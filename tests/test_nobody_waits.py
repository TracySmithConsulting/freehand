"""One person's slow request never makes everyone wait.

FreeHand answers everyone from one place (Python's event loop). Code there
that waits for the network by itself, instead of handing the wait to a
thread, stops all of it: every page, for everyone. With OpenConnector or the
WhatsApp part stopped, that was up to 13 seconds (Dec 2026).

So this reads FreeHand's own code, as scripts/guard_tests.py does, and
follows every `async def` through the ordinary functions it calls. None may
reach one that waits for the network. The way out is
`await asyncio.to_thread(function, ...)`.
"""
import ast
import asyncio
import threading
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
FILES = [ROOT / "server.py", *sorted((ROOT / "core").rglob("*.py"))]
# Python's own that wait for the network.
WAITS = {"urllib.request.urlopen", "socket.getaddrinfo", "socket.gethostbyname", "socket.create_connection",
         "requests.get", "requests.post", "requests.request", "smtplib.SMTP", "smtplib.SMTP_SSL",
         "imaplib.IMAP4_SSL", "time.sleep"}
# Handing a function to one of these is the way out: it runs in a thread.
# Handed to anything else (a cache, say), it counts as called.
THREADS = ("to_thread", "run_in_executor", "Thread", "submit", "add_job")
# Reached, but never while FreeHand is answering people. Say why.
ALLOWED: dict = {}


def module_name(path: Path) -> str:
    parts = list(path.relative_to(ROOT).with_suffix("").parts)
    return ".".join(parts[:-1] if parts[-1] == "__init__" else parts)


def imports(tree, package: str, names: dict) -> None:
    for node in tree:
        if isinstance(node, ast.Import):
            for a in node.names:
                names[a.asname or a.name.split(".")[0]] = a.name if a.asname else a.name.split(".")[0]
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                up = package.split(".")[:len(package.split(".")) - (node.level - 1)]
                base = ".".join([*up, base] if base else up)
            for a in node.names:
                names[a.asname or a.name] = f"{base}.{a.name}"


def own_nodes(function):
    """What the function itself does: not what's inside functions it defines
    (they run when called, often in a thread)."""
    waiting = list(ast.iter_child_nodes(function))
    while waiting:
        node = waiting.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            continue
        yield node
        waiting.extend(ast.iter_child_nodes(node))


def dotted(node) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        base = dotted(node.value)
        return f"{base}.{node.attr}" if base else ""
    return ""


def read_code() -> dict:
    """{function: (is it async, {what it calls: line}, where)}"""
    found = {}
    for path in FILES:
        module = module_name(path)
        package = module if path.name == "__init__.py" else module.rpartition(".")[0]
        tree = ast.parse(path.read_text(encoding="utf-8"))
        top: dict = {}
        imports(tree.body, package, top)
        for node in ast.walk(tree):
            if isinstance(node, (ast.Try, ast.If)) and node in tree.body:
                imports(node.body, package, top)
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                top[node.name] = f"{module}.{node.name}"
        functions = [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
        for function in functions:
            nodes = list(own_nodes(function))
            names = dict(top)
            imports(nodes, package, names)
            inner = {n.name: f"{module}.{function.name}.{n.name}" for n in ast.walk(function)
                     if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n is not function}
            calls = {}
            for node in nodes:
                if isinstance(node, ast.Call):
                    if dotted(node.func).rpartition(".")[2] in THREADS or getattr(node.func, "attr", "") in THREADS:
                        continue
                    given = [*node.args, *(k.value for k in node.keywords)]
                    used = [node.func, *(a for a in given if isinstance(a, (ast.Name, ast.Attribute)))]
                    for a in given:
                        if isinstance(a, ast.Lambda):
                            used += [c.func for c in ast.walk(a.body) if isinstance(c, ast.Call)]
                else:
                    continue
                for name in map(dotted, used):
                    first, _, rest = name.partition(".")
                    if first in inner and not rest:
                        calls[inner[first]] = node.lineno
                    elif first in names:
                        calls[names[first] + (f".{rest}" if rest else "")] = node.lineno
            entry = (isinstance(function, ast.AsyncFunctionDef), calls, f"{path.relative_to(ROOT).as_posix()}:{function.lineno}")
            if function in tree.body:
                found[f"{module}.{function.name}"] = entry
            else:
                for outer in functions:
                    if outer is not function and function in list(ast.walk(outer)):
                        found[f"{module}.{outer.name}.{function.name}"] = entry
                found.setdefault(f"{module}.{function.name}", entry)
    return found


def who_makes_everyone_wait() -> list[str]:
    code = read_code()
    slow = {name: name for name in WAITS}
    more = True
    while more:
        more = False
        for name, (is_async, calls, _) in code.items():
            if not is_async and name not in slow:
                through = next((c for c in calls if c in slow), None)
                if through:
                    slow[name] = through
                    more = True
    said = []
    for name, (is_async, calls, where) in code.items():
        for call, line in calls.items() if is_async else ():
            if call in slow and (name, call) not in ALLOWED:
                way = [call]
                while slow[way[-1]] != way[-1]:
                    way.append(slow[way[-1]])
                said.append(f"{where} {name} (line {line}): " + " > ".join(way))
    return sorted(set(said))


def test_nobody_waits_for_someone_elses_request():
    assert who_makes_everyone_wait() == []


def test_the_check_itself_notices(tmp_path, monkeypatch):
    """Directly, through another function, and handed to a cache; not in a thread."""
    import sys
    (tmp_path / "server.py").write_text(
        "import asyncio, urllib.request\n"
        "def ask(): return urllib.request.urlopen('x')\n"
        "def between(): return ask()\n"
        "def cached(key, loader): return loader()\n"
        "async def straight(): return urllib.request.urlopen('x')\n"
        "async def through(): return between()\n"
        "async def handed(): return cached('k', ask)\n"
        "async def as_lambda(): return cached('k', lambda: ask())\n"
        "async def right(): return await asyncio.to_thread(between)\n", encoding="utf-8")
    here = sys.modules[__name__]
    monkeypatch.setattr(here, "ROOT", tmp_path)
    monkeypatch.setattr(here, "FILES", [tmp_path / "server.py"])
    said = " ".join(who_makes_everyone_wait())
    for name in ("straight", "through", "handed", "as_lambda"):
        assert f"server.{name} " in said, name
    assert "server.right " not in said


# ── And for real, for the ones that matter most ──────────────────────

def others_carry_on(ask) -> object:
    async def meanwhile():
        asked = asyncio.create_task(ask())
        await asyncio.sleep(0.05)       # someone else's turn
        assert not asked.done(), "everyone waited"
        return await asked
    return asyncio.run(meanwhile())


def test_using_a_connected_app_holds_nobody_up(monkeypatch):
    from core import agent
    from core.tools import dispatch
    monkeypatch.setattr(dispatch, "dispatch_oc_tool",
                        lambda name, args: time.sleep(0.5) or {"ok": True, "content": "your mail"})
    assert others_carry_on(lambda: agent.execute_tool("oc_gmail_default_list", {})) == {"content": "your mail"}


@pytest.mark.parametrize("source", ["telegram", "slack", "whatsapp"])
def test_asking_for_a_yes_in_a_chat_app_holds_nobody_up_and_is_still_sent(monkeypatch, source):
    from core import people, security
    asked, answered = [], threading.Event()

    def slow(*args, **kwargs):
        answered.wait(10)       # still sending when the answer is given, however slow the computer
        asked.append((args[3], kwargs["caller_id"], people.current()))

    monkeypatch.setattr(security, "get_current_tier", lambda: security.PermissionTier.SEMI_AUTONOMOUS)
    monkeypatch.setattr(security, "_send_external_approval", slow)
    before = people.set_current("thandi")
    try:
        result = security.intercept_action("oauth_access", "Send a mail", {}, source=source, caller_id="111")
        assert asked == [] and result["status"] == "pending"
    finally:
        answered.set()
        people.reset(before)
    for thread in threading.enumerate():
        if thread.name == "freehand-ask":
            thread.join(timeout=10)
    assert asked == [(source, "111", "thandi")]     # sent, as the person who asked


def test_a_tool_used_over_mcp_holds_nobody_up(monkeypatch):
    from core import mcp_server

    class Asked:
        async def json(self):
            return {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {}}

    monkeypatch.setattr(mcp_server, "_dispatch", lambda *a: time.sleep(0.5) or {"id": 1, "result": "done"})
    assert others_carry_on(lambda: mcp_server.mcp_endpoint(Asked())).status_code == 200
