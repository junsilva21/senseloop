package kr.ac.cbnu.senseloop;

/** Displays server availability conservatively; never decides field eligibility. */
public final class UiMissionPolicy {
    private UiMissionPolicy() {}

    public static boolean canSelect(UiIntegrationContract.MissionItem item) {
        return item != null && item.eligible && item.cooldownRemainingMs <= 0
                && !"MISSION_COOLDOWN".equals(item.unavailableReason)
                && !"MISSION_UNAVAILABLE".equals(item.unavailableReason);
    }
}
