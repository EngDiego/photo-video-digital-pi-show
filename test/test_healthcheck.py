"""Healthcheck tests use mocked HTTP requests only."""

import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import requests

from healthcheck import HealthcheckMonitor, load_dotenv


class TestLoadDotenv(unittest.TestCase):
    def test_loads_values_without_overriding_process_environment(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            env_file = Path(temp_dir, ".env")
            env_file.write_text(
                "# private settings\n"
                "HEALTHCHECKS_PING_URL='https://example.invalid/check'\n"
                "export EXTRA_SETTING=value\n",
                encoding="utf-8",
            )
            with patch.dict(
                os.environ, {"EXTRA_SETTING": "existing"}, clear=True
            ):
                load_dotenv(env_file)

                self.assertEqual(
                    os.environ["HEALTHCHECKS_PING_URL"],
                    "https://example.invalid/check",
                )
                self.assertEqual(os.environ["EXTRA_SETTING"], "existing")


class TestHealthcheckMonitor(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(
            os.environ,
            {"HEALTHCHECKS_PING_URL": "https://example.invalid/check"},
            clear=True,
        )
        self.env.start()
        self.addCleanup(self.env.stop)

    @staticmethod
    def _wait(event):
        if not event.wait(1):
            raise AssertionError("Healthcheck worker did not issue the request")

    def test_startup_ping_includes_version_and_hostname(self):
        posted = threading.Event()
        requester = Mock()
        requester.post.side_effect = lambda *args, **kwargs: (
            posted.set() or Mock())
        monitor = HealthcheckMonitor(
            enabled=True,
            interval_seconds=300,
            version="1.2.3",
            hostname="pi-test",
            requester=requester,
        )
        self.addCleanup(monitor.stop)

        self.assertTrue(monitor.start())
        self._wait(posted)

        requester.post.assert_called_once_with(
            "https://example.invalid/check",
            data="Photo Video Digital Pi Show 1.2.3 on pi-test",
            timeout=5,
        )

    def test_uses_https_url_configured_directly(self):
        posted = threading.Event()
        requester = Mock()
        requester.post.side_effect = lambda *args, **kwargs: (
            posted.set() or Mock())
        monitor = HealthcheckMonitor(
            enabled=True,
            ping_url_env="https://configured.example/check",
            hostname="pi-test",
            requester=requester,
        )
        self.addCleanup(monitor.stop)

        self.assertTrue(monitor.start())
        self._wait(posted)

        requester.post.assert_called_once_with(
            "https://configured.example/check",
            data="Photo Video Digital Pi Show unknown on pi-test",
            timeout=5,
        )

    def test_periodic_heartbeat_uses_get(self):
        startup_posted = threading.Event()
        heartbeat_sent = threading.Event()
        requester = Mock()
        requester.post.side_effect = lambda *args, **kwargs: (
            startup_posted.set() or Mock())
        requester.get.side_effect = lambda *args, **kwargs: (
            heartbeat_sent.set() or Mock())
        monitor = HealthcheckMonitor(
            enabled=True,
            interval_seconds=0.01,
            requester=requester,
        )
        self.addCleanup(monitor.stop)

        monitor.start()
        self._wait(startup_posted)
        self._wait(heartbeat_sent)

        requester.get.assert_called_once_with(
            "https://example.invalid/check", timeout=5)

    def test_failure_is_posted_once_and_rate_limited(self):
        startup_posted = threading.Event()
        failure_posted = threading.Event()
        requester = Mock()

        def post(url, **kwargs):
            if url.endswith("/fail"):
                failure_posted.set()
            else:
                startup_posted.set()
            return Mock()

        requester.post.side_effect = post
        monitor = HealthcheckMonitor(
            enabled=True,
            interval_seconds=300,
            requester=requester,
        )
        self.addCleanup(monitor.stop)
        monitor.start()
        self._wait(startup_posted)

        self.assertTrue(
            monitor.report_failure(
                "Album load failed at https://private.invalid/token"))
        self._wait(failure_posted)
        self.assertFalse(monitor.report_failure("another failure"))

        failure_call = next(
            call for call in requester.post.call_args_list
            if call.args[0].endswith("/fail"))
        self.assertEqual(failure_call.args[0],
                         "https://example.invalid/check/fail")
        self.assertIn("[url]", failure_call.kwargs["data"])
        self.assertNotIn("private.invalid", failure_call.kwargs["data"])

    def test_network_failure_does_not_escape_worker(self):
        posted = threading.Event()
        requester = Mock()

        def fail(*_args, **_kwargs):
            posted.set()
            raise requests.ConnectionError("network unavailable")

        requester.post.side_effect = fail
        monitor = HealthcheckMonitor(
            enabled=True,
            interval_seconds=300,
            requester=requester,
        )
        self.addCleanup(monitor.stop)

        with patch("builtins.print") as log:
            monitor.start()
            self._wait(posted)
            time.sleep(0.01)

        self.assertIsNotNone(monitor._thread)
        log.assert_called()

    def test_disabled_monitor_does_not_start_worker(self):
        monitor = HealthcheckMonitor(enabled=False)

        self.assertFalse(monitor.start())
        self.assertIsNone(monitor._thread)
