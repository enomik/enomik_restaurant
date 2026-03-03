import json
import os
import sys
import threading
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import main as app


def run_encoding_repair_checks():
    # Single-step mojibake: UTF-8 bytes interpreted as latin-1.
    good = "\ud55c\ucd0c"
    broken_once = good.encode("utf-8").decode("latin-1")
    fixed_once = app.repair_mojibake_text(broken_once)
    if fixed_once != good:
        raise RuntimeError("Failed to repair single-step mojibake")

    # Double-step mojibake.
    broken_twice = broken_once.encode("utf-8").decode("latin-1")
    fixed_twice = app.repair_mojibake_text(broken_twice)
    if fixed_twice != good:
        raise RuntimeError("Failed to repair double-step mojibake")


def build_test_data():
    today = datetime.now(timezone.utc).date()
    recent = (today - timedelta(days=1)).strftime("%Y-%m-%d")
    old = (today - timedelta(days=10)).strftime("%Y-%m-%d")

    restaurants_csv = """restaurant
R1
R2
R3
R4
R5
R6
"""
    blacklist_csv = """restaurant
R6
"""
    history_csv = f"""date,restaurant
{recent},R1
{old},R2
"""
    return restaurants_csv, blacklist_csv, history_csv


def run_smoke_test():
    run_encoding_repair_checks()
    restaurants_csv, blacklist_csv, history_csv = build_test_data()
    state = {"dooray_payload": None, "append_payload": None}

    class Handler(BaseHTTPRequestHandler):
        def _send_text(self, text, code=200):
            body = text.encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "text/csv; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.path == "/restaurants.csv":
                return self._send_text(restaurants_csv)
            if self.path == "/blacklist.csv":
                return self._send_text(blacklist_csv)
            if self.path == "/history.csv":
                return self._send_text(history_csv)
            return self._send_text("not found", 404)

        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length).decode("utf-8")
            data = json.loads(raw or "{}")
            if self.path == "/dooray":
                state["dooray_payload"] = data
                return self._send_text("ok")
            if self.path == "/append":
                state["append_payload"] = data
                return self._send_text("ok")
            return self._send_text("not found", 404)

        def log_message(self, fmt, *args):
            return

    server = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    base = f"http://127.0.0.1:{server.server_port}"
    os.environ["RESTAURANTS_CSV_URL"] = f"{base}/restaurants.csv"
    os.environ["BLACKLIST_CSV_URL"] = f"{base}/blacklist.csv"
    os.environ["HISTORY_CSV_URL"] = f"{base}/history.csv"
    os.environ["DOORAY_WEBHOOK_URL"] = f"{base}/dooray"
    os.environ["HISTORY_APPEND_URL"] = f"{base}/append"
    os.environ["BOT_TIMEZONE"] = "UTC"
    os.environ["LOOKBACK_DAYS"] = "5"
    os.environ["DRY_RUN"] = "0"

    try:
        app.main()
    finally:
        server.shutdown()
        server.server_close()

    if not state["dooray_payload"]:
        raise RuntimeError("Dooray payload was not posted")
    if not state["append_payload"]:
        raise RuntimeError("History append payload was not posted")

    picked = state["append_payload"]["restaurants"]
    if len(picked) != 3:
        raise RuntimeError(f"Expected 3 picks, got {len(picked)}")
    if "R1" in picked:
        raise RuntimeError("Recent restaurant was not excluded")
    if "R6" in picked:
        raise RuntimeError("Blacklisted restaurant was not excluded")

    actions = state["dooray_payload"]["attachments"][0]["actions"]
    action_names = [action["text"] for action in actions]
    if action_names != picked:
        raise RuntimeError("Dooray actions do not match appended history list")

    print("Smoke test passed.")


if __name__ == "__main__":
    run_smoke_test()
