"""High-resolution monotonic clock shared by worker, monitor and orchestrator.

time.perf_counter() maps to QueryPerformanceCounter on Windows and is readable
from every process on the same boot, so timestamps taken in different
processes are directly comparable.  Plain time.monotonic() on Windows is
tick-quantised (~15.6 ms), which is too coarse for stop-latency measurements.
"""

import time

mono = time.perf_counter
