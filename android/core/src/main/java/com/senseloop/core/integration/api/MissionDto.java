package com.senseloop.core.integration.api;

/** One player-visible entry from GET /api/v1/missions. */
public final class MissionDto {
    public final String sensorId;
    public final String locationName;
    public final String participationMode;
    public final String unavailableReason;
    public final Integer recommendationScore;
    public final boolean eligible;
    public final long cooldownRemainingMs;
    public final String listId;

    public MissionDto(String sensorId, String locationName, String participationMode,
                      String unavailableReason, Integer recommendationScore, boolean eligible,
                      long cooldownRemainingMs) {
        this(sensorId, locationName, participationMode, unavailableReason, recommendationScore,
                eligible, cooldownRemainingMs, null);
    }

    public MissionDto(String sensorId, String locationName, String participationMode,
                      String unavailableReason, Integer recommendationScore, boolean eligible,
                      long cooldownRemainingMs, String listId) {
        this.sensorId = sensorId;
        this.locationName = locationName;
        this.participationMode = participationMode;
        this.unavailableReason = unavailableReason;
        this.recommendationScore = recommendationScore;
        this.eligible = eligible;
        this.cooldownRemainingMs = cooldownRemainingMs;
        this.listId = listId;
    }
}
