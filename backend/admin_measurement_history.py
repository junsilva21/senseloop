"""Render recorded Direct measurements without interpolating missing samples."""

from collections import Counter, defaultdict
from datetime import datetime, timedelta
from html import escape

from analysis_policy import SETTINGS

from direct_history_pipeline import KST
from sensor_measurement_history import MeasurementHistory, compare_latest_measurements


GAS_NAMES = {"CO2": "CO₂", "ECO2": "eCO₂", "UNKNOWN": "가스 종류 미확정"}
ERROR_NAMES = {
    "INVALID_TIMESTAMP": "측정 시각 오류",
    "FUTURE_TIMESTAMP": "미래 측정 시각",
    "MISSING": "값 없음",
    "INVALID_NUMBER": "숫자 형식 오류",
    "READ_FAILURE": "센서 읽기 실패",
    "SATURATED": "측정 포화",
    "OUT_OF_RANGE": "허용 범위 밖",
    "KNOWN_ZERO": "알려진 0값 오류",
}


def local_time(stamp: datetime | None, pattern="%m-%d %H:%M:%S") -> str:
    return stamp.astimezone(KST).strftime(pattern) if stamp is not None else "미확인"


def duration_label(seconds: float) -> str:
    if 0 < seconds < 60:
        return "1분 미만"
    hours, minutes = divmod(int(seconds // 60), 60)
    return f"{hours}시간 {minutes}분" if hours else f"{minutes}분"


def coverage_panel(history: MeasurementHistory) -> str:
    width = 720
    span = (history.end - history.start).total_seconds()
    covered_seconds = sum((end - start).total_seconds() for start, end in history.confirmed)
    segments = []
    for start, end in history.confirmed:
        x = (start - history.start).total_seconds() / span * width
        length = (end - start).total_seconds() / span * width
        segments.append(
            f'<rect x="{x:.3f}" y="0" width="{length:.3f}" height="16" class="coverage-confirmed"/>'
        )
    gaps = history.missing_ranges
    details = ""
    if gaps:
        items = "".join(
            f"<li>{local_time(start)} ~ {local_time(end)} · {duration_label((end-start).total_seconds())}</li>"
            for start, end in gaps[:20]
        )
        extra = f"<li>그 외 {len(gaps)-20}개 구간</li>" if len(gaps) > 20 else ""
        details = (
            f"<details><summary>미확인 구간 {len(gaps)}개</summary><ul>{items}{extra}</ul></details>"
        )
    return (
        f'<section class="coverage-panel"><h3>{history.mode.title()} 조회 범위</h3>'
        '<p class="muted">전체 페이지의 조회가 끝난 구간을 표시합니다. 조회 완료 구간에도 측정값 공백이 있을 수 있습니다.</p>'
        '<svg class="coverage-strip" viewBox="0 0 720 16" preserveAspectRatio="none" role="img" aria-label="조회 완료 및 미확인 구간">'
        '<rect x="0" y="0" width="720" height="16" class="coverage-unknown"/>'
        f'{"".join(segments)}</svg>'
        '<div class="coverage-labels">'
        f'<span><i class="key confirmed"></i>조회 완료 {duration_label(covered_seconds)}</span>'
        f'<span><i class="key unknown"></i>미확인 {duration_label(span-covered_seconds)}</span>'
        '</div>'
        f'{details}</section>'
    )


def measurement_value(item, metric: str):
    if metric == "UNKNOWN" and item.gas_kind == "UNKNOWN":
        return None if item.input_errors or item.gas.error else item.gas.value
    return item.usable_value(metric)


def metric_points(history: MeasurementHistory, metric: str):
    return sorted({
        (item.measured_at, value)
        for item in history.measurements
        if item.measured_at is not None
        and history.start <= item.measured_at < history.end
        and (value := measurement_value(item, metric)) is not None
    })


def render_chart(history: MeasurementHistory, metric: str, label: str, unit: str) -> str:
    points = metric_points(history, metric)
    heading = f'<figure class="measurement-chart"><figcaption><h3>{label} ({unit})</h3>'
    if not points:
        return heading + '<p class="muted">최근 24시간 내 유효 측정값 없음</p></figcaption></figure>'

    # Keep the extreme points of each five-minute bucket at their actual timestamps.
    buckets = defaultdict(list)
    for point in points:
        index = (point[0] - history.start) // timedelta(minutes=5)
        buckets[index].append(point)
    marks = set()
    for bucket in buckets.values():
        marks.add(min(bucket, key=lambda point: point[1]))
        marks.add(max(bucket, key=lambda point: point[1]))

    x_min, x_max, y_min, y_max = 76, 716, 22, 150
    low = float(min(value for _, value in points))
    high = float(max(value for _, value in points))
    minimum_range = 1.0 if metric == "TEMP" else 10.0
    if high - low < minimum_range:
        middle = (high + low) / 2.0
        low, high = middle - minimum_range / 2.0, middle + minimum_range / 2.0
    span = (history.end - history.start).total_seconds()
    svg = []
    for index in range(3):
        fraction = index / 2
        value = high - (high-low) * fraction
        y = y_min + (y_max-y_min) * fraction
        svg.append(
            f'<path d="M{x_min} {y:.2f} H{x_max}" class="chart-grid"/>'
            f'<text x="{x_min-8}" y="{y+4:.2f}" text-anchor="end">{value:.1f}</text>'
        )
    for stamp, value in sorted(marks):
        x = x_min + (stamp - history.start).total_seconds() / span * (x_max-x_min)
        y = y_max - (float(value) - low) / (high-low) * (y_max-y_min)
        svg.append(
            f'<circle cx="{x:.2f}" cy="{y:.2f}" r="2.2" class="measurement-point">'
            f'<title>{local_time(stamp)} · {escape(str(value))} {unit}</title></circle>'
        )
    for index in range(5):
        fraction = index / 4
        stamp = history.start + (history.end-history.start) * fraction
        x = x_min + (x_max-x_min) * fraction
        anchor = "start" if index == 0 else "end" if index == 4 else "middle"
        svg.append(
            f'<text x="{x:.2f}" y="172" text-anchor="{anchor}">{local_time(stamp, "%H:%M")}</text>'
        )
    stamp, value = points[-1]
    return (
        heading + f'<p><strong class="latest-number">{escape(str(value))} {unit}</strong>'
        f' <span class="muted">최근 유효 측정 {local_time(stamp)}</span></p></figcaption>'
        f'<div class="chart-frame" tabindex="0" role="region" aria-label="{label} 그래프">'
        f'<svg viewBox="0 0 728 182" class="history-chart" role="img" aria-label="{label} 최근 24시간">'
        f'{"".join(svg)}</svg></div>'
        f'<p class="muted">유효 시각·값 {len(points):,}건 · 5분 구간별 최솟값·최댓값 표시</p></figure>'
    )


def field_text(field) -> str:
    return escape(str(field.value)) if field.value is not None else "—"


def error_label(code: str) -> str:
    return escape(ERROR_NAMES.get(code, code))


def record_table(history: MeasurementHistory) -> str:
    if not history.measurements:
        return f'<p class="muted">최근 24시간에 저장된 {history.mode.title()} 측정 기록이 없습니다.</p>'
    counts = Counter()
    for item in history.measurements:
        counts.update(item.input_errors)
        if item.temperature.error:
            counts.update([item.temperature.error])
        if item.gas.error:
            counts.update([item.gas.error])
    warnings = " · ".join(f"{error_label(code)} {count:,}건" for code, count in counts.most_common())
    rows = []
    for item in reversed(history.measurements[-20:]):
        time_status = ", ".join(error_label(error) for error in item.input_errors) or "유효"
        rows.append(
            f"<tr><td>{local_time(item.measured_at)}<small>{time_status}</small></td>"
            f"<td>{field_text(item.temperature)} °C<small>{error_label(item.temperature.error) if item.temperature.error else '정상 범위'}</small></td>"
            f"<td>{field_text(item.gas)} ppm<small>{escape(GAS_NAMES.get(item.gas_kind, '가스 종류 미확정'))}"
            f" · {error_label(item.gas.error) if item.gas.error else '정상 범위'}</small></td></tr>"
        )
    return (
        f'<p class="history-warnings">{warnings or "저장된 입력·항목 오류 없음"}</p>'
        '<p class="muted">최근 20개 고유 원본 기록 · 시각 오류가 있는 행은 항목이 정상 범위여도 그래프에서 제외됩니다.</p>'
        '<div class="table-wrap"><table class="measurement-table">'
        '<thead><tr><th scope="col">측정 시각 (KST)</th>'
        '<th scope="col">온도</th><th scope="col">가스</th></tr></thead>'
        f'<tbody>{"".join(rows)}</tbody></table></div>'
    )


def render_mode_history(history: MeasurementHistory) -> str:
    mode = history.mode.title()
    graphs = [render_chart(history, "TEMP", f"{mode} 온도", "°C")]
    kinds = {item.gas_kind for item in history.measurements}
    for kind, label in GAS_NAMES.items():
        if kind in kinds:
            graphs.append(render_chart(history, kind, f"{mode} {label}", "ppm"))
    if not kinds:
        graphs.append(render_chart(history, "UNKNOWN", f"{mode} 가스 종류 미확정", "ppm"))
    return (
        f'{coverage_panel(history)}<div class="measurement-graphs">{"".join(graphs)}</div>'
        f'<h3>{mode} 측정 기록과 유효성</h3>{record_table(history)}'
    )


def comparison_table(direct: MeasurementHistory, mobile: MeasurementHistory) -> str:
    labels = {
        "MOBILE_VALUE_UNAVAILABLE": "Mobile 유효값 없음",
        "MOBILE_VALUE_CONFLICT": "동일 Mobile 시각 값 충돌",
        "DIRECT_VALUE_CONFLICT": "동일 Direct 시각 값 충돌",
        "NO_VALID_DIRECT_WITHIN_60_SECONDS": "60초 이내 유효 Direct 측정값 없음",
        "NO_VALID_DIRECT_WITHIN_CONFIGURED_WINDOW": f"{SETTINGS.comparison_tolerance_seconds}초 이내 유효 Direct 측정값 없음",
        "GAS_KIND_MISMATCH": "CO₂/eCO₂ 종류 불일치",
        "DIRECT_GAS_KIND_UNCONFIRMED": "Direct 가스 종류 미확정",
        "MOBILE_GAS_KIND_UNCONFIRMED": "Mobile 가스 종류 미확정",
    }
    rows = []
    for item in compare_latest_measurements(direct, mobile):
        metric = item.metric
        name = "온도" if metric == "TEMP" else GAS_NAMES[metric]
        unit = "°C" if metric == "TEMP" else "ppm"
        mobile_text = "—"
        direct_text = "—"
        delta = "—"
        difference = "—"
        if item.mobile is not None:
            mobile_kind = "" if metric == "TEMP" else f"{GAS_NAMES[item.mobile.gas_kind]} · "
            mobile_text = (
                f"{measurement_value(item.mobile, metric)} {unit}"
                f"<small>{mobile_kind}{local_time(item.mobile.measured_at)}</small>"
            )
        displayed_direct = item.direct or item.nearby_direct
        if displayed_direct is not None and item.mobile is not None:
            direct_metric = "TEMP" if metric == "TEMP" else displayed_direct.gas_kind
            direct_kind = "" if metric == "TEMP" else f"{GAS_NAMES[displayed_direct.gas_kind]} · "
            direct_text = (
                f"{measurement_value(displayed_direct, direct_metric)} {unit}"
                f"<small>{direct_kind}{local_time(displayed_direct.measured_at)}</small>"
            )
            delta = f"{abs((item.mobile.measured_at-displayed_direct.measured_at).total_seconds()):g}초"
        if item.direct is not None and item.unavailable_reason is None:
            difference = f"{item.mobile.usable_value(metric)-item.direct.usable_value(metric):+} {unit}"
        state = f"비교 불가 · {labels[item.unavailable_reason]}" if item.unavailable_reason else "비교 가능"
        rows.append(
            f"<tr><th scope='row'>{name}</th><td>{mobile_text}</td><td>{direct_text}</td>"
            f"<td>{delta}</td><td>{difference}</td><td>{state}</td></tr>"
        )
    return (
        '<h3>Direct / Mobile 근접 시각 참고 비교</h3>'
        f'<p class="muted">측정 항목별 최근 유효 Mobile 시각에 가장 가까운 Direct 후보를 ±{SETTINGS.comparison_tolerance_seconds}초 범위에서 비교합니다. 값 차이는 Mobile − Direct이며 이상 판정을 자동 변경하지 않습니다.</p>'
        '<div class="table-wrap"><table class="measurement-table"><thead><tr>'
        '<th scope="col">항목</th><th scope="col">Mobile</th><th scope="col">Direct</th><th scope="col">시각 차이</th>'
        '<th scope="col">값 차이</th><th scope="col">비교 결과</th></tr></thead>'
        f'<tbody>{"".join(rows)}</tbody></table></div>'
    )


def render_measurement_history(history: MeasurementHistory, mobile: MeasurementHistory | None = None) -> str:
    mobile_section = (
        render_mode_history(mobile) + comparison_table(history, mobile) if mobile is not None
        else '<h3>Mobile 측정 및 경로 비교</h3><p class="muted">현재 비교 자료가 없습니다.</p>'
    )
    return (
        '<section class="detail measurement-history"><h2>최근 24시간 측정 이력</h2>'
        f'<p class="muted">{local_time(history.start)} ~ {local_time(history.end)} KST'
        ' · 유효 측정값만 표시하며 공백을 보간하지 않습니다.</p>'
        f'{render_mode_history(history)}{mobile_section}'
        '</section>'
    )
