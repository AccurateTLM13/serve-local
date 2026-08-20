"""
Server-Sent Events broker for serve-local.

Maintains a set of subscriber queues and lets producers publish events
that are fanned out to all connected clients.
"""
from __future__ import annotations

import json
import queue
import threading


class SSEBroker:
    """Thread-safe fan-out SSE broker."""

    _MAX_QUEUE = 64  # drop old events rather than block a subscriber forever

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._clients: set[queue.Queue[str]] = set()

    # ------------------------------------------------------------------ public

    def subscribe(self) -> queue.Queue[str]:
        """Return a queue that will receive formatted SSE payloads."""
        q: queue.Queue[str] = queue.Queue(maxsize=self._MAX_QUEUE)
        with self._lock:
            self._clients.add(q)
        return q

    def unsubscribe(self, q: queue.Queue[str]) -> None:
        with self._lock:
            self._clients.discard(q)

    def publish(self, event_type: str, data: object = None) -> None:
        """Push an event to all connected subscribers (non-blocking)."""
        payload = f"event: {event_type}\ndata: {json.dumps(data or {})}\n\n"
        with self._lock:
            stale: list[queue.Queue[str]] = []
            for q in self._clients:
                try:
                    q.put_nowait(payload)
                except queue.Full:
                    stale.append(q)
            for q in stale:
                self._clients.discard(q)

    def subscriber_count(self) -> int:
        with self._lock:
            return len(self._clients)


# Module-level singleton shared by the handler and process_manager.
broker = SSEBroker()
