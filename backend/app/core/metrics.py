"""Lightweight, low-cardinality Prometheus text exposition for internal observability (ADR-012, M4.3)."""

from __future__ import annotations

import os
import threading
import time
from collections import defaultdict
from dataclasses import dataclass, field


def _escape_label(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def _get_process_rss_bytes() -> int:
    """Best-effort current process resident memory in bytes (Linux/Windows safe, zero extra deps)."""
    try:
        if os.name == "nt":
            import ctypes

            class PROCESS_MEMORY_COUNTERS(ctypes.Structure):
                _fields_ = [
                    ("cb", ctypes.c_ulong),
                    ("PageFaultCount", ctypes.c_ulong),
                    ("PeakWorkingSetSize", ctypes.c_size_t),
                    ("WorkingSetSize", ctypes.c_size_t),
                    ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                    ("PagefileUsage", ctypes.c_size_t),
                    ("PeakPagefileUsage", ctypes.c_size_t),
                ]

            pmc = PROCESS_MEMORY_COUNTERS()
            pmc.cb = ctypes.sizeof(PROCESS_MEMORY_COUNTERS)
            handle = ctypes.windll.kernel32.GetCurrentProcess()
            if ctypes.windll.psapi.GetProcessMemoryInfo(handle, ctypes.byref(pmc), pmc.cb):
                return int(pmc.WorkingSetSize)
        else:
            with open("/proc/self/statm", encoding="utf-8") as fh:
                parts = fh.read().split()
                if len(parts) >= 2:
                    return int(parts[1]) * os.sysconf("SC_PAGE_SIZE")
    except Exception:  # noqa: BLE001
        return 0
    return 0


@dataclass
class MetricsRegistry:
    """Thread-safe low-cardinality in-process metrics store (bounded route-template labels only)."""

    _lock: threading.Lock = field(default_factory=threading.Lock)
    _req_counts: dict[tuple[str, str, str], int] = field(default_factory=lambda: defaultdict(int))
    _req_duration_sum: dict[tuple[str, str], float] = field(default_factory=lambda: defaultdict(float))
    _req_duration_count: dict[tuple[str, str], int] = field(default_factory=lambda: defaultdict(int))
    _started_at: float = field(default_factory=time.time)

    def observe_http(self, *, method: str, route_template: str, status_code: int, duration_s: float) -> None:
        m = method.upper()
        # Restrict cardinality: only record matched FastAPI route templates or 'unmatched'
        rt = route_template if route_template.startswith("/") else "/unmatched"
        status_class = f"{status_code // 100}xx"
        with self._lock:
            self._req_counts[(m, rt, status_class)] += 1
            self._req_duration_sum[(m, rt)] += max(0.0, duration_s)
            self._req_duration_count[(m, rt)] += 1

    def render_prometheus(self, *, ready: bool = True) -> str:
        lines: list[str] = [
            "# HELP sp_process_uptime_seconds Process uptime in seconds.",
            "# TYPE sp_process_uptime_seconds gauge",
            f"sp_process_uptime_seconds {max(0.0, time.time() - self._started_at):.3f}",
            "# HELP sp_process_resident_memory_bytes Process resident set size in bytes.",
            "# TYPE sp_process_resident_memory_bytes gauge",
            f"sp_process_resident_memory_bytes {_get_process_rss_bytes()}",
            "# HELP sp_ready_state Cached readiness probe state (1=ready, 0=not ready).",
            "# TYPE sp_ready_state gauge",
            f"sp_ready_state {1 if ready else 0}",
            "# HELP sp_http_requests_total Total HTTP requests by method, route template, and status class.",
            "# TYPE sp_http_requests_total counter",
        ]
        with self._lock:
            for (m, rt, sc), cnt in sorted(self._req_counts.items()):
                lines.append(
                    f'sp_http_requests_total{{method="{_escape_label(m)}",'
                    f'route="{_escape_label(rt)}",status_class="{_escape_label(sc)}"}} {cnt}'
                )
            lines.append("# HELP sp_http_request_duration_seconds_sum Total HTTP request duration in seconds.")
            lines.append("# TYPE sp_http_request_duration_seconds_sum counter")
            for (m, rt), dur in sorted(self._req_duration_sum.items()):
                lines.append(
                    f'sp_http_request_duration_seconds_sum{{method="{_escape_label(m)}",'
                    f'route="{_escape_label(rt)}"}} {dur:.6f}'
                )
            lines.append("# HELP sp_http_request_duration_seconds_count Count of observed HTTP requests.")
            lines.append("# TYPE sp_http_request_duration_seconds_count counter")
            for (m, rt), cnt in sorted(self._req_duration_count.items()):
                lines.append(
                    f'sp_http_request_duration_seconds_count{{method="{_escape_label(m)}",'
                    f'route="{_escape_label(rt)}"}} {cnt}'
                )
        return "\n".join(lines) + "\n"


def is_internal_metrics_client(client_host: str | None, forwarded_for: str | None) -> bool:
    """Reject proxied/public scrapes fail-closed; allow only direct loopback or RFC1918 private network."""
    if forwarded_for:
        return False
    if not client_host:
        return False
    host = client_host.strip().lower()
    if host in ("127.0.0.1", "::1", "localhost", "testclient"):
        return True
    try:
        import ipaddress

        ip = ipaddress.ip_address(host)
        return ip.is_loopback or ip.is_private
    except ValueError:
        return False
