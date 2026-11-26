from __future__ import annotations

import asyncio
import json
from typing import Any

HEARTBEAT = ": keep-alive\n\n"


def encode_frame(event_type: str, payload: dict[str, Any]) -> str:
    """One SSE frame. The event name equals the JSON `type`; the blank line is the delimiter."""
    data = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    return f"event: {event_type}\ndata: {data}\n\n"


class EventChannel:
    """Bounded one-subscriber channel from the background turn to one SSE response.

    `publish` never blocks: a slow or gone subscriber is dropped (the stream is
    closed) so that a browser cannot hold back the CLI reader.
    """

    def __init__(self, max_events: int, max_bytes: int) -> None:
        self._queue: asyncio.Queue[tuple[str, int]] = asyncio.Queue(maxsize=max_events)
        self._max_bytes = max_bytes
        self._queued_bytes = 0
        self.sequence = 0
        self.subscribed = False
        self.closed = False
        self.overflowed = False
        self.published = 0
        self.delivered = 0

    @property
    def _drained(self) -> bool:
        return self.closed and self._queue.empty()

    def publish(self, event_type: str, data: dict[str, Any], base: dict[str, Any]) -> bool:
        """Queue one event. Return False when there is no subscriber left."""
        if self.closed:
            return False
        self.sequence += 1
        payload = {**base, "sequence": self.sequence, "type": event_type, "data": data}
        frame = encode_frame(event_type, payload)
        size = len(frame.encode("utf-8"))
        if self._queue.full() or self._queued_bytes + size > self._max_bytes:
            # Too slow: stop queuing, but let the reader receive what is already
            # queued before the stream ends.
            self.overflowed = True
            self.closed = True
            return False
        self._queue.put_nowait((frame, size))
        self._queued_bytes += size
        self.published += 1
        return True

    def finish(self) -> None:
        """End the stream after everything queued so far."""
        self.closed = True

    async def stream(self, heartbeat_seconds: float):
        """Yield SSE text. Only this coroutine reads from the channel."""
        self.subscribed = True
        try:
            while not self._drained:
                try:
                    frame, size = await asyncio.wait_for(
                        self._queue.get(), timeout=heartbeat_seconds
                    )
                except TimeoutError:
                    if self._drained:
                        break
                    yield HEARTBEAT
                    continue
                self._queued_bytes -= size
                self.delivered += 1
                yield frame
        finally:
            # Disconnecting only unsubscribes the display; the turn keeps running.
            self.closed = True
            self.subscribed = False
