from __future__ import annotations

import secrets
import threading
import time

_LOCK = threading.Lock()
_LAST_MS = 0
_SEQUENCE = 0


def new_id() -> str:
    """Return an opaque 32-char id whose text order follows creation order.

    Server-generated ids keep "order by created time, then id" stable even for
    rows created inside the same transaction.
    """
    global _LAST_MS, _SEQUENCE
    with _LOCK:
        now_ms = int(time.time() * 1000)
        if now_ms <= _LAST_MS:
            now_ms = _LAST_MS
            _SEQUENCE += 1
        else:
            _SEQUENCE = 0
        _LAST_MS = now_ms
        return f"{now_ms:012x}{_SEQUENCE & 0xFFFF:04x}{secrets.token_hex(5)}"
