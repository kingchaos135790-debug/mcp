import asyncio
import json
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch


bootstrap = types.ModuleType("bootstrap")
sys.modules["bootstrap"] = bootstrap


class FastMCP:
    pass


fastmcp = types.ModuleType("fastmcp")
fastmcp.FastMCP = FastMCP
sys.modules["fastmcp"] = fastmcp

mcp = types.ModuleType("mcp")
mcp_types = types.ModuleType("mcp.types")


class ToolAnnotations:
    def __init__(self, **kwargs):
        self.__dict__.update(kwargs)


mcp_types.ToolAnnotations = ToolAnnotations
sys.modules["mcp"] = mcp
sys.modules["mcp.types"] = mcp_types

windows_mcp = types.ModuleType("windows_mcp")
windows_mcp_tools = types.ModuleType("windows_mcp.tools")
windows_mcp_tools.register_all = lambda *args, **kwargs: None
sys.modules["windows_mcp"] = windows_mcp
sys.modules["windows_mcp.tools"] = windows_mcp_tools

server_config = types.ModuleType("server_config")
server_config.path_is_within = lambda candidate, root: True
server_config.parse_bool = lambda value, default=False: default if value is None else str(value).strip().lower() in {"1", "true", "yes", "on"}
sys.modules["server_config"] = server_config

server_runtime = types.ModuleType("server_runtime")
server_runtime.ServerContext = object
sys.modules["server_runtime"] = server_runtime

server_vscode_bridge = types.ModuleType("server_vscode_bridge")
server_vscode_bridge.VSCodeBridgeServer = object
sys.modules["server_vscode_bridge"] = server_vscode_bridge

import extensions.common as common
import extensions.file_edits as file_edits
from extensions.file_edits import FileEditExtension
from extensions.workspace import WorkspaceSummaryExtension
import server_extensions

sys.modules.pop("server_config", None)
sys.modules.pop("server_runtime", None)
sys.modules.pop("server_vscode_bridge", None)


class FakeMCP:
    def __init__(self) -> None:
        self.tools = {}

    def tool(self, **metadata):
        def decorator(func):
            self.tools[metadata["name"]] = {"func": func, "metadata": metadata}
            return func

        return decorator


class FakeBridgeState:
    def __init__(self, workspace_root: str = "C:/repo") -> None:
        self.workspace_root = workspace_root

    def get_session_snapshot(self, session_id: str):
        return {"sessionId": session_id, "workspaceRoot": self.workspace_root}

    def list_sessions(self):
        return []

    def get_context_items(self, session_id: str):
        return []

    def get_diagnostics(self, session_id: str):
        return []

    def create_session(self, session_id: str = "", payload=None):
        return {"sessionId": session_id, "payload": payload or {}}

    def close_session(self, session_id: str):
        return {"closed": session_id}


class FakeBridge:
    def __init__(self) -> None:
        self.enabled = True
        self.base_url = "http://127.0.0.1:8876"
        self.state = FakeBridgeState()
        self.workspace_edit_calls = []
        self.edit_calls = []
        self.edit_results = []
        self.workspace_edit_results = []

    async def request_edit(
        self,
        *,
        session_id: str,
        file_path: str,
        start_line: int,
        start_column: int,
        end_line: int,
        end_column: int,
        new_text: str,
        expected_text: str,
        timeout_seconds: int,
    ):
        self.edit_calls.append(
            {
                "session_id": session_id,
                "file_path": file_path,
                "start_line": start_line,
                "start_column": start_column,
                "end_line": end_line,
                "end_column": end_column,
                "new_text": new_text,
                "expected_text": expected_text,
                "timeout_seconds": timeout_seconds,
            }
        )
        if self.edit_results:
            return self.edit_results.pop(0)
        return {"status": "ok", "payload": {"applied": True}}

    async def request_workspace_edit(self, *, session_id: str, label: str, edits, timeout_seconds: int):
        self.workspace_edit_calls.append(
            {
                "session_id": session_id,
                "label": label,
                "edits": edits,
                "timeout_seconds": timeout_seconds,
            }
        )
        if self.workspace_edit_results:
            return self.workspace_edit_results.pop(0)
        return {"status": "ok", "payload": {"applied": True}}


class FakeContext:
    def __init__(self, bridge: FakeBridge | None = None) -> None:
        self._bridge = bridge or FakeBridge()

    def get_vscode_bridge(self):
        return self._bridge


class CommonHelperTests(unittest.TestCase):
    def test_is_vscode_edit_drift_error_detects_known_messages(self) -> None:
        self.assertTrue(common.is_vscode_edit_drift_error({"status": "error", "error": "Expected text mismatch before applying edit."}))
        self.assertTrue(common.is_vscode_edit_drift_error({"status": "error", "error": "Could not reliably locate edit target after drift."}))
        self.assertFalse(common.is_vscode_edit_drift_error({"status": "ok", "error": "Expected text mismatch before applying edit."}))
        self.assertFalse(common.is_vscode_edit_drift_error("not-a-dict"))

    def test_bind_chat_session_prefers_explicit_bound_session(self) -> None:
        with patch.object(common, "bind_current_request_session", return_value="bound-session") as bind_mock:
            with patch.object(common, "get_current_chat_session_id", return_value=""):
                self.assertEqual(common.bind_chat_session("requested-session"), "bound-session")
        bind_mock.assert_called_once_with("requested-session")

    def test_bind_chat_session_falls_back_to_current_session(self) -> None:
        with patch.object(common, "bind_current_request_session", return_value=""):
            with patch.object(common, "get_current_chat_session_id", return_value="chat-session"):
                self.assertEqual(common.bind_chat_session(""), "chat-session")

    def test_bind_chat_session_raises_when_required_and_unbound(self) -> None:
        with patch.object(common, "bind_current_request_session", return_value=""):
            with patch.object(common, "get_current_chat_session_id", return_value=""):
                with self.assertRaisesRegex(ValueError, "session_id is required"):
                    common.bind_chat_session("")

    def test_session_bound_tool_injects_bound_session_for_sync_function(self) -> None:
        @common.session_bound_tool
        def sample_tool(session_id: str = "") -> str:
            return session_id

        with patch.object(common, "bind_chat_session", return_value="sync-session") as bind_mock:
            self.assertEqual(sample_tool(""), "sync-session")
        bind_mock.assert_called_once_with("")

    def test_session_bound_tool_injects_bound_session_for_async_function(self) -> None:
        @common.session_bound_tool
        async def sample_tool(session_id: str = "") -> str:
            return session_id

        with patch.object(common, "bind_chat_session", return_value="async-session") as bind_mock:
            self.assertEqual(asyncio.run(sample_tool("")), "async-session")
        bind_mock.assert_called_once_with("")


class WorkspaceSummaryExtensionTests(unittest.TestCase):
    def _git_available(self) -> bool:
        import shutil
        return shutil.which("git") is not None

    def _run_git(self, repo: Path, *args: str) -> None:
        import subprocess
        subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True)

    def test_workspace_summary_extension_registers_read_only_tools(self) -> None:
        mcp = FakeMCP()
        context = FakeContext()

        WorkspaceSummaryExtension().register(mcp, context)

        self.assertEqual(set(mcp.tools), {"workspace_patch_summary"})
        self.assertTrue(mcp.tools["workspace_patch_summary"]["metadata"]["annotations"].readOnlyHint)

    def test_workspace_patch_summary_and_session_context_report_git_changes(self) -> None:
        if not self._git_available():
            self.skipTest("git is not available")
        mcp = FakeMCP()
        context = FakeContext()
        WorkspaceSummaryExtension().register(mcp, context)

        with tempfile.TemporaryDirectory() as tmpdir:
            repo = Path(tmpdir)
            self._run_git(repo, "init")
            self._run_git(repo, "config", "user.email", "test@example.com")
            self._run_git(repo, "config", "user.name", "Test User")
            target = repo / "app.py"
            target.write_text("alpha\nbeta\ngamma\n", encoding="utf-8", newline="\n")
            self._run_git(repo, "add", "app.py")
            self._run_git(repo, "commit", "-m", "initial")
            target.write_text("alpha\ndelta\ngamma\n", encoding="utf-8", newline="\n")

            summary = json.loads(mcp.tools["workspace_patch_summary"]["func"](repo_root=str(repo)))
            self.assertEqual(summary["status"], "ok")
            self.assertTrue(summary["dirty"])
            self.assertEqual(summary["summary"]["modified"], 1)
            self.assertEqual(summary["unstagedNameStatus"][0]["path"], "app.py")



class ExtensionBoundaryTests(unittest.TestCase):
    def test_server_extensions_re_exports_common_helpers(self) -> None:
        self.assertIs(server_extensions.bind_chat_session, common.bind_chat_session)
        self.assertIs(server_extensions.require_vscode_command_success, common.require_vscode_command_success)
        self.assertIs(server_extensions.run_engine_tool, common.run_engine_tool)
        self.assertIs(server_extensions.session_bound_tool, common.session_bound_tool)

    def test_file_edit_extension_registers_direct_edit_tool_set(self) -> None:
        mcp = FakeMCP()
        context = FakeContext()

        FileEditExtension().register(mcp, context)

        self.assertEqual(
            set(mcp.tools),
            {
                "get_file_range",
                "get_multiple_file_ranges",
                "replace_range_or_anchor",
                "multi_anchor_file_edit",
            },
        )
        self.assertTrue(mcp.tools["get_file_range"]["metadata"]["annotations"].readOnlyHint)
        self.assertTrue(mcp.tools["get_multiple_file_ranges"]["metadata"]["annotations"].readOnlyHint)
        self.assertFalse(mcp.tools["replace_range_or_anchor"]["metadata"]["annotations"].readOnlyHint)
        self.assertFalse(mcp.tools["multi_anchor_file_edit"]["metadata"]["annotations"].readOnlyHint)


class FileEditExtensionTests(unittest.TestCase):
    def test_resolve_anchor_edit_offsets_requires_exact_anchor_lines(self) -> None:
        with self.assertRaisesRegex(ValueError, "start_anchor exact line was not found"):
            file_edits.resolve_anchor_edit_offsets(
                "prefix start\nlive\nend suffix\n",
                start_anchor="start",
                end_anchor="end",
            )

    def test_get_file_range_reads_numbered_lines_without_vscode(self) -> None:
        mcp = FakeMCP()
        context = FakeContext()
        FileEditExtension().register(mcp, context)

        with tempfile.TemporaryDirectory() as tmpdir:
            target = Path(tmpdir) / "app.py"
            target.write_text("alpha\nbeta\ngamma\n", encoding="utf-8", newline="\n")
            result = mcp.tools["get_file_range"]["func"](
                file_path=str(target),
                start_line=2,
                end_line=2,
                context_before=1,
                include_lines=True,
            )
            payload = json.loads(result)
            self.assertTrue(payload["directFileRead"])
            self.assertEqual(payload["startLine"], 1)
            self.assertEqual(payload["endLine"], 2)
            self.assertEqual(payload["content"], "alpha\nbeta")
            self.assertEqual(payload["lines"][1]["text"], "beta")
            self.assertIn("replace_range_or_anchor", payload["anchorEditHint"])
            compact = json.loads(mcp.tools["get_file_range"]["func"](file_path=str(target), start_line=1, end_line=2))
            self.assertNotIn("lines", compact)
            self.assertNotIn("anchorEditHint", compact)
            self.assertNotIn("expectedSha256Hint", compact)
            self.assertEqual(compact["content"], payload["content"])
            self.assertEqual(compact["contentSha256"], payload["contentSha256"])
            self.assertLess(len(json.dumps(compact)), len(result))

    def test_get_multiple_file_ranges_reads_multiple_files_without_vscode(self) -> None:
        mcp = FakeMCP()
        context = FakeContext()
        FileEditExtension().register(mcp, context)

        with tempfile.TemporaryDirectory() as tmpdir:
            first = Path(tmpdir) / "app.py"
            second = Path(tmpdir) / "lib.py"
            first.write_text("alpha\nbeta\n", encoding="utf-8", newline="\n")
            second.write_text("one\ntwo\nthree\n", encoding="utf-8", newline="\n")
            files_json = json.dumps(
                [
                    {"filePath": str(first), "startLine": 1, "endLine": 2},
                    {"filePath": str(second), "startLine": 2, "endLine": 3, "contextBefore": 1},
                ]
            )
            result = mcp.tools["get_multiple_file_ranges"]["func"](files_json=files_json)
            payload = json.loads(result)
            self.assertTrue(payload["directFileRead"])
            self.assertEqual(payload["count"], 2)
            self.assertEqual(payload["files"][0]["content"], "alpha\nbeta")
            self.assertEqual(payload["files"][1]["content"], "one\ntwo\nthree")
            self.assertEqual(payload["files"][1]["startLine"], 1)
            self.assertEqual(payload["files"][1]["endLine"], 3)
            self.assertNotIn("lines", payload["files"][0])
            legacy = json.loads(mcp.tools["get_multiple_file_ranges"]["func"](files_json=files_json, include_lines=True))
            self.assertEqual(legacy["files"][0]["lines"][0]["text"], "alpha")
            self.assertEqual(legacy["files"][0]["contentSha256"], payload["files"][0]["contentSha256"])

    def test_replace_range_or_anchor_applies_single_unique_expected_text_match(self) -> None:
        mcp = FakeMCP()
        context = FakeContext()
        FileEditExtension().register(mcp, context)

        with tempfile.TemporaryDirectory() as tmpdir:
            target = Path(tmpdir) / "app.py"
            target.write_text("alpha\nbeta\ngamma\n", encoding="utf-8", newline="\n")
            result = mcp.tools["replace_range_or_anchor"]["func"](
                file_path=str(target),
                expected_text="beta",
                replacement_text="delta",
            )
            payload = json.loads(result)
            self.assertEqual(payload["status"], "ok")
            self.assertEqual(payload["strategy"], "expected_text")
            self.assertEqual(target.read_text(encoding="utf-8"), "alpha\ndelta\ngamma\n")

    def test_replace_range_or_anchor_replaces_anchored_body_without_vscode(self) -> None:
        mcp = FakeMCP()
        context = FakeContext()
        FileEditExtension().register(mcp, context)

        with tempfile.TemporaryDirectory() as tmpdir:
            target = Path(tmpdir) / "app.py"
            target.write_text("before\n<start>\nlive\n<end>\nafter\n", encoding="utf-8", newline="\n")
            result = mcp.tools["replace_range_or_anchor"]["func"](
                file_path=str(target),
                start_anchor="<start>",
                end_anchor="<end>",
                replacement_text="updated\n",
            )
            payload = json.loads(result)
            self.assertEqual(payload["status"], "ok")
            self.assertEqual(payload["strategy"], "anchor")
            self.assertEqual(target.read_text(encoding="utf-8"), "before\n<start>\nupdated\n<end>\nafter\n")

    def test_get_file_range_includes_content_sha256_guard(self) -> None:
        mcp = FakeMCP()
        context = FakeContext()
        FileEditExtension().register(mcp, context)

        with tempfile.TemporaryDirectory() as tmpdir:
            target = Path(tmpdir) / "app.py"
            target.write_text("alpha\nbeta\n", encoding="utf-8", newline="\n")
            payload = json.loads(mcp.tools["get_file_range"]["func"](file_path=str(target), start_line=1, end_line=2))
            self.assertEqual(len(payload["contentSha256"]), 64)
            self.assertNotIn("expectedSha256Hint", payload)
            legacy = json.loads(mcp.tools["get_file_range"]["func"](file_path=str(target), start_line=1, end_line=2, include_lines=True))
            self.assertIn("expected_sha256", legacy["expectedSha256Hint"])
            self.assertEqual(legacy["contentSha256"], payload["contentSha256"])

    def test_replace_range_or_anchor_uses_hash_guard_for_line_range(self) -> None:
        mcp = FakeMCP()
        context = FakeContext()
        FileEditExtension().register(mcp, context)

        with tempfile.TemporaryDirectory() as tmpdir:
            target = Path(tmpdir) / "app.py"
            target.write_text("alpha\nbeta\ngamma\n", encoding="utf-8", newline="\n")
            selected = json.loads(mcp.tools["get_file_range"]["func"](file_path=str(target), start_line=2, end_line=2))
            result = mcp.tools["replace_range_or_anchor"]["func"](
                file_path=str(target),
                start_line=2,
                start_column=1,
                end_line=2,
                end_column=5,
                replacement_text="delta",
                expected_sha256=selected["contentSha256"],
            )
            payload = json.loads(result)
            self.assertEqual(payload["status"], "ok")
            self.assertEqual(payload["strategy"], "line_range")
            self.assertEqual(target.read_text(encoding="utf-8"), "alpha\ndelta\ngamma\n")

    def test_replace_range_or_anchor_dry_run_does_not_write(self) -> None:
        mcp = FakeMCP()
        context = FakeContext()
        FileEditExtension().register(mcp, context)

        with tempfile.TemporaryDirectory() as tmpdir:
            target = Path(tmpdir) / "app.py"
            target.write_text("start\nlive\nend\n", encoding="utf-8", newline="\n")
            result = mcp.tools["replace_range_or_anchor"]["func"](
                file_path=str(target),
                start_anchor="start",
                end_anchor="end",
                replacement_text="updated\n",
                dry_run=True,
            )
            payload = json.loads(result)
            self.assertTrue(payload["dryRun"])
            self.assertFalse(payload["applied"])
            self.assertEqual(payload["strategy"], "anchor")
            self.assertEqual(target.read_text(encoding="utf-8"), "start\nlive\nend\n")

    def test_replace_range_or_anchor_reports_hash_mismatch_with_next_call(self) -> None:
        mcp = FakeMCP()
        context = FakeContext()
        FileEditExtension().register(mcp, context)

        with tempfile.TemporaryDirectory() as tmpdir:
            target = Path(tmpdir) / "app.py"
            target.write_text("alpha\nbeta\n", encoding="utf-8", newline="\n")
            result = mcp.tools["replace_range_or_anchor"]["func"](
                file_path=str(target),
                start_line=2,
                start_column=1,
                end_line=2,
                end_column=5,
                replacement_text="delta",
                expected_sha256="0" * 64,
            )
            payload = json.loads(result)
            self.assertEqual(payload["status"], "error")
            self.assertEqual(payload["suggested_next_tool_call"]["tool"], "get_file_range")
            self.assertEqual(target.read_text(encoding="utf-8"), "alpha\nbeta\n")

    def test_replace_range_or_anchor_failure_returns_close_match_diagnostics(self) -> None:
        mcp = FakeMCP()
        context = FakeContext()
        FileEditExtension().register(mcp, context)

        with tempfile.TemporaryDirectory() as tmpdir:
            target = Path(tmpdir) / "app.py"
            target.write_text("start\nlive\nend corrected\n", encoding="utf-8", newline="\n")
            result = mcp.tools["replace_range_or_anchor"]["func"](
                file_path=str(target),
                start_anchor="start",
                end_anchor="end correctd",
                replacement_text="updated\n",
            )
            payload = json.loads(result)
            self.assertEqual(payload["status"], "error")
            self.assertTrue(payload["anchorDiagnostics"]["startAnchorFound"])
            self.assertFalse(payload["anchorDiagnostics"]["endAnchorFoundAfterStart"])
            self.assertEqual(payload["anchorDiagnostics"]["recommendedCorrectedEndAnchor"], "end corrected")
            self.assertEqual(payload["suggested_next_tool_call"]["tool"], "get_file_range")


    def test_multi_anchor_file_edit_replaces_multiple_bodies_in_one_request(self) -> None:
        mcp = FakeMCP()
        context = FakeContext()
        FileEditExtension().register(mcp, context)

        with tempfile.TemporaryDirectory() as tmpdir:
            target = Path(tmpdir) / "app.py"
            target.write_text(
                "one\n<a>\nfirst\n</a>\nmid\n<b>\nsecond\n</b>\ntail\n",
                encoding="utf-8",
                newline="\n",
            )
            edits_json = json.dumps(
                [
                    {"filePath": str(target), "startAnchor": "<a>", "endAnchor": "</a>", "replacementText": "FIRST\n", "expectedBody": "first\n"},
                    {"filePath": str(target), "startAnchor": "<b>", "endAnchor": "</b>", "replacementText": "SECOND\n", "expectedBody": "second\n"},
                ]
            )
            result = mcp.tools["multi_anchor_file_edit"]["func"](
                edits_json=edits_json,
                include_modified_files_with_lines=True,
            )
            payload = json.loads(result)
            self.assertEqual(payload["status"], "ok")
            self.assertEqual(payload["editCount"], 2)
            self.assertEqual(payload["fileCount"], 1)
            self.assertEqual(
                target.read_text(encoding="utf-8"),
                "one\n<a>\nFIRST\n</a>\nmid\n<b>\nSECOND\n</b>\ntail\n",
            )
            self.assertEqual(payload["modifiedFiles"][0]["lines"][2]["text"], "FIRST")
            self.assertEqual(payload["modifiedFiles"][0]["lines"][6]["text"], "SECOND")


if __name__ == "__main__":
    unittest.main()
