package com.senseloop.core.integration.api;

import java.util.List;

/** Player economy read models returned by the backend. */
public final class GameEconomyDto {
    private GameEconomyDto() {}

    public static final class Wallet {
        public final long balanceUnits;
        public final long estimatedPendingUnits;
        public final String lastSettledAt;

        public Wallet(long balanceUnits, long estimatedPendingUnits, String lastSettledAt) {
            this.balanceUnits = balanceUnits;
            this.estimatedPendingUnits = estimatedPendingUnits;
            this.lastSettledAt = lastSettledAt;
        }
    }

    public static final class Pickaxe {
        public final int level;
        public final int miningDamageUnitsPerMs;
        public final Long nextUpgradeCostUnits;

        public Pickaxe(int level, int miningDamageUnitsPerMs, Long nextUpgradeCostUnits) {
            this.level = level;
            this.miningDamageUnitsPerMs = miningDamageUnitsPerMs;
            this.nextUpgradeCostUnits = nextUpgradeCostUnits;
        }
    }

    public static final class CollectionSlot {
        public final String slotId;
        public final String speciesId;
        public final String visibility;
        public final boolean discovered;
        public final int ownedCount;
        public final String displayName;
        public final Long productionRateUnitsPerMs;
        public final String grade;
        public final String element;

        public CollectionSlot(String slotId, String speciesId, String visibility, boolean discovered,
                              int ownedCount, String displayName, Long productionRateUnitsPerMs,
                              String grade, String element) {
            this.slotId = slotId;
            this.speciesId = speciesId;
            this.visibility = visibility;
            this.discovered = discovered;
            this.ownedCount = ownedCount;
            this.displayName = displayName;
            this.productionRateUnitsPerMs = productionRateUnitsPerMs;
            this.grade = grade;
            this.element = element;
        }
    }

    public static final class Monster {
        public final String instanceId;
        public final String speciesId;
        public final String grade;
        public final String element;
        public final String displayName;
        public final long productionRateUnitsPerMs;

        public Monster(String instanceId, String speciesId, String grade, String element,
                       String displayName, long productionRateUnitsPerMs) {
            this.instanceId = instanceId;
            this.speciesId = speciesId;
            this.grade = grade;
            this.element = element;
            this.displayName = displayName;
            this.productionRateUnitsPerMs = productionRateUnitsPerMs;
        }
    }

    public static final class Inventory {
        public final List<Monster> items;
        public final int reservedCount;
        public final int capacity;

        public Inventory(List<Monster> items, int reservedCount, int capacity) {
            this.items = items;
            this.reservedCount = reservedCount;
            this.capacity = capacity;
        }
    }
}
