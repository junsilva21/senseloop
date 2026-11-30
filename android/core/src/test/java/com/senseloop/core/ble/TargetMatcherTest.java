package com.senseloop.core.ble;

import org.junit.Test;

import java.util.Arrays;
import java.util.Collections;

import static com.senseloop.core.ble.Packets.*;
import static org.junit.Assert.*;

/** F3 TC-36·37·43: 대상 식별은 정확한 Local Name + UUID 0x181A. MAC은 판정에 쓰지 않는다. */
public class TargetMatcherTest {

    @Test
    public void tc36_exactNameAndUuid_isTarget_forGeneralAndOpensrc() {
        assertTrue(TargetMatcher.isTarget(SENSOR01, "sensor 01", UUID_181A));
        for (int i = 1; i <= 5; i++) {
            SensorTarget t = SensorTarget.opensrc(i);
            assertTrue(TargetMatcher.isTarget(t, "opensrc" + i, UUID_181A));
        }
    }

    @Test
    public void tc36_uppercaseUuidString_isAccepted() {
        assertTrue(TargetMatcher.isTarget(SENSOR01, "sensor 01",
                Collections.singletonList("0000181A-0000-1000-8000-00805F9B34FB")));
    }

    @Test
    public void tc36_otherSensorName_isNotTarget() {
        assertFalse(TargetMatcher.isTarget(SENSOR01, "sensor 02", UUID_181A));
        assertFalse(TargetMatcher.isTarget(SensorTarget.opensrc(3), "opensrc4", UUID_181A));
    }

    @Test
    public void tc36_missingOrDifferentUuid_isNotTarget() {
        assertFalse(TargetMatcher.isTarget(SENSOR01, "sensor 01", Collections.<String>emptyList()));
        assertFalse(TargetMatcher.isTarget(SENSOR01, "sensor 01",
                Collections.singletonList("0000180f-0000-1000-8000-00805f9b34fb")));
    }

    @Test
    public void tc36_missingName_isNotTarget() {
        assertFalse(TargetMatcher.isTarget(SENSOR01, null, UUID_181A));
    }

    @Test
    public void tc36_noFuzzyMatching_onSpacesOrZeroPadding() {
        assertFalse(TargetMatcher.isTarget(SENSOR01, "sensor1", UUID_181A));
        assertFalse(TargetMatcher.isTarget(SENSOR01, "sensor 01 ", UUID_181A));
        assertFalse(TargetMatcher.isTarget(SENSOR01, "Sensor 01", UUID_181A));
    }

    @Test
    public void tc37_macOnlyMatch_isNotTarget() {
        // 이름이 다르면 MAC이 같아도 대상이 아니다. 관측 MAC은 기록만 한다.
        BleObservation obs = AdvertisementProcessor.process(SENSOR01,
                ad("other-device", UUID_181A, general(600, 2000, TS), "D8:3A:DD:C1:89:2E"), refAt(TS));
        assertFalse(obs.isTargetObserved());
    }

    @Test
    public void tc43_sameNameDifferentMac_isObserved_andMacIsKept() {
        BleObservation a = AdvertisementProcessor.process(SENSOR01,
                ad("sensor 01", UUID_181A, general(600, 2000, TS), "AA:AA:AA:AA:AA:AA"), refAt(TS));
        BleObservation b = AdvertisementProcessor.process(SENSOR01,
                ad("sensor 01", Arrays.asList("0000181a-0000-1000-8000-00805f9b34fb"),
                        general(600, 2000, TS), "BB:BB:BB:BB:BB:BB"), refAt(TS));
        assertTrue(a.isTargetObserved());
        assertTrue(b.isTargetObserved());
        assertEquals("AA:AA:AA:AA:AA:AA", a.getInput().getMac());
        assertEquals("BB:BB:BB:BB:BB:BB", b.getInput().getMac());
    }

    @Test
    public void opensrcMapping_matchesApiV4AppendixB() {
        assertEquals("sensor 07", SensorTarget.opensrc(1).getLabId());
        assertEquals("sensor 15", SensorTarget.opensrc(2).getLabId());
        assertEquals("sensor 31", SensorTarget.opensrc(3).getLabId());
        assertEquals("sensor 32", SensorTarget.opensrc(4).getLabId());
        assertEquals("sensor 33", SensorTarget.opensrc(5).getLabId());
    }
}
