package com.senseloop.core.session;

/**
 * 센서 설치 좌표와 위치 표본 사이의 지표 거리(m) 계산 방법 (F3 FR-16).
 * Android 앱에서는 Location.distanceBetween을 감싼 구현을 넣어도 된다.
 * JVM 테스트에서는 HAVERSINE이나 고정 거리를 돌려주는 구현을 쓴다.
 */
public interface DistanceCalculator {
    double distanceMeters(double sensorLatitude, double sensorLongitude, double latitude, double longitude);

    /**
     * 구면 근사(하버사인, 지구 평균 반지름 6,371,008.8m).
     * 자료에는 없지만 50m 규모에서는 타원체 계산(Android distanceBetween)과 차이가 수 cm 수준이라 판정 오차가 거의 없다.
     * 다만 경계(50.000m) 근처에서는 두 방법의 결과가 다를 수 있으므로, 한 앱 안에서는 한 방법만 쓴다.
     */
    DistanceCalculator HAVERSINE = new DistanceCalculator() {
        private static final double EARTH_RADIUS_METERS = 6_371_008.8;

        @Override
        public double distanceMeters(double lat1, double lon1, double lat2, double lon2) {
            double p1 = Math.toRadians(lat1);
            double p2 = Math.toRadians(lat2);
            double dp = Math.toRadians(lat2 - lat1);
            double dl = Math.toRadians(lon2 - lon1);
            double a = Math.sin(dp / 2) * Math.sin(dp / 2)
                    + Math.cos(p1) * Math.cos(p2) * Math.sin(dl / 2) * Math.sin(dl / 2);
            return 2 * EARTH_RADIUS_METERS * Math.asin(Math.min(1.0, Math.sqrt(a)));
        }
    };
}
