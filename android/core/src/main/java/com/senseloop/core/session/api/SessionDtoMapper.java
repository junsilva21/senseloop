package com.senseloop.core.session.api;

import com.senseloop.core.ble.BleObservation;
import com.senseloop.core.ble.api.ApiFormats;
import com.senseloop.core.ble.api.ObservationBleDto;
import com.senseloop.core.ble.api.ObservationDtoMapper;
import com.senseloop.core.session.DeviceEvent;
import com.senseloop.core.session.DeviceState;
import com.senseloop.core.session.GpsFixRecord;
import com.senseloop.core.session.GpsInterval;
import com.senseloop.core.session.ObservationContext;

import java.util.ArrayList;
import java.util.List;

/** session 패키지의 기록을 Backend API v1.3 형식으로 바꾼다. */
public final class SessionDtoMapper {
    private SessionDtoMapper() {}

    public static GpsFixDto toDto(GpsFixRecord f) {
        if (f == null) return null;
        String sampledAt = f.getSampledAtEpochMs() == null ? null : ApiFormats.rfc3339UtcMillis(f.getSampledAtEpochMs());
        return new GpsFixDto(f.getFixId(), f.getSampledOffsetMs(), f.getDistanceMeters(), f.getAccuracyMeters(),
                f.getFixAgeMs(), sampledAt);
    }

    public static DeviceEventDto toDto(DeviceEvent e) {
        DeviceState s = e.getState();
        return new DeviceEventDto(e.getOffsetMs(), ApiFormats.rfc3339UtcMillis(e.getObservedAtEpochMs()),
                s.isForeground(), s.isMissionScreenActive(), s.isBluetoothEnabled(), s.isPermissionsGranted(),
                s.isLocationServiceEnabled(), s.isScanRunning());
    }

    public static List<GpsFixDto> toFixDtos(List<GpsFixRecord> fixes) {
        List<GpsFixDto> out = new ArrayList<GpsFixDto>();
        for (GpsFixRecord f : fixes) out.add(toDto(f));
        return out;
    }

    public static List<DeviceEventDto> toDeviceEventDtos(List<DeviceEvent> events) {
        List<DeviceEventDto> out = new ArrayList<DeviceEventDto>();
        for (DeviceEvent e : events) out.add(toDto(e));
        return out;
    }

    public static List<GpsIntervalDto> toIntervalDtos(List<GpsInterval> intervals) {
        List<GpsIntervalDto> out = new ArrayList<GpsIntervalDto>();
        for (GpsInterval i : intervals) out.add(new GpsIntervalDto(i.getStartOffsetMs(), i.getEndOffsetMs(), i.getFixId()));
        return out;
    }

    /**
     * 관측 A 한 건을 만든다.
     *
     * @param eventId     세션 안에서 고유한 사건 ID. 영속 큐에 넣을 때 정하고, 재전송 때 바꾸지 않는다
     * @param sensorId    표준 센서 ID(예: "sensor 01")
     * @param ruleVersion 시작 응답 settings.ruleVersion
     */
    public static ObservationDto toObservationDto(String eventId, String sensorId, String ruleVersion,
                                                  BleObservation observation, ObservationContext ctx) {
        ObservationBleDto ble = ObservationDtoMapper.toDto(observation);
        return new ObservationDto(eventId, sensorId, ruleVersion,
                ApiFormats.rfc3339UtcMillis(ctx.getObservedAtEpochMs()),
                ble.measuredAt,
                ctx.getPhase().name(),
                ctx.getOffsetMs(),
                ble.targetObserved,
                ble.packetParsed,
                ctx.getDistanceMeters(),
                ctx.getAccuracyMeters(),
                ctx.getFixAgeMs(),
                ble.measurement,
                ble.advertisement,
                ble.parseErrorCode,
                ble.rawUnavailableReason,
                ble.parserVersion,
                ble.serviceDataLengthBytes,
                ble.extraBytesPresent,
                ble.timestampErrorCode,
                ApiFormats.rfc3339UtcMillis(ctx.getPhaseAnchorAtEpochMs()),
                toDto(ctx.getGpsFix()),
                toDto(ctx.getDeviceEvent()));
    }
}
