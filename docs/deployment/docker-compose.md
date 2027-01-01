# FreeHand deployment — Docker Compose

> **Status:** Round 9 (Oct 2026). `docker compose up` brings up FreeHand + OpenConnector together with healthchecks on a fresh host.

This document covers the local-dev / single-host deployment. Production deployment on a Tailscale box or VPS is structurally similar but needs additional hardening (real tokens, external Postgres for OC, TLS termination, vault encryption key management) — out of scope here.

## What you get

A single `docker compose up` brings up three services:

| Service | Image | Port | Purpose |
|---|---|---|---|
| `open-connector` | `ghcr.io/oomol-lab/open-connector` (pinned by digest) | 3001 | Node runtime that hosts 1500+ provider OAuth configs (Round 7 tier-5 fallback) |
| `freehand` | Local Dockerfile build | 8000 | Python FastAPI app |
| `hindsight` | `ghcr.io/vectorize-io/hindsight` (pinned by digest) | 8888, 9999 | Long-term memory (Nov 2026): API on 8888, Hindsight's own console on 9999 |

All three bind to `127.0.0.1` only — no LAN exposure. To expose on a tailnet or VPS, change the `ports:` lines in `compose.yml` from `127.0.0.1:PORT:PORT` to `PORT:PORT`.

## Quick start

```bash
# 1. Clone FreeHand
git clone https://github.com/TracySmithConsulting/freehand.git
cd freehand

# 2. Create .env with random OpenConnector passwords
python scripts/setup_env.py

# 3. (Round 10 PR 1: no chmod needed — agent.db now lives inside ./vault/)

# 4. Bring up the stack
docker compose up -d --build

# 5. Verify both services are healthy
docker compose ps

# 6. Tail logs from both
docker compose logs -f

# 7. Stop (vault volume preserved)
docker compose down

# 8. Stop AND wipe the vault (data loss)
docker compose down -v
```

After step 5 you should see:

```
NAME                     STATUS                    PORTS
freehand-app              Up (healthy)              127.0.0.1:8000->8000/tcp
freehand-open-connector   Up (healthy)              127.0.0.1:3001->3001/tcp
freehand-hindsight        Up (healthy)              127.0.0.1:8888->8888/tcp, 127.0.0.1:9999->9999/tcp
```

## Service map

On the Docker host:

- **open-connector** (Node): port 3001 on this computer, to 3001 inside.
  Its health check is `wget /health`. It keeps its data (its SQLite store)
  in the named volume `oc-data`.
- **freehand** (Python): port 8000 on this computer, to 8000 inside. Its
  health check is `GET /`. It keeps everything in `./vault` (a folder on
  this computer, mounted into the container): `encryption.key`,
  `connections.db`, `broker_config.json` and `agent.db`. There's no
  separate mount for `agent.db` (Round 10 PR 1).
- The two talk to each other in both directions.

## Volume mounts

| Host path | Container path | Owner | Purpose |
|---|---|---|---|
| `./vault` | `/app/vault` | `freehand:freehand` | FreeHand's encrypted vault — encryption.key, connection tokens, broker config, credential store, AND agent.db (Round 10 PR 1 consolidated these into one directory) |
| `freehand-oc-data` | `/app/data` (in OC) | OC's runtime user | OC's own SQLite store (`connect.sqlite`) |
| `hindsight-data` | `/home/hindsight/.pg0` (in Hindsight) | Hindsight's user | Everything FreeHand remembers. `down -v` deletes it |

**`./vault` is bind-mounted from the host — your existing data survives `docker compose down/up`.** OC's `/app/data` is the named Docker volume `freehand-oc-data`, which survives `down` and rebuilds but is removed by `down -v`. (Before Nov 2026 the volume was mounted at `/data`, which OC never uses, so OC's data lived in an unnamed volume and was left behind on each rebuild.)

> **Round 10 PR 1 note**: Round 9 had two separate bind-mounts (`./vault` and `./agent.db`) which forced the Windows-only `FREEHAND_USER=0:0` workaround because Docker Desktop on Windows uses gRPC-FUSE and doesn't propagate host UID mappings cleanly across two mounts. Round 10 puts agent.db inside `./vault` — one mount covers everything, no Windows workaround needed for that reason alone.

## Memory (Hindsight)

FreeHand's long-term memory runs in the `hindsight` service. FreeHand
recalls the memories that matter for each message, saves each conversation
in the background, and shows what it remembers on the Memory page.

- **One model setup.** Hindsight needs an AI model to pick facts out of
  conversations. It uses FreeHand's: it calls FreeHand at
  `/internal/llm/v1`, and FreeHand passes the request to the model set up
  in Settings, with the token `FREEHAND_LLM_PROXY_TOKEN` from `.env`
  (`setup_env.py` creates it). To give memory its own model, set
  `HINDSIGHT_LLM_BASE_URL`, `HINDSIGHT_LLM_API_KEY` and
  `HINDSIGHT_LLM_MODEL` in `.env`.
- **First start is slow.** Hindsight downloads its search models the first
  time, which can take a few minutes. FreeHand works meanwhile, without
  memory.
- **This computer only.** Ports 8888 and 9999 have no password, so they
  are bound to `127.0.0.1`. Other programs on this computer, such as
  Hermes, can share the same memory at `http://127.0.0.1:8888`.
- **Hindsight already on this computer** (for example for Hermes)? On a new
  `.env`, `python scripts/setup_env.py` notices and asks how FreeHand should
  keep its memories:
  1. A new bank of its own in that Hindsight (recommended).
  2. Sharing an existing bank, so both apps remember the same things.
  3. Running FreeHand's own Hindsight on other ports (8890 and 9990).

  Choices 1 and 2 set `FREEHAND_OWN_MEMORY=0`, so FreeHand's own `hindsight`
  service doesn't start. Run `python scripts/setup_env.py --memory` to be
  asked again.
- **Choosing the bank later:** on the Memory page, open "Memory bank". It
  lists the banks with how many memories each holds, and can make a new
  one. Memories in the old bank stay where they are.
- **Already running Hindsight by hand?** Its memories are in the
  `hindsight-data` volume, which this service reuses. Stop and remove the
  old container (`docker rm -f hindsight`), then `docker compose up -d`.
  Compose warns that the volume "was not created by Docker Compose"; that
  is expected.
- **Which memory bank.** FreeHand uses the bank `freehand` for the owner's
  memories unless `memory.bank_id` in `vault/settings.json` (or
  `FREEHAND_MEMORY_BANK`) says otherwise. Everyone else has a bank of their
  own, and one holds what's shared. Their names start with `freehand-for-`.
- **A Hindsight you started yourself** needs `--shm-size 1g` on its `docker run`
  line. Without it, it can't make a new bank once it holds a few thousand
  memories. FreeHand's own has it. Give it
  `-e HINDSIGHT_API_RERANKER_LOCAL_BUCKET_BATCHING=true`,
  `-e HINDSIGHT_API_RERANKER_MAX_CANDIDATES_MID=100`,
  `-e HINDSIGHT_API_RERANKER_LOCAL_BATCH_SIZE=8`, `-e OMP_NUM_THREADS=4`,
  `-e MKL_NUM_THREADS=4` and
  `-e HINDSIGHT_API_RERANKER_MAX_CANDIDATES_LOW=50` too. Without those, searching
  hundreds of memories can take longer than FreeHand waits.

## Environment variables

`compose.yml` reads from `.env` (gitignored). Create it with:

```bash
python scripts/setup_env.py
```

That copies `.env.example` and fills in random values for `OC_ADMIN_TOKEN`,
`OC_RUNTIME_TOKEN` and `OC_ENCRYPTION_KEY`. Run it again on an existing
install to replace the old public test values (`admintest123`,
`runttest123`). It keeps the encryption key if OpenConnector already has
data, because a new key makes saved connections unreadable.

`compose.yml` has no defaults for these three: it stops with a message
naming the missing value instead of starting with a guessable password.

**Production hardening** (recommended before exposing to a network):

```bash
# Real OC tokens — generate via:
openssl rand -hex 32   # → OC_ADMIN_TOKEN, OC_RUNTIME_TOKEN
openssl rand -base64 32  # → OC_ENCRYPTION_KEY (must be exactly 32 bytes)

# Real FreeHand vault key — generate via:
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
# Seed vault/encryption.key with the output BEFORE first compose-up.

# FreeHand never runs as root: the container starts as root only to hand
# vault/ to its owner (or to the image's freehand user when root owns
# it), then runs FreeHand as that user (scripts/container-start.sh).
# To start it as a given user instead (that user must own vault/):
FREEHAND_USER=${UID}:${GID}   # optional, in .env
```

## Healthchecks

| Service | Check | Expected |
|---|---|---|
| `open-connector` | `wget --spider http://127.0.0.1:3001/health` | 200 OK |
| `freehand` | `python -c "urllib.request.urlopen('http://127.0.0.1:8000/').read()"` | HTML index page |

If `freehand` is stuck in `Restarting`, check the logs:
```bash
docker compose logs freehand
```
The most common cause is a different vault/agent.db bind-mount issue — see "Known issue: Windows bind-mount UID mapping" below.

## Smoke test (verifies the stack after every change)

```bash
# Confirm both services healthy
docker compose ps

# Confirm OC catalog probe works through FreeHand
docker compose exec freehand curl -s http://open-connector:3001/v1/providers \
  -H "Authorization: Bearer runttest123" | python -c "import json,sys; print(len(json.load(sys.stdin).get('data',[])))"

# Confirm the 5-service matrix against the running compose stack:
API_KEY=$(python -c "import json; print(json.load(open('vault/settings.json'))['api_key'])")

for svc in google slack hackernews linear myspace; do
  printf "%-12s → " "$svc"
  curl -s -o /dev/null -w "%{http_code}\n" --max-time 5 \
      "http://localhost:8000/api/integrations/${svc}/authorize?label=tracy" \
      -H "X-API-Key: $API_KEY"
done

# Expected:
# google     → 200 (tier-1 broker legacy JSON path)
# slack      → 200 (Round 9 tier-1b + SlackConnector)
# hackernews → 302 (Round 7 tier-5 OC redirect)
# linear     → 302 (Round 7 tier-5 OC redirect)
# myspace    → 503 (Round 8 honest-option-A fallback with pre-filled GitHub URL)
```

## Known issue: Windows bind-mount UID mapping

Docker Desktop on Windows uses **gRPC-FUSE** for bind mounts and doesn't propagate host UID mappings to the container cleanly. Round 10 PR 1 fixed this for the agent.db path (one mount, container owns the whole vault), but Windows hosts still hit it for other files like FreeHand's python source — the container's `freehand` user can't write to `COPY --chown=freehand:freehand . /app/` outputs unless the build context is chmod'd on the host.

**Symptom:** `freehand-app` is stuck in `Restarting (N)` status. Logs show:

```
File "/app/core/database.py", line 12, in init_db
    conn.execute("PRAGMA journal_mode=WAL")
sqlite3.OperationalError: attempt to write a readonly database
```

(or similar — could be `permissions denied` on any other write).

**Fixed (December 2026):** the container starts as root only long enough to give `vault/` (and the voice models volume) to a normal user: the folder's owner when that isn't root (on Linux, the person who installed FreeHand), otherwise the image's `freehand` user. Then FreeHand runs as that user, with no capabilities and `no-new-privileges` (scripts/container-start.sh). Docker Desktop on Windows keeps these owners in its own records, so this works there too, and an existing vault made by root is handed over at the next start. If you set `FREEHAND_USER` yourself, that user must own `vault/`.

## Known issue: OC's `requestedScopes` is global

When you `PUT /api/oauth/configs/<service>` with `requestedScopes: [...]`, OC stores that override for ALL users of this OC instance. If you ever need to wire a service with a different scope set for a different purpose (e.g. test Slack with `chat:write` only vs. production Slack with all 5 scopes), you'd need a separate OC instance per scope profile. For now, one OC = one scope set per service.

## Backup and restore

Installed with the one-line install on Linux? Use its `backup.sh` instead, which
also covers the connections and memories: [Backing up your own FreeHand](../backups.md).
What follows is for running from the source code.

**Backup** (the vault is the thing to preserve; Round 10 PR 1 moved agent.db into vault/ so one tar covers everything):

```bash
# Stop the stack first (clean snapshot)
docker compose down

# Archive the vault directory — encryption.key, connections.db,
# broker_config.json, credential_store.json, AND agent.db all live
# inside vault/ now.
tar -czf freehand-vault-$(date +%Y%m%d).tar.gz vault/
```

**Restore**:

```bash
# Stop the stack
docker compose down

# Wipe the current state (CAREFUL — this is destructive)
rm -rf vault/*

# Extract the backup
tar -xzf freehand-vault-YYYYMMDD.tar.gz

# Bring up the stack — FreeHand picks up the restored state
docker compose up -d
```

**OC's own data** (`/app/data` inside the OC container, Docker volume `freehand-oc-data`): contains Slack token records, GitHub OAuth configs, etc. Not currently backed up by this process — pull it via `docker compose exec open-connector ...` if you need it.

## When NOT to use

- **Production with multiple users**: compose brings up a single FreeHand instance with shared state. If you need per-user isolation, the per-user tier-1 broker overrides already cover that — but the host vault is still shared. Real multi-user wants FreeHand per user behind a reverse proxy.
- **High availability**: single-instance compose has zero HA. For real HA, Kubernetes or Nomad.
- **Internet exposure**: this compose binds to `127.0.0.1` only. For Tailscale / reverse-proxy / HTTPS, additional reverse-proxy config (Caddy / nginx / Traefik) is needed.

## Related

- `docs/integrations/shared-apps.md` — Round 8 tier-1b workflow (`freehand shared-app add ...`)
- `docs/integrations/open-connector.md` — Round 7 OC bring-up (alternative to direct broker)
- `docs/integrations/slack-oauth-setup.md` — Slack-portal walkthrough (per-service OAuth app creation)
- `references/open-connector-runtime.md` (in the `freehand-agent-development` skill) — Detailed OC runtime quirks, auth-scope table, MCP canonical Accept header