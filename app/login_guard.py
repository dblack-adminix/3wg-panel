"""Bound concurrent and failed logins in the single-worker panel."""
import threading
import time
from collections import OrderedDict

from fastapi import HTTPException


_lock = threading.Lock()
_attempts = OrderedDict()


def reserve(request):
    # Only the ASGI server may interpret forwarded addresses.
    host = request.client.host if request.client else "unknown"
    with _lock:
        now = time.monotonic()
        recent = [t for t in _attempts.get(host, ()) if now - t < 60]
        if len(recent) >= 10:
            raise HTTPException(429, "Слишком много попыток входа", headers={"Retry-After": "60"})
        _attempts[host] = recent + [now]
        _attempts.move_to_end(host)
        if len(_attempts) > 4096:
            _attempts.popitem(last=False)
        return host, now


def success(ticket):
    host, timestamp = ticket
    with _lock:
        attempts = _attempts.get(host, [])
        if timestamp in attempts:
            attempts.remove(timestamp)
        if not attempts:
            _attempts.pop(host, None)
