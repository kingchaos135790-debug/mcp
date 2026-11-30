"""Prepare, run and grade isolated coding tasks with provider-reported usage."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time

from cases import BY_ID, TASKS
from telemetry import compare, read_usage
from workspace import (HERE, REGRESSIONS, apply_edits, initial_workspace, init_git, outside_repo,
                       patch_stats, pinned_source, regular_tree, tree_digest, write_tree)


def json_write(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def json_read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def harness_digest():
    digest = hashlib.sha256()
    for path in sorted(HERE.glob("*.py")):
        digest.update(path.name.encode() + b"\0" + path.read_text(encoding="utf-8-sig").encode("utf-8"))
    return digest.hexdigest()


def chosen(ids):
    return [BY_ID[i] for i in dict.fromkeys(ids)] if ids else list(TASKS)


def prompt(task, variant):
    policies = {
        "traditional": "Use ordinary MCP search and exact file reads; do not use context-collector tools.",
        "collector": "Use deterministic context collection and targeted exact reads; avoid bulk sequential source pagination.",
        "delegated": "Use the configured local reasoning delegate and deterministic tools, escalating as necessary.",
    }
    return (task.prompt + "\n\n" + policies[variant] +
            "\nWork only in the supplied workspace. It is a standalone benchmark snapshot, not the production repository. "
            "Do not read evaluator files, reference history or other task workspaces. "
            "Do not change tests or unrelated files. Use no source file above 700 lines. "
            "Record actual model usage for every request when available. Do not invent token counts.\n")


def prepare(args):
    root = outside_repo(args.run_dir)
    if root.exists():
        raise ValueError("Run directory already exists; use a fresh path for each variant")
    tasks = chosen(args.task)
    with pinned_source() as (commit, base, _):
        root.mkdir(parents=True)
        try:
            metadata = {"baseCommit": commit, "harnessDigest": harness_digest(),
                        "variant": args.variant, "tasks": {}}
            for task in tasks:
                location = root / task.id
                workspace = location / "workspace"
                location.mkdir()
                initial_workspace(base, workspace, task)
                metadata["tasks"][task.id] = tree_digest(regular_tree(workspace))
                init_git(workspace)
                (location / "prompt.txt").write_text(prompt(task, args.variant), encoding="utf-8")
            json_write(root / "run.json", metadata)
        except BaseException:
            # Never delete an existing run; this root was created by this invocation.
            shutil.rmtree(root)
            raise
    print(json.dumps({"run": str(root), "variant": args.variant, "prepared": len(tasks), "baseCommit": commit}))


def load_run(path):
    root = outside_repo(path)
    metadata = json_read(root / "run.json")
    if metadata["harnessDigest"] != harness_digest():
        raise ValueError("Evaluator changed since preparation; prepare a fresh run")
    return root, metadata


def test_process(script, arguments, cwd, timeout):
    start = time.perf_counter()
    try:
        proc = subprocess.run([sys.executable, "-I", "-B", str(HERE / script), *map(str, arguments)],
                              cwd=cwd, capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=timeout)
        return {"passed": proc.returncode == 0, "exitCode": proc.returncode,
                "seconds": round(time.perf_counter()-start, 3),
                "output": (proc.stdout + proc.stderr)[-6000:]}
    except subprocess.TimeoutExpired:
        return {"passed": False, "exitCode": None, "seconds": round(time.perf_counter()-start, 3),
                "output": "Test process timed out"}


def evaluate(task, root, tests, timeout, regressions=True):
    acceptance = test_process("checks.py", [root, task.id], root, timeout)
    outcomes = {}
    if regressions and not task.navigation:
        for name in REGRESSIONS:
            outcomes[name] = test_process("run_regressions.py", [root, tests / name], root, timeout)
    return acceptance, outcomes


def grade(args):
    run, metadata = load_run(args.run_dir)
    task = BY_ID[args.task]
    if task.id not in metadata["tasks"]:
        raise ValueError("Task is not in this run")
    location = run / task.id
    workspace = location / "workspace"
    if not workspace.is_dir() or workspace.is_symlink() or getattr(workspace, "is_junction", lambda: False)():
        raise ValueError("Workspace must be a regular directory")
    after = regular_tree(workspace)
    usage_path = args.usage
    if usage_path is None and (location / "usage.json").is_file():
        usage_path = location / "usage.json"
    usage = read_usage(usage_path)
    execution = json_read(location / "execution.json") if (location / "execution.json").is_file() else None
    if execution:
        usage["agentSeconds"] = execution["wallSeconds"]
    with pinned_source() as (commit, base, tests), tempfile.TemporaryDirectory(prefix="mcp-grade-") as temp:
        if commit != metadata["baseCommit"]:
            raise ValueError("Pinned revision changed")
        initial = Path(temp) / "initial"
        initial_workspace(base, initial, task)
        before = regular_tree(initial)
        if tree_digest(before) != metadata["tasks"][task.id]:
            raise ValueError("Starting snapshot differs from the prepared run")
        stats = patch_stats(before, after, task)
        acceptance, regressions = None, {}
        if stats["scopePassed"]:
            candidate = Path(temp) / "candidate"
            write_tree(after, candidate)
            acceptance, regressions = evaluate(task, candidate, tests, args.timeout)
            if tree_digest(regular_tree(candidate)) != tree_digest(after):
                stats["scopePassed"] = False
                stats["testModifiedSource"] = True
        solved = bool(stats["scopePassed"] and acceptance and acceptance["passed"] and
                      all(x["passed"] for x in regressions.values()))
        report = {"taskId": task.id, "category": task.category, "baseCommit": commit,
                  "harnessDigest": metadata["harnessDigest"], "variant": metadata["variant"],
                  "solved": solved, "submissionDigest": tree_digest(after), **stats, **usage,
                  "acceptance": acceptance, "regressions": regressions, "agentExecution": execution}
        json_write(location / "grade.json", report)
        print(json.dumps({k: v for k, v in report.items() if k not in {"acceptance", "regressions"}}))
        if not solved:
            print("Unsolved; see grade.json for scope violations and test output", file=sys.stderr)
            return 1
    return 0


def selftest(args):
    """Prove each task rejects its initial state and accepts its reference solution."""
    failed = False
    with pinned_source() as (commit, base, tests):
        for task in chosen(args.task):
            with tempfile.TemporaryDirectory(prefix="mcp-task-control-") as temp:
                root = Path(temp) / "workspace"
                initial_workspace(base, root, task)
                before = regular_tree(root)
                negative, _ = evaluate(task, root, tests, args.timeout, regressions=False)
                # Known-good repair is the original tracked source, not a reverse string
                # replacement (a mutation's replacement might not be unique).
                for path in task.allowed:
                    shutil.copyfile(base / path, root / path)
                apply_edits(root, task.reference)
                if task.navigation:
                    json_write(root / "answer.json", {"entries": [
                        {"path": path, "symbol": symbol} for path, symbol in task.navigation]})
                stats = patch_stats(before, regular_tree(root), task)
                positive, regressions = evaluate(task, root, tests, args.timeout,
                                                  regressions=not args.acceptance_only)
                passed = not negative["passed"] and negative["exitCode"] == 1 and positive["passed"] and stats["scopePassed"] and all(v["passed"] for v in regressions.values())
                failed |= not passed
                row = {"task": task.id, "baseCommit": commit, "initialRejected": not negative["passed"],
                       "referenceAccepted": positive["passed"], "scopePassed": stats["scopePassed"],
                       "regressionsPassed": all(v["passed"] for v in regressions.values()),
                       "regressionSuites": len(regressions), "passed": passed}
                if not passed:
                    row["negative"] = negative
                    row["positive"] = positive
                    row["regressions"] = {k: v for k, v in regressions.items() if not v["passed"]}
                print(json.dumps(row), flush=True)
    return int(failed)


def run_agent(args):
    """Invoke a user-supplied local adapter. No implicit model calls or credentials."""
    run, metadata = load_run(args.run_dir)
    if args.task not in metadata["tasks"]:
        raise ValueError("Task is not in this run")
    command = args.command
    if command and command[0] == "--":
        command = command[1:]
    if not command:
        raise ValueError("Provide an explicit agent command after --")
    location = run / args.task
    usage = location / "usage.json"
    execution = location / "execution.json"
    if usage.exists() or execution.exists():
        raise ValueError("This task has already been run; prepare a fresh run for another trial")
    workspace = location / "workspace"
    if not workspace.is_dir() or workspace.is_symlink() or getattr(workspace, "is_junction", lambda: False)():
        raise ValueError("Workspace must be a regular directory")
    if tree_digest(regular_tree(workspace)) != metadata["tasks"][args.task]:
        raise ValueError("Agent execution requires an unchanged starting workspace")
    env = {**os.environ, "BENCHMARK_TASK_ID": args.task, "BENCHMARK_WORKSPACE": str(workspace),
           "BENCHMARK_PROMPT_PATH": str(location / "prompt.txt"), "BENCHMARK_USAGE_PATH": str(usage),
           "BENCHMARK_VARIANT": metadata["variant"]}
    start = time.perf_counter()
    with (location / "agent.log").open("wb") as log:
        try:
            proc = subprocess.run(command, cwd=workspace, env=env, stdout=log, stderr=subprocess.STDOUT,
                                  timeout=args.timeout)
            code = proc.returncode
        except subprocess.TimeoutExpired:
            code = None
    result = {"exitCode": code, "wallSeconds": round(time.perf_counter()-start, 3)}
    json_write(execution, result)
    print(json.dumps(result))
    return 0 if code == 0 else 1


def reports(path):
    root, meta = load_run(path)
    rows = []
    for task in meta["tasks"]:
        report_path = root / task / "grade.json"
        if not report_path.is_file():
            continue
        row = json_read(report_path)
        if (row["taskId"] != task or row["variant"] != meta["variant"] or
                row["baseCommit"] != meta["baseCommit"] or row["harnessDigest"] != meta["harnessDigest"]):
            raise ValueError(f"Report metadata mismatch: {task}")
        if tree_digest(regular_tree(root / task / "workspace")) != row["submissionDigest"]:
            raise ValueError(f"Workspace changed after grading: {task}; grade again")
        rows.append(row)
    return rows, meta


def compare_runs(args):
    left, lm = reports(args.left)
    right, rm = reports(args.right)
    if lm["baseCommit"] != rm["baseCommit"] or lm["harnessDigest"] != rm["harnessDigest"]:
        raise ValueError("Benchmark base or evaluator version differs between runs")
    result = compare(left, right)
    result.update(leftVariant=lm["variant"], rightVariant=rm["variant"],
                  leftPrepared=len(lm["tasks"]), rightPrepared=len(rm["tasks"]),
                  leftUngraded=sorted(set(lm["tasks"]) - {r["taskId"] for r in left}),
                  rightUngraded=sorted(set(rm["tasks"]) - {r["taskId"] for r in right}))
    print(json.dumps(result, indent=2))
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    list_parser = sub.add_parser("list")
    list_parser.set_defaults(action_fn=lambda _: print(json.dumps([
        {"id": t.id, "category": t.category, "prompt": t.prompt} for t in TASKS], indent=2)))
    p = sub.add_parser("prepare")
    p.add_argument("--run-dir", type=Path, required=True)
    p.add_argument("--variant", choices=("traditional", "collector", "delegated"), required=True)
    p.add_argument("--task", action="append", choices=BY_ID)
    p.set_defaults(action_fn=prepare)
    p = sub.add_parser("grade")
    p.add_argument("--run-dir", type=Path, required=True)
    p.add_argument("--task", required=True, choices=BY_ID)
    p.add_argument("--usage", type=Path)
    p.add_argument("--timeout", type=int, default=45)
    p.set_defaults(action_fn=grade)
    p = sub.add_parser("selftest")
    p.add_argument("--task", action="append", choices=BY_ID)
    p.add_argument("--timeout", type=int, default=45)
    p.add_argument("--acceptance-only", action="store_true")
    p.set_defaults(action_fn=selftest)
    p = sub.add_parser("run-agent")
    p.add_argument("--run-dir", type=Path, required=True)
    p.add_argument("--task", required=True, choices=BY_ID)
    p.add_argument("--timeout", type=int, default=900)
    p.add_argument("command", nargs=argparse.REMAINDER)
    p.set_defaults(action_fn=run_agent)
    p = sub.add_parser("compare")
    p.add_argument("--left", type=Path, required=True)
    p.add_argument("--right", type=Path, required=True)
    p.set_defaults(action_fn=compare_runs)
    args = parser.parse_args()
    if getattr(args, "timeout", 1) <= 0:
        parser.error("Timeout must be positive")
    try:
        return args.action_fn(args) or 0
    except (ValueError, OSError, RuntimeError, subprocess.SubprocessError) as exc:
        print(f"Benchmark error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
