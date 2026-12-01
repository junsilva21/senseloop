package com.senseloop.core.ble;

/**
 * 세션 대상 센서의 등록 정보.
 * 서버 시작 응답·원세션 조회의 sensorBinding(labId, bleName, packetType)에서 만든다 (Backend API v1.2 §4).
 */
public final class SensorTarget {
    private final String labId;
    private final String bleName;
    private final PacketType packetType;

    public SensorTarget(String labId, String bleName, PacketType packetType) {
        if (labId == null || labId.isEmpty()) throw new IllegalArgumentException("labId");
        if (bleName == null || bleName.isEmpty()) throw new IllegalArgumentException("bleName");
        if (packetType == null) throw new IllegalArgumentException("packetType");
        this.labId = labId;
        this.bleName = bleName;
        this.packetType = packetType;
    }

    /**
     * opensrc1~5의 표준 ID 대응 (API v4 부록 B, F3 FR-01).
     * opensrc1/2/3/4/5 → sensor 07/15/31/32/33.
     */
    public static SensorTarget opensrc(int number) {
        String labId;
        switch (number) {
            case 1: labId = "sensor 07"; break;
            case 2: labId = "sensor 15"; break;
            case 3: labId = "sensor 31"; break;
            case 4: labId = "sensor 32"; break;
            case 5: labId = "sensor 33"; break;
            default: throw new IllegalArgumentException("opensrc 번호는 1~5: " + number);
        }
        return new SensorTarget(labId, "opensrc" + number, PacketType.OPENSRC);
    }

    /** 연구실·SenseLoop에서 쓰는 표준 센서 ID (예: "sensor 31"). */
    public String getLabId() { return labId; }

    /** 광고에서 정확히 일치해야 하는 Local Name (예: "opensrc3"). */
    public String getBleName() { return bleName; }

    public PacketType getPacketType() { return packetType; }

    /**
     * opensrc3(sensor 31)·opensrc4(sensor 32)는 온도·습도 0이 알려진 오류다 (API v4 §4, F3 FR-45).
     * 다른 센서의 실제 0℃에는 이 규칙을 넓히지 않는다.
     */
    public boolean hasKnownZeroTemperatureHumidityError() {
        return packetType == PacketType.OPENSRC
                && ("opensrc3".equals(bleName) || "opensrc4".equals(bleName));
    }
}
