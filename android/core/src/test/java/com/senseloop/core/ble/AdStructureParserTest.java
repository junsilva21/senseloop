package com.senseloop.core.ble;

import org.junit.Test;

import java.io.ByteArrayOutputStream;
import java.util.Arrays;

import static com.senseloop.core.ble.Packets.*;
import static org.junit.Assert.*;

/**
 * 광고 전체 AD 바이트 해석 (Backend API v1.2 §5 advertisement.rawData).
 * 기준 예시는 v1.2 관측 A 예시의 rawData다.
 */
public class AdStructureParserTest {

    /** v1.2 §5 예시 rawData "DAlkZW1vLXNlbnNvcgMDGhgLFhoYMAKeB/2EAms="를 직접 푼 29바이트. */
    static final byte[] V12_AD = {
            0x0C, 0x09, 'd', 'e', 'm', 'o', '-', 's', 'e', 'n', 's', 'o', 'r', // Complete Local Name
            0x03, 0x03, 0x1A, 0x18,                                            // 16비트 UUID 목록: 181A
            0x0B, 0x16, 0x1A, 0x18,                                            // Service Data, UUID 181A
            0x30, 0x02, (byte) 0x9E, 0x07, (byte) 0xFD, (byte) 0x84, 0x02, 0x6B // 8바이트
    };
    static final byte[] V12_SERVICE_DATA = {0x30, 0x02, (byte) 0x9E, 0x07, (byte) 0xFD, (byte) 0x84, 0x02, 0x6B};
    static final SensorTarget DEMO = new SensorTarget("sensor 01", "demo-sensor", PacketType.GENERAL);

    @Test
    public void v12Fixture_nameUuidAndServiceData() {
        AdStructureParser.Result r = AdStructureParser.parse(V12_AD);
        assertEquals("demo-sensor", r.getLocalName());
        assertEquals(Arrays.asList(TargetMatcher.ENVIRONMENTAL_SENSING_UUID), r.getServiceUuids()); // 중복 없이 1개
        assertArrayEquals(V12_SERVICE_DATA, r.getServiceData(TargetMatcher.ENVIRONMENTAL_SENSING_UUID));
        assertFalse(r.isMalformed());
    }

    @Test
    public void v12Fixture_endToEnd_targetParsedAndValues() {
        AdvertisementInput in = AdvertisementInput.fromAdvertisingBytes(V12_AD, null, -61, 1L, 0L);
        BleObservation obs = AdvertisementProcessor.process(DEMO, in, refAt(1_795_327_229L));
        assertTrue(obs.isTargetObserved());
        assertTrue(obs.isPacketParsed());
        Measurement m = obs.getMeasurement();
        assertEquals(560.0, m.getCo2Family().getValue(), 0.0);
        assertEquals(19.5, m.getTemperature().getValue(), 0.0);
        assertEquals(1_795_327_229L, m.getTimestampUnsigned()); // 2026-11-22T06:00:29Z
        assertTrue(m.hasAllRequiredFieldsValid());
        assertArrayEquals(V12_AD, in.getRawAdvertisementBytes()); // 원본은 그대로 보존
    }

    @Test
    public void trailingZeroPadding_isIgnored_andRawKeepsPadding() {
        byte[] padded = Arrays.copyOf(V12_AD, 62); // getBytes()가 0으로 채운 버퍼를 줄 수 있다
        AdStructureParser.Result r = AdStructureParser.parse(padded);
        assertEquals("demo-sensor", r.getLocalName());
        assertArrayEquals(V12_SERVICE_DATA, r.getServiceData(TargetMatcher.ENVIRONMENTAL_SENSING_UUID));
        assertFalse(r.isMalformed());
        AdvertisementInput in = AdvertisementInput.fromAdvertisingBytes(padded, null, null, 1L, 0L);
        assertEquals(62, in.getRawAdvertisementBytes().length);
    }

    @Test
    public void scanResponseAfterPadding_isStillRead() {
        // 광고 31바이트(UUID + Service Data + 0 채움) 뒤에 scan response(이름)가 붙은 경우
        byte[] adv = Arrays.copyOf(concat(
                new byte[]{0x03, 0x03, 0x1A, 0x18},
                new byte[]{0x0B, 0x16, 0x1A, 0x18}, V12_SERVICE_DATA), 31);
        byte[] rsp = concat(new byte[]{0x0C, 0x09}, "demo-sensor".getBytes());
        AdStructureParser.Result r = AdStructureParser.parse(concat(adv, rsp));
        assertEquals("demo-sensor", r.getLocalName());
        assertTrue(TargetMatcher.isTarget(DEMO, r.getLocalName(), r.getServiceUuids()));
    }

    @Test
    public void lengthBeyondEnd_keepsEarlierStructures_andMarksMalformed() {
        byte[] broken = concat(Arrays.copyOf(V12_AD, 17), new byte[]{0x0B, 0x16, 0x1A}); // Service Data가 잘림
        AdStructureParser.Result r = AdStructureParser.parse(broken);
        assertTrue(r.isMalformed());
        assertEquals("demo-sensor", r.getLocalName());
        assertTrue(r.getServiceUuids().contains(TargetMatcher.ENVIRONMENTAL_SENSING_UUID));
        assertNull(r.getServiceData(TargetMatcher.ENVIRONMENTAL_SENSING_UUID));

        // 대상 관측은 남고, Service Data가 없으므로 구조 파싱만 실패한다 (F3 FR-34·40)
        BleObservation obs = AdvertisementProcessor.process(DEMO,
                AdvertisementInput.fromAdvertisingBytes(broken, null, null, 1L, 0L), null);
        assertTrue(obs.isTargetObserved());
        assertFalse(obs.isPacketParsed());
        assertEquals(ErrorCodes.NO_SERVICE_DATA, obs.getParseErrorCode());
    }

    @Test
    public void serviceDataKeyAlone_countsAsUuid() {
        // UUID 목록 AD 없이 Service Data만 있어도 0x181A가 있는 것으로 본다(기존 입력 규칙과 같다)
        byte[] ad = concat(new byte[]{0x0C, 0x09}, "demo-sensor".getBytes(),
                new byte[]{0x0B, 0x16, 0x1A, 0x18}, V12_SERVICE_DATA);
        AdStructureParser.Result r = AdStructureParser.parse(ad);
        assertTrue(TargetMatcher.isTarget(DEMO, r.getLocalName(), r.getServiceUuids()));
    }

    @Test
    public void completeNamePreferredOverShortened_shortenedUsedAlone() {
        byte[] both = concat(new byte[]{0x05, 0x08}, "demo".getBytes(),
                new byte[]{0x0C, 0x09}, "demo-sensor".getBytes());
        assertEquals("demo-sensor", AdStructureParser.parse(both).getLocalName());
        byte[] shortOnly = concat(new byte[]{0x05, 0x08}, "demo".getBytes());
        assertEquals("demo", AdStructureParser.parse(shortOnly).getLocalName());
    }

    @Test
    public void uuid128AndUuid32Lists_areExpanded() {
        // 128비트 6e400001-b5a3-f393-e0a9-e50e24dcca9e (Little-Endian으로 실림), 32비트 0x1234181A
        byte[] u128 = {(byte) 0x9e, (byte) 0xca, (byte) 0xdc, 0x24, 0x0e, (byte) 0xe5, (byte) 0xa9, (byte) 0xe0,
                (byte) 0x93, (byte) 0xf3, (byte) 0xa3, (byte) 0xb5, 0x01, 0x00, 0x40, 0x6e};
        byte[] ad = concat(new byte[]{0x11, 0x07}, u128, new byte[]{0x05, 0x05, 0x1A, 0x18, 0x34, 0x12});
        AdStructureParser.Result r = AdStructureParser.parse(ad);
        assertEquals(Arrays.asList("6e400001-b5a3-f393-e0a9-e50e24dcca9e",
                "1234181a-0000-1000-8000-00805f9b34fb"), r.getServiceUuids());
        // 32비트 1234181A는 16비트 181A와 다른 UUID다
        assertFalse(TargetMatcher.hasEnvironmentalSensingUuid(r.getServiceUuids()));
    }

    @Test
    public void oddUuidListLength_marksMalformed_keepsWholeUuids() {
        AdStructureParser.Result r = AdStructureParser.parse(new byte[]{0x04, 0x03, 0x1A, 0x18, 0x0F});
        assertTrue(r.isMalformed());
        assertEquals(Arrays.asList(TargetMatcher.ENVIRONMENTAL_SENSING_UUID), r.getServiceUuids());
    }

    @Test
    public void nullOrEmptyBytes_giveEmptyResult() {
        for (byte[] b : new byte[][]{null, new byte[0], new byte[31]}) {
            AdStructureParser.Result r = AdStructureParser.parse(b);
            assertNull(r.getLocalName());
            assertTrue(r.getServiceUuids().isEmpty());
            assertFalse(r.isMalformed());
        }
    }

    @Test
    public void opensrcServiceDataWithExtraBytes_isPassedWhole() {
        byte[] sd = withLength(opensrc(2150, 4500, 2, 200, 693, TS), 16);
        byte[] ad = concat(new byte[]{0x09, 0x09}, "opensrc1".getBytes(),
                new byte[]{(byte) (sd.length + 3), 0x16, 0x1A, 0x18}, sd);
        AdvertisementInput in = AdvertisementInput.fromAdvertisingBytes(ad, "M", -50, 1L, 0L);
        BleObservation obs = AdvertisementProcessor.process(SensorTarget.opensrc(1), in, refAt(TS));
        assertTrue(obs.isPacketParsed());
        assertEquals(16, obs.getRawPacket().getActualLength());
        assertEquals(Boolean.TRUE, obs.getRawPacket().getExtraBytesPresent());
    }

    // ---- serviceDataLengthBytes · extraBytesPresent (API v1.2 §5) ----

    @Test
    public void extraBytesPresent_general() {
        assertEquals(Boolean.FALSE, PacketParser.parse(PacketType.GENERAL, general(600, 2000, TS)).getExtraBytesPresent());
        assertNull(PacketParser.parse(PacketType.GENERAL, withLength(general(600, 2000, TS), 7)).getExtraBytesPresent());
        assertNull(PacketParser.parse(PacketType.GENERAL, withLength(general(600, 2000, TS), 9)).getExtraBytesPresent());
        assertNull(PacketParser.parse(PacketType.GENERAL, null).getExtraBytesPresent());
    }

    @Test
    public void extraBytesPresent_opensrc() {
        byte[] thirteen = opensrc(2150, 4500, 2, 200, 693, TS);
        assertEquals(Boolean.FALSE, PacketParser.parse(PacketType.OPENSRC, thirteen).getExtraBytesPresent());
        assertEquals(Boolean.TRUE, PacketParser.parse(PacketType.OPENSRC, withLength(thirteen, 14)).getExtraBytesPresent());
        assertNull(PacketParser.parse(PacketType.OPENSRC, withLength(thirteen, 12)).getExtraBytesPresent());
    }

    @Test
    public void serviceDataLengthBytes_nullOnlyWithoutServiceData() {
        assertEquals(Integer.valueOf(8), PacketParser.parse(PacketType.GENERAL, general(600, 2000, TS)).getServiceDataLengthBytes());
        assertEquals(Integer.valueOf(0), PacketParser.parse(PacketType.GENERAL, new byte[0]).getServiceDataLengthBytes());
        assertNull(PacketParser.parse(PacketType.GENERAL, null).getServiceDataLengthBytes());
    }

    static byte[] concat(byte[]... parts) {
        ByteArrayOutputStream out = new ByteArrayOutputStream();
        for (byte[] p : parts) out.write(p, 0, p.length);
        return out.toByteArray();
    }
}
