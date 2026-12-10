"""Render persisted quality reasons and their audit trail; no research calls or writes."""

from html import escape

from admin_measurement_history import ERROR_NAMES, local_time
from sensor_analysis.quality import RULE_VERSION

METRICS = {
    "TEMP": "온도", "CO2": "CO₂", "ECO2": "eCO₂",
    "GAS_UNKNOWN": "가스 종류 미확정", "TIMESTAMP": "측정 시각",
}
REASONS = {
    "MEASUREMENT_ERROR": "일시 측정 오류",
    "PERSISTENT_MEASUREMENT_ERROR": "지속 측정 오류",
    "TIMESTAMP_ERROR": "측정 시각 오류",
}
NEEDS = {"MEDIUM": "중간", "HIGH": "높음"}


def reason_label(scope, code):
    return f"{scope.mode.title()} · {METRICS.get(scope.metric, scope.metric)} · {REASONS.get(code, code)}"


def sensor_quality_reasons(checkpoints, sensor):
    return tuple(
        (scope, reason)
        for mode in ("direct", "mobile")
        if (stored := checkpoints.get((sensor, mode))) is not None
        for scope, snapshot in stored.report.snapshots.items()
        for reason in snapshot.reasons
    )


def quality_missing_inputs(checkpoints, sensor):
    # The four remaining analysis/operation areas must not become NORMAL
    # simply because no Research quality reason is currently active.
    missing = ["현장 BLE 측정값 품질 평가 미연동(온도·가스)"]
    for mode in ("direct", "mobile"):
        stored = checkpoints.get((sensor, mode))
        if stored is None:
            missing.append(f"{mode.title()} 품질 근거 부족")
            continue
        if stored.bootstrap_incomplete:
            missing.append(f"{mode.title()} 기존 품질 이력 일부 확보 불가")
        if not stored.report.snapshots:
            missing.append(f"{mode.title()} 품질 근거 부족")
            continue
        snapshots = stored.report.snapshots
        if not any(scope.metric == "TEMP" and snap.latest
                   for scope, snap in snapshots.items()):
            missing.append(f"{mode.title()} 온도 근거 부족")
        if not any(scope.metric in ("CO2", "ECO2") and snap.latest
                   for scope, snap in snapshots.items()):
            missing.append(f"{mode.title()} 가스 종류 또는 측정 근거 미확인")
    return missing


def _evidence_html(evidence):
    pieces = []
    for item in evidence[-3:]:
        errors = ", ".join(ERROR_NAMES.get(code, code) for code in item.errors)
        description = errors or ("동일 시각 값 충돌" if item.ambiguous else "유효")
        if item.value is not None:
            description = f"{item.value} · {description}"
        refs = ", ".join(item.fingerprints)
        short_refs = ", ".join(fp[:10] for fp in item.fingerprints[:3])
        pieces.append(
            f'<small>{escape(local_time(item.measured_at))} · {escape(description)} '
            f'<code title="{escape(refs, quote=True)}">{escape(short_refs)}</code></small>'
        )
    if len(evidence) > 3:
        pieces.append(f"<small>외 {len(evidence)-3}건 (전체 근거는 DB 보존)</small>")
    return "".join(pieces) or "—"


def _table(headings, rows):
    columns = "".join(f'<th scope="col">{escape(h)}</th>' for h in headings)
    return f'<div class="table-wrap"><table><thead><tr>{columns}</tr></thead><tbody>{"".join(rows)}</tbody></table></div>'


def render_quality_detail(sensor, checkpoints, events):
    parts = [
        '<section class="detail measurement-history" aria-labelledby="quality-title">',
        '<h2 id="quality-title">측정 품질 판정 및 이력</h2>',
        '<p class="muted">완료된 Research history 수집 구간에 한해 갱신합니다. '
        '미완료·무수신·시간 경과만으로 기존 오류를 해제하지 않습니다.</p>',
        '<dl>',
    ]
    for mode in ("direct", "mobile"):
        stored = checkpoints.get((sensor, mode))
        label = f"{mode.title()} 마지막 완료창 판정 (KST)"
        if stored is None:
            detail = "품질 판정 이력 미확인"
        else:
            status = ("저장된 측정 근거 없음" if not stored.report.snapshots
                      else "이전 활성 사유와 근거 보존")
            detail = f"{local_time(stored.report.evaluated_at)} · {status}"
            if stored.bootstrap_incomplete:
                detail += " · 기존 이력 일부 확보 불가"
        parts.append(f"<dt>{escape(label)}</dt><dd>{escape(detail)}</dd>")
    parts.extend([f"<dt>품질 규칙</dt><dd>{escape(RULE_VERSION)}</dd>", "</dl>"])

    active = []
    for scope, reason in sensor_quality_reasons(checkpoints, sensor):
        active.append(
            f'<tr><td>{escape(reason_label(scope, reason.code))}</td>'
            f'<td>{escape(NEEDS.get(reason.need_level, reason.need_level))}</td>'
            f'<td>{escape(local_time(reason.activated_at))}</td>'
            f'<td>{escape(local_time(reason.confirmed_at))}</td>'
            f'<td>{_evidence_html(reason.evidence)}</td></tr>'
        )
    parts.append("<h3>활성 측정 품질 사유</h3>")
    parts.append(_table(("사유", "필요도", "최초 활성 (KST)", "최근 확인 (KST)", "근거 측정 (KST) · ID"), active)
                 if active else '<p class="muted">확인된 활성 품질 사유 없음 · 정보 부족과 구분</p>')
    history = []
    for event, version in events:
        action = {"ACTIVATED": "활성", "CLEARED": "해제"}.get(event.action, event.action)
        history.append(
            f'<tr><td>{escape(reason_label(event.scope, event.code))}</td>'
            f'<td>{escape(action)}</td><td>{escape(local_time(event.at))}</td>'
            f'<td>{_evidence_html(event.evidence)}</td><td>{escape(version)}</td></tr>'
        )
    parts.append("<h3>최근 품질 상태 변경 이력 (최대 20건)</h3>")
    parts.append(_table(("사유", "변경", "판정 시각 (KST)", "근거 측정 (KST) · ID", "규칙"), history)
                 if history else '<p class="muted">기록된 상태 변경 없음</p>')
    parts.append("</section>")
    return "".join(parts)
