package com.senseloop.core.integration.api;

import java.util.List;

/** SessionView.reward (Backend API v1.3 §6 Reward 응답 모델). completedAt 전에는 null이다. */
public final class RewardDto {
    public Monster monster;
    public List<Grant> grants;
    public String cooldownUntil;

    public static final class Monster {
        public String instanceId;
        public String speciesId;
        /** NORMAL/EPIC/LEGEND */
        public String grade;
        /** ICE/EARTH/FIRE/GHOST */
        public String element;
        public Boolean isNew;
    }

    public static final class Grant {
        /** COLLECTION_SUCCESS 또는 FIELD_GAP */
        public String type;
        public Long amountUnits;
    }
}
