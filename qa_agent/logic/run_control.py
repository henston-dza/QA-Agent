"""Progress and cancellation for running tests.

A run reports what it is doing at checkpoints and learns at the same points that it should stop.
Stopping is cooperative on purpose: a browser action is never cut off halfway, because then nobody
could tell whether it took effect.
"""
from __future__ import annotations

import copy
import threading
import time
from collections import OrderedDict
from datetime import datetime, timezone
from typing import Any

STAGES = ("queued", "preparing", "exploring", "generating", "executing", "verifying", "reporting", "finished")
_MAX_EVENTS = 200
_MAX_FINISHED = 50
_MAX_RECOVERIES = 50
# Lists that a caller asks for by following one run, not by listing all of them.
_DETAILS = ("scenarios", "capabilities")


class RunCancelled(Exception):
    """Raised at a checkpoint after cancellation was requested."""


class RunInProgress(ValueError):
    """A run with this number is waiting or running."""


class RunControl:
    """Thread-safe progress of one run."""

    def __init__(self, run_id: str, url: str = "", workflow_mode: str = "", application_name: str = "") -> None:
        self.run_id = run_id
        self._lock = threading.Lock()
        self._cancel = threading.Event()
        self._started = time.monotonic()
        self._finished: float | None = None
        self._events: list[dict[str, str]] = []
        self._stages: list[dict[str, Any]] = [{"stage": "queued", "started_s": 0.0}]
        self._recoveries: list[dict[str, Any]] = []
        self._state: dict[str, Any] = {
            "run_id": run_id, "url": url, "application_name": application_name, "workflow_mode": workflow_mode, "status": "queued", "stage": "queued", "message": "Waiting to start",
            "pages_explored": 0, "scenarios_total": 0, "scenarios_done": 0, "outcomes": {}, "defects": 0, "recoveries": 0, "error": "",
            # What is happening at this moment. Empty when the engine does not report it.
            "current_page": "", "current_scenario": None, "current_step": None, "activity": "",
            "capabilities": {}, "scenarios": [], "evidence": 0,
        }

    def update(self, message: str = "", **values: Any) -> None:
        with self._lock:
            unknown = set(values) - set(self._state)
            if unknown:
                raise KeyError(f"Unknown progress fields: {sorted(unknown)}")
            if self._finished is not None:
                return
            if values.get("stage", self._state["stage"]) != self._state["stage"]:
                self._stages.append({"stage": values["stage"], "started_s": self._elapsed()})
                self._state.update(current_page="", current_scenario=None, current_step=None, activity="")
            self._state.update(values)
            if message:
                self._state["message"] = message[:240]
                self._events.append({"time": datetime.now(timezone.utc).isoformat(), "stage": self._state["stage"], "message": message[:240]})
                del self._events[:-_MAX_EVENTS]

    def note_recovery(self, scenario: str, entry: dict[str, Any]) -> None:
        """Remember how one failed step was dealt with, once the engine has confirmed the outcome."""
        analysis = entry.get("analysis") or {}
        with self._lock:
            self._recoveries.append({
                "time": datetime.now(timezone.utc).isoformat(), "scenario": scenario, "what_failed": analysis.get("what_failed", ""), "why": analysis.get("why", ""),
                "strategy": entry.get("strategy", ""), "outcome": entry.get("outcome", ""), "analysis": {"safe_to_retry": analysis.get("safe_to_retry"), "retry_reason": analysis.get("retry_reason", "")},
            })
            del self._recoveries[:-_MAX_RECOVERIES]

    def _elapsed(self) -> float:
        end = self._finished if self._finished is not None else time.monotonic()
        return round(end - self._started, 1)

    def _stage_history(self) -> list[dict[str, Any]]:
        ends = [s["started_s"] for s in self._stages[1:]] + [self._elapsed()]
        return [{**stage, "duration_s": round(end - stage["started_s"], 1)} for stage, end in zip(self._stages, ends)]

    def checkpoint(self, message: str = "", **values: Any) -> None:
        """Report progress and stop here if the run was cancelled."""
        if self._cancel.is_set():
            raise RunCancelled("The run was cancelled.")
        self.update(message, **values)

    def cancel(self) -> bool:
        """Ask the run to stop; one that still waits for its turn is over at once. Returns ``False`` when it has already finished."""
        with self._lock:
            if self._finished is not None:
                return False
            self._cancel.set()
            self._state["message"] = "Stopping after the current action"
            waiting = self._state["stage"] == "queued"
        if waiting:
            self.finish("cancelled")
        return True

    @property
    def cancel_requested(self) -> bool:
        return self._cancel.is_set()

    @property
    def is_finished(self) -> bool:
        return self._finished is not None

    def finish(self, status: str, error: str = "") -> None:
        with self._lock:
            if self._finished is None:
                self._finished = time.monotonic()
            self._state.update(
                status=status, stage="finished", error=error[:400], message={"cancelled": "Cancelled", "error": "Stopped because of an error"}.get(status, "Finished"),
                current_page="", current_scenario=None, current_step=None, activity="",
            )

    def snapshot(self, events: int = 40, details: bool = True) -> dict[str, Any]:
        """The progress as plain data. Without ``details`` it is small enough for a list of runs."""
        with self._lock:
            state = copy.deepcopy(self._state if details else {k: v for k, v in self._state.items() if k not in _DETAILS})
            snapshot = {**state, "elapsed_s": self._elapsed(), "finished": self._finished is not None, "cancel_requested": self._cancel.is_set(), "events": list(self._events[-events:])}
            if details:
                snapshot.update(stages=self._stage_history(), recovery_log=copy.deepcopy(self._recoveries))
            return snapshot


class RunRegistry:
    """Runs of this process, so the API can report on them and stop them."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._runs: OrderedDict[str, RunControl] = OrderedDict()

    def create(self, run_id: str, url: str = "", workflow_mode: str = "", application_name: str = "") -> RunControl:
        with self._lock:
            existing = self._runs.get(run_id)
            if existing is not None and not existing.is_finished:
                raise RunInProgress(f"Run '{run_id}' is already in progress.")
            control = self._runs[run_id] = RunControl(run_id, url, workflow_mode, application_name)
            self._runs.move_to_end(run_id)
            finished = [k for k, v in self._runs.items() if v.is_finished]
            for key in finished[: max(0, len(finished) - _MAX_FINISHED)]:
                del self._runs[key]
            return control

    def get(self, run_id: str) -> RunControl | None:
        with self._lock:
            return self._runs.get(run_id)

    def in_progress(self, run_id: str) -> RunControl | None:
        """The control of a run that is waiting or running."""
        control = self.get(run_id)
        return None if control is None or control.is_finished else control

    def active(self) -> list[RunControl]:
        with self._lock:
            return [r for r in self._runs.values() if not r.is_finished]


registry = RunRegistry()
