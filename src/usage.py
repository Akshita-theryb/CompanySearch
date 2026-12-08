"""Usage counters (Serper credits, Tavily calls, Tavily fallbacks) for run tracking.

The tools call record(); whoever is tracking a run subscribes with listen().
Thread-safe; with no listener record() does nothing.
"""

import threading
from typing import Callable

_lock = threading.Lock()
_listeners: list[Callable[[str, float], None]] = []


def record(kind: str, amount: float = 1) -> None:
    with _lock:
        listeners = list(_listeners)
    for fn in listeners:
        try:
            fn(kind, amount)
        except Exception:  # noqa: BLE001 - tracking must never break a tool
            pass


def listen(fn: Callable[[str, float], None]) -> Callable[[], None]:
    """Subscribe; returns a function that unsubscribes."""
    with _lock:
        _listeners.append(fn)

    def stop():
        with _lock:
            if fn in _listeners:
                _listeners.remove(fn)
    return stop
