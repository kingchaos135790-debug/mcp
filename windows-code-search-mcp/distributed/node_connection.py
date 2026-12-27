from __future__ import annotations

import asyncio
from datetime import UTC, datetime
import json
import os
import ssl
from uuid import uuid4

import httpx
from fastmcp.client.transports import StreamableHttpTransport
from fastmcp.exceptions import ToolError
from fastmcp.server.providers import Provider
from fastmcp.server.providers.proxy import ProxyClient, ProxyTool
from fastmcp.tools.tool import ToolResult
from mcp.types import Tool

from . import PROTOCOL_VERSION
from .models import DeviceConfig, DeviceStatus
from .schema_cache import NodeSchemaCache

_TLS_CONTEXT = ssl.create_default_context()


def result_json(result):
    if getattr(result, "is_error", False) or getattr(result, "isError", False):
        raise ValueError("Node returned an MCP tool error")
    structured = getattr(result, "structured_content", None)
    if structured is None:
        structured = getattr(result, "structuredContent", None)
    if structured is not None:
        value = structured.get("result") if isinstance(structured, dict) and set(structured) == {"result"} else structured
        if isinstance(value, str):
            try:
                return json.loads(value)
            except json.JSONDecodeError:
                return value
        return value
    text = "".join(item.text for item in result.content if getattr(item, "type", "") == "text")
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return text


def private_http_client(**kwargs) -> httpx.AsyncClient:
    # Do not leak gateway OAuth credentials, cookies or transport-session IDs.
    headers = kwargs.pop("headers", {})
    safe = {k: v for k, v in headers.items() if k.lower() == "x-openai-session"}
    kwargs.pop("auth", None)
    kwargs.pop("follow_redirects", None)
    return httpx.AsyncClient(headers=safe, trust_env=False, follow_redirects=False, verify=_TLS_CONTEXT, **kwargs)


def validate_identity(identity, expected_device: str) -> dict:
    if not isinstance(identity, dict) or identity.get("device_id") != expected_device:
        raise ValueError(f"Node identity mismatch for {expected_device}")
    if identity.get("protocol_version") != PROTOCOL_VERSION or identity.get("role") != "node":
        raise ValueError("Incompatible node role or distribution protocol")
    return identity


class VerifiedNodeClient(ProxyClient):
    def __init__(
        self,
        *args,
        expected_device: str,
        health_timeout: float,
        cancellation_callback=None,
        **kwargs,
    ):
        super().__init__(*args, **kwargs)
        self.expected_device = expected_device
        self.health_timeout = health_timeout
        self.cancellation_callback = cancellation_callback
        self.identity: dict = {}

    async def __aenter__(self):
        await super().__aenter__()
        try:
            result = await self.call_tool("node_health", {}, timeout=self.health_timeout)
            self.identity = validate_identity(result_json(result), self.expected_device)
            return self
        except BaseException as exc:
            await super().__aexit__(type(exc), exc, exc.__traceback__)
            raise

    async def _cancel_inflight_request(self, cancel_token: str, reason: str) -> None:
        if self.cancellation_callback is None:
            return
        cancel_task = asyncio.create_task(
            self.cancellation_callback(cancel_token, reason)
        )
        try:
            await asyncio.wait_for(asyncio.shield(cancel_task), timeout=2)
        except (Exception, asyncio.CancelledError):
            cancel_task.cancel()

    async def call_tool_mcp(
        self,
        name,
        arguments,
        progress_handler=None,
        timeout=None,
        meta=None,
    ):
        # JSON-RPC IDs repeat across sessions. Generate a fresh token for
        # each cancellable call, even if the incoming metadata includes one.
        cancel_token = None
        if name == "PowerShell":
            cancel_token = uuid4().hex
            meta = {**(meta or {}), "windows-mcp/shell-cancel-token": cancel_token}
        elif name == "call_toolset_tool":
            cancel_token = f"toolset-{uuid4().hex}"
            meta = {**(meta or {}), "windows-mcp/toolset-cancel-token": cancel_token}
        try:
            return await super().call_tool_mcp(
                name,
                arguments,
                progress_handler=progress_handler,
                timeout=timeout,
                meta=meta,
            )
        except asyncio.CancelledError:
            if cancel_token is not None:
                await self._cancel_inflight_request(
                    cancel_token, f"Gateway cancelled tools/call {name}"
                )
            raise


class BoundedProxyTool(ProxyTool):
    async def run(self, arguments, context=None):
        connection = self._connection
        try:
            async with asyncio.timeout(connection.call_timeout):
                async with connection.slots:
                    arguments = connection.scoped_arguments(self.name, arguments)
                    result = await super().run(arguments, context)
                    return connection.clamp_tool_result(result)
        except Exception as exc:
            raise ToolError(
                f"Device {connection.device.device_id}: {exc or type(exc).__name__}. "
                "The call was not retried; if it could change state, verify its outcome before retrying."
            ) from exc


class NodeConnection(Provider):
    """Proxy provider with persistent last-verified tool schemas."""

    def __init__(
        self,
        device: DeviceConfig,
        *,
        health_timeout: float = 5,
        call_timeout: float = 600,
        client_factory=None,
        schema_cache: NodeSchemaCache | None = None,
    ) -> None:
        super().__init__()
        self.device = device
        self.health_timeout = health_timeout
        self.call_timeout = call_timeout
        try:
            self.max_result_chars = max(4_000, int(os.getenv("MCP_GATEWAY_MAX_RESULT_CHARS", "24000")))
        except ValueError:
            self.max_result_chars = 24_000
        self.status = DeviceStatus()
        self._tools: dict[str, ProxyTool] = {}
        self._schemas: list[Tool] = []
        self._tool_contract = ""
        self._client_factory = client_factory
        self._schema_cache = schema_cache
        self._refresh_lock = asyncio.Lock()
        self.slots = asyncio.Semaphore(8)
        self._restore_cached_schema()

    @staticmethod
    def _clip_text(value: str, budget: int) -> str:
        if len(value) <= budget:
            return value
        suffix = f"\n... [MCP result truncated: {len(value) - budget} characters omitted]"
        keep = max(0, budget - len(suffix))
        return value[:keep] + suffix

    @classmethod
    def _compact_structured(cls, value, budget: int):
        if budget < 64:
            budget = 64
        if isinstance(value, str):
            return cls._clip_text(value, budget)
        if isinstance(value, list):
            if not value:
                return []
            limit = min(len(value), 32)
            per_item = max(64, budget // limit)
            return [cls._compact_structured(item, per_item) for item in value[:limit]]
        if isinstance(value, dict):
            if not value:
                return {}
            per_item = max(64, budget // len(value))
            return {key: cls._compact_structured(item, per_item) for key, item in value.items()}
        return value

    def clamp_tool_result(self, result: ToolResult) -> ToolResult:
        max_chars = self.max_result_chars
        structured = result.structured_content
        meta = dict(result.meta or {})
        structured_size = 0
        if structured is not None:
            serialized = json.dumps(structured, ensure_ascii=False, default=str)
            if len(serialized) > max_chars // 2:
                if {"notes", "noteCount"} <= structured.keys():
                    raise ToolError("Piano roll page exceeds the gateway budget. Retry with a smaller limit.")
                compact = self._compact_structured(structured, max_chars // 2)
                if compact != structured:
                    meta["windows-mcp/truncated"] = {"structured": True, "original_chars": len(serialized)}
                structured = compact
                serialized = json.dumps(structured, ensure_ascii=False, default=str)
            structured_size = len(serialized)

        text_budget = max(1_000, max_chars - min(structured_size, max_chars - 1_000))
        content = []
        used = 0
        for block in result.content:
            if getattr(block, "type", "") != "text":
                content.append(block)
                continue
            text = getattr(block, "text", "") or ""
            remaining = max(0, text_budget - used)
            if len(text) <= remaining:
                content.append(block)
                used += len(text)
                continue
            if remaining:
                content.append(block.model_copy(update={"text": self._clip_text(text, remaining)}))
            flags = meta.get("windows-mcp/truncated")
            if not isinstance(flags, dict):
                flags = {}
            meta["windows-mcp/truncated"] = {**flags, "text": True}
            # Keep media blocks that follow a clipped sync timing report.
            used = text_budget

        return ToolResult(content=content, structured_content=structured, meta=meta or None)

    @property
    def health_url(self) -> str:
        base = self.device.url.removesuffix("/mcp")
        return f"{base}/__node_health"

    @property
    def cancel_url(self) -> str:
        base = self.device.url.removesuffix("/mcp")
        return f"{base}/__cancel_request"

    async def cancel_request(self, cancel_token: str, reason: str = "") -> bool:
        timeout = min(max(float(self.health_timeout), 1.0), 5.0)
        try:
            async with private_http_client(headers=self._headers(), timeout=timeout) as client:
                response = await client.post(
                    self.cancel_url,
                    json={"request_id": cancel_token, "reason": reason},
                )
                response.raise_for_status()
                payload = response.json()
                return bool(payload.get("cancelled"))
        except Exception:
            return False

    def _headers(self) -> dict[str, str]:
        from session_context import get_current_chat_session_id

        session = get_current_chat_session_id()
        return {"x-openai-session": session} if session else {}

    def _restore_cached_schema(self) -> None:
        if self._schema_cache is None:
            return
        cached = self._schema_cache.load(self.device.device_id)
        if cached is None:
            return
        identity, schemas, contract = cached
        self._install_schemas(schemas)
        self._tool_contract = contract
        self.status.identity = identity
        self.status.advertised_tools = sorted(self._tools)

    def _install_schemas(self, schemas: list[Tool]) -> None:
        tools: dict[str, ProxyTool] = {}
        for schema in schemas:
            if not self.device.permits(schema.name):
                continue
            tool = BoundedProxyTool.from_mcp_tool(self.client, schema)
            tool._connection = self
            tools[schema.name] = tool
        self._tools = tools
        # The contract describes the full node. Reapply the current policy on
        # every restore, including when a device gains additional permissions.
        self._schemas = list(schemas)

    def _transport(self) -> StreamableHttpTransport:
        return StreamableHttpTransport(
            self.device.url,
            headers=self._headers(),
            httpx_client_factory=private_http_client,
        )

    def client(self, *, timeout: float | None = None):
        if self._client_factory is not None:
            return self._client_factory()
        return VerifiedNodeClient(
            self._transport(),
            expected_device=self.device.device_id,
            health_timeout=self.health_timeout,
            cancellation_callback=self.cancel_request,
            init_timeout=self.health_timeout,
            timeout=timeout or self.call_timeout,
        )

    async def _fetch_health(self) -> dict:
        async with private_http_client(headers=self._headers(), timeout=self.health_timeout) as client:
            response = await client.get(self.health_url)
            response.raise_for_status()
            return validate_identity(response.json(), self.device.device_id)

    async def _fetch_schemas(self) -> tuple[dict, list[Tool]]:
        async with self.client(timeout=self.health_timeout) as client:
            schemas = list(await client.list_tools())
            return client.identity, schemas

    async def _sync(self, *, force_schema: bool) -> None:
        if self._refresh_lock.locked():
            return
        async with self._refresh_lock:
            try:
                async with asyncio.timeout(self.health_timeout):
                    identity = await self._fetch_health()
                    contract = str(identity.get("tool_contract") or "")
                    schema_changed = bool(contract and contract != self._tool_contract)
                    schemas: list[Tool] | None = None
                    if force_schema or not self._schemas or schema_changed:
                        verified_identity, schemas = await self._fetch_schemas()
                        identity = verified_identity
                        contract = str(identity.get("tool_contract") or contract)
                if schemas is not None:
                    self._install_schemas(schemas)
                    self._tool_contract = contract
                self.status.identity = identity
                self.status.advertised_tools = sorted(self._tools)
                self.status.state = "online"
                self.status.last_success = datetime.now(UTC).isoformat()
                self.status.last_error = None
                if self._schema_cache is not None and self._schemas:
                    self._schema_cache.save(
                        self.device.device_id,
                        identity,
                        self._schemas,
                        self._tool_contract or contract,
                    )
            except Exception as exc:
                self.status.state = "offline"
                self.status.last_error = str(exc) or type(exc).__name__
                # Keep verified schemas so the gateway tool surface stays stable.

    async def check_health(self) -> None:
        """Check identity/readiness and fetch schemas only when the contract changed."""
        await self._sync(force_schema=False)

    async def refresh(self) -> None:
        """Explicitly re-fetch and persist tool schemas after verifying identity."""
        await self._sync(force_schema=True)

    async def stop(self) -> None:
        return None

    async def _list_tools(self):
        return list(self._tools.values())

    async def _get_tool(self, name, version=None):
        return self._tools.get(name)

    async def get_tasks(self):
        return []

    def _authorize_sync(self, member: str, payload: object) -> None:
        """Check the whole batch before forwarding it. Never trust node-side coercion."""
        if payload is None:
            payload = {}
        if not isinstance(payload, dict) or "device_id" in payload:
            raise ValueError("Sync arguments must be an object on the selected device")
        if member == "GetTimingReport":
            if "action" in payload or "actions" in payload:
                raise ValueError("Timing reports do not accept actions")
            return
        if member == "ScheduleAction" and "actions" not in payload:
            actions = [payload.get("action")]
        elif member in {"RunParallel", "RunSynchronized"} and "action" not in payload:
            actions = payload.get("actions")
        else:
            raise ValueError("Unsupported sync operation or action shape")
        if not isinstance(actions, list) or not actions:
            raise ValueError("Expected a nonempty list of sync actions")

        for action in actions:
            if not isinstance(action, dict) or "device_id" in action:
                raise ValueError("Expected a local sync action object")
            group = action.get("toolset", "")
            tool = action.get("tool_name")
            params = action.get("arguments", {})
            if not isinstance(group, str) or not isinstance(tool, str) or not tool:
                raise ValueError("Invalid sync target")
            if not isinstance(params, dict) or "device_id" in params:
                raise ValueError("Expected local sync tool arguments")
            if group == "sync" or tool in {
                "call_toolset_tool", "get_toolset", "node_health",
                "list_devices", "device_health", "distributed_code_search",
            }:
                raise ValueError("Sync cannot invoke nested routing, discovery or sync tools")
            # Unambiguous permission keys use exactly one separator for members.
            if "." in group or "." in tool:
                raise ValueError("Use separate toolset and tool_name fields")
            target = f"{group}.{tool}" if group else tool
            if not self.device.permits(target):
                raise ValueError(f"Sync target is not allowed on {self.device.device_id}")

    def scoped_arguments(self, name: str, arguments: dict) -> dict:
        """Apply the target device's policy before forwarding either kind of call."""
        if not self.device.permits(name):
            raise ValueError(f"Tool {name} is not allowed on {self.device.device_id}")
        allowed = self.device.allowed_tools
        if name == "call_toolset_tool":
            group, member = arguments.get("toolset"), arguments.get("tool_name")
            if (not isinstance(group, str) or not isinstance(member, str)
                    or not self.device.permits(f"{group}.{member}")):
                raise ValueError(f"Toolset member is not allowed on {self.device.device_id}")
            if group == "sync":
                self._authorize_sync(member, arguments.get("arguments"))
        elif name == "get_toolset" and allowed is not None:
            members = [entry for entry in allowed if "." in entry]
            requested = arguments.get("members")
            if requested is not None:
                if not isinstance(requested, list):
                    raise ValueError("members must be a list of qualified tool names")
                members = [entry for entry in members if entry in requested]
            return {**arguments, "members": members}
        return arguments

    async def call(self, name: str, arguments: dict):
        arguments = self.scoped_arguments(name, arguments)
        async with asyncio.timeout(self.call_timeout):
            async with self.slots:
                async with self.client() as client:
                    return result_json(await client.call_tool(name, arguments))
