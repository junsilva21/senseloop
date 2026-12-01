package com.senseloop.core.ble;

import java.util.ArrayList;
import java.util.Collections;
import java.util.List;

/**
 * Android ScanResult에서 꺼낸 값만 담는 입력 객체.
 * Android 클래스에 의존하지 않게 해서 JVM 단위 테스트에서 그대로 쓸 수 있게 한다.
 *
 * 실제 앱에서는 fromAdvertisingBytes()를 쓴다. 광고 전체 AD 바이트 하나에서 Local Name·UUID·Service Data를
 * 꺼내므로, 서버로 보내는 rawData와 Core의 판정 근거가 같은 바이트가 된다 (Backend API v1.2 §5).
 */
public final class AdvertisementInput {
    private final String localName;
    private final List<String> serviceUuids;
    private final byte[] environmentalServiceData;
    private final byte[] rawAdvertisementBytes;
    private final String mac;
    private final Integer rssiDbm;
    private final long elapsedRealtimeNanos;
    private final long observedAtEpochMs;

    /**
     * 광고 전체 AD 바이트가 없는 입력. 서버에 보낼 때 rawData는 null이 되고 rawUnavailableReason이 붙는다.
     * 테스트나 원본을 얻지 못한 경우에만 쓴다.
     */
    public AdvertisementInput(String localName, List<String> serviceUuids, byte[] environmentalServiceData,
                              String mac, Integer rssiDbm, long elapsedRealtimeNanos, long observedAtEpochMs) {
        this(localName, serviceUuids, environmentalServiceData, null,
                mac, rssiDbm, elapsedRealtimeNanos, observedAtEpochMs);
    }

    /**
     * @param localName                광고의 Local Name (없으면 null)
     * @param serviceUuids             Service UUID와 Service Data 키를 합친 128비트 문자열 목록
     * @param environmentalServiceData 0x181A Service Data (없으면 null)
     * @param rawAdvertisementBytes    광고 전체 AD 바이트 (ScanRecord.getBytes(), 없으면 null). 그대로 보존한다
     * @param mac                      관측한 MAC. 대상 판정에는 쓰지 않고 기록·Research mac에만 쓴다
     * @param rssiDbm                  RSSI (없으면 null)
     * @param elapsedRealtimeNanos     ScanResult.getTimestampNanos(). 간격·누적 계산용 단조 시각
     * @param observedAtEpochMs        기록용 벽시계 시각
     */
    public AdvertisementInput(String localName, List<String> serviceUuids, byte[] environmentalServiceData,
                              byte[] rawAdvertisementBytes, String mac, Integer rssiDbm,
                              long elapsedRealtimeNanos, long observedAtEpochMs) {
        this.localName = localName;
        this.serviceUuids = serviceUuids == null
                ? Collections.<String>emptyList()
                : Collections.unmodifiableList(new ArrayList<String>(serviceUuids));
        this.environmentalServiceData = environmentalServiceData == null ? null : environmentalServiceData.clone();
        this.rawAdvertisementBytes = rawAdvertisementBytes == null ? null : rawAdvertisementBytes.clone();
        this.mac = mac;
        this.rssiDbm = rssiDbm;
        this.elapsedRealtimeNanos = elapsedRealtimeNanos;
        this.observedAtEpochMs = observedAtEpochMs;
    }

    /**
     * 광고 전체 AD 바이트에서 입력을 만든다.
     *
     * @param adBytes ScanRecord.getBytes(). null이면 이름·UUID·Service Data가 모두 없는 입력이 된다
     */
    public static AdvertisementInput fromAdvertisingBytes(byte[] adBytes, String mac, Integer rssiDbm,
                                                          long elapsedRealtimeNanos, long observedAtEpochMs) {
        AdStructureParser.Result ad = AdStructureParser.parse(adBytes);
        return new AdvertisementInput(ad.getLocalName(), ad.getServiceUuids(),
                ad.getServiceData(TargetMatcher.ENVIRONMENTAL_SENSING_UUID), adBytes,
                mac, rssiDbm, elapsedRealtimeNanos, observedAtEpochMs);
    }

    public String getLocalName() { return localName; }
    public List<String> getServiceUuids() { return serviceUuids; }
    public byte[] getEnvironmentalServiceData() {
        return environmentalServiceData == null ? null : environmentalServiceData.clone();
    }
    /** 광고 전체 AD 바이트. 받은 그대로이며 뒤쪽 0 채움도 지우지 않는다. 없으면 null. */
    public byte[] getRawAdvertisementBytes() {
        return rawAdvertisementBytes == null ? null : rawAdvertisementBytes.clone();
    }
    public String getMac() { return mac; }
    public Integer getRssiDbm() { return rssiDbm; }
    public long getElapsedRealtimeNanos() { return elapsedRealtimeNanos; }
    public long getObservedAtEpochMs() { return observedAtEpochMs; }
}
