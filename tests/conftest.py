"""Round 18: test→real-vault isolation, enforced for the whole suite.

Root cause this closes: several core modules used to bind DB_PATH /
SETTINGS_PATH at import time (`from core.database import DB_PATH`), so a test
fixture that patched core.database.DB_PATH still left security/gateway/
oauth-manager/memory writing approvals and OAuth state into the REAL
vault/agent.db and vault/settings.json. The modules now read those paths
dynamically through `core.database` / `core.agent_config`, and this autouse
fixture points every persistent-state constant at a per-test tmp directory.

Ordering matters: this fixture runs BEFORE any test-level monkeypatch, so a
test that deliberately re-points a path still wins.

If you add a new module that derives paths from vault/, make it read
core.database / core.agent_config dynamically instead of from-importing,
and add its constant here.
"""
import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))


@pytest.fixture(autouse=True)
def _isolate_persistent_state(tmp_path, monkeypatch):
    import core.agent_config as agent_config
    import core.database as database
    import core.gateway as gateway
    import core.memory as memory
    import core.oauth.manager as oauth_manager
    import core.security as security
    import server as server_module

    vault = tmp_path / "vault"
    vault.mkdir()

    monkeypatch.setattr(database, "VAULT_DIR", vault)
    monkeypatch.setattr(database, "DB_PATH", vault / "agent.db")

    monkeypatch.setattr(agent_config, "VAULT_DIR", vault)
    monkeypatch.setattr(agent_config, "SETTINGS_PATH", vault / "settings.json")

    monkeypatch.setattr(memory, "VAULT_DIR", vault)

    # security.py binds its own SETTINGS_PATH (tier, approval base URL) at
    # import time — without this, a tier change in a test hit the real vault.
    monkeypatch.setattr(security, "VAULT_DIR", vault)
    monkeypatch.setattr(security, "SETTINGS_PATH", vault / "settings.json")

    monkeypatch.setattr(gateway, "VAULT_DIR", vault)
    monkeypatch.setattr(gateway, "SCRIBBLE_PATH", vault / "00_Scribble.md")

    # Never generate or consume the real encryption.key.
    monkeypatch.setattr(oauth_manager, "VAULT_DIR", vault)
    monkeypatch.setattr(oauth_manager, "ENCRYPTION_KEY_PATH", vault / "encryption.key")

    # server.py from-imports DB_PATH from core.database and derives its own
    # VAULT_DIR/SCRIBBLE_PATH/VAULT_SETTINGS_PATH at import time — a fresh
    # checkout therefore resolves them to THAT checkout's (empty) vault,
    # which broke server-driven tests and polluted the checkout. Same
    # isolation net as the modules above: repoint server's constants at the
    # tmp vault per test (test-level patches can still override).
    monkeypatch.setattr(server_module, "DB_PATH", vault / "agent.db")
    monkeypatch.setattr(server_module, "VAULT_DIR", vault)
    monkeypatch.setattr(server_module, "SCRIBBLE_PATH", vault / "00_Scribble.md")
    monkeypatch.setattr(server_module, "VAULT_SETTINGS_PATH", vault / "settings.json")

    # What one test found about memory and WhatsApp isn't the next one's.
    import core.health as health
    health.forget()
    import core.number_check as number_check
    number_check._asked.clear()

    # The scheduler's settings (time zone, limits) and the team members
    # (core/team.py) live in the vault too.
    import core.scheduler as scheduler_module
    import core.team as team_module
    monkeypatch.setattr(scheduler_module, "VAULT_DIR", vault)
    monkeypatch.setattr(team_module, "TEAM_DIR", vault / "team")

    # Long-term memory (Hindsight) and OpenConnector's admin API are real
    # services on the developer's machine: a test that runs the agent must
    # never save test chatter into someone's memory, or touch their OC
    # accounts. Port 9 (discard) refuses connections at once. Tests that
    # exercise these clients patch them directly.
    monkeypatch.setenv("FREEHAND_HINDSIGHT_URL", "http://127.0.0.1:9")
    # Moving memories to each person's store waits in the background; tests
    # of it call core/memory_stores.py directly.
    import core.memory_stores as memory_stores
    monkeypatch.setattr(memory_stores, "start", lambda: None)
    import core.long_memory as long_memory
    monkeypatch.setattr(long_memory, "_quick_until", 0.0)
    monkeypatch.setattr(long_memory, "_gave_up", 0)
    # Never poll a real Telegram bot from a test.
    monkeypatch.setenv("FREEHAND_TELEGRAM_POLLING", "0")
    import core.oauth.open_connector as open_connector
    monkeypatch.setattr(open_connector, "_load_admin_token", lambda: None)
    # Composio too: core/oauth/composio.py loads the developer's .env into
    # the environment when imported, so without this a test that asks for
    # a Facebook connection made a real one with the real key, and saved it
    # in the real vault (found 6 December 2026). Tests that exercise
    # Composio set their own fake key and patch its client.
    import core.oauth.composio as composio
    from core.tools import composio_registry
    monkeypatch.setattr(composio, "VAULT_DIR", vault)
    monkeypatch.setattr(composio, "IDENTITY_PATH", vault / "composio_identity.json")
    monkeypatch.setattr(composio, "ACCOUNTS_PATH", vault / "composio_accounts.json")
    monkeypatch.setattr(composio, "PENDING_PATH", vault / "composio_pending.json")
    monkeypatch.setattr(composio, "BASE_URL", "http://127.0.0.1:9")
    monkeypatch.setattr(composio_registry, "VAULT_DIR", vault)
    monkeypatch.setattr(composio_registry, "STORAGE_PATH", vault / "composio_tool_registry.json")
    for name in ("COMPOSIO_API_KEY", *composio.SERVICE_AUTH_CONFIG_ENV.values()):
        monkeypatch.delenv(name, raising=False)

    # The tmp DB always exists and always has the full schema, so any code
    # path (security, gateway, OAuth manager, MCP, server endpoints) that
    # opens core.database.DB_PATH sees a valid, EMPTY database — never the
    # real one, and never a schema-less file.
    database.init_db().close()
