import kr.ac.cbnu.senseloop.CoinFormat;
import kr.ac.cbnu.senseloop.UiMissionPolicy;
import kr.ac.cbnu.senseloop.UiIntegrationContract.MissionItem;
import kr.ac.cbnu.senseloop.UiSessionPolicy;

/** No Android SDK required. Run from android/: bash tests/plainjava/run.sh */
public class UiPolicySmokeTest {
    static void yes(boolean assertion, String message) {
        if (!assertion) throw new AssertionError(message);
    }

    public static void main(String[] args) {
        yes(!UiMissionPolicy.canSelect(null), "Loading availability must not enable start");
        yes(!UiMissionPolicy.canSelect(new MissionItem("a", "campus", "manual", null, null, true, 1)),
                "Positive server cooldown must override stale eligible=true");
        yes(!UiMissionPolicy.canSelect(new MissionItem("a", "campus", "manual", "MISSION_COOLDOWN", null, true, 0)),
                "Unknown cooldown duration must not enable start");
        yes(!UiMissionPolicy.canSelect(new MissionItem("a", "campus", "manual", "MISSION_UNAVAILABLE", null, true, 0)),
                "Unavailable server reason must not enable start");
        yes(!UiMissionPolicy.canSelect(new MissionItem("a", "campus", "manual", null, null, false, 0)),
                "Zero cooldown alone does not prove eligibility");
        yes(UiMissionPolicy.canSelect(new MissionItem("a", "campus", "manual", null, null, true, 0)),
                "Fresh eligible response enables selection");
        UiSessionPolicy.Stage s = UiSessionPolicy.Stage.RECEIVING;
        yes(UiSessionPolicy.canRequestCancel(s, true), "RECEIVING before storedAt may request cancel");
        yes(!UiSessionPolicy.canRequestCancel(s, false), "RECEIVING unknown/after storedAt is not cancellable");
        yes(!UiSessionPolicy.canRequestCancel(UiSessionPolicy.Stage.COMPLETION_PENDING, true),
                "COMPLETION_PENDING is after storage and never cancellable");
        yes(!UiSessionPolicy.canRequestCancel(UiSessionPolicy.Stage.REWARD_PENDING, true),
                "REWARD_PENDING is never cancellable");
        yes(UiSessionPolicy.canRequestCancel(UiSessionPolicy.Stage.SUBMISSION_GRACE, true),
                "Grace before storage may request cancel");
        yes(!UiSessionPolicy.canSubmitOriginal(UiSessionPolicy.Stage.SUBMISSION_GRACE, false),
                "Cannot submit missing persisted proof");
        yes(UiSessionPolicy.canSubmitOriginal(UiSessionPolicy.Stage.SUBMISSION_GRACE, true),
                "Can re-submit same persisted timely proof");
        yes(!UiSessionPolicy.canSubmitOriginal(UiSessionPolicy.Stage.COMPLETION_PENDING, true),
                "Cannot introduce a proof after storage");
        yes(!UiSessionPolicy.canMine(UiSessionPolicy.Stage.GPS_PENDING, true),
                "GPS_PENDING cannot mine");
        yes(!UiSessionPolicy.canMine(UiSessionPolicy.Stage.ACTIVE, false),
                "GPS pause blocks mining");
        yes(UiSessionPolicy.canMine(UiSessionPolicy.Stage.ACTIVE, true),
                "Active/valid GPS may mine per Core");
        yes(!UiSessionPolicy.shouldDisplayReward(UiSessionPolicy.Stage.HP_ZERO_VERIFYING),
                "HP0 isn't a reward");
        yes(!UiSessionPolicy.shouldDisplayReward(UiSessionPolicy.Stage.REWARD_PENDING),
                "Pending is not completed");
        yes(UiSessionPolicy.shouldDisplayReward(UiSessionPolicy.Stage.COMPLETED),
                "Only COMPLETED allows reward display");
        yes(!UiSessionPolicy.canRevealReward(UiSessionPolicy.Stage.COMPLETION_PENDING, "s1", "s1"),
                "202 remains on the wait screen even if a matching reward arrives");
        yes(!UiSessionPolicy.canRevealReward(UiSessionPolicy.Stage.COMPLETED, "s1", null),
                "A completed response without a committed reward keeps waiting");
        yes(!UiSessionPolicy.canRevealReward(UiSessionPolicy.Stage.COMPLETED, "s1", "s2"),
                "A different session's reward cannot open the reveal");
        yes(UiSessionPolicy.canRevealReward(UiSessionPolicy.Stage.COMPLETED, "s1", "s1"),
                "A matching completed response and committed reward open the reveal");
        yes(!UiSessionPolicy.canRequestCancel(UiSessionPolicy.Stage.EVIDENCE_SUBMITTING, true),
                "A locally stored completion is already past the cancellation boundary");
        yes(UiSessionPolicy.eggCracks(51, 75) == 0 && UiSessionPolicy.eggCracks(40, 60) == 1,
                "The initial crack uses the configured two-thirds threshold");
        yes(!UiSessionPolicy.canAutoResumeMining(UiSessionPolicy.Stage.ACTIVE),
                "Activity recreation cannot auto-resume ACTIVE mining");
        yes(UiSessionPolicy.needsLookupScreen(UiSessionPolicy.Stage.ACTIVE, false),
                "Restored ACTIVE without a live Core field engine opens the lookup screen");
        yes(UiSessionPolicy.needsLookupScreen(UiSessionPolicy.Stage.GPS_PENDING, false),
                "GPS_PENDING without a live field engine opens the lookup screen");
        yes(!UiSessionPolicy.needsLookupScreen(UiSessionPolicy.Stage.ACTIVE, true),
                "Live ACTIVE keeps the mining screen");
        yes(!UiSessionPolicy.needsLookupScreen(UiSessionPolicy.Stage.HP_ZERO_VERIFYING, false),
                "HP0 verification keeps its own verify screen");
        yes(UiSessionPolicy.endedGuidance(UiSessionPolicy.Stage.EXPIRED, "GPS_EXPIRED").contains("도착"),
                "Arrival expiry has a player-facing recovery hint");
        yes(UiSessionPolicy.endedGuidance(UiSessionPolicy.Stage.EXPIRED, "SUBMISSION_DEADLINE_EXPIRED")
                        .contains("부화"),
                "Completion expiry has its own player-facing recovery hint");
        yes(UiSessionPolicy.eggCracks(75, 75) == 0 && UiSessionPolicy.eggCracks(60, 60) == 0,
                "Both supported egg health ranges start uncracked");
        yes(UiSessionPolicy.eggCracks(50, 75) == 1 && UiSessionPolicy.eggCracks(25, 75) == 2,
                "Cracks reflect the Core maximum in the 75 HP rules");
        yes(UiSessionPolicy.eggCracks(0, 75) == 3
                        && !UiSessionPolicy.shouldDisplayReward(UiSessionPolicy.Stage.HP_ZERO_VERIFYING),
                "A heavily cracked egg remains closed before server completion");
        yes(UiSessionPolicy.isTerminal(UiSessionPolicy.Stage.FAILED),
                "FAILED is terminal");
        yes(!UiSessionPolicy.isTerminal(UiSessionPolicy.Stage.RECEIVING),
                "RECEIVING remains an in-progress presentation");
        yes(CoinFormat.coinsFromUnits(120000000L) == 1200.0,
                "Backend internal units: 100000 to 1 coin");
        yes(CoinFormat.hourlyProduction(1L) == 36.0,
                "1 internal unit/ms equals 36 coins/hour");
        for (UiSessionPolicy.Stage stage : UiSessionPolicy.Stage.values()) {
            boolean failure = stage == UiSessionPolicy.Stage.FAILED
                    || stage == UiSessionPolicy.Stage.CANCELLED || stage == UiSessionPolicy.Stage.EXPIRED;
            yes(UiSessionPolicy.shouldShowEscape(stage, true) == failure,
                    "Only a confirmed unsuccessful terminal state may show escape: " + stage);
            yes(!UiSessionPolicy.shouldShowEscape(stage, false),
                    "A mission without a silhouette must not show escape: " + stage);
        }
        System.out.println("PASS: presentation policy / units assertions including all escape states");
    }
}
