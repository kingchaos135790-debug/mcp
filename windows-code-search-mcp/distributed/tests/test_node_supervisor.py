from __future__ import annotations

import os
from pathlib import Path
import socket
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from distributed.node_supervisor import Policy, ensure_no_listener, monitor, probe, supervise


class FakeChild:
    pid = 123

    def __init__(self, clock):
        self.clock = clock
        self.closed = False

    def wait(self, timeout):
        self.clock[0] += timeout
        return None

    def snapshot(self):
        return {"ActiveProcesses": 1}

    def close(self):
        self.closed = True


class WatchdogPolicyTests(unittest.TestCase):
    def test_success_resets_failures_and_startup_grace(self):
        clock = [0]
        child = FakeChild(clock)
        checks = iter([False, False, True, False, True, False, False])
        policy = Policy(interval=1, timeout=.1, failures=2, startup_grace=4)
        reason, healthy = monitor(child, lambda: (next(checks), "test"),
                                  policy, clock=lambda: clock[0])
        self.assertEqual(reason, "health failure threshold")
        self.assertTrue(healthy)
        self.assertEqual(clock[0], 6)

    def test_persistent_startup_failures_exit_after_limit(self):
        children = []

        def spawn():
            child = FakeChild([0])
            children.append(child)
            return child

        with patch("distributed.node_supervisor.monitor", return_value=("startup timeout", False)):
            result = supervise(spawn, lambda: (False, "timeout"), Policy(),
                               sleep=lambda _: None)
        self.assertEqual(result, 1)
        self.assertEqual(len(children), 3)
        self.assertTrue(all(child.closed for child in children))

    def test_startup_grace_expires_before_counting(self):
        clock = [0]
        child = FakeChild(clock)
        reason, healthy = monitor(child, lambda: (False, "timeout"),
                                  Policy(interval=1, timeout=.1, failures=2, startup_grace=3),
                                  clock=lambda: clock[0])
        self.assertEqual(reason, "health failure threshold")
        self.assertFalse(healthy)
        self.assertEqual(clock[0], 4)

    def test_refuses_an_existing_listener(self):
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            with self.assertRaisesRegex(RuntimeError, "already has a listener"):
                ensure_no_listener("127.0.0.1", listener.getsockname()[1])

    def test_policy_rejects_invalid_values(self):
        for values in ({"interval": 0}, {"timeout": float("nan")}, {"failures": 0}):
            with self.assertRaises(ValueError):
                Policy(**values)


@unittest.skipUnless(os.name == "nt", "Windows process jobs")
class WindowsRecoveryTests(unittest.TestCase):
    def test_hung_http_node_is_replaced_and_port_released(self):
        from distributed.windows_child import WindowsChild
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
        children = []
        script = """
from http.server import HTTPServer, BaseHTTPRequestHandler
import sys, time
class Handler(BaseHTTPRequestHandler):
    count = 0
    def do_GET(self):
        Handler.count += 1
        if sys.argv[2] == "hang" and Handler.count > 1:
            time.sleep(300)
        body = b'{"device_id":"test_node","role":"node","protocol_version":1}'
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
    def log_message(self, *args):
        pass
HTTPServer(("127.0.0.1", int(sys.argv[1])), Handler).serve_forever()
"""
        policy = Policy(interval=.15, timeout=.1, failures=2, startup_grace=5, restart_delay=.15)
        deadline = time.monotonic() + 15

        def spawn():
            mode = "hang" if not children else "healthy"
            child = WindowsChild([sys.executable, "-c", script, str(port), mode], os.getcwd())
            children.append(child.pid)
            return child

        def check():
            if time.monotonic() > deadline:
                self.fail("Node did not recover")
            result = probe("127.0.0.1", port, "test_node", policy.timeout)
            if len(children) == 2 and result[0]:
                # Stop the test supervisor after the replacement has responded.
                raise KeyboardInterrupt
            return result

        with self.assertRaises(KeyboardInterrupt):
            supervise(spawn, check, policy,
                      before_start=lambda: ensure_no_listener("127.0.0.1", port))
        self.assertEqual(len(set(children)), 2)
        # Windows can briefly complete TCP handshakes from the old backlog
        # even after all processes in the job have terminated.
        deadline = time.monotonic() + 5
        while True:
            try:
                ensure_no_listener("127.0.0.1", port)
                break
            except RuntimeError:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(.1)

    def test_job_cleanup_kills_descendant(self):
        from distributed.windows_child import WindowsChild
        import win32api
        import win32con
        import win32event
        with tempfile.TemporaryDirectory() as folder:
            marker = Path(folder) / "pid"
            script = ("import subprocess,sys,time,pathlib; "
                      "p=subprocess.Popen([sys.executable,'-c','import time; time.sleep(300)']); "
                      "pathlib.Path(sys.argv[1]).write_text(str(p.pid)); time.sleep(300)")
            child = WindowsChild([sys.executable, "-c", script, str(marker)], os.getcwd())
            handle = None
            try:
                deadline = time.monotonic() + 5
                while not marker.exists() and time.monotonic() < deadline:
                    time.sleep(.05)
                handle = win32api.OpenProcess(win32con.SYNCHRONIZE, False,
                                              int(marker.read_text()))
                self.assertGreaterEqual(child.snapshot()["ActiveProcesses"], 2)
            finally:
                child.close()
            try:
                self.assertEqual(win32event.WaitForSingleObject(handle, 5000),
                                 win32event.WAIT_OBJECT_0)
            finally:
                if handle is not None:
                    handle.Close()


if __name__ == "__main__":
    unittest.main()
