import os
import secrets
import threading
import time
from uuid import UUID

_lock = threading.Lock()
_last_ms = -1
_last_random = 0


def new_uuid7() -> UUID:
    """Generate a process-monotonic RFC 9562 UUIDv7."""
    global _last_ms, _last_random
    with _lock:
        timestamp = time.time_ns() // 1_000_000
        if timestamp > _last_ms:
            _last_ms = timestamp
            _last_random = int.from_bytes(os.urandom(10), "big") & ((1 << 74) - 1)
        else:
            _last_random += 1
            if _last_random >= 1 << 74:
                _last_ms += 1
                _last_random = 0
        value = (_last_ms << 80) | (7 << 76) | ((_last_random >> 62) << 64)
        value |= (2 << 62) | (_last_random & ((1 << 62) - 1))
        return UUID(int=value)


def new_object_id() -> str:
    return secrets.token_hex(16)
