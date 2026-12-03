package com.senseloop.core.ble.api;

import java.util.Collections;
import java.util.List;

/**
 * Backend API v1.2 §5 Observation.advertisement.
 * rawData는 광고 전체 AD 바이트의 Base64다. Service Data만 넣지 않는다.
 */
public final class AdvertisementDto {
    public static final String RAW_ENCODING_BASE64 = "BASE64";

    public final String bleName;
    public final List<String> serviceUuids;
    public final String mac;
    public final Integer rssiDbm;
    public final String rawEncoding;
    public final String rawData;
    /** 서버가 확인할 수 있는 원본 참조. Core는 원본을 인라인으로 보내므로 항상 null이다. */
    public final String rawRef;

    AdvertisementDto(String bleName, List<String> serviceUuids, String mac, Integer rssiDbm,
                     String rawEncoding, String rawData, String rawRef) {
        this.bleName = bleName;
        this.serviceUuids = Collections.unmodifiableList(serviceUuids);
        this.mac = mac;
        this.rssiDbm = rssiDbm;
        this.rawEncoding = rawEncoding;
        this.rawData = rawData;
        this.rawRef = rawRef;
    }
}
