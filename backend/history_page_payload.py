"""Decode a Research page's raw rows or its retained assessment references."""

import json
import re

from sensor_analysis.history import history_row_fingerprint


RETAINED_KEY = "retainedFingerprintsV1"
RETAINED_PREFIX = '{"' + RETAINED_KEY + '":'
FINGERPRINT = re.compile(r"[0-9a-f]{64}")


def page_members(payload: str) -> tuple[bool, dict[str, dict | None]]:
    data = json.loads(payload)
    if isinstance(data, list) and all(isinstance(row, dict) for row in data):
        return False, {history_row_fingerprint(row): row for row in data}
    if isinstance(data, dict) and set(data) == {RETAINED_KEY}:
        refs = data[RETAINED_KEY]
        if (isinstance(refs, list)
                and all(isinstance(ref, str) and FINGERPRINT.fullmatch(ref) for ref in refs)
                and len(set(refs)) == len(refs)):
            return True, dict.fromkeys(refs)
    raise ValueError("Invalid Research page payload.")


def retained_page(members: dict[str, dict | None]) -> str:
    return json.dumps({RETAINED_KEY: list(members)}, separators=(",", ":"))
