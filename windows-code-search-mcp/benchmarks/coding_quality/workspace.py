"""Reproducible source snapshots and change checks, without touching live code."""
from __future__ import annotations

import difflib
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import tarfile
import tempfile
from contextlib import contextmanager

from cases import BASE_REVISION, Task

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
PREFIX = "windows-code-search-mcp/"
GIT = shutil.which("git")
REGRESSIONS = ("test_search_selection.py", "test_context_collection.py",
               "test_extensions_refactor.py", "test_session_context_middleware.py")
SKIP_DIRS = {".git", "__pycache__", ".pytest_cache"}


def git(*args: str, cwd: Path = REPO) -> bytes:
    if not GIT:
        raise RuntimeError("git is required")
    try:
        return subprocess.run([GIT, *args], cwd=cwd, check=True, capture_output=True, timeout=60).stdout
    except subprocess.CalledProcessError as exc:
        detail = (exc.stderr or b"").decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"Git {' '.join(args)} failed ({exc.returncode}): {detail}") from exc


def pinned_commit() -> str:
    return git("rev-parse", f"{BASE_REVISION}^{{commit}}").decode().strip()


def outside_repo(path: Path) -> Path:
    path = path.resolve()
    if path.is_relative_to(REPO) or REPO.is_relative_to(path):
        raise ValueError("Choose a benchmark directory outside the production repository")
    return path


@contextmanager
def pinned_source():
    """Only archive known tracked Python sources and selected documentation/tests."""
    revision = pinned_commit()
    paths = git("ls-tree", "-r", "--name-only", revision, "--", PREFIX).decode().splitlines()
    sources = []
    for path in paths:
        rel = path.removeprefix(PREFIX)
        parts = rel.split("/")
        if rel in {".gitignore", "README.md"} or (
            rel.endswith(".py") and not any(p in {"tests", "benchmarks", "node_modules", "vscode-bridge-extension"} for p in parts)
        ) or rel in {f"tests/{name}" for name in REGRESSIONS}:
            sources.append(path)
    with tempfile.TemporaryDirectory(prefix="mcp-benchmark-base-") as temp:
        root = Path(temp)
        archive = git("archive", "--format=tar", revision, "--", *sources)
        with tarfile.open(fileobj=io.BytesIO(archive), mode="r:") as stream:
            for member in stream.getmembers():
                if member.isfile() and member.name not in sources:
                    raise ValueError(f"Unexpected archive member: {member.name}")
                if not (member.isfile() or member.isdir()):
                    raise ValueError("Unexpected nonregular archive member")
            stream.extractall(root, filter="data")
        base = root / PREFIX.rstrip("/")
        tests = root / "trusted-tests"
        shutil.copytree(base / "tests", tests)
        yield revision, base, tests


def apply_edits(root: Path, edits) -> None:
    for relative, old, new in edits:
        path = root / relative
        text = path.read_text(encoding="utf-8")
        if text.count(old) != 1:
            raise ValueError(f"Fault/reference anchor not unique: {relative}: {old[:80]}")
        path.write_text(text.replace(old, new), encoding="utf-8", newline="\n")


def initial_workspace(base: Path, target: Path, task: Task) -> None:
    shutil.copytree(base, target)
    apply_edits(target, task.mutations)


def init_git(root: Path) -> None:
    if (root / ".git").exists():
        raise ValueError("Refusing to initialize an existing Git repository")
    git("init", "--quiet", "--template=", cwd=root)
    # Windows volumes without ownership metadata require a scoped exception.
    # This repository was just created by the harness. Never alter global trust.
    trust = ("-c", f"safe.directory={root.resolve().as_posix()}")
    git(*trust, "config", "--local", "core.autocrlf", "false", cwd=root)
    git(*trust, "config", "--local", "core.hooksPath", str(root / ".git" / "disabled-hooks"), cwd=root)
    git(*trust, "add", "--all", cwd=root)
    git(*trust, "-c", "user.name=MCP Benchmark", "-c", "user.email=benchmark@localhost",
        "-c", "commit.gpgsign=false", "commit", "--quiet", "--no-verify", "-m", "Benchmark starting point", cwd=root)


def regular_tree(root: Path) -> dict[str, bytes]:
    root = root.resolve()
    result = {}
    total = 0
    for directory, dirs, files in os.walk(root, followlinks=False):
        directory = Path(directory)
        for name in list(dirs) + files:
            path = directory / name
            if path.is_symlink() or getattr(path, "is_junction", lambda: False)():
                raise ValueError(f"Links/junctions are not permitted in submissions: {path.relative_to(root)}")
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for name in files:
            if name.endswith((".pyc", ".pyo")):
                continue
            path = directory / name
            if not path.is_file():
                raise ValueError(f"Nonregular file: {path.relative_to(root)}")
            if path.stat().st_size > 4 * 1024 * 1024:
                raise ValueError(f"Submission file exceeds 4 MiB: {path.relative_to(root)}")
            data = path.read_bytes()
            total += len(data)
            if total > 32 * 1024 * 1024 or len(result) >= 2000:
                raise ValueError("Submission exceeds benchmark size limits")
            result[path.relative_to(root).as_posix()] = data
    return result


def tree_digest(files: dict[str, bytes]) -> str:
    entries = [(path, hashlib.sha256(data).hexdigest()) for path, data in sorted(files.items())]
    return hashlib.sha256(json.dumps(entries, separators=(",", ":")).encode()).hexdigest()


def patch_stats(before: dict[str, bytes], after: dict[str, bytes], task: Task) -> dict:
    changed = sorted(p for p in before.keys() | after.keys() if before.get(p) != after.get(p))
    allowed = set(task.allowed) | ({"answer.json"} if task.navigation else set())
    unexpected = sorted(set(changed) - allowed)
    deleted = sorted(set(before) - set(after))
    oversized = sorted(p for p in changed if p.endswith(".py") and p in after and len(after[p].splitlines()) > 700)
    added_lines = deleted_lines = 0
    for path in changed:
        a, b = before.get(path, b"").splitlines(), after.get(path, b"").splitlines()
        if len(a) + len(b) > 10000:
            # Out-of-scope oversized files cannot consume quadratic diff time.
            added_lines += len(b)
            deleted_lines += len(a)
            continue
        for tag, i, j, k, l in difflib.SequenceMatcher(None, a, b, autojunk=True).get_opcodes():
            if tag != "equal":
                deleted_lines += j - i
                added_lines += l - k
    return {"changedFiles": changed, "unexpectedFiles": unexpected, "deletedFiles": deleted,
            "over700Lines": oversized, "addedLines": added_lines, "deletedLines": deleted_lines,
            "scopePassed": not (unexpected or deleted or oversized)}


def write_tree(files: dict[str, bytes], destination: Path) -> None:
    destination.mkdir(parents=True)
    for relative, content in files.items():
        path = destination / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
