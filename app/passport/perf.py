"""Request-local timings. Only counts and durations leave the store."""

from contextvars import ContextVar
from dataclasses import dataclass
from time import perf_counter


@dataclass
class ReadTiming:
    reads: int = 0
    queries: int = 0
    query_ms: float = 0
    connect_ms: float = 0


read_timing = ContextVar("read_timing", default=None)
TIMED_ROUTES = {"/", "/exec", "/passports"}


def record_query(start):
    if timing := read_timing.get():
        timing.queries += 1
        timing.query_ms += (perf_counter() - start) * 1000
