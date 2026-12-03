package com.senseloop.core.session.api;

/** Backend API v1.3 §6 bonusHits[] 원소: eventId, offsetMs. */
public final class BonusHitDto {
    public final String eventId;
    public final long offsetMs;

    BonusHitDto(String eventId, long offsetMs) {
        this.eventId = eventId;
        this.offsetMs = offsetMs;
    }
}
