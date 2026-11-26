"""Independent loopback watchdog for a single distributed node."""
from __future__ import annotations

import argparse
from dataclasses import dataclass
import http.client
import json
import logging
import math
import os
from pathlib import Path
import socket
import sys
import time

from . import PROTOCOL_VERSION
from .models import validate_device_id
from .roles import is_loopback

LOG = logging.getLogger("node-watchdog")


@dataclass(frozen=True)
class Policy:
    interval: float = 15
    timeout: float = 5
    failures: int = 3
    startup_grace: float = 90
    restart_delay: float = 5
    max_start_failures: int = 3

    def __post_init__(self):
        for value in (self.interval, self.timeout, self.startup_grace, self.restart_delay):
            if not math.isfinite(value) or value <= 0:
                raise ValueError("Watchdog durations must be positive and finite")
        if self.failures < 1 or self.max_start_failures < 1:
            raise ValueError("Watchdog failure limits must be positive")


def probe(host: str, port: int, device_id: str, timeout: float) -> tuple[bool, str]:
    # Direct HTTP: no system proxy, redirects, or forwarded OAuth credentials.
    connection = http.client.HTTPConnection(host, port, timeout=timeout)
    try:
        connection.request("GET", "/__node_health", headers={"Connection": "close"})
        response = connection.getresponse()
        if response.status != 200:
            return False, f"HTTP {response.status}"
        payload = json.loads(response.read(65537))
        if not isinstance(payload, dict) or (
            payload.get("device_id"), payload.get("role"), payload.get("protocol_version")
        ) != (device_id, "node", PROTOCOL_VERSION):
            return False, "identity mismatch"
        return True, "healthy"
    except (OSError, http.client.HTTPException, ValueError) as exc:
        return False, type(exc).__name__
    finally:
        connection.close()


def monitor(child, check, policy: Policy, *, clock=time.monotonic) -> tuple[str, bool]:
    started = clock()
    seen_healthy = False
    failures = 0
    while True:
        exit_code = child.wait(0)
        if exit_code is not None:
            return f"child exited ({exit_code})", seen_healthy
        tick = clock()
        healthy, reason = check()
        if healthy:
            if not seen_healthy or failures:
                LOG.info("node healthy pid=%s", child.pid)
            seen_healthy = True
            failures = 0
        elif seen_healthy or clock() - started >= policy.startup_grace:
            failures += 1
            LOG.warning("failed probe %s/%s pid=%s reason=%s",
                        failures, policy.failures, child.pid, reason)
            if failures >= policy.failures:
                return "health failure threshold", seen_healthy
        delay = max(0, policy.interval - (clock() - tick))
        exit_code = child.wait(delay)
        if exit_code is not None:
            return f"child exited ({exit_code})", seen_healthy


def supervise(spawn, check, policy: Policy, *, before_start=lambda: None,
              sleep=time.sleep) -> int:
    startup_failures = 0
    while True:
        before_start()
        child = spawn()
        try:
            LOG.info("started owned node pid=%s", child.pid)
            reason, healthy = monitor(child, check, policy)
            LOG.warning("restarting pid=%s reason=%s process_accounting=%s",
                        child.pid, reason, child.snapshot())
        finally:
            child.close()
        startup_failures = 0 if healthy else startup_failures + 1
        if startup_failures >= policy.max_start_failures:
            LOG.error("startup failure limit reached; leaving recovery to launcher")
            return 1
        sleep(policy.restart_delay)


def ensure_no_listener(host: str, port: int) -> None:
    # Refuse to supervise an already-running, unowned node.
    try:
        with socket.create_connection((host, port), timeout=3):
            raise RuntimeError("Node port already has a listener; refusing duplicate launch")
    except ConnectionRefusedError:
        return


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--log-path", type=Path, required=True)
    parser.add_argument("--trace-path", type=Path, required=True)
    args = parser.parse_args()
    device_id = validate_device_id(os.environ.get("MCP_DEVICE_ID", ""))
    if os.getenv("MCP_ROLE") != "node" or not is_loopback(args.host):
        parser.error("Watchdog requires node role and a loopback host")
    if not 1 <= args.port <= 65535:
        parser.error("Invalid node port")
    try:
        policy = Policy(
            interval=float(os.getenv("MCP_NODE_WATCHDOG_INTERVAL_SECONDS", "15")),
            timeout=float(os.getenv("MCP_NODE_WATCHDOG_TIMEOUT_SECONDS", "5")),
            failures=int(os.getenv("MCP_NODE_WATCHDOG_FAILURES", "3")),
            startup_grace=float(os.getenv("MCP_NODE_WATCHDOG_STARTUP_GRACE_SECONDS", "90")),
            restart_delay=float(os.getenv("MCP_NODE_WATCHDOG_RESTART_DELAY_SECONDS", "5")),
        )
    except ValueError as exc:
        parser.error(str(exc))
    logging.basicConfig(filename=args.log_path, encoding="utf-8", level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s")
    os.environ["MCP_NODE_WATCHDOG_TRACE_PATH"] = str(args.trace_path.resolve())
    from .windows_child import WindowsChild

    root = Path(__file__).resolve().parent.parent
    command = [sys.executable, "-X", "faulthandler", str(root / "server.py"),
               "--transport", "streamable-http", "--host", args.host, "--port", str(args.port)]
    LOG.info("watchdog started device=%s port=%s policy=%s", device_id, args.port, policy)
    try:
        return supervise(
            lambda: WindowsChild(command, str(root)),
            lambda: probe(args.host, args.port, device_id, policy.timeout),
            policy, before_start=lambda: ensure_no_listener(args.host, args.port),
        )
    except KeyboardInterrupt:
        LOG.info("watchdog stopped by operator")
        return 0
    except Exception:
        LOG.exception("watchdog failed")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
