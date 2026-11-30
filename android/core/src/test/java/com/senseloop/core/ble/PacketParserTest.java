package com.senseloop.core.ble;

import org.junit.Test;

import static com.senseloop.core.ble.Packets.*;
import static org.junit.Assert.*;

/** F3 TC-38~42: 길이 검사와 Little-Endian 해석. */
public class PacketParserTest {

    @Test
    public void tc38_general_onlyExactly8BytesParse() {
        byte[] eight = general(600, 2000, TS);
        assertTrue(PacketParser.parse(PacketType.GENERAL, eight).isPacketParsed());

        RawPacket seven = PacketParser.parse(PacketType.GENERAL, withLength(eight, 7));
        assertFalse(seven.isPacketParsed());
        assertEquals(ErrorCodes.INVALID_LENGTH, seven.getParseErrorCode());
        assertEquals(7, seven.getActualLength());

        RawPacket nine = PacketParser.parse(PacketType.GENERAL, withLength(eight, 9));
        assertFalse(nine.isPacketParsed());
        assertEquals(9, nine.getActualLength());
    }

    @Test
    public void tc38_failedParse_keepsOriginalBytes() {
        byte[] seven = withLength(general(600, 2000, TS), 7);
        assertArrayEquals(seven, PacketParser.parse(PacketType.GENERAL, seven).getRawServiceData());
    }

    @Test
    public void tc39_opensrc_12Fails_13AndLongerGiveSameResult() {
        byte[] thirteen = opensrc(2150, 4500, 2, 200, 693, TS);
        assertFalse(PacketParser.parse(PacketType.OPENSRC, withLength(thirteen, 12)).isPacketParsed());

        RawPacket r13 = PacketParser.parse(PacketType.OPENSRC, thirteen);
        RawPacket r14 = PacketParser.parse(PacketType.OPENSRC, withLength(thirteen, 14));
        byte[] longer = withLength(thirteen, 21);
        for (int i = 13; i < 21; i++) longer[i] = (byte) 0xAB; // 검증용 추가 바이트
        RawPacket r21 = PacketParser.parse(PacketType.OPENSRC, longer);

        for (RawPacket r : new RawPacket[]{r13, r14, r21}) {
            assertTrue(r.isPacketParsed());
            assertEquals(2150, r.getTemperatureX100());
            assertEquals(4500, r.getHumidityX100());
            assertEquals(2, r.getAqi());
            assertEquals(200, r.getTvocPpb());
            assertEquals(693, r.getCo2Ppm());
            assertEquals(TS, r.getTimestampUnsigned());
        }
        assertEquals(21, r21.getActualLength());
    }

    @Test
    public void tc40_general_literalBytes_co2First_negativeTemperature() {
        // python struct.pack('<HhI', 600, -1234, 1795498417)
        byte[] raw = {0x58, 0x02, 0x2e, (byte) 0xfb, (byte) 0xb1, 0x21, 0x05, 0x6b};
        RawPacket r = PacketParser.parse(PacketType.GENERAL, raw);
        assertTrue(r.isPacketParsed());
        assertEquals(600, r.getCo2Ppm());
        assertEquals(-1234, r.getTemperatureX100());
        assertEquals(1_795_498_417L, r.getTimestampUnsigned());
        assertFalse(r.isTimestampSignAmbiguous());
    }

    @Test
    public void tc40_general_uint16Co2_noSignExtension() {
        RawPacket r = PacketParser.parse(PacketType.GENERAL, general(65_535, 2000, TS));
        assertEquals(65_535, r.getCo2Ppm());
    }

    @Test
    public void tc41_opensrc_eachOffsetReadsItsOwnBytes() {
        byte[] raw = new byte[13];
        for (int i = 0; i < 13; i++) raw[i] = (byte) (i + 1); // 01 02 ... 0D
        RawPacket r = PacketParser.parse(PacketType.OPENSRC, raw);
        // python struct.unpack('<hHBHHI', bytes(range(1,14)))
        assertEquals(513, r.getTemperatureX100());
        assertEquals(1027, r.getHumidityX100());
        assertEquals(5, r.getAqi());
        assertEquals(1798, r.getTvocPpb());
        assertEquals(2312, r.getCo2Ppm());
        assertEquals(218_893_066L, r.getTimestampUnsigned());
    }

    @Test
    public void tc41_opensrc_signsAndUnsignedFields() {
        // python struct.pack('<hHBHHI', -1234, 5000, 255, 1798, 2312, 4294967295)
        byte[] raw = {0x2e, (byte) 0xfb, (byte) 0x88, 0x13, (byte) 0xff, 0x06, 0x07, 0x08, 0x09,
                (byte) 0xff, (byte) 0xff, (byte) 0xff, (byte) 0xff};
        RawPacket r = PacketParser.parse(PacketType.OPENSRC, raw);
        assertEquals(-1234, r.getTemperatureX100());
        assertEquals(5000, r.getHumidityX100());
        assertEquals(255, r.getAqi());
        assertEquals(4_294_967_295L, r.getTimestampUnsigned());
        // opensrc timestamp는 API v4가 uint32로 명시했으므로 부호 모호로 보지 않는다.
        assertFalse(r.isTimestampSignAmbiguous());
    }

    @Test
    public void tc42_general_timestampHighBitSet_isAmbiguous_butStructureParses() {
        RawPacket r = PacketParser.parse(PacketType.GENERAL, general(600, 2000, 0x8000_0000L));
        assertTrue(r.isPacketParsed());
        assertTrue(r.isTimestampSignAmbiguous());
        assertEquals(0x8000_0000L, r.getTimestampUnsigned());
    }

    @Test
    public void nullServiceData_isNoServiceData() {
        RawPacket r = PacketParser.parse(PacketType.GENERAL, null);
        assertFalse(r.isPacketParsed());
        assertEquals(ErrorCodes.NO_SERVICE_DATA, r.getParseErrorCode());
    }
    /** Backend API v0.9 §6 관측 A 예시의 rawData("MAKeB/2EAms=")를 그대로 해석한다. */
    @Test
    public void apiV09_fixture_general8Bytes() {
        byte[] raw = {0x30, 0x02, (byte) 0x9E, 0x07, (byte) 0xFD, (byte) 0x84, 0x02, 0x6B};
        RawPacket r = PacketParser.parse(PacketType.GENERAL, raw);
        assertTrue(r.isPacketParsed());
        assertEquals(8, r.getActualLength());
        assertEquals(560, r.getCo2Ppm());
        assertEquals(1950, r.getTemperatureX100());
        assertEquals(1_795_327_229L, r.getTimestampUnsigned()); // 2026-11-22T06:00:29Z
        assertFalse(r.isTimestampSignAmbiguous());
    }
}
