package com.senseloop.core.session;

/** 한 시점까지의 두 누적시간 (F3 FR-26~28). 항상 0 ≤ negative ≤ total이다(NFR-03). */
public final class ScanTotals {
    private final long elapsedMs;
    private final long totalValidScanMs;
    private final long qualifiedNegativeScanMs;
    private final long minScanMs;
    private final long minNegativeScanMs;

    ScanTotals(long elapsedMs, long totalValidScanMs, long qualifiedNegativeScanMs,
               long minScanMs, long minNegativeScanMs) {
        this.elapsedMs = elapsedMs;
        this.totalValidScanMs = totalValidScanMs;
        this.qualifiedNegativeScanMs = qualifiedNegativeScanMs;
        this.minScanMs = minScanMs;
        this.minNegativeScanMs = minNegativeScanMs;
    }

    /** ACTIVE 시작부터의 경과(최대 300초까지). GPS 품질 정지 중에도 늘어난다. */
    public long getElapsedMs() { return elapsedMs; }
    public long getTotalValidScanMs() { return totalValidScanMs; }
    public long getQualifiedNegativeScanMs() { return qualifiedNegativeScanMs; }

    /** total ≥ 30.000초 (FR-26). 29.999초는 미달이다. */
    public boolean meetsMinScan() { return totalValidScanMs >= minScanMs; }

    /** negative ≥ 70.000초 (CoreRules, API §6). 비공개 수치라 UI에 이 판정 이유를 그대로 보여 주지 않는다. */
    public boolean meetsMinNegativeScan() { return qualifiedNegativeScanMs >= minNegativeScanMs; }
}
