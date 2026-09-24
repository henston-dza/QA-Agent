"""Persistent interval scheduler for approved QA requests (no external service required)."""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from uuid import uuid4

from qa_agent.core.target_url import validate_target_url


class RunScheduler:
    def __init__(self, path: str = "qa_schedules.json") -> None:
        self.path, self._lock, self._thread = Path(path), threading.Lock(), None

    def list(self) -> list[dict]:
        try: return json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError): return []

    def add(self, request: dict, every_minutes: int, name: str = "Scheduled QA") -> dict:
        if every_minutes < 5:
            raise ValueError("Schedules must run at least five minutes apart.")
        if not isinstance(request, dict):
            raise ValueError("Schedule request must be a JSON object.")
        request_url = request.get("url")
        request["url"] = validate_target_url(request_url, source="Schedule request url")
        item = {"id": uuid4().hex[:12], "name": name, "request": request, "every_minutes": every_minutes, "next_run": time.time() + every_minutes * 60, "enabled": True}
        with self._lock:
            data = self.list(); data.append(item); self._write(data)
        return item

    def remove(self, schedule_id: str) -> bool:
        with self._lock:
            data = self.list(); remaining = [x for x in data if x["id"] != schedule_id]; self._write(remaining)
        return len(data) != len(remaining)

    def start(self, callback) -> None:
        if self._thread and self._thread.is_alive(): return
        def loop():
            while True:
                now = time.time()
                with self._lock:
                    schedules = self.list()
                    for item in schedules:
                        if item.get("enabled") and item.get("next_run", now + 1) <= now:
                            item["next_run"] = now + int(item["every_minutes"]) * 60
                            threading.Thread(target=callback, args=(item["request"],), daemon=True).start()
                    self._write(schedules)
                time.sleep(30)
        self._thread = threading.Thread(target=loop, daemon=True, name="qa-scheduler"); self._thread.start()

    def _write(self, schedules: list[dict]) -> None:
        self.path.write_text(json.dumps(schedules, indent=2), encoding="utf-8")
