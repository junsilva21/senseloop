"""연구실 API2(GET /sensor/sensing/) Mock 서버. 실서버로 보내기 전에 앱의 Research 업로드를 시험한다.

센서 공용 API v4 §2의 응답 형식을 흉내 낸다. 실제 연구실 서버에는 아무것도 보내지 않는다.

실행(PC):
    python android/tools/mock_research_server.py            # 0.0.0.0:10021
    python android/tools/mock_research_server.py --mode timeout   # 응답을 늦춰 UNKNOWN 시험
    python android/tools/mock_research_server.py --mode 400       # 모든 요청을 400으로 거절
    python android/tools/mock_research_server.py --mode drop      # 요청을 다 읽고 응답 없이 연결을 끊음(응답 유실 시험)

응답 유실 시험(--mode drop): 앱이 한 건을 보내면 "수신 #1"이 한 번만 찍혀야 한다.
같은 측정이 다시 오면 DUPLICATE가 붙는다. 앱의 큐에는 그 항목이 UNKNOWN으로 남아야 한다.

폰 연결(USB 디버깅):
    adb reverse tcp:10021 tcp:10021
    cd android
    .\\gradlew.bat installDebug -PsenseloopServerUrl=https://161.33.22.54 -PsenseloopResearchUrl=http://127.0.0.1:10021

받은 요청은 이 창에 한 줄씩 찍힌다. 같은 (sensor, time)이 두 번 오면 "DUPLICATE"를 표시한다(앱 중복 차단 확인용).
"""

import argparse
import json
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

REQUIRED_ID = ("mac", "sensor", "sender")
REQUIRED_VALUE = ("temp", "co2", "time")


class State:
    next_id = 1
    received = 0
    seen = {}
    last_by_sensor = {}
    last_any = None
    mode = "ok"
    delay = 15.0


def is_number(text):
    try:
        float(text)
        return True
    except ValueError:
        return False


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def reply(self, status, body):
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        parts = urlsplit(self.path)
        if parts.path == "/sensor/sensing":
            self.send_response(301)
            self.send_header("Location", "/sensor/sensing/?" + parts.query)
            self.end_headers()
            print("301 sensing 뒤 / 빠짐:", self.path)
            return
        if parts.path != "/sensor/sensing/":
            self.reply(404, {"error": "Not found"})
            return
        q = {k: v[0] for k, v in parse_qs(parts.query, keep_blank_values=True).items()}
        now = time.time()
        sensor = q.get("sensor", "")
        gap_any = None if State.last_any is None else now - State.last_any
        gap_sensor = None if sensor not in State.last_by_sensor else now - State.last_by_sensor[sensor]
        State.last_any = now
        State.last_by_sensor[sensor] = now
        key = (sensor, q.get("time"))
        dup = key in State.seen
        State.seen[key] = True
        State.received += 1
        print(
            time.strftime("%H:%M:%S"),
            "수신 #%d" % State.received,
            "GET", parts.query,
            "| 앱전체 간격=%s 같은센서 간격=%s" % (
                "-" if gap_any is None else "%.1fs" % gap_any,
                "-" if gap_sensor is None else "%.1fs" % gap_sensor),
            "| DUPLICATE" if dup else "",
            flush=True,
        )
        if self.headers.get("Authorization"):
            print("  경고: Authorization 헤더가 왔다(연구실로 토큰을 보내면 안 된다)", flush=True)

        if State.mode == "drop":
            # 응답을 한 바이트도 쓰지 않고 연결을 닫는다. 클라이언트는 응답 유실(UNKNOWN)로 봐야 한다.
            self.close_connection = True
            print("  drop: 응답 없이 연결을 닫음", flush=True)
            return
        if State.mode == "timeout":
            time.sleep(State.delay)
        if State.mode == "400":
            self.reply(400, {"error": "Invalid parameters"})
            return
        if State.mode == "500":
            self.reply(500, {"error": "Server error"})
            return

        missing = [k for k in REQUIRED_ID if k not in q]
        if missing:
            self.reply(400, {"error": "Missing required parameters", "missing": missing})
            return
        if any(q[k] == "" for k in REQUIRED_ID):
            self.reply(400, {"error": "Empty required parameters"})
            return
        if any(k not in q for k in REQUIRED_VALUE):
            self.reply(400, {"error": "Invalid parameters"})
            return
        if not all(is_number(q[k]) for k in REQUIRED_VALUE):
            self.reply(400, {"error": "Invalid data types"})
            return
        if "rssi" in q and not q["rssi"].lstrip("-").isdigit():
            self.reply(400, {"error": "Server error"})
            return
        if q.get("mode") != "mobile":
            print("  경고: mode가 mobile이 아니다:", q.get("mode"), flush=True)
        record_id = State.next_id
        State.next_id += 1
        self.reply(200, {"status": "success", "message": "Data received", "id": record_id})


def main():
    p = argparse.ArgumentParser(description="연구실 API2 Mock 서버")
    p.add_argument("--host", default="0.0.0.0")
    p.add_argument("--port", type=int, default=10021)
    p.add_argument("--mode", choices=["ok", "timeout", "400", "500", "drop"], default="ok")
    p.add_argument("--delay", type=float, default=15.0, help="timeout 모드에서 응답을 늦출 초")
    a = p.parse_args()
    State.mode = a.mode
    State.delay = a.delay
    print("Mock 연구실 API2: http://%s:%d/sensor/sensing/ (mode=%s)" % (a.host, a.port, a.mode), flush=True)
    ThreadingHTTPServer((a.host, a.port), Handler).serve_forever()


if __name__ == "__main__":
    main()
