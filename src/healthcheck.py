"""Non-blocking healthchecks.io heartbeat and failure reporting."""

from __future__ import annotations

import os
import queue
import re
import socket
import sys
import threading
import time
from pathlib import Path

import requests

PING_TIMEOUT_SECONDS = 5
FAILURE_COOLDOWN_SECONDS = 600
MAX_FAILURE_SUMMARY_LENGTH = 240
_STOP = object()
_URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)


def load_dotenv(path: str | Path = ".env") -> None:
    """Load simple KEY=VALUE entries without overriding process variables."""
    try:
        lines = Path(path).read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return

    for line in lines:
        entry = line.strip()
        if not entry or entry.startswith("#"):
            continue
        if entry.startswith("export "):
            entry = entry[len("export "):].lstrip()
        key, separator, value = entry.partition("=")
        key = key.strip()
        if not separator or not key or not key.replace("_", "a").isalnum():
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        os.environ.setdefault(key, value)


def _safe_summary(summary: str) -> str:
    clean = _URL_RE.sub("[url]", summary).replace("\r", " ").replace("\n", " ")
    return clean[:MAX_FAILURE_SUMMARY_LENGTH]


class HealthcheckMonitor:
    """Send heartbeat requests on a daemon thread; callers never do I/O."""

    def __init__(
        self,
        *,
        enabled: bool,
        interval_seconds: int = 300,
        ping_url_env: str = "HEALTHCHECKS_PING_URL",
        version: str = "unknown",
        hostname: str | None = None,
        requester=requests,
    ) -> None:
        self.enabled = enabled
        self.interval_seconds = interval_seconds
        self.ping_url_env = ping_url_env
        configured_url = ping_url_env.strip()
        self.ping_url = (
            configured_url if configured_url.startswith("https://")
            else os.environ.get(configured_url, "")
        ).strip().rstrip("/")
        self.version = version
        self.hostname = hostname or socket.gethostname()
        self._requester = requester
        self._failures: queue.Queue[str | object] = queue.Queue(maxsize=1)
        self._last_failure_at = float("-inf")
        self._failure_lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> bool:
        if not self.enabled:
            return False
        if not self.ping_url:
            print(
                f"Healthchecks is enabled, but {self.ping_url_env} is not set.")
            return False
        if not self.ping_url.startswith("https://"):
            print("Healthchecks ping URL must use HTTPS; monitoring disabled.")
            return False
        if self._thread is not None:
            return True

        self._thread = threading.Thread(
            target=self._run,
            name="healthchecks-heartbeat",
            daemon=True,
        )
        self._thread.start()
        return True

    def report_failure(self, summary: str) -> bool:
        """Queue a failure ping, rate-limited to one per ten minutes."""
        if not self.enabled or not self.ping_url:
            return False
        now = time.monotonic()
        with self._failure_lock:
            if now - self._last_failure_at < FAILURE_COOLDOWN_SECONDS:
                return False
            try:
                self._failures.put_nowait(_safe_summary(summary))
            except queue.Full:
                return False
            self._last_failure_at = now
        return True

    def stop(self, timeout: float = 1.0) -> None:
        thread = self._thread
        if thread is None:
            return
        self._stop_event.set()
        try:
            self._failures.put_nowait(_STOP)
        except queue.Full:
            pass
        thread.join(timeout=timeout)
        self._thread = None

    def _run(self) -> None:
        startup_message = (
            f"Photo Video Digital Pi Show {self.version} on {self.hostname}")
        self._send_startup_ping(startup_message)
        next_ping = time.monotonic() + self.interval_seconds
        while not self._stop_event.is_set():
            timeout = max(0.0, next_ping - time.monotonic())
            try:
                failure = self._failures.get(timeout=min(timeout, 0.2))
            except queue.Empty:
                if time.monotonic() < next_ping:
                    continue
                self._send_periodic_ping()
                next_ping = time.monotonic() + self.interval_seconds
                continue
            if failure is _STOP:
                return
            self._send_failure_ping(str(failure))

    def _send_startup_ping(self, message: str) -> None:
        try:
            response = self._requester.post(
                self.ping_url, data=message, timeout=PING_TIMEOUT_SECONDS)
            response.raise_for_status()
        except requests.RequestException as exc:
            print(f"Healthchecks startup ping failed ({type(exc).__name__}).")

    def _send_periodic_ping(self) -> None:
        try:
            response = self._requester.get(
                self.ping_url, timeout=PING_TIMEOUT_SECONDS)
            response.raise_for_status()
        except requests.RequestException as exc:
            print(f"Healthchecks heartbeat failed ({type(exc).__name__}).")

    def _send_failure_ping(self, summary: str) -> None:
        try:
            response = self._requester.post(
                f"{self.ping_url}/fail",
                data=_safe_summary(summary),
                timeout=PING_TIMEOUT_SECONDS,
            )
            response.raise_for_status()
        except requests.RequestException as exc:
            print(f"Healthchecks failure ping failed ({type(exc).__name__}).")


def install_exception_hooks(monitor: HealthcheckMonitor) -> None:
    """Report unhandled main-thread and worker-thread exceptions."""
    previous_sys_hook = sys.excepthook

    def report_uncaught(
        exception_type: type[BaseException],
        exception: BaseException,
        traceback,
    ) -> None:
        monitor.report_failure(
            f"Unhandled {exception_type.__name__}: {exception}")
        previous_sys_hook(exception_type, exception, traceback)

    sys.excepthook = report_uncaught

    previous_thread_hook = threading.excepthook

    def report_thread_uncaught(args: threading.ExceptHookArgs) -> None:
        monitor.report_failure(
            f"Unhandled thread exception {args.exc_type.__name__}: "
            f"{args.exc_value}")
        previous_thread_hook(args)

    threading.excepthook = report_thread_uncaught
