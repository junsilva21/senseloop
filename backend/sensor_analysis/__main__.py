"""로컬 history JSON의 전처리 결과를 확인한다. 외부 요청을 보내지 않는다."""
import argparse
from datetime import datetime
import json
from pathlib import Path

from .history import assess_history


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("page", type=Path, help="rows 배열이 있는 연구실 history 응답 파일")
    parser.add_argument("--at", required=True, help="최초 평가 시각(시간대 포함 ISO 8601)")
    args = parser.parse_args()
    try:
        evaluated = datetime.fromisoformat(args.at.replace("Z", "+00:00"))
        rows = json.loads(args.page.read_text(encoding="utf-8-sig"))["rows"]
        if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
            raise ValueError("rows must be an array of objects")
        for row in rows:
            result = assess_history(row, evaluated)
            print(json.dumps({
                "sensor": result.sensor, "mode": result.mode,
                "timeAndIdentityErrors": result.input_errors,
                "temperatureError": result.temperature.error,
                "gasValueError": result.gas.error, "gasKind": result.gas_kind,
                "usableTemperature": str(result.usable_value("TEMP"))
                if result.usable_value("TEMP") is not None else None,
            }, ensure_ascii=False))
    except (OSError, KeyError, ValueError, TypeError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
