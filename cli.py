import typer
from pathlib import Path
import sys
import threading
import webbrowser
from datetime import date

app = typer.Typer(
    help="FreeHand CLI - Local AI agent system with Tailscale access",
    add_completion=False
)

def _get_project_root() -> Path:
    """Get the project root directory."""
    return Path(__file__).parent


def _initialize_workspace(verbose: bool = True) -> None:
    """Create FreeHand's persistent workspace if it does not exist yet."""
    project_root = _get_project_root()

    sys.path.insert(0, str(project_root))
    from core.database import init_db

    if verbose:
        typer.echo("Initializing FreeHand...")

    conn = init_db()
    if verbose:
        typer.echo("   [OK] Database initialized at " + str(project_root / "vault" / "agent.db"))
    conn.close()

    vault_dir = project_root / "vault"
    vault_dir.mkdir(exist_ok=True)

    scribble_path = vault_dir / "00_Scribble.md"
    if not scribble_path.exists():
        scribble_content = """# 00_Scribble

> Agent scratchpad for quick notes and ideas

## Quick Notes

- [ ] Task to remember
- [ ] Idea to explore
- [ ] Question to investigate

## Recent Activity

### {date}
- Agent initialized

---

*This file serves as the agent's working memory. Use it for:*
- *Quick notes during agent operation*
- *Temporarily storing information between tasks*
- *Tracking ongoing investigations*
"""
        scribble_path.write_text(scribble_content.format(date=date.today().isoformat()))
        if verbose:
            typer.echo("   [OK] Created " + str(scribble_path))
    elif verbose:
        typer.echo("   - Vault already exists at " + str(vault_dir))


@app.command()
def init():
    """Initialize FreeHand's database and local vault (safe to repeat)."""
    _initialize_workspace(verbose=True)

    typer.echo("FreeHand initialization complete!")
    typer.echo("")
    typer.echo("Next steps:")
    typer.echo("   - Start FreeHand: freehand start")
    typer.echo("   - Access locally: http://localhost:8000")
    typer.echo('   - On a phone or another device: open FreeHand, choose "Show all settings')
    typer.echo('     and tools", then "Phones and other devices"')


def _run_server(host: str, port: int) -> None:
    """Run the FastAPI application with the requested bind address."""
    import os
    import uvicorn

    # So FreeHand knows whether other devices can reach it, and on which
    # port (core/other_devices.py, the "Phones and other devices" page).
    os.environ["FREEHAND_LISTEN"] = host
    os.environ["FREEHAND_PORT"] = str(port)
    uvicorn.run("server:app", host=host, port=port, log_level="info")


def _say_how_other_devices_reach_it(host: str, port: int) -> None:
    """When FreeHand listens beyond this computer: its addresses on the
    network, and where to make a sign-in link for another device."""
    if host in {"127.0.0.1", "localhost", "::1"}:
        return
    sys.path.insert(0, str(_get_project_root()))
    from core import other_devices

    addresses = other_devices.network_addresses()
    if addresses:
        typer.echo("Other devices on your network can open FreeHand at:")
        for address in addresses:
            typer.echo(f"   http://{address}:{port}")
    typer.echo('To sign in on a phone or another device: on this computer, open FreeHand, choose '
               '"Show all settings and tools", then "Phones and other devices".')


@app.command()
def start(
    host: str = typer.Option(
        "127.0.0.1",
        "--host",
        help="Address to listen on. Use 0.0.0.0 for access from another device.",
    ),
    port: int = typer.Option(8000, "--port", min=1, max=65535),
    open_browser: bool = typer.Option(
        True,
        "--open/--no-open",
        help="Open the FreeHand web interface in your browser.",
    ),
):
    """Initialize FreeHand, start the local server, and open the web interface."""
    _initialize_workspace(verbose=False)

    browser_host = "127.0.0.1" if host in {"0.0.0.0", "::"} else host
    url = f"http://{browser_host}:{port}"
    typer.echo(f"Starting FreeHand at {url}")
    _say_how_other_devices_reach_it(host, port)
    typer.echo("Press Ctrl+C to stop")

    if open_browser:
        browser_timer = threading.Timer(1.0, webbrowser.open, args=(url,))
        browser_timer.daemon = True
        browser_timer.start()

    _run_server(host, port)


@app.command()
def serve(
    host: str = typer.Option("0.0.0.0", "--host"),
    port: int = typer.Option(8000, "--port", min=1, max=65535),
):
    """Start only the server (advanced/headless use; does not open a browser)."""
    typer.echo(f"Starting FreeHand server on http://{host}:{port}")
    _say_how_other_devices_reach_it(host, port)
    typer.echo("Press Ctrl+C to stop")
    _run_server(host, port)


@app.command("sign-in")
def sign_in():
    """Make a one-time link that signs you in on this computer.

    For when FreeHand's page asks you to sign in on its own computer. Only
    somebody who can run commands here can make one.
    """
    import os
    sys.path.insert(0, str(_get_project_root()))
    from core import other_devices, people, sessions

    made = sessions.make_link(people.OWNER_ID, minutes=other_devices.LINK_MINUTES)
    port = os.environ.get("FREEHAND_PORT") or other_devices.DEFAULT_PORT
    typer.echo(f"Open this in your browser, on this computer. It works once, within {made['minutes']} minutes:")
    typer.echo(f"http://localhost:{port}{made['link']}")
    typer.echo("It signs you in as FreeHand's owner, so don't send it to anyone.")


@app.command()
def sweep():
    """Run an immediate scribble sweep."""
    import sys
    sys.path.insert(0, str(_get_project_root()))
    from core.scheduler import process_scribble
    result = process_scribble()
    typer.echo("Sweep complete:")
    typer.echo("  Processed:  " + str(result["processed"]) + " entry(ies)")
    typer.echo("  Tasks created: " + str(result["tasks_created"]))
    typer.echo("  Threads updated: " + str(result["threads_updated"]))


@app.command()
def gateway(subcommand: str = typer.Argument(help="status|start|stop|pair|secret"), phone: str = typer.Argument(default="")):
    """Manage the remote chat gateway (Telegram, Slack, WhatsApp)."""
    import sys
    sys.path.insert(0, str(_get_project_root()))
    from core.gateway import get_gateway_status, _get_bridge_url

    if subcommand == "status":
        status = get_gateway_status()
        typer.echo("Gateway Status:")
        typer.echo("  Tier: " + status["tier"])
        typer.echo("  Pending approvals: " + str(status["pending_approvals"]))
        typer.echo("")
        tg = status["telegram"]
        typer.echo("  Telegram: " + ("configured" if tg["configured"] else "not configured"))
        sk = status["slack"]
        typer.echo("  Slack: " + ("configured" if sk["configured"] else "not configured"))
        wa = status["whatsapp"]
        typer.echo("  WhatsApp: " + ("linked" if wa["auth_exists"] else "not linked"))
        typer.echo("  Bridge secret: " + ("set" if wa.get("bridge_secret_set") else "NOT SET - run: freehand gateway secret"))
        typer.echo("  Bridge port: " + str(status["bridge_port"]))

    elif subcommand == "start":
        typer.echo("Starting gateway...")
        typer.echo("  Telegram/Slack webhooks: enabled (configure tokens in settings)")
        typer.echo("  WhatsApp bridge: run 'npm start' in the freehand/bridge directory")
        typer.echo("  Status: freehand gateway status")

    elif subcommand == "stop":
        typer.echo("Gateway stopped.")

    elif subcommand == "pair":
        if not phone:
            typer.echo("Usage: freehand gateway pair <phone_number>")
            raise SystemExit(1)
        import asyncio
        from core.gateway import handle_whatsapp_pair
        result = asyncio.run(handle_whatsapp_pair(phone))
        if result.get("error") == "risk_not_accepted":
            typer.echo("Before you link: this isn't an official WhatsApp connection.")
            typer.echo("WhatsApp doesn't support linking programs like FreeHand, and it may be against")
            typer.echo("WhatsApp's terms. WhatsApp could disconnect FreeHand or block the number at any")
            typer.echo("time. If you link your own number and it's blocked, you lose your own WhatsApp.")
            if not typer.confirm("I understand, and I want to link WhatsApp anyway"):
                typer.echo("Nothing was linked.")
                raise SystemExit(1)
            result = asyncio.run(handle_whatsapp_pair(phone, understood=True))
        if "code" in result:
            typer.echo("Linking code for " + result["phone"] + ": " + result["code"])
            typer.echo("On the phone with that number, open WhatsApp, then Settings, Linked devices,")
            typer.echo("Link a device, 'Link with phone number instead', and type the code.")
            typer.echo("")
            typer.echo("Linked your own number? Talk to FreeHand in your 'Message yourself' chat.")
            typer.echo("Linked a separate number? Add your own number to whatsapp_allow_from,")
            typer.echo("in the web console under Chat apps, WhatsApp, step 3.")
        elif result.get("error") == "Bridge unavailable":
            typer.echo("The WhatsApp bridge is not running. In the freehand/bridge folder, run: npm start")
        else:
            typer.echo("Could not get a code: " + result.get("error", "unknown error"))

    elif subcommand == "secret":
        # The shared secret between FreeHand and the WhatsApp bridge. Created
        # once; printed so it can go into freehand/bridge/.env.
        import secrets as _secrets
        from core import agent_config
        settings = agent_config._load_settings()
        secret = str(settings.get("bridge_secret", "")).strip()
        if not secret:
            secret = _secrets.token_urlsafe(32)
            settings["bridge_secret"] = secret
            agent_config._save_settings(settings)
            typer.echo("Created a new bridge secret and saved it in FreeHand's settings.")
        typer.echo("Put this line in freehand/bridge/.env, then restart the bridge:")
        typer.echo("BRIDGE_SECRET=" + secret)

    else:
        typer.echo("Usage: freehand gateway [status|start|stop|pair <phone>|secret]")


# ── Connection commands ──────────────────────────────────────────────────────────

@app.command()
def connect(service: str = typer.Argument(help="Service: google, microsoft, zoom, instagram, slack, facebook, email"),
            label: str = typer.Option("default", "--label", "-l", help="Account label (e.g. work, personal)")):
    """Connect a service via OAuth or token."""
    import sys
    sys.path.insert(0, str(_get_project_root()))
    from core.oauth.router import _get_redirect_uri
    from core.oauth.providers import get_connector
    from core.oauth.manager import get_connection

    oc_apps = {
        "google": ["Gmail", "Google Calendar", "Google Sheets"],
        "microsoft": ["Outlook", "Outlook Calendar"],
        "zoom": ["Zoom"],
        "instagram": ["Instagram"],
        "slack": ["Slack"],
    }
    if service in oc_apps:
        # Nov 2026: these accounts live in OpenConnector. FreeHand's console
        # starts the sign-in, so nobody needs OpenConnector's admin page.
        typer.echo(f"{service.capitalize()} accounts connect in the FreeHand console.")
        typer.echo("Open Connections and choose:")
        for app_name in oc_apps[service]:
            typer.echo(f"  Connect {app_name}")
        typer.echo(f"When asked for the account name, enter '{label}'.")
        raise SystemExit(0)

    conn = get_connection(service, label)
    if conn:
        typer.echo(f"Already connected: {service} ({label})")
        typer.echo(f"  Scopes: {conn['scopes']}")
        typer.echo(f"  Connected: {conn['connected_at']}")
        raise SystemExit(0)

    if service not in ("google", "microsoft", "zoom", "facebook", "instagram", "github", "email"):
        typer.echo(f"Unknown service: {service}")
        typer.echo("Available: google, microsoft, zoom, facebook, instagram, github, email")
        raise SystemExit(1)

    connector = get_connector(service)
    if not connector:
        if service == "github":
            # Round 14: the static GitHub PAT connector was dropped. GitHub
            # now connects through OpenConnector (OC) with a fine-grained
            # PAT via the api_key connection, and FreeHand's oc_github_*
            # tools dispatch through it.
            typer.echo("GitHub moved to OpenConnector in Round 14.")
            typer.echo("")
            typer.echo("To connect GitHub:")
            typer.echo("  1. Create a fine-grained PAT at")
            typer.echo("     https://github.com/settings/personal-access-tokens?policy_type=fine_grained")
            typer.echo("  2. Register it in FreeHand's vault:")
            typer.echo('     freehand credential add github --label default --token <PAT>')
            typer.echo("  3. Connect it in OpenConnector (see docs/integrations/open-connector.md).")
            raise SystemExit(0)
        elif service == "email":
            host = typer.prompt("IMAP/SMTP Host")
            port = typer.prompt("Port (993 for SSL, 587 for TLS)", default="993")
            username = typer.prompt("Username (email address)")
            password = typer.prompt("Password", hide_input=True)
            use_ssl = typer.confirm("Use SSL?", default=True)
            typer.echo(f"Email configured: {username}@{host}")
        else:
            typer.echo(f"To connect {service}, open the FreeHand web UI at http://localhost:8000")
            typer.echo(f"Go to the Connections panel and click Connect.")
        raise SystemExit(0)

    typer.echo(f"Connecting to {connector.name} ({label})...")
    typer.echo(f"Open this URL in your browser:")
    import asyncio
    from fastapi.testclient import TestClient
    from server import app as server_app
    from server import get_or_create_api_key
    client = TestClient(server_app, headers={"X-API-Key": get_or_create_api_key()})
    resp = client.get(f"/api/integrations/{service}/authorize?label={label}")
    if resp.status_code == 200:
        data = resp.json()
        typer.echo("")
        typer.echo(data["authorize_url"])
        typer.echo("")
        typer.echo("After authorizing, the callback will complete the connection.")
    else:
        typer.echo(f"Error: {resp.status_code} - {resp.text}")
        raise SystemExit(1)


@app.command()
def connections():
    """List all connected services."""
    import sys
    sys.path.insert(0, str(_get_project_root()))
    from core.oauth.manager import list_connections
    conns = list_connections()
    if not conns:
        typer.echo("No connections. Use 'freehand connect <service>' to add one.")
        return
    typer.echo(f"{'Service':<15} {'Label':<12} {'Status':<10} {'Connected At'}")
    typer.echo("-" * 65)
    for c in conns:
        typer.echo(f"{c['service']:<15} {c['label']:<12} {c['status']:<10} {c['connected_at']}")


@app.command()
def rename(
    service: str = typer.Argument(),
    old_label: str = typer.Option(..., "--from", help="Current label"),
    new_label: str = typer.Option(..., "--to", help="New label"),
):
    """Rename a connection's label (e.g. 'dbsa' -> 'shazacin')."""
    import sys
    sys.path.insert(0, str(_get_project_root()))
    from core.oauth.manager import rename_connection_label
    ok = rename_connection_label(service, old_label, new_label)
    if ok:
        typer.echo(f"Renamed: {service} ({old_label}) -> ({new_label})")
    else:
        typer.echo(f"No connection found: {service} ({old_label})")
        raise SystemExit(1)


@app.command()
def disconnect(service: str = typer.Argument(), label: str = typer.Option("default", "--label", "-l")):
    """Disconnect a service."""
    import sys
    sys.path.insert(0, str(_get_project_root()))
    from core.oauth.manager import delete_connection
    deleted = delete_connection(service, label)
    if deleted:
        typer.echo(f"Disconnected: {service} ({label})")
    else:
        typer.echo(f"Not connected: {service} ({label})")
        raise SystemExit(1)


@app.command()
def test(service: str = typer.Argument(), label: str = typer.Option("default", "--label", "-l")):
    """Test if a connection is still valid."""
    import sys
    sys.path.insert(0, str(_get_project_root()))
    from core.oauth.manager import get_connection
    from core.oauth.providers import get_connector

    conn = get_connection(service, label)
    if not conn:
        typer.echo(f"Not connected: {service} ({label})")
        raise SystemExit(1)

    connector = get_connector(service)
    if not connector:
        typer.echo(f"No connector for: {service}")
        raise SystemExit(1)

    import asyncio
    valid = asyncio.run(connector.test(conn["token_data"]))
    if valid:
        typer.echo(f"{service.title()} ({label}): Connected and valid")
    else:
        typer.echo(f"{service.title()} ({label}): Connection invalid — reconnect required")
        raise SystemExit(1)


# ── Shared OAuth app commands (Round 8) ─────────────────────────────────
# Tracy-managed registry of FreeHand-owned shared OAuth apps. Each entry
# holds a client_id + Fernet-encrypted client_secret in broker_config.json.
# `add` / `remove` / `list` round-trip the registry. `list` NEVER displays
# secrets — only client_id + scopes + audit metadata.

shared_app_app = typer.Typer(help="Manage FreeHand-managed shared OAuth apps (Round 8 tier-1b).")


def _shared_app_imports():
    """Lazy import — keeps the CLI boot path fast."""
    import sys
    sys.path.insert(0, str(_get_project_root()))
    from core.oauth import shared_apps as _sa
    return _sa


@shared_app_app.command("add")
def shared_app_add(
    service: str = typer.Argument(..., help="Service id (e.g. slack, github, notion)"),
    client_id: str = typer.Option(..., "--client-id", help="OAuth client_id from the developer portal"),
    client_secret: str = typer.Option(..., "--client-secret", help="OAuth client_secret — encrypted on disk, never displayed"),
    scopes: str = typer.Option("", "--scopes", help="Comma-separated OAuth scopes (e.g. 'chat:write,channels:read')"),
    registered_by: str = typer.Option("tracy", "--registered-by", help="Audit: who registered this app"),
    config_id: str = typer.Option("", "--config-id", help="Provider login configuration id (for example Meta config_id)"),
):
    """Register a FreeHand-managed shared OAuth app. The client_secret is
    Fernet-encrypted in vault/broker_config.json immediately on write."""
    if not client_id.strip() or not client_secret.strip():
        typer.echo("client_id and client_secret are required (non-empty).")
        raise SystemExit(1)
    sa = _shared_app_imports()
    scope_list = [s.strip() for s in scopes.split(",") if s.strip()] if scopes else []
    entry = sa.add_shared_app(
        service=service,
        client_id=client_id,
        client_secret=client_secret,
        scopes=scope_list,
        registered_by=registered_by,
        config_id=config_id,
    )
    typer.echo(f"Added shared app: {entry['service']}")
    typer.echo(f"  client_id:  {entry['client_id']}")
    typer.echo(f"  scopes:     {', '.join(entry['scopes']) or '(none)'}")
    if entry.get("config_id"):
        typer.echo(f"  config_id:  {entry['config_id']}")
    typer.echo(f"  registered: {entry['registered_at']} by {entry['registered_by']}")
    typer.echo("")
    typer.echo("Secret is encrypted on disk. Use 'freehand shared-app list' to view metadata.")


@shared_app_app.command("list")
def shared_app_list():
    """List all registered shared apps. Secrets are NEVER displayed."""
    sa = _shared_app_imports()
    entries = sa.list_shared_apps()
    if not entries:
        typer.echo("No shared apps registered. Use 'freehand shared-app add <service>' to add one.")
        return
    typer.echo(f"{'Service':<15} {'Client ID':<30} {'Scopes':<40} {'Registered':<20}")
    typer.echo("-" * 105)
    for e in entries:
        scopes_str = ",".join(e["scopes"][:3])
        if len(e["scopes"]) > 3:
            scopes_str += f" (+{len(e['scopes']) - 3} more)"
        typer.echo(f"{e['service']:<15} {e['client_id']:<30} {scopes_str:<40} {e['registered_by']}")


@shared_app_app.command("remove")
def shared_app_remove(
    service: str = typer.Argument(..., help="Service id to remove"),
):
    """Remove a shared app entry. The user secret on the developer portal
    is unaffected — this only removes the local copy from the FreeHand vault."""
    sa = _shared_app_imports()
    if sa.remove_shared_app(service):
        typer.echo(f"Removed shared app: {service}")
    else:
        typer.echo(f"No shared app registered for: {service}")
        raise SystemExit(1)


app.add_typer(shared_app_app, name="shared-app")


# ── Credential store commands (Round 10 PR 2) ──────────────────────────
# Per-service, per-label credentials. Tracy can wire two GitHub accounts
# (work, personal) or two Slack workspaces under different labels.
# Secrets are Fernet-encrypted on disk; list NEVER displays them.

credential_app = typer.Typer(help="Manage FreeHand credentials (Round 10 PR 2: multi-credential, Fernet-encrypted).")


def _credential_imports():
    """Lazy import — keeps CLI boot path fast."""
    import sys
    sys.path.insert(0, str(_get_project_root()))
    from core.oauth import credential_store as _cs
    return _cs


@credential_app.command("add")
def credential_add(
    service: str = typer.Argument(..., help="Service id (e.g. github, slack, notion, anthropic)"),
    token: str = typer.Option(..., "--token", help="API key / token / OAuth access token — Fernet-encrypted on disk, never displayed"),
    label: str = typer.Option("default", "--label", "-l", help="Account label (e.g. work, personal, default)"),
    registered_by: str = typer.Option("tracy", "--registered-by", help="Audit: who registered this credential"),
):
    """Register a FreeHand credential (API key, PAT, or OAuth token).

    Secrets are Fernet-encrypted in vault/credential_store.json
    immediately on write. The CLI never displays secrets in any
    output.
    """
    if not token.strip():
        typer.echo("Token is required (non-empty).")
        raise SystemExit(1)
    cs = _credential_imports()
    entry = cs.add(
        service=service,
        label=label,
        secret=token,
        auth_type="api_key",  # CLI 'add' is for API keys; OAuth tokens come from the dance
        registered_by=registered_by,
    )
    typer.echo(f"Added credential: {entry['service']}/{entry['label']}")
    typer.echo(f"  auth_type:    {entry['auth_type']}")
    typer.echo(f"  registered:   {entry['registered_at']} by {entry['registered_by']}")
    typer.echo("")
    typer.echo("Secret is encrypted on disk. Use 'freehand credential list' to view metadata.")


@credential_app.command("list")
def credential_list():
    """List all registered credentials. Secrets are NEVER displayed."""
    cs = _credential_imports()
    entries = cs.list_all()
    if not entries:
        typer.echo("No credentials registered. Use 'freehand credential add <service> --token <key>' to add one.")
        return
    typer.echo(f"{'Service':<15} {'Label':<15} {'Auth Type':<12} {'Registered':<20}")
    typer.echo("-" * 62)
    for e in entries:
        typer.echo(f"{e['service']:<15} {e['label']:<15} {e['auth_type']:<12} {e['registered_by']}")


@credential_app.command("remove")
def credential_remove(
    service: str = typer.Argument(..., help="Service id to remove"),
    label: str = typer.Option("default", "--label", "-l", help="Account label"),
):
    """Remove a credential. The token on the provider's portal is unaffected —
    this only removes the local copy from the FreeHand vault.
    """
    cs = _credential_imports()
    if cs.remove(service, label):
        typer.echo(f"Removed credential: {service}/{label}")
    else:
        typer.echo(f"No credential registered for: {service}/{label}")
        raise SystemExit(1)


@credential_app.command("rename")
def credential_rename(
    service: str = typer.Argument(..., help="Service id"),
    from_label: str = typer.Option(..., "--from", help="Current label"),
    to_label: str = typer.Option(..., "--to", help="New label"),
):
    """Move a credential from one label to another. Same shape as Round 6.1's
    `freehand rename` for OAuth connections. Useful when the user picked
    the wrong label at connect time.
    """
    cs = _credential_imports()
    if cs.rename(service, from_label, to_label):
        typer.echo(f"Renamed: {service}/{from_label} -> {service}/{to_label}")
    else:
        typer.echo(f"No credential found: {service}/{from_label}")
        raise SystemExit(1)


app.add_typer(credential_app, name="credential")


# ── Tool discovery commands (Round 10 PR 2) ────────────────────────────
# Mirrors the credential CLI shape. Tracy can see what tools are
# registered, opt-in to sensitive/destructive actions, and disable
# entire services when done.

tools_app = typer.Typer(help="Manage LLM-visible tools (OC-discovered actions, Round 10 PR 2).")


def _tools_imports():
    """Lazy import — keeps CLI boot path fast."""
    import sys
    sys.path.insert(0, str(_get_project_root()))
    from core.tools import registry as _reg
    return _reg


def _composio_tools_imports():
    """Lazy import for optional Composio action discovery."""
    import sys
    sys.path.insert(0, str(_get_project_root()))
    from core.tools import composio_registry as _reg
    return _reg


@tools_app.command("list")
def tools_list(
    service: str = typer.Argument(None, help="Filter by service id (e.g. slack)"),
):
    """List currently-active LLM tools. By default shows all
    registered tools. Pass a service to filter.

    Reads from vault/tool_registry.json — the same store that
    bootstrap() reads at server startup. Tools only appear here
    after freehand tools refresh has probed OpenConnector.
    """
    reg = _tools_imports()
    composio_reg = _composio_tools_imports()
    tools = reg.list_tools(service=service) + composio_reg.list_tools(service=service)
    if not tools:
        if service:
            typer.echo(f"No tools registered for {service}.")
            typer.echo("Run 'freehand tools refresh' to discover tools from OpenConnector and Composio.")
        else:
            typer.echo("No tools registered.")
            typer.echo("Run 'freehand tools refresh' to discover tools from OpenConnector and Composio.")
        return
    typer.echo(f"{'Service':<14} {'Label':<14} {'Tool':<48} {'Auth':<10}")
    typer.echo("-" * 88)
    for t in tools:
        typer.echo(
            f"{t['service']:<14} {t['label']:<14} {t['tool_name']:<48} {'api_key' if 'api_key' in t['tool_name'] else 'oauth'}"
        )


@tools_app.command("enable-writes")
def tools_enable_writes(
    service: str = typer.Argument(..., help="Service id to enable sensitive/destructive actions for"),
    label: str = typer.Option("default", "--label", "-l", help="Account label"),
    yes: bool = typer.Option(False, "--yes", "-y", help="Skip the confirmation prompt (for scripted/automation use)"),
):
    """Promote write and destructive actions for a service from
    'pending' to the active tool list.

    By default, only read actions are auto-registered as tools. This
    command opts the user in to write and destructive actions — the ones
    that can mutate or irreversibly delete data — so it confirms first.
    The confirmation surfaces how many are DESTRUCTIVE so the user knows
    what they're unlocking. Pass --yes to skip the prompt (automation).

    Requires a credential for the service and a running OpenConnector.
    """
    reg = _tools_imports()
    composio_reg = _composio_tools_imports()
    backend = composio_reg if composio_reg.has_account(service, label) else reg
    writes, destructive = backend.pending_writes_summary(service, label)
    total = writes + destructive
    if total == 0:
        typer.echo(f"No pending writes for {service}/{label}.")
        typer.echo("Either no account is connected, or the connector has no pending write/destructive actions for this service.")
        raise SystemExit(1)

    # ── Confirmation gate (Round 15) ────────────────────────────────
    # Fail closed: the user must see the destructive count and affirm.
    # --yes is the escape hatch for scripted use.
    typer.echo(f"This will enable {writes} write action(s) for {service}/{label}.")
    if destructive:
        typer.echo(f"  WARNING: {destructive} are DESTRUCTIVE (irreversible delete/destroy).")
    if not yes:
        proceed = typer.confirm(
            f"Enable these {total} write/destructive tool(s)?",
            default=False,
        )
        if not proceed:
            typer.echo("Aborted — no tools were enabled.")
            raise SystemExit(1)

    promoted = backend.enable_writes(service, label)
    if promoted == 0:
        typer.echo(f"Nothing to enable for {service}/{label}.")
        raise SystemExit(1)
    typer.echo(f"Enabled {promoted} write/sensitive tools for {service}/{label}.")
    typer.echo("Use 'freehand tools list' to view them.")


@tools_app.command("disable")
def tools_disable(
    service: str = typer.Argument(..., help="Service id to disable"),
    label: str = typer.Option("default", "--label", "-l", help="Account label"),
):
    """Remove ALL tools (read + write) for a service/label. The OC
    credential and OAuth token are unaffected — this only hides
    the tools from the LLM.

    Re-enable with 'freehand tools refresh'.
    """
    reg = _tools_imports()
    composio_reg = _composio_tools_imports()
    backend = composio_reg if composio_reg.has_account(service, label) else reg
    removed = backend.disable(service, label)
    if removed == 0:
        typer.echo(f"No tools registered for {service}/{label}.")
        raise SystemExit(1)
    typer.echo(f"Disabled {removed} tools for {service}/{label}.")


@tools_app.command("refresh")
def tools_refresh():
    """Re-probe OpenConnector for every credentialed service. Adds
    new actions, drops actions OC no longer exposes.

    Typical use: after OC ships new actions, or after a credential
    is added/removed via 'freehand credential add' / 'remove'.
    """
    reg = _tools_imports()
    summary = reg.refresh()
    composio_summary = _composio_tools_imports().refresh()
    added = summary.get("added", 0)
    removed = summary.get("removed", 0)
    updated = summary.get("updated", 0)
    typer.echo(
        f"Refresh complete: {added} OpenConnector changes and "
        f"{composio_summary.get('updated', 0)} Composio account(s) refreshed; "
        f"{removed} OpenConnector tools removed, {composio_summary.get('removed', 0)} Composio tools removed."
    )
    if added or removed:
        typer.echo("Run 'freehand tools list' to see the current active set.")


app.add_typer(tools_app, name="tools")


# ── Agent subcommands ──────────────────────────────────────────────────────────

agent_app = typer.Typer(help="Manage AI agents (detection, import, status)")


@agent_app.command("list")
def agents_list():
    """List detected AI agents and their import status."""
    import sys
    sys.path.insert(0, str(_get_project_root()))
    from core.agents import detect_agents, get_import_status

    agents = detect_agents()
    status = get_import_status()

    typer.echo(f"Detected agents: {len(agents)}\n")
    for agent in agents:
        imported = agent.name in status.get("agents", [])
        status_str = "imported" if imported else "not imported"
        typer.echo(f"  [{agent.display_name}] at {agent.path}")
        typer.echo(f"    Files: {agent.file_count()} | Skills: N/A | State DB: {agent.state_db_path is not None}")
        typer.echo(f"    Status: {status_str}")
        typer.echo("")

    if not agents:
        typer.echo("  No AI agents detected on this system.")


@agent_app.command("import")
def agents_import(agent_name: str = typer.Argument(..., help="Agent to import (hermes, openclaw)"),
                   include_state: bool = typer.Option(False, "--state", help="Also extract from SQLite state.db"),
                   no_skills: bool = typer.Option(False, "--no-skills", help="Skip importing skills"),
                   dry_run: bool = typer.Option(False, "--dry-run", help="Preview without writing")):
    """Import memories and skills from a detected agent."""
    import sys
    sys.path.insert(0, str(_get_project_root()))
    from core.agents import detect_agent, import_hermes, import_openclaw, record_import
    from core.agents.models import ImportOptions
    from core.database import init_db

    init_db()

    detected = detect_agent(agent_name)
    if not detected:
        typer.echo(f"Agent not found: {agent_name}")
        typer.echo(f"Available agents: {[a.name for a in detect_agents()]}")
        raise SystemExit(1)

    vault_dir = _get_project_root() / "vault"
    opts = ImportOptions(
        agent=agent_name,
        include_state=include_state,
        include_skills=not no_skills,
        dry_run=dry_run,
        overwrite=True,
    )

    importers = {
        "hermes": import_hermes,
        "openclaw": import_openclaw,
    }
    importer = importers.get(agent_name)
    if not importer:
        typer.echo(f"No importer for: {agent_name}")
        raise SystemExit(1)

    result = importer(detected, opts, vault_dir)

    typer.echo(f"Agent: {detected.display_name}")
    typer.echo(f"  Path: {detected.path}")
    typer.echo(f"  Files imported: {len(result.files_imported)}")
    typer.echo(f"  Skills imported: {len(result.skills_imported)}")
    typer.echo(f"  State extracted: {result.state_extracted}")
    if result.errors:
        typer.echo(f"  Errors: {len(result.errors)}")
        for e in result.errors[:5]:
            typer.echo(f"    - {e}")
    if result.skipped:
        typer.echo(f"  Skipped: {len(result.skipped)}")
        for s in result.skipped[:5]:
            typer.echo(f"    - {s}")

    if not opts.dry_run:
        record_import(result)
        typer.echo(f"\nImport recorded to database.")

    if opts.dry_run:
        typer.echo(f"\n(Dry run — no files were written.)")
    else:
        typer.echo(f"\nImports saved to: {result.vault_root}")


@agent_app.command("status")
def agents_status():
    """Show import history and current status."""
    import sys
    sys.path.insert(0, str(_get_project_root()))
    from core.agents import list_imports, list_imported_sources, get_import_status

    status = get_import_status()
    typer.echo(f"Total imports: {status['total_imports']}")
    typer.echo(f"Total files: {status['total_files']}")
    typer.echo(f"Total skills: {status['total_skills']}")
    typer.echo(f"Agents: {', '.join(status['agents'] or ['none'])}")
    typer.echo("")
    for imp in status["imports"]:
        typer.echo(f"  {imp['agent']:<12} files={imp['files_imported']:>3} skills={imp['skills_imported']:>2} "
                   f"state={'Y' if imp['state_extracted'] else 'n'}  {imp['imported_at']}")


@agent_app.command("remove")
def agents_remove(agent_name: str = typer.Argument(..., help="Agent to remove (hermes, openclaw)")):
    """Remove all imported sources for an agent."""
    import sys
    sys.path.insert(0, str(_get_project_root()))
    from core.agents import remove_import
    from core.database import init_db
    from pathlib import Path

    init_db()
    vault_dir = _get_project_root() / "vault"
    deleted = remove_import(agent_name)

    # Also remove from disk
    import_shares = ["imports" / agent_name, "skills" / f"{agent_name}-imports"]
    for share in import_shares:
        p = vault_dir / share
        if p.exists():
            import shutil
            shutil.rmtree(p)
            typer.echo(f"  Removed: {p}")

    if deleted:
        typer.echo(f"Removed imports for: {agent_name}")
    else:
        typer.echo(f"No imports found for: {agent_name}")


# ── Tool subcommands ────────────────────────────────────────────────────────────

office_app = typer.Typer(help="Office document tools (docx, xlsx, pptx)")


@office_app.command("read-docx")
def office_read_docx(path: str = typer.Argument(..., help="Path to .docx file")):
    """Read a .docx file."""
    import sys
    sys.path.insert(0, str(_get_project_root()))
    from core.tools.office import read_docx as _read_docx
    result = _read_docx(path)
    if "error" in result:
        typer.echo("Error: " + result["error"])
        raise SystemExit(1)
    typer.echo("Title: " + result["title"])
    typer.echo("Paragraphs: " + str(result["paragraph_count"]))
    typer.echo("Tables: " + str(result["table_count"]))
    typer.echo("---")
    for para in result['paragraphs'][:20]:
        typer.echo(para)


@office_app.command("read-xlsx")
def office_read_xlsx(path: str = typer.Argument(..., help="Path to .xlsx file")):
    """Read an .xlsx file."""
    import sys
    sys.path.insert(0, str(_get_project_root()))
    from core.tools.office import read_xlsx as _read_xlsx
    result = _read_xlsx(path)
    if "error" in result:
        typer.echo("Error: " + result["error"])
        raise SystemExit(1)
    typer.echo("Sheets: " + str(result['metadata']['sheet_count']))
    for sheet_name, rows in result['sheets'].items():
        typer.echo("")
        typer.echo("--- " + sheet_name + " (rows: " + str(len(rows)) + ") ---")
        for row in rows[:10]:
            typer.echo(" | ".join(row[:5]))


@office_app.command("read-pptx")
def office_read_pptx(path: str = typer.Argument(..., help="Path to .pptx file")):
    """Read a .pptx file."""
    import sys
    sys.path.insert(0, str(_get_project_root()))
    from core.tools.office import read_pptx as _read_pptx
    result = _read_pptx(path)
    if "error" in result:
        typer.echo("Error: " + result["error"])
        raise SystemExit(1)
    typer.echo("Slides: " + str(result['metadata']['slide_count']))
    for slide in result['slides'][:5]:
        typer.echo("")
        typer.echo("Slide " + str(slide['index']) + ": " + slide['title'])
        for text in slide['texts'][:3]:
            typer.echo("  - " + text[:80])


app.add_typer(office_app, name="office")


browser_app = typer.Typer(help="Browser automation tools (AXTree, screenshots)")


@browser_app.command("axtree")
def browser_axtree(url: str = typer.Argument(..., help="URL to extract AXTree from"),
                   mode: str = typer.Option("headless", "--mode", help="headless or headed")):
    """Get the accessibility tree from a URL."""
    import sys
    sys.path.insert(0, str(_get_project_root()))
    from core.tools.browser import get_axtree
    import asyncio
    result = asyncio.run(get_axtree(url, mode=mode))
    if "error" in result:
        typer.echo("Error: " + result["error"])
        raise SystemExit(1)
    typer.echo("URL: " + result['url'])
    typer.echo("Title: " + result['title'])
    typer.echo("Elements: " + str(result['element_count']))
    typer.echo("---")
    typer.echo(result['snapshot'][:2000])


@browser_app.command("text")
def browser_text(url: str = typer.Argument(..., help="URL to extract text from"),
                 mode: str = typer.Option("headless", "--mode", help="headless or headed")):
    """Extract readable text from a URL."""
    import sys
    sys.path.insert(0, str(_get_project_root()))
    from core.tools.browser import extract_text
    import asyncio
    result = asyncio.run(extract_text(url, mode=mode))
    if "error" in result:
        typer.echo("Error: " + result["error"])
        raise SystemExit(1)
    typer.echo("URL: " + result['url'])
    typer.echo("Title: " + result['title'])
    typer.echo("---")
    typer.echo(result.get('text', '')[:2000])


@browser_app.command("screenshot")
def browser_screenshot(url: str = typer.Argument(..., help="URL to screenshot"),
                       mode: str = typer.Option("headless", "--mode", help="headless or headed"),
                       full: bool = typer.Option(False, "--full", help="Full page screenshot")):
    """Take a screenshot of a URL."""
    import sys
    sys.path.insert(0, str(_get_project_root()))
    from core.tools.browser import screenshot as _screenshot
    import asyncio
    result = asyncio.run(_screenshot(url, mode=mode, full_page=full))
    if "error" in result:
        typer.echo("Error: " + result["error"])
        raise SystemExit(1)
    typer.echo("Screenshot saved to: " + result['screenshot_path'])


app.add_typer(browser_app, name="browser")
app.add_typer(agent_app, name="agents")


if __name__ == "__main__":
    app()
