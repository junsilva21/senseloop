package com.senseloop.core.ble.api;

import com.senseloop.core.ble.AdvertisementInput;
import com.senseloop.core.ble.AdvertisementProcessor;
import com.senseloop.core.ble.BleObservation;
import com.senseloop.core.ble.ErrorCodes;
import com.senseloop.core.ble.PacketType;
import com.senseloop.core.ble.SensorTarget;
import com.senseloop.core.ble.TargetMatcher;
import org.junit.Test;

import java.io.ByteArrayOutputStream;
import java.nio.ByteBuffer;
import java.nio.ByteOrder;
import java.util.Arrays;
import java.util.Collections;
import java.util.Random;

import static org.junit.Assert.*;

/** Core 결과 → Backend API v1.2 §5 관측 A 필드 변환. 기대값은 v1.2 예시 JSON과 인수인계 10.3·10.4의 Core 결정. */
public class ObservationDtoMapperTest {

    static final String V12_RAW = "DAlkZW1vLXNlbnNvcgMDGhgLFhoYMAKeB/2EAms=";
    static final long V12_TS = 1_795_327_229L; // 2026-11-22T06:00:29Z
    static final SensorTarget DEMO = new SensorTarget("sensor 01", "demo-sensor", PacketType.GENERAL);

    private static ObservationBleDto dtoFromAd(SensorTarget target, byte[] ad, Long refMs) {
        AdvertisementInput in = AdvertisementInput.fromAdvertisingBytes(ad, null, -61, 1L, 0L);
        return ObservationDtoMapper.toDto(AdvertisementProcessor.process(target, in, refMs));
    }

    // ---- v1.2 예시와 같은 값이 나오는가 ----

    @Test
    public void v12Fixture_matchesExampleJson() {
        byte[] ad = java.util.Base64.getDecoder().decode(V12_RAW);
        ObservationBleDto d = dtoFromAd(DEMO, ad, V12_TS * 1000L);

        assertTrue(d.targetObserved);
        assertTrue(d.packetParsed);
        assertEquals("2026-11-22T06:00:29Z", d.measuredAt);
        assertNull(d.parseErrorCode);
        assertNull(d.rawUnavailableReason);
        assertEquals(Integer.valueOf(8), d.serviceDataLengthBytes);
        assertEquals(Boolean.FALSE, d.extraBytesPresent);
        assertNull(d.timestampErrorCode);

        assertEquals("CO2", d.measurement.co2Kind);
        assertEquals(2, d.measurement.fields.size()); // timestamp는 fields에 넣지 않는다
        assertField(d.measurement.fields.get(0), "temp", 19.5, "C", true, null);
        assertField(d.measurement.fields.get(1), "co2", 560, "ppm", true, null);
        assertEquals(Integer.class, d.measurement.fields.get(1).value.getClass()); // 560.0이 아니라 560

        assertEquals("demo-sensor", d.advertisement.bleName);
        assertEquals(Collections.singletonList("181A"), d.advertisement.serviceUuids);
        assertNull(d.advertisement.mac);
        assertEquals(Integer.valueOf(-61), d.advertisement.rssiDbm);
        assertEquals("BASE64", d.advertisement.rawEncoding);
        assertEquals(V12_RAW, d.advertisement.rawData); // 광고 전체 AD 바이트를 바꾸지 않고 다시 인코딩
        assertNull(d.advertisement.rawRef);
    }

    // ---- 시각 ----

    @Test
    public void signAmbiguous_FFFFFFFF_measuredAtNull_codeSet_packetStillParsed() {
        // v1.2 §5 부호 경계 시험 예: 원 4바이트 FF FF FF FF
        ObservationBleDto d = dtoFromAd(DEMO, adWith("demo-sensor", general(600, 2000, 0xFFFF_FFFFL)), V12_TS * 1000L);
        assertTrue(d.targetObserved);
        assertTrue(d.packetParsed);
        assertNull(d.parseErrorCode);
        assertNull(d.measuredAt);
        assertEquals(ErrorCodes.TIMESTAMP_SIGN_AMBIGUOUS, d.timestampErrorCode);
        assertNotNull(d.measurement); // 다른 항목과 원본은 보존한다
        assertField(d.measurement.fields.get(1), "co2", 600, "ppm", true, null);
    }

    @Test
    public void highBitZero_isNotAmbiguous() {
        ObservationBleDto d = dtoFromAd(DEMO, adWith("demo-sensor", general(600, 2000, 0x7FFF_FFFFL)), null);
        assertEquals("2038-01-19T03:14:07Z", d.measuredAt);
        assertNull(d.timestampErrorCode);
    }

    @Test
    public void futureTimestamp_isSentAsIs_serverDecides() {
        // Core 기준으로는 미래(+31초)지만 관측 A에는 measuredAt을 그대로 보낸다 (인수인계 10.3)
        ObservationBleDto d = dtoFromAd(DEMO, adWith("demo-sensor", general(600, 2000, V12_TS)), (V12_TS - 31) * 1000L);
        assertEquals("2026-11-22T06:00:29Z", d.measuredAt);
        assertNull(d.timestampErrorCode);
    }

    @Test
    public void noTrustedServerTime_isSentAsIs() {
        ObservationBleDto d = dtoFromAd(DEMO, adWith("demo-sensor", general(600, 2000, V12_TS)), null);
        assertEquals("2026-11-22T06:00:29Z", d.measuredAt);
        assertNull(d.timestampErrorCode);
    }

    // ---- 항목 이름·단위·valid ----

    @Test
    public void opensrc_namesUnitsAndKind() {
        ObservationBleDto d = dtoFromAd(SensorTarget.opensrc(1),
                adWith("opensrc1", opensrc(2150, 4550, 2, 200, 693, V12_TS)), V12_TS * 1000L);
        assertEquals("ECO2", d.measurement.co2Kind);
        assertEquals(5, d.measurement.fields.size());
        assertField(d.measurement.fields.get(0), "temp", 21.5, "C", true, null);
        assertField(d.measurement.fields.get(1), "humidity", 45.5, "%", false, ErrorCodes.NO_VALIDATION_RULE);
        assertField(d.measurement.fields.get(2), "aqi", 2, null, false, ErrorCodes.NO_VALIDATION_RULE);
        assertField(d.measurement.fields.get(3), "tvoc", 200, "ppb", false, ErrorCodes.NO_VALIDATION_RULE);
        assertField(d.measurement.fields.get(4), "eco2", 693, "ppm", true, null);
        assertEquals(Boolean.FALSE, d.extraBytesPresent);
        assertEquals("2026-11-22T06:00:29Z", d.measuredAt); // opensrc는 uint32라 부호 모호가 없다
    }

    @Test
    public void opensrc3ZeroTemperature_isInvalidWithKnownZero() {
        ObservationBleDto d = dtoFromAd(SensorTarget.opensrc(3),
                adWith("opensrc3", opensrc(0, 0, 2, 200, 693, V12_TS)), V12_TS * 1000L);
        assertField(d.measurement.fields.get(0), "temp", 0.0, "C", false, ErrorCodes.KNOWN_ZERO_ERROR);
        assertField(d.measurement.fields.get(4), "eco2", 693, "ppm", true, null);
    }

    @Test
    public void invalidValue_keepsOriginalValue() {
        ObservationBleDto d = dtoFromAd(DEMO, adWith("demo-sensor", general(0, -5000, V12_TS)), V12_TS * 1000L);
        assertField(d.measurement.fields.get(0), "temp", -50.0, "C", false, ErrorCodes.READ_FAILURE);
        assertField(d.measurement.fields.get(1), "co2", 0, "ppm", false, ErrorCodes.READ_FAILURE);
    }

    // ---- 구조 파싱 실패·원본 없음·대상 아님 ----

    @Test
    public void lengthError_noMeasurement_lengthKept() {
        byte[] nine = Arrays.copyOf(general(600, 2000, V12_TS), 9);
        ObservationBleDto d = dtoFromAd(DEMO, adWith("demo-sensor", nine), V12_TS * 1000L);
        assertTrue(d.targetObserved);
        assertFalse(d.packetParsed);
        assertEquals(ErrorCodes.INVALID_LENGTH, d.parseErrorCode);
        assertNull(d.measurement);
        assertNull(d.measuredAt);
        assertNull(d.timestampErrorCode);
        assertEquals(Integer.valueOf(9), d.serviceDataLengthBytes);
        assertNull(d.extraBytesPresent);
        assertNotNull(d.advertisement.rawData);
    }

    @Test
    public void noServiceData_lengthNull() {
        byte[] ad = concat(new byte[]{0x0C, 0x09}, "demo-sensor".getBytes(), new byte[]{0x03, 0x03, 0x1A, 0x18});
        ObservationBleDto d = dtoFromAd(DEMO, ad, null);
        assertTrue(d.targetObserved);
        assertEquals(ErrorCodes.NO_SERVICE_DATA, d.parseErrorCode);
        assertNull(d.serviceDataLengthBytes);
        assertNull(d.extraBytesPresent);
    }

    @Test
    public void withoutRawBytes_rawFieldsNull_reasonSet() {
        AdvertisementInput in = new AdvertisementInput("demo-sensor",
                Collections.singletonList(TargetMatcher.ENVIRONMENTAL_SENSING_UUID),
                general(600, 2000, V12_TS), "AA:BB:CC:DD:EE:FF", -70, 1L, 0L);
        ObservationBleDto d = ObservationDtoMapper.toDto(AdvertisementProcessor.process(DEMO, in, null));
        assertNull(d.advertisement.rawEncoding);
        assertNull(d.advertisement.rawData);
        assertEquals(ErrorCodes.RAW_AD_BYTES_UNAVAILABLE, d.rawUnavailableReason);
        assertEquals("AA:BB:CC:DD:EE:FF", d.advertisement.mac);
    }

    @Test(expected = IllegalArgumentException.class)
    public void nonTarget_isRejected() {
        BleObservation obs = AdvertisementProcessor.process(DEMO,
                AdvertisementInput.fromAdvertisingBytes(adWith("other", general(600, 2000, V12_TS)), null, null, 1L, 0L),
                null);
        ObservationDtoMapper.toDto(obs);
    }

    // ---- 형식 도우미 ----

    @Test
    public void base64_matchesJdk_forManyLengths() {
        Random rnd = new Random(42);
        for (int len = 0; len <= 64; len++) {
            byte[] b = new byte[len];
            rnd.nextBytes(b);
            assertEquals("len=" + len, java.util.Base64.getEncoder().encodeToString(b), ApiFormats.base64(b));
        }
    }

    @Test
    public void rfc3339_boundaries() {
        assertEquals("1970-01-01T00:00:00Z", ApiFormats.rfc3339UtcSeconds(0));
        assertEquals("2106-02-07T06:28:15Z", ApiFormats.rfc3339UtcSeconds(4_294_967_295L)); // opensrc uint32 최댓값
    }

    @Test
    public void shortUuid_forms() {
        assertEquals("181A", ApiFormats.shortUuid(TargetMatcher.ENVIRONMENTAL_SENSING_UUID));
        assertEquals("181A", ApiFormats.shortUuid("0000181A-0000-1000-8000-00805F9B34FB"));
        assertEquals("1234181A", ApiFormats.shortUuid("1234181a-0000-1000-8000-00805f9b34fb"));
        assertEquals("6e400001-b5a3-f393-e0a9-e50e24dcca9e",
                ApiFormats.shortUuid("6E400001-B5A3-F393-E0A9-E50E24DCCA9E"));
    }

    // ---- 도우미 ----

    private static void assertField(MeasurementFieldDto f, String name, Number value, String unit,
                                    boolean valid, String errorCode) {
        assertEquals(name, f.name);
        assertEquals(name, value.doubleValue(), f.value.doubleValue(), 0.0);
        assertEquals(name, unit, f.unit);
        assertEquals(name, valid, f.valid);
        assertEquals(name, errorCode, f.errorCode);
    }

    static byte[] general(int co2, int tempX100, long ts) {
        return ByteBuffer.allocate(8).order(ByteOrder.LITTLE_ENDIAN)
                .putShort((short) co2).putShort((short) tempX100).putInt((int) ts).array();
    }

    static byte[] opensrc(int tempX100, int humX100, int aqi, int tvoc, int eco2, long ts) {
        return ByteBuffer.allocate(13).order(ByteOrder.LITTLE_ENDIAN)
                .putShort((short) tempX100).putShort((short) humX100).put((byte) aqi)
                .putShort((short) tvoc).putShort((short) eco2).putInt((int) ts).array();
    }

    /** Complete Local Name + 16비트 UUID 181A + 181A Service Data로 된 광고 AD 바이트. */
    static byte[] adWith(String name, byte[] serviceData) {
        byte[] n = name.getBytes();
        return concat(new byte[]{(byte) (n.length + 1), 0x09}, n,
                new byte[]{0x03, 0x03, 0x1A, 0x18},
                new byte[]{(byte) (serviceData.length + 3), 0x16, 0x1A, 0x18}, serviceData);
    }

    static byte[] concat(byte[]... parts) {
        ByteArrayOutputStream out = new ByteArrayOutputStream();
        for (byte[] p : parts) out.write(p, 0, p.length);
        return out.toByteArray();
    }
}
