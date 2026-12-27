"""Persistent interval scheduler for approved QA requests (no external service required)."""
from __future__ import annotations

import json
import logging
import os
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from uuid import uuid4

from qa_agent.core.target_url import validate_target_url

logger = logging.getLogger(__name__)

SHORTEST_INTERVAL, LONGEST_INTERVAL = 5, 366 * 24 * 60  # minutes
_ROUND_SECONDS = 30
# Every request of the API opens the same file with a scheduler of its own, next to the one that starts the runs.
_locks: dict[str, threading.RLock] = {}


class SchedulesUnavailable(RuntimeError):
    """The stored schedules cannot be read or replaced. They are left as they are."""


class RunScheduler:
    def __init__(self, path: str = "qa_schedules.json") -> None:
        self.path, self._thread = Path(path), None
        self._lock = _locks.setdefault(str(self.path.resolve()), threading.RLock())
        self._running: dict[str, threading.Thread] = {}

    def list(self) -> list[dict]:
        with self._lock:
            try:
                stored = json.loads(self.path.read_text(encoding="utf-8"))
            except FileNotFoundError:
                return []
            except (OSError, ValueError) as exc:  # an empty list would replace them the next time something is stored
                raise SchedulesUnavailable(f"The stored schedules cannot be read ({type(exc).__name__}). Repair or remove {self.path.name}.") from exc
            if not isinstance(stored, list) or any(not isinstance(item, dict) or "id" not in item for item in stored):
                raise SchedulesUnavailable(f"{self.path.name} does not contain a list of schedules. Repair or remove it.")
            return stored

    def add(self, request: dict, every_minutes: int, name: str = "Scheduled QA") -> dict:
        if every_minutes < SHORTEST_INTERVAL:
            raise ValueError("Schedules must run at least five minutes apart.")
        if every_minutes > LONGEST_INTERVAL:
            raise ValueError("Schedules must run at least once a year.")
        if not isinstance(request, dict):
            raise ValueError("Schedule request must be a JSON object.")
        request_url = request.get("url")
        request["url"] = validate_target_url(request_url, source="Schedule request url")
        item = {"id": uuid4().hex[:12], "name": name[:200], "request": request, "every_minutes": every_minutes, "next_run": time.time() + every_minutes * 60, "enabled": True}
        with self._lock:
            self._write([*self.list(), item])
        return item

    def remove(self, schedule_id: str) -> bool:
        with self._lock:
            data = self.list()
            remaining = [x for x in data if x["id"] != schedule_id]
            if len(remaining) != len(data):
                self._write(remaining)
        return len(data) != len(remaining)

    def start(self, callback: Callable[[dict], None], free_places: Callable[[], int] = lambda: sys.maxsize) -> None:
        """Start what is due, every half minute. What finds no free place stays due until a later round."""
        if self._thread and self._thread.is_alive():
            return

        def loop() -> None:
            while True:
                try:
                    self._start_due(callback, free_places())
                except Exception as exc:  # one bad round, such as a full disk, must not end all schedules
                    logger.error("The schedules could not be looked through and are tried again: %s", exc)
                time.sleep(_ROUND_SECONDS)

        self._thread = threading.Thread(target=loop, daemon=True, name="qa-scheduler")
        self._thread.start()

    def _start_due(self, callback: Callable[[dict], None], places: int) -> None:
        now = time.time()
        with self._lock:
            schedules = self.list()
            due = [item for item in schedules if item.get("enabled") and item.get("next_run", now + 1) <= now]
            busy = [item for item in due if item["id"] in self._running and self._running[item["id"]].is_alive()]
            chosen = [item for item in due if item not in busy][: max(0, places)]
            for item in (*busy, *chosen):
                item["next_run"] = now + int(item["every_minutes"]) * 60
            if busy or chosen:
                self._write(schedules)  # before anything starts, so that nothing starts twice
        for item in busy:
            logger.warning("Schedule %s was left out once, because its previous test is still running.", item["id"])
        for item in chosen:
            thread = self._running[item["id"]] = threading.Thread(target=callback, args=(item["request"],), daemon=True, name=f"qa-schedule-{item['id']}")
            thread.start()

    def _write(self, schedules: list[dict]) -> None:
        """Replace the file in one step, so that nobody ever reads half of it. It may hold passwords, so only its owner may read it."""
        self.path.parent.mkdir(parents=True, exist_ok=True)  # missing until the first run has stored something
        new = self.path.with_name(f"{self.path.name}.{uuid4().hex[:8]}.new")
        try:
            with open(os.open(new, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as file:
                json.dump(schedules, file, indent=2)
            os.replace(new, self.path)
        except OSError as exc:
            raise SchedulesUnavailable(f"The schedules cannot be stored ({type(exc).__name__}). Check the folder of {self.path.name}.") from exc
        finally:
            new.unlink(missing_ok=True)
