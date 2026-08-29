"""Resource manager — MVP uses a simple serial queue."""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, TypeVar
from uuid import uuid4

T = TypeVar("T")


class Priority(int, Enum):
    LOW = 0
    NORMAL = 1
    HIGH = 2


@dataclass(order=True)
class QueueItem:
    priority: int
    seq: int
    job_id: str = field(compare=False)
    fn: Callable[[], Any] = field(compare=False)
    cancelled: bool = field(default=False, compare=False)


class SerialQueue:
    """Single-worker serial queue with cancel by job id."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._cv = threading.Condition(self._lock)
        self._items: list[QueueItem] = []
        self._seq = 0
        self._current_id: str | None = None
        self._stop = False
        self._worker = threading.Thread(target=self._run, name="bolt-queue", daemon=True)
        self._worker.start()

    def submit(
        self, fn: Callable[[], T], *, priority: Priority = Priority.NORMAL
    ) -> tuple[str, threading.Event, list[Any]]:
        """Submit work; returns (job_id, done_event, result_box)."""
        done = threading.Event()
        box: list[Any] = []
        job_id = str(uuid4())[:8]

        def wrapper() -> None:
            try:
                box.append(("ok", fn()))
            except Exception as exc:  # noqa: BLE001 — surface to caller
                box.append(("err", exc))
            finally:
                done.set()

        with self._cv:
            self._seq += 1
            # Higher priority first: store negated for heap-like sort
            item = QueueItem(
                priority=-int(priority),
                seq=self._seq,
                job_id=job_id,
                fn=wrapper,
            )
            self._items.append(item)
            self._items.sort()
            self._cv.notify()
        return job_id, done, box

    def run(self, fn: Callable[[], T], *, priority: Priority = Priority.NORMAL) -> T:
        """Submit and wait for result."""
        _job_id, done, box = self.submit(fn, priority=priority)
        done.wait()
        kind, payload = box[0]
        if kind == "err":
            raise payload
        return payload

    def cancel(self, job_id: str) -> bool:
        with self._cv:
            for item in self._items:
                if item.job_id == job_id:
                    item.cancelled = True
                    return True
            return False

    def shutdown(self) -> None:
        with self._cv:
            self._stop = True
            self._cv.notify_all()
        self._worker.join(timeout=2.0)

    def _run(self) -> None:
        while True:
            with self._cv:
                while not self._items and not self._stop:
                    self._cv.wait()
                if self._stop and not self._items:
                    return
                item = self._items.pop(0)
                if item.cancelled:
                    continue
                self._current_id = item.job_id
            try:
                item.fn()
            finally:
                with self._cv:
                    self._current_id = None
