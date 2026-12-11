from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from enum import Enum

from analysis_policy import SETTINGS


class DirectReason(str, Enum):
    DELAYED = "DIRECT_DELAYED"
    STALE = "DIRECT_STALE"


@dataclass(frozen=True)
class DirectStatus:
    reason: DirectReason | None
    latest_available: bool
    age: timedelta | None

    @property
    def recheck_need(self) -> str | None:
        if self.reason == DirectReason.STALE:
            return "HIGH"
        if self.reason == DirectReason.DELAYED:
            return "MEDIUM"
        return "LOW" if self.age is not None else None


def evaluate_direct(
    *,
    evaluated_at: datetime,
    last_direct_at: datetime | None,
    latest_available: bool,
    previous_reason: DirectReason | None = None,
) -> DirectStatus:
    """전처리를 통과한 최신 Direct 측정 시각으로 Direct 사유를 계산한다."""
    if evaluated_at.utcoffset() is None:
        raise ValueError("evaluated_at에 시간대가 필요합니다.")

    if not latest_available or last_direct_at is None:
        return DirectStatus(previous_reason, latest_available, None)

    if last_direct_at.utcoffset() is None:
        raise ValueError("last_direct_at에 시간대가 필요합니다.")

    elapsed = (
        evaluated_at.astimezone(timezone.utc)
        - last_direct_at.astimezone(timezone.utc)
    )
    age = max(timedelta(0), elapsed)

    if age >= timedelta(seconds=SETTINGS.direct_stale_seconds):
        reason = DirectReason.STALE
    elif age >= timedelta(seconds=SETTINGS.direct_delayed_seconds):
        reason = DirectReason.DELAYED
    else:
        reason = None

    return DirectStatus(reason, latest_available, age)