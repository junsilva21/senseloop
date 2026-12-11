import json
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from time import monotonic, sleep
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen


MIN_HISTORY_REQUEST_INTERVAL_SECONDS = 5.0
HISTORY_OUTAGE_WAIT_SECONDS = 3600


class HistoryRetryLater(RuntimeError):
    def __init__(self, status: int, delay: float):
        self.status = status
        self.delay = delay
        super().__init__(f"history HTTP {status}. Retry after {delay:g}s.")


def retry_delay(header: str | None) -> float:
    if not header:
        return MIN_HISTORY_REQUEST_INTERVAL_SECONDS
    if header.isdecimal():
        return max(MIN_HISTORY_REQUEST_INTERVAL_SECONDS, float(header))
    try:
        retry_at = parsedate_to_datetime(header)
        return max(
            MIN_HISTORY_REQUEST_INTERVAL_SECONDS,
            (retry_at - datetime.now(timezone.utc)).total_seconds(),
        )
    except (ValueError, TypeError, OverflowError):
        return MIN_HISTORY_REQUEST_INTERVAL_SECONDS


class HistoryClient:
    """같은 API 키의 순차 수집 작업에서 인스턴스 하나를 재사용한다."""

    def __init__(self, base_url: str, api_key: str, timeout: float = 10.0):
        self.url = base_url.rstrip("/") + "/sensor/api/history"
        self.api_key = api_key
        self.timeout = timeout
        self.next_request_at = 0.0

    def fetch_page(
        self,
        *,
        sensor: str,
        start: str,
        end: str,
        mode: str,
        cursor: str | None = None,
        limit: int = 5000,
    ) -> dict:
        if not 1 <= limit <= 5000:
            raise ValueError("limit은 1~5000이어야 합니다.")
        if mode not in {"direct", "mobile"}:
            raise ValueError("mode는 direct 또는 mobile이어야 합니다.")

        start_at = datetime.fromisoformat(start.replace("Z", "+00:00"))
        end_at = datetime.fromisoformat(end.replace("Z", "+00:00"))
        if start_at.utcoffset() is None or end_at.utcoffset() is None:
            raise ValueError("start와 end에 시간대를 포함해야 합니다.")
        if not timedelta(0) < end_at - start_at <= timedelta(days=7):
            raise ValueError("조회 기간은 0일 초과, 7일 이하여야 합니다.")

        params = {
            "sensor": sensor,
            "start": start,
            "end": end,
            "mode": mode,
            "limit": limit,
        }
        if cursor is not None:
            params["cursor"] = cursor

        request = Request(
            f"{self.url}?{urlencode(params)}",
            headers={"Accept": "application/json"},
        )
        request.add_unredirected_header("X-API-Key", self.api_key)

        wait = self.next_request_at - monotonic()
        if wait > 0:
            sleep(wait)
        self.next_request_at = monotonic() + MIN_HISTORY_REQUEST_INTERVAL_SECONDS

        try:
            with urlopen(request, timeout=self.timeout) as response:
                page = json.load(response)
        except HTTPError as exc:
            if exc.code not in {401, 403, 429, 503}:
                raise
            delay = retry_delay(exc.headers.get("Retry-After") if exc.headers else None)
            if exc.code in {401, 403}:
                delay = max(HISTORY_OUTAGE_WAIT_SECONDS, delay)
            self.next_request_at = max(self.next_request_at, monotonic() + delay)
            raise HistoryRetryLater(exc.code, delay) from exc

        if not isinstance(page, dict):
            raise ValueError("history 응답은 JSON 객체여야 합니다.")
        return page
