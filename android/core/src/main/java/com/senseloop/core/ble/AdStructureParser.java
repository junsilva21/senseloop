package com.senseloop.core.ble;

import java.nio.charset.Charset;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collections;
import java.util.LinkedHashMap;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;

/**
 * 광고 전체 AD 바이트(Android ScanRecord.getBytes())를 AD 구조 단위로 나눈다.
 *
 * AD 구조 하나는 [길이 L][종류 1바이트][데이터 L−1바이트]로 되어 있다. 길이 L은 종류 바이트를 포함한다.
 * Backend API v1.2 §5가 rawData에 광고 전체 AD 바이트를 보내라고 정했다. 그래서 서버로 보내는 원본과
 * Core가 판정에 쓰는 Local Name·UUID·Service Data가 같은 바이트에서 나오도록 이 클래스로 직접 꺼낸다.
 *
 * 자료에는 없지만 Bluetooth Core 규격의 AD 형식을 따른 구현이다. 다음 두 가지는 Core가 정한 처리다.
 * - 길이 바이트 0은 채움 바이트로 보고 건너뛴다. Android ScanRecord는 0에서 해석을 멈춘다.
 *   하지만 광고 뒤에 scan response가 이어 붙는 경우를 놓치지 않으려고 끝까지 읽는다.
 *   실기기의 getBytes()가 어떤 모양인지는 확인하지 않았다.
 * - 길이가 남은 바이트보다 길면 그 구조부터 해석을 멈추고 malformed=true로 둔다. 앞에서 읽은 구조는 유지한다.
 */
public final class AdStructureParser {
    static final int TYPE_UUID16_INCOMPLETE = 0x02;
    static final int TYPE_UUID16_COMPLETE = 0x03;
    static final int TYPE_UUID32_INCOMPLETE = 0x04;
    static final int TYPE_UUID32_COMPLETE = 0x05;
    static final int TYPE_UUID128_INCOMPLETE = 0x06;
    static final int TYPE_UUID128_COMPLETE = 0x07;
    static final int TYPE_LOCAL_NAME_SHORT = 0x08;
    static final int TYPE_LOCAL_NAME_COMPLETE = 0x09;
    static final int TYPE_SERVICE_DATA_UUID16 = 0x16;
    static final int TYPE_SERVICE_DATA_UUID32 = 0x20;
    static final int TYPE_SERVICE_DATA_UUID128 = 0x21;

    private static final Charset UTF_8 = Charset.forName("UTF-8");
    private static final String BASE_UUID_SUFFIX = "-0000-1000-8000-00805f9b34fb";

    private AdStructureParser() {}

    /** AD 바이트를 해석한 결과. */
    public static final class Result {
        private final String localName;
        private final List<String> serviceUuids;
        private final Map<String, byte[]> serviceData;
        private final boolean malformed;

        Result(String localName, List<String> serviceUuids, Map<String, byte[]> serviceData, boolean malformed) {
            this.localName = localName;
            this.serviceUuids = Collections.unmodifiableList(serviceUuids);
            this.serviceData = Collections.unmodifiableMap(serviceData);
            this.malformed = malformed;
        }

        /** Complete Local Name(0x09). 없으면 Shortened Local Name(0x08). 둘 다 없으면 null. */
        public String getLocalName() { return localName; }

        /** UUID 목록 AD와 Service Data 키를 합친 128비트 소문자 문자열. 처음 나온 순서대로, 중복 없이. */
        public List<String> getServiceUuids() { return serviceUuids; }

        /** 해당 UUID의 Service Data(UUID 바이트를 뺀 나머지). 같은 UUID가 여러 번 나오면 처음 것. 없으면 null. */
        public byte[] getServiceData(String uuid128) {
            byte[] data = serviceData.get(uuid128.toLowerCase(Locale.ROOT));
            return data == null ? null : data.clone();
        }

        /** 길이가 맞지 않는 구조를 만나 해석을 중간에 멈췄는가. */
        public boolean isMalformed() { return malformed; }
    }

    public static Result parse(byte[] ad) {
        String completeName = null;
        String shortName = null;
        Set<String> uuids = new LinkedHashSet<String>();
        Map<String, byte[]> serviceData = new LinkedHashMap<String, byte[]>();
        boolean malformed = false;

        if (ad == null) return new Result(null, new ArrayList<String>(), serviceData, false);

        int pos = 0;
        while (pos < ad.length) {
            int length = ad[pos] & 0xFF;
            if (length == 0) { // 채움 바이트
                pos++;
                continue;
            }
            if (pos + 1 + length > ad.length) {
                malformed = true;
                break;
            }
            int type = ad[pos + 1] & 0xFF;
            byte[] data = Arrays.copyOfRange(ad, pos + 2, pos + 1 + length);
            pos += 1 + length;

            switch (type) {
                case TYPE_LOCAL_NAME_COMPLETE:
                    if (completeName == null) completeName = new String(data, UTF_8);
                    break;
                case TYPE_LOCAL_NAME_SHORT:
                    if (shortName == null) shortName = new String(data, UTF_8);
                    break;
                case TYPE_UUID16_INCOMPLETE:
                case TYPE_UUID16_COMPLETE:
                    malformed |= addUuidList(data, 2, uuids);
                    break;
                case TYPE_UUID32_INCOMPLETE:
                case TYPE_UUID32_COMPLETE:
                    malformed |= addUuidList(data, 4, uuids);
                    break;
                case TYPE_UUID128_INCOMPLETE:
                case TYPE_UUID128_COMPLETE:
                    malformed |= addUuidList(data, 16, uuids);
                    break;
                case TYPE_SERVICE_DATA_UUID16:
                    malformed |= addServiceData(data, 2, uuids, serviceData);
                    break;
                case TYPE_SERVICE_DATA_UUID32:
                    malformed |= addServiceData(data, 4, uuids, serviceData);
                    break;
                case TYPE_SERVICE_DATA_UUID128:
                    malformed |= addServiceData(data, 16, uuids, serviceData);
                    break;
                default:
                    // Flags(0x01), 제조사 데이터(0xFF) 등은 판정에 쓰지 않는다. 원본은 rawData로 그대로 보낸다.
                    break;
            }
        }
        String name = completeName != null ? completeName : shortName;
        return new Result(name, new ArrayList<String>(uuids), serviceData, malformed);
    }

    /** @return 데이터 길이가 UUID 크기의 배수가 아니면 true(남는 바이트는 버린다) */
    private static boolean addUuidList(byte[] data, int size, Set<String> out) {
        for (int i = 0; i + size <= data.length; i += size) {
            out.add(toUuid128(data, i, size));
        }
        return data.length % size != 0;
    }

    /** @return Service Data가 UUID 크기보다 짧으면 true(그 구조는 버린다) */
    private static boolean addServiceData(byte[] data, int size, Set<String> uuids, Map<String, byte[]> out) {
        if (data.length < size) return true;
        String uuid = toUuid128(data, 0, size);
        uuids.add(uuid);
        if (!out.containsKey(uuid)) out.put(uuid, Arrays.copyOfRange(data, size, data.length));
        return false;
    }

    /** Little-Endian UUID 바이트를 128비트 소문자 문자열로 바꾼다. 16·32비트는 Bluetooth Base UUID로 늘린다. */
    static String toUuid128(byte[] b, int offset, int size) {
        if (size == 2 || size == 4) {
            long v = 0;
            for (int i = size - 1; i >= 0; i--) v = (v << 8) | (b[offset + i] & 0xFF);
            return String.format(Locale.ROOT, "%08x", v) + BASE_UUID_SUFFIX;
        }
        StringBuilder hex = new StringBuilder(32);
        for (int i = 15; i >= 0; i--) hex.append(String.format(Locale.ROOT, "%02x", b[offset + i] & 0xFF));
        String h = hex.toString();
        return h.substring(0, 8) + "-" + h.substring(8, 12) + "-" + h.substring(12, 16) + "-"
                + h.substring(16, 20) + "-" + h.substring(20);
    }
}
