"""Optional machine-local indexing admission policy (Windows)."""
from __future__ import annotations

import ctypes
from ctypes import wintypes
from dataclasses import dataclass
from datetime import datetime, UTC
import json
import logging
import os
from pathlib import Path

logger = logging.getLogger("server_runtime")
MIB = 1024 * 1024


@dataclass(frozen=True)
class IndexMemoryPolicy:
    pause_automatic: bool = False
    minimum_available_mib: int = 0
    minimum_commit_headroom_mib: int = 0


class IndexDeferred(RuntimeError):
    """Indexing was not started; existing index is retained."""


def policy_path(config) -> Path | None:
    path = getattr(config, "managed_repositories_path", "")
    return Path(path).with_name("index-memory-policy.json") if path else None


def load_policy(config) -> IndexMemoryPolicy:
    path = policy_path(config)
    if path is None:
        return IndexMemoryPolicy()
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return IndexMemoryPolicy()
    except (OSError, ValueError) as exc:
        raise IndexDeferred(f"Cannot read index memory policy: {exc}") from exc
    if not isinstance(data, dict) or set(data) - set(IndexMemoryPolicy.__dataclass_fields__):
        raise IndexDeferred("Invalid index memory policy fields")
    policy = IndexMemoryPolicy(**data)
    if type(policy.pause_automatic) is not bool or any(
        type(v) is not int or not 0 <= v <= 1048576
        for v in (policy.minimum_available_mib, policy.minimum_commit_headroom_mib)
    ):
        raise IndexDeferred("Invalid index memory policy values")
    return policy


class _MemoryStatus(ctypes.Structure):
    _fields_ = [("dwLength", wintypes.DWORD), ("dwMemoryLoad", wintypes.DWORD)] + [
        (name, ctypes.c_ulonglong) for name in (
            "ullTotalPhys", "ullAvailPhys", "ullTotalPageFile", "ullAvailPageFile",
            "ullTotalVirtual", "ullAvailVirtual", "ullAvailExtendedVirtual"
        )
    ]


def memory_headroom() -> tuple[int, int]:
    if os.name != "nt":
        raise IndexDeferred("Windows memory status unavailable")
    status = _MemoryStatus()
    status.dwLength = ctypes.sizeof(status)
    query = ctypes.WinDLL("kernel32", use_last_error=True).GlobalMemoryStatusEx
    query.argtypes = [ctypes.POINTER(_MemoryStatus)]
    query.restype = wintypes.BOOL
    if not query(ctypes.byref(status)):
        raise IndexDeferred(f"Memory status unavailable (WinError {ctypes.get_last_error()})")
    # AvailPageFile is the smaller of system and process commit headroom.
    return status.ullAvailPhys // MIB, status.ullAvailPageFile // MIB


def check_admission(config, reason: str) -> dict:
    policy = load_policy(config)
    if policy.pause_automatic and reason in {"watch", "startup"}:
        raise IndexDeferred("Automatic indexing paused by machine-local policy")
    if not (policy.minimum_available_mib or policy.minimum_commit_headroom_mib):
        return {}
    available, commit = memory_headroom()
    metrics = {"availableMiB": available, "commitHeadroomMiB": commit}
    if available < policy.minimum_available_mib or commit < policy.minimum_commit_headroom_mib:
        severity = "critical" if min(available, commit) < 2048 else "low"
        raise IndexDeferred(
            f"Index deferred ({severity} memory pressure): available={available} MiB "
            f"(minimum {policy.minimum_available_mib}), commit headroom={commit} MiB "
            f"(minimum {policy.minimum_commit_headroom_mib}). Existing index retained."
        )
    return metrics


def index_event(config, repo: str, reason: str, event: str, **detail) -> None:
    # Only configured machines get a separate event stream. Never log source or tool arguments.
    path = policy_path(config)
    if path is None or not path.exists():
        return
    now = datetime.now(UTC)
    folder = Path(os.getenv("MCP_LOG_DIR", str(Path(__file__).resolve().parents[2] / "logs"))) / "memory-monitor"
    try:
        folder.mkdir(parents=True, exist_ok=True)
        target = folder / f"index-events-{now:%Y%m%d}.jsonl"
        if target.exists() and target.stat().st_size >= 4 * MIB:
            logger.warning("Index event log reached daily limit: %s", target)
            return
        with target.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps({"utc": now.isoformat(), "repo": repo, "reason": reason,
                                     "event": event, **detail}, ensure_ascii=False) + "\n")
    except OSError:
        logger.warning("Unable to record index event", exc_info=True)
