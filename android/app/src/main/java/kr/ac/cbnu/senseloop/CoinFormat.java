package kr.ac.cbnu.senseloop;

/** UI presentation only. 100,000 internal units = one displayed coin. */
public final class CoinFormat {
    private CoinFormat() { }
    public static final long UNITS_PER_COIN = 100000L;

    public static double coinsFromUnits(long units) {
        return (double) units / UNITS_PER_COIN;
    }
    public static double hourlyProduction(long unitsPerMs) {
        return ((double) unitsPerMs * 3_600_000) / UNITS_PER_COIN;
    }
}
