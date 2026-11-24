from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
import asyncio
import sys
import tempfile
import types
import unittest
from unittest.mock import patch


bootstrap = types.ModuleType("bootstrap")
sys.modules["bootstrap"] = bootstrap


class _ModelBase:
    def model_dump(self, mode: str = "json"):
        return dict(self.__dict__)

    @classmethod
    def model_validate(cls, value):
        if isinstance(value, cls):
            return value
        return cls(**value)

class AccessToken(_ModelBase):
    def __init__(self, token: str, client_id: str = "windows", scopes: list[str] | None = None, expires_at=None, resource=None):
        self.token = token
        self.client_id = client_id
        self.scopes = list(scopes or ["mcp:access"])
        self.expires_at = expires_at
        self.resource = resource


class RefreshToken(_ModelBase):
    def __init__(self, token: str, client_id: str = "windows", scopes: list[str] | None = None, expires_at=None):
        self.token = token
        self.client_id = client_id
        self.scopes = list(scopes or ["mcp:access", "offline_access"])
        self.expires_at = expires_at


class AuthorizationCode(_ModelBase):
    def __init__(self, code: str, client_id: str = "windows"):
        self.code = code
        self.client_id = client_id


class OAuthClientInformationFull(_ModelBase):
    def __init__(self, client_id: str, **kwargs):
        self.client_id = client_id
        for key, value in kwargs.items():
            setattr(self, key, value)


provider_module = types.ModuleType("mcp.server.auth.provider")
provider_module.AccessToken = AccessToken
provider_module.AuthorizationCode = AuthorizationCode
provider_module.RefreshToken = RefreshToken
sys.modules["mcp.server.auth.provider"] = provider_module

shared_auth_module = types.ModuleType("mcp.shared.auth")
shared_auth_module.OAuthClientInformationFull = OAuthClientInformationFull
sys.modules["mcp.shared.auth"] = shared_auth_module


class InMemoryOAuthProvider:
    def __init__(self, **kwargs):
        self.clients = {}
        self.auth_codes = {}
        self.access_tokens = {}
        self.refresh_tokens = {}
        self._access_to_refresh_map = {}
        self._refresh_to_access_map = {}
        self._next_code = 0
        self._next_access = 0
        self._next_refresh = 0

    async def register_client(self, client_info):
        self.clients[client_info.client_id] = client_info

    async def authorize(self, client, params):
        self._next_code += 1
        code = f"code-{self._next_code}"
        self.auth_codes[code] = AuthorizationCode(code=code, client_id=client.client_id)
        return getattr(params, "redirect_uri", "https://example.test/callback")

    async def load_authorization_code(self, client, authorization_code):
        return self.auth_codes.get(authorization_code)

    async def exchange_authorization_code(self, client, authorization_code):
        self.auth_codes.pop(authorization_code, None)
        self._next_access += 1
        self._next_refresh += 1
        access_value = f"access-{self._next_access}"
        refresh_value = f"refresh-{self._next_refresh}"
        access_token = AccessToken(token=access_value, client_id=client.client_id)
        refresh_token = RefreshToken(token=refresh_value, client_id=client.client_id)
        self.access_tokens[access_value] = access_token
        self.refresh_tokens[refresh_value] = refresh_token
        self._access_to_refresh_map[access_value] = refresh_value
        self._refresh_to_access_map[refresh_value] = access_value
        return SimpleNamespace(access_token=access_value, refresh_token=refresh_value)

    async def load_refresh_token(self, client, refresh_token):
        return self.refresh_tokens.get(refresh_token)

    async def exchange_refresh_token(self, client, refresh_token, scopes):
        refresh_token_str = getattr(refresh_token, "token", None) or str(refresh_token or "")
        refresh_token_str = str(refresh_token_str).strip()
        # Revoke old mappings (matching real InMemoryOAuthProvider rotation behaviour)
        old_access = self._refresh_to_access_map.pop(refresh_token_str, "")
        if old_access:
            self._access_to_refresh_map.pop(old_access, None)
            self.access_tokens.pop(old_access, None)
        self.refresh_tokens.pop(refresh_token_str, None)
        self._next_access += 1
        self._next_refresh += 1
        access_value = f"access-{self._next_access}"
        new_refresh_value = f"refresh-{self._next_refresh}"
        access_token = AccessToken(token=access_value, client_id=client.client_id, scopes=scopes)
        new_refresh_token = RefreshToken(token=new_refresh_value, client_id=client.client_id, scopes=scopes)
        self.access_tokens[access_value] = access_token
        self.refresh_tokens[new_refresh_value] = new_refresh_token
        self._access_to_refresh_map[access_value] = new_refresh_value
        self._refresh_to_access_map[new_refresh_value] = access_value
        return SimpleNamespace(access_token=access_value, refresh_token=new_refresh_value)

    async def load_access_token(self, token):
        return self.access_tokens.get(token)

    async def revoke_token(self, token):
        token_value = str(token)
        self.access_tokens.pop(token_value, None)
        self.refresh_tokens.pop(token_value, None)


in_memory_module = types.ModuleType("fastmcp.server.auth.providers.in_memory")
in_memory_module.InMemoryOAuthProvider = InMemoryOAuthProvider
sys.modules["fastmcp.server.auth.providers.in_memory"] = in_memory_module


class StaticClientOAuthProvider(InMemoryOAuthProvider):
    def __init__(
        self, *, pre_registered_client_id="", pre_registered_redirect_uris=None, **kwargs
    ):
        super().__init__(**kwargs)
        self._pre_registered_client_id = pre_registered_client_id
        self._pre_registered_redirect_uris = list(pre_registered_redirect_uris or [])

    async def get_client(self, client_id: str):
        return self.clients.get(client_id)


windows_auth_module = types.ModuleType("windows_mcp.auth")
windows_auth_module.StaticClientOAuthProvider = StaticClientOAuthProvider
sys.modules["windows_mcp.auth"] = windows_auth_module


import session_context
import server_config


class PersistentOAuthProviderTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)
        self.storage_path = Path(self.tempdir.name) / "oauth-state.json"
        session_context.set_current_chat_session_id("")
        session_context.set_current_access_token("")
        self.provider = server_config.PersistentInMemoryOAuthProvider(storage_path=self.storage_path)
        self.client = OAuthClientInformationFull(client_id="windows")
        asyncio.run(self.provider.register_client(self.client))

    def test_exchange_authorization_code_uses_saved_auth_code_session_when_context_is_missing(self) -> None:
        session_context.set_current_chat_session_id("chat-mid-reauth")
        asyncio.run(self.provider.authorize(self.client, SimpleNamespace()))

        auth_code = next(iter(self.provider.auth_codes))
        self.assertEqual(self.provider._auth_code_session_map[auth_code], "chat-mid-reauth")

        session_context.set_current_chat_session_id("")
        token = asyncio.run(self.provider.exchange_authorization_code(self.client, auth_code))

        self.assertEqual(
            self.provider.resolve_chat_session_for_access_token(token.access_token),
            "chat-mid-reauth",
        )
        self.assertNotIn(auth_code, self.provider._auth_code_session_map)

    def test_load_access_token_rebinds_missing_session_maps_from_current_request_context(self) -> None:
        session_context.set_current_chat_session_id("chat-continue")
        asyncio.run(self.provider.authorize(self.client, SimpleNamespace()))
        auth_code = next(iter(self.provider.auth_codes))
        token = asyncio.run(self.provider.exchange_authorization_code(self.client, auth_code))

        refresh_token = self.provider._access_to_refresh_map[token.access_token]
        self.provider._access_token_session_map.clear()
        self.provider._refresh_token_session_map.clear()
        self.provider._persist_state()

        session_context.set_current_chat_session_id("chat-continue")
        asyncio.run(self.provider.load_access_token(token.access_token))

        self.assertEqual(
            self.provider._access_token_session_map[token.access_token],
            "chat-continue",
        )
        self.assertEqual(
            self.provider._refresh_token_session_map[refresh_token],
            "chat-continue",
        )

    def test_transport_session_wins_when_shared_token_has_another_fallback(self) -> None:
        session_context.set_current_chat_session_id("chat-a")
        asyncio.run(self.provider.authorize(self.client, SimpleNamespace()))
        auth_code = next(iter(self.provider.auth_codes))
        token = asyncio.run(self.provider.exchange_authorization_code(self.client, auth_code))

        self.assertEqual(
            self.provider.resolve_chat_session_for_access_token(token.access_token),
            "chat-a",
        )

        session_context.set_current_chat_session_id("chat-b")
        asyncio.run(self.provider.load_access_token(token.access_token))

        self.assertEqual(session_context.get_current_chat_session_id(), "chat-b")
        self.assertEqual(
            self.provider.resolve_chat_session_for_access_token(token.access_token),
            "chat-a",
        )

    def test_soft_token_cap_does_not_evict_valid_credentials(self) -> None:
        self.provider._max_persisted_tokens = 1
        session_context.set_current_chat_session_id("")

        asyncio.run(self.provider.authorize(self.client, SimpleNamespace()))
        first_code = next(iter(self.provider.auth_codes))
        first_token = asyncio.run(self.provider.exchange_authorization_code(self.client, first_code))

        asyncio.run(self.provider.authorize(self.client, SimpleNamespace()))
        second_code = next(iter(self.provider.auth_codes))
        second_token = asyncio.run(self.provider.exchange_authorization_code(self.client, second_code))
        self.provider._persist_state()

        self.assertIn(first_token.access_token, self.provider.access_tokens)
        self.assertIn(second_token.access_token, self.provider.access_tokens)
        self.assertEqual(len(self.provider.access_tokens), 2)

    def test_restart_preserves_refresh_token_for_expired_access_token(self) -> None:
        self.provider._max_persisted_tokens = 0
        session_context.set_current_chat_session_id("")
        resource = "https://mcp.example.com/mcp"
        asyncio.run(self.provider.authorize(self.client, SimpleNamespace(resource=resource)))
        auth_code = next(iter(self.provider.auth_codes))
        token = asyncio.run(self.provider.exchange_authorization_code(self.client, auth_code))
        self.provider.access_tokens[token.access_token].expires_at = 0

        self.provider._persist_state()

        restarted_provider = server_config.PersistentInMemoryOAuthProvider(storage_path=self.storage_path)
        refresh_token_str = restarted_provider._access_to_refresh_map[token.access_token]
        refresh_token = asyncio.run(restarted_provider.load_refresh_token(self.client, refresh_token_str))

        self.assertIsNotNone(refresh_token)
        self.assertIsNone(asyncio.run(restarted_provider.load_access_token(token.access_token)))
        self.assertIn(refresh_token_str, restarted_provider.refresh_tokens)

        rotated = asyncio.run(
            restarted_provider.exchange_refresh_token(self.client, refresh_token, ["mcp:access"])
        )
        self.assertEqual(restarted_provider.access_tokens[rotated.access_token].resource, resource)

    def test_concurrent_shared_token_requests_keep_distinct_transport_contexts(self) -> None:
        session_context.set_current_chat_session_id("chat-original")
        asyncio.run(self.provider.authorize(self.client, SimpleNamespace()))
        auth_code = next(iter(self.provider.auth_codes))
        token = asyncio.run(self.provider.exchange_authorization_code(self.client, auth_code))

        async def load_for(session_id: str) -> str:
            session_context.set_current_chat_session_id(session_id)
            await asyncio.sleep(0)
            await self.provider.load_access_token(token.access_token)
            return session_context.get_current_chat_session_id()

        async def run_both() -> list[str]:
            return await asyncio.gather(load_for("chat-one"), load_for("chat-two"))

        results = asyncio.run(run_both())
        self.assertCountEqual(results, ["chat-one", "chat-two"])


class ResourceStampingTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)
        self.storage_path = Path(self.tempdir.name) / "oauth-state.json"
        session_context.set_current_chat_session_id("")
        session_context.set_current_access_token("")
        self.provider = server_config.PersistentInMemoryOAuthProvider(storage_path=self.storage_path)
        self.client = OAuthClientInformationFull(client_id="windows")
        asyncio.run(self.provider.register_client(self.client))

    def _authorize_with_resource(self, resource: str) -> str:
        """Run authorize with a resource param and return the auth code string."""
        params = SimpleNamespace(resource=resource)
        asyncio.run(self.provider.authorize(self.client, params))
        return next(iter(self.provider.auth_codes))

    def test_resource_stamped_on_access_token_after_code_exchange(self) -> None:
        resource = "https://mcp.example.com/mcp"
        auth_code = self._authorize_with_resource(resource)

        self.assertIn(auth_code, self.provider._auth_code_resource_map)
        self.assertEqual(self.provider._auth_code_resource_map[auth_code], resource)

        token = asyncio.run(self.provider.exchange_authorization_code(self.client, auth_code))

        access_token_obj = self.provider.access_tokens.get(token.access_token)
        self.assertIsNotNone(access_token_obj)
        self.assertEqual(access_token_obj.resource, resource)
        self.assertNotIn(auth_code, self.provider._auth_code_resource_map)

    def test_resource_propagated_through_refresh_token_exchange(self) -> None:
        resource = "https://mcp.example.com/mcp"
        auth_code = self._authorize_with_resource(resource)
        token = asyncio.run(self.provider.exchange_authorization_code(self.client, auth_code))

        # Confirm resource was stamped on the initial access token
        initial_access_obj = self.provider.access_tokens.get(token.access_token)
        self.assertIsNotNone(initial_access_obj)
        self.assertEqual(initial_access_obj.resource, resource)

        # Get the refresh token object to pass into refresh exchange
        refresh_token_str = self.provider._access_to_refresh_map[token.access_token]
        refresh_token_obj = self.provider.refresh_tokens.get(refresh_token_str)
        self.assertIsNotNone(refresh_token_obj)

        new_token = asyncio.run(
            self.provider.exchange_refresh_token(self.client, refresh_token_obj, ["mcp:access"])
        )

        new_access_token_obj = self.provider.access_tokens.get(new_token.access_token)
        self.assertIsNotNone(new_access_token_obj)
        self.assertEqual(new_access_token_obj.resource, resource)

    def test_no_resource_when_authorize_has_no_resource_param(self) -> None:
        asyncio.run(self.provider.authorize(self.client, SimpleNamespace()))
        auth_code = next(iter(self.provider.auth_codes))

        self.assertNotIn(auth_code, self.provider._auth_code_resource_map)

        token = asyncio.run(self.provider.exchange_authorization_code(self.client, auth_code))

        access_token_obj = self.provider.access_tokens.get(token.access_token)
        self.assertIsNotNone(access_token_obj)
        self.assertIsNone(access_token_obj.resource)

    def test_resource_map_pruned_after_auth_code_expires(self) -> None:
        resource = "https://mcp.example.com/mcp"
        auth_code = self._authorize_with_resource(resource)

        self.provider.auth_codes.clear()
        self.provider._prune_session_maps()

        self.assertNotIn(auth_code, self.provider._auth_code_resource_map)

    def test_resource_map_persisted_and_reloaded(self) -> None:
        resource = "https://mcp.example.com/mcp"
        auth_code = self._authorize_with_resource(resource)

        provider2 = server_config.PersistentInMemoryOAuthProvider(storage_path=self.storage_path)
        self.assertIn(auth_code, provider2._auth_code_resource_map)
        self.assertEqual(provider2._auth_code_resource_map[auth_code], resource)


class PersistentStaticClientRedirectTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)
        self.storage_path = Path(self.tempdir.name) / "oauth-state.json"

    def _provider(self, redirects):
        return server_config.PersistentStaticClientOAuthProvider(
            storage_path=self.storage_path,
            pre_registered_client_id="shared",
            pre_registered_redirect_uris=redirects,
        )

    def test_new_redirect_survives_restart_without_revoking_existing_tokens(self) -> None:
        original_redirects = [
            "https://chatgpt.com/connector/oauth/connector",
            "https://claude.ai/api/mcp/auth_callback",
        ]
        google_redirect = (
            "https://oauth-redirect.googleusercontent.com/r/user_bound_custom-mcp-example"
        )
        initial = self._provider(original_redirects)
        initial.clients["shared"] = OAuthClientInformationFull(
            client_id="shared",
            redirect_uris=original_redirects,
            client_secret="previous-secret",
        )
        initial.clients["other-client"] = OAuthClientInformationFull(
            client_id="other-client", redirect_uris=["https://other.test/callback"]
        )
        initial.access_tokens["existing-access"] = AccessToken(token="existing-access")
        initial.refresh_tokens["existing-refresh"] = RefreshToken(token="existing-refresh")
        initial._access_to_refresh_map["existing-access"] = "existing-refresh"
        initial._refresh_to_access_map["existing-refresh"] = "existing-access"
        initial._access_token_session_map["existing-access"] = "chat-existing"
        initial._persist_state()

        updated_redirects = original_redirects + [google_redirect]
        updated = self._provider(updated_redirects)
        self.assertEqual(updated.clients["shared"].redirect_uris, updated_redirects)
        self.assertEqual(updated.clients["shared"].client_secret, "previous-secret")
        self.assertIn("other-client", updated.clients)
        self.assertIn("existing-access", updated.access_tokens)
        self.assertIn("existing-refresh", updated.refresh_tokens)
        self.assertEqual(
            updated.resolve_chat_session_for_access_token("existing-access"),
            "chat-existing",
        )

        restarted = self._provider(updated_redirects)
        self.assertEqual(restarted.clients["shared"].redirect_uris, updated_redirects)
        self.assertIn("existing-access", restarted.access_tokens)

    def test_configured_redirects_replace_stale_persisted_redirects(self) -> None:
        initial = self._provider(["https://old.test/callback"])
        initial.clients["shared"] = OAuthClientInformationFull(
            client_id="shared", redirect_uris=["https://old.test/callback"]
        )
        initial._persist_state()

        updated = self._provider(["https://new.test/callback"])
        self.assertEqual(
            updated.clients["shared"].redirect_uris, ["https://new.test/callback"]
        )


class OAuthSecretFileTests(unittest.TestCase):
    def test_restart_loads_secret_file_without_exported_secret(self):
        from config.loader import build_config

        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "client-secret.txt"
            path.write_text("existing-client-secret\n", encoding="utf-8-sig")
            with patch.dict("os.environ", {"OAUTH_ENABLED": "true", "OAUTH_CLIENT_SECRET_FILE": str(path)}, clear=True):
                config = build_config("127.0.0.1", 8000)
            self.assertEqual(config.oauth_client_secret, "existing-client-secret")

    def test_explicit_secret_takes_precedence_over_file(self):
        from config.loader import build_config

        with patch.dict("os.environ", {"OAUTH_CLIENT_SECRET": "explicit-secret", "OAUTH_CLIENT_SECRET_FILE": "missing-file"}, clear=True):
            self.assertEqual(build_config("127.0.0.1", 8000).oauth_client_secret, "explicit-secret")

    def test_missing_or_empty_secret_file_reports_configuration_error(self):
        from config.loader import build_config

        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "client-secret.txt"
            with patch.dict("os.environ", {"OAUTH_CLIENT_SECRET_FILE": str(path)}, clear=True):
                with self.assertRaisesRegex(ValueError, "Cannot read OAUTH_CLIENT_SECRET_FILE"):
                    build_config("127.0.0.1", 8000)
                path.write_text("\n", encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "OAUTH_CLIENT_SECRET_FILE is empty"):
                    build_config("127.0.0.1", 8000)


if __name__ == "__main__":
    unittest.main()
