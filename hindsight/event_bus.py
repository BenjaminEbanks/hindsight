"""The coordinator's one open stream to the plugin (step 16).

Three kinds of event: run_started, design_ready and run_ended (with nothing). Plus
answer, when a question put to a design's final worker comes back. Each subscriber
gets its own queue. A design_ready a subscriber missed is not lost: the stream starts by
replaying every delivery not yet marked sent.
"""

from __future__ import annotations

import itertools
import queue
import threading
import time
from typing import Iterator, Optional

KINDS = ("run_started", "design_ready", "run_ended", "answer")


class EventBus:
    def __init__(self, max_queue: int = 1000):
        self._lock = threading.Lock()
        self._subscribers: list[queue.Queue] = []
        self._ids = itertools.count(1)
        self._max = max_queue
        self.published: list[dict] = []  # for tests and the trace; bounded below

    def publish(self, kind: str, session_id: str, **fields) -> dict:
        if kind not in KINDS:
            raise ValueError(f"unknown event kind {kind!r}")
        event = {"id": next(self._ids), "type": kind, "session_id": session_id,
                 "ts": time.time(), **fields}
        with self._lock:
            self.published.append(event)
            del self.published[:-200]
            for q in list(self._subscribers):
                try:
                    q.put_nowait(event)
                except queue.Full:  # a stuck subscriber loses events, never blocks us
                    pass
        return event

    def subscribe(self) -> queue.Queue:
        q: queue.Queue = queue.Queue(maxsize=self._max)
        with self._lock:
            self._subscribers.append(q)
        return q

    def unsubscribe(self, q: queue.Queue) -> None:
        with self._lock:
            if q in self._subscribers:
                self._subscribers.remove(q)

    def listen(self, q: queue.Queue, keepalive: float = 15.0,
               stop: Optional[threading.Event] = None) -> Iterator[Optional[dict]]:
        """Events as they come; None every `keepalive` seconds so the caller can
        write a comment line and notice a closed connection."""
        while stop is None or not stop.is_set():
            try:
                yield q.get(timeout=keepalive)
            except queue.Empty:
                yield None
