"""Connecting to FreeHand and answering it: the answers, and the connection loop.

No server and no desktop: the desktop is a fake, and the connection is a fake socket that
stands in for FreeHand, so the loop (hello, answers, retry, removed, Stop and Resume) runs
for real on its own thread.
"""
import asyncio
import json
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "helper" / "linux"))

from freehand_helper import connection as cn  # noqa: E402
from freehand_helper.consent import SAID_NO, SAID_NO_SECRET, STOPPED, Consent, looks_secret  # noqa: E402
from freehand_helper.desktop import Window  # noqa: E402


class Frame:
    def __init__(self, role, name="", children=()):
        self.role, self.name, self.states = role, name, frozenset(("enabled", "sensitive"))
        self.access_key = self.shortcut = ""
        self._children = list(children)

    def value(self):
        return None

    def children(self):
        return iter(self._children)


class FakeDesktop:
    def windows(self):
        return [Window("Notes", "gedit", True, Frame("frame", "Notes", [Frame("push button", "Save")])),
                Window("Mail", "thunderbird", False, Frame("frame", "Mail"))]


class DesktopWithSecrets:
    def windows(self):
        return [Window("Passwords.kdbx - KeePassXC", "keepassxc", True, Frame("frame", "KeePassXC")),
                Window("Notes", "gedit", False, Frame("frame", "Notes"))]


def consent(*answers):
    asked = []

    def ask(question):
        asked.append(question)
        return answers[len(asked) - 1] if len(asked) <= len(answers) else False
    return Consent(ask), asked


def reply_to(message, c, log=None):
    return cn.answer(message, c, FakeDesktop, lambda: {"system": "Ubuntu 26.04"},
                     log=(log.append if log is not None else (lambda text: None)))


# --- the answers -------------------------------------------------------------

def test_the_address_of_the_connection_follows_the_paired_address():
    assert cn.connect_url("https://f.example.com") == "wss://f.example.com/api/helper/connect"
    assert cn.connect_url("http://192.168.1.20:8000/") == "ws://192.168.1.20:8000/api/helper/connect"


def test_hello_says_linux_and_only_what_it_can_do():
    assert cn.HELLO == {"type": "hello", "os": "linux", "can": ["windows", "look", "about"]}


def test_windows_look_and_about_are_answered_once_the_person_says_yes():
    c, asked = consent(True)
    log = []
    windows = reply_to({"type": "request", "id": "a1", "action": "windows", "why": "to  find\nNotes"}, c, log)
    assert windows == {"type": "result", "id": "a1", "ok": True,
                       "data": [{"title": "Notes", "app": "gedit", "in_front": True},
                                {"title": "Mail", "app": "thunderbird"}]}
    assert "Why: to find Notes" in asked[0]
    looked = reply_to({"id": "a2", "action": "look", "args": {"window": "mail"}}, c, log)
    assert looked["ok"] and looked["data"]["window"] == "Mail"
    assert reply_to({"id": "a3", "action": "about"}, c, log)["data"] == {"system": "Ubuntu 26.04"}
    assert len(asked) == 1  # a yes holds for the session
    assert log == ["Listed the open windows. to find Notes", 'Read "Mail".', "Checked this computer's details."]


def test_a_no_is_passed_on_and_nothing_is_read():
    c, _ = consent(False)
    assert reply_to({"id": "b", "action": "windows"}, c) == {"type": "result", "id": "b", "ok": False, "error": SAID_NO}


def test_after_stop_nothing_is_asked_or_answered():
    c, asked = consent(True)
    c.stop()
    assert reply_to({"id": "c", "action": "look"}, c)["error"] == STOPPED
    assert asked == []


def test_what_it_cannot_do_gets_a_plain_sentence_without_asking_the_person():
    c, asked = consent(True)
    cases = {("screenshot", ""): cn.PICTURES, ("act", ""): cn.LOOK_ONLY, ("open", ""): cn.LOOK_ONLY,
             ("window", ""): cn.LOOK_ONLY, ("package", ""): cn.NO_CHANGES, ("fix", "sound"): cn.NO_CHANGES,
             ("fix", "taskbar"): cn.NO_TASKBAR, ("programs", ""): cn.CANT, ("dance", ""): cn.CANT}
    for (action, fix), sentence in cases.items():
        result = reply_to({"id": "d", "action": action, "args": {"fix": fix}}, c)
        assert result == {"type": "result", "id": "d", "ok": False, "error": sentence}, action
    assert asked == []


def test_windows_that_look_secret_are_found_by_title_or_program():
    for text in ("Passwords and Keys", "KeePassXC", ".env - Text Editor", "id_ed25519", "Bitwarden",
                 "Recovery codes", "seahorse", "Backup code"):
        assert looks_secret(text), text
    for text in ("Notes", "Mail", "Firefox", "Files", "Terminal"):
        assert not looks_secret(text), text


def test_a_window_that_looks_secret_is_asked_about_again_each_time():
    c, asked = consent(True, True, False)
    ok = cn.answer({"id": "s1", "action": "look", "why": "to help"}, c, DesktopWithSecrets, dict)
    assert ok["ok"] and ok["data"]["window"] == "Passwords.kdbx - KeePassXC"
    assert asked[1].startswith('CAREFUL: "Passwords.kdbx - KeePassXC" looks like a window with passwords')
    assert "Why FreeHand wants to read it: to help" in asked[1]
    again = cn.answer({"id": "s2", "action": "look"}, c, DesktopWithSecrets, dict)
    assert again == {"type": "result", "id": "s2", "ok": False, "error": SAID_NO_SECRET}
    assert len(asked) == 3  # the session's yes, then once for each read of that window
    plain = cn.answer({"id": "s3", "action": "look", "args": {"window": "notes"}}, c, DesktopWithSecrets, dict)
    assert plain["ok"] and len(asked) == 3  # an ordinary window is not asked about again


def test_stop_during_the_careful_question_voids_its_yes():
    c = None

    def ask(question):
        if question.startswith("CAREFUL"):
            c.stop()
        return True
    c = Consent(ask)
    result = cn.answer({"id": "s4", "action": "look"}, c, DesktopWithSecrets, dict)
    assert result["error"] == STOPPED


def test_a_failure_inside_is_a_sentence_not_a_crash():
    c, _ = consent(True)

    class Broken:
        def windows(self):
            raise RuntimeError("the bus\nwent away")
    result = cn.answer({"id": "e", "action": "windows"}, c, Broken, dict)
    assert result == {"type": "result", "id": "e", "ok": False, "error": "The Helper couldn't do that: the bus went away"}


# --- the connection loop -------------------------------------------------------

class FakeSocket:
    """FreeHand's end: what the Helper sent, and a way to send it requests or close."""

    def __init__(self, loop):
        self.loop, self.sent, self.close_code = loop, [], None
        self._inbox = asyncio.Queue()

    async def send_str(self, text):
        self.sent.append(json.loads(text))

    async def close(self):
        await self._inbox.put(None)

    def __aiter__(self):
        return self

    async def __anext__(self):
        item = await self._inbox.get()
        if item is None:
            raise StopAsyncIteration
        return item

    # from the test's thread
    def request(self, message):
        frame = type("Frame", (), {"data": json.dumps(message)})()
        self.loop.call_soon_threadsafe(self._inbox.put_nowait, frame)

    def raw(self, text):
        frame = type("Frame", (), {"data": text})()
        self.loop.call_soon_threadsafe(self._inbox.put_nowait, frame)

    def hang_up(self, code=None):
        self.close_code = code
        self.loop.call_soon_threadsafe(self._inbox.put_nowait, None)


class FakeFreeHand:
    """Stands in for `aiohttp_connect`: fails `refuse` times, then hands out sockets."""

    def __init__(self, refuse=0, turn_away=0):
        self.refuse, self.turn_away, self.tries, self.sockets, self.tokens = refuse, turn_away, 0, [], []
        self.when = []  # when each try came

    async def __call__(self, url, token):
        self.tries += 1
        self.when.append(time.monotonic())
        self.tokens.append((url, token))
        if self.tries <= self.turn_away:
            raise cn.TurnedAway()
        if self.tries <= self.refuse:
            raise OSError("connection refused")
        ws = FakeSocket(asyncio.get_running_loop())
        self.sockets.append(ws)

        class Session:
            async def close(self):
                pass
        return ws, Session()


def until(test, seconds=5.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if test():
            return True
        time.sleep(0.01)
    return False


def started(freehand, c=None, handle=None, removed=None, refused_retry=0.05):
    c = c or consent(True)[0]
    states = []
    conn = cn.Connection("https://f.example.com", "secret-key", c,
                         handle or (lambda m: cn.answer(m, c, FakeDesktop, dict)),
                         states.append, removed or (lambda: None), connect=freehand, retry=0.05,
                         refused_retry=refused_retry)
    conn.start()
    return conn, c, states


def test_it_says_hello_first_then_answers_each_request_by_id():
    freehand = FakeFreeHand()
    conn, _, states = started(freehand)
    try:
        assert until(lambda: freehand.sockets and freehand.sockets[0].sent)
        ws = freehand.sockets[0]
        assert ws.sent[0] == cn.HELLO
        assert freehand.tokens[0] == ("wss://f.example.com/api/helper/connect", "secret-key")
        ws.request({"type": "welcome", "name": "Laptop"})  # not a request: no answer
        ws.request({"type": "request", "id": "r1", "action": "windows", "args": {}, "why": ""})
        ws.request({"type": "request", "id": "r2", "action": "screenshot", "args": {}, "why": ""})
        assert until(lambda: len(ws.sent) == 3)
        answers = {m["id"]: m for m in ws.sent[1:]}
        assert answers["r1"]["ok"] and answers["r2"]["error"] == cn.PICTURES
        assert "Connected to FreeHand." in states
    finally:
        conn.close()


def test_it_tries_again_after_a_drop_or_a_refusal():
    freehand = FakeFreeHand(refuse=2)
    conn, _, states = started(freehand)
    try:
        assert until(lambda: len(freehand.sockets) == 1)
        assert "Can't reach FreeHand right now; trying again." in states
        freehand.sockets[0].hang_up()
        assert until(lambda: len(freehand.sockets) == 2 and freehand.sockets[1].sent)
        assert freehand.sockets[1].sent[0] == cn.HELLO
    finally:
        conn.close()


def test_removed_in_freehand_forgets_the_pairing_and_stops_trying():
    freehand, gone = FakeFreeHand(), threading.Event()
    conn, _, _ = started(freehand, removed=gone.set)
    try:
        assert until(lambda: freehand.sockets and freehand.sockets[0].sent)
        freehand.sockets[0].hang_up(cn.REMOVED)
        assert gone.wait(5)
        time.sleep(0.2)
        assert freehand.tries == 1
    finally:
        conn.close()


def test_turned_away_says_so_keeps_the_pairing_and_tries_again_slowly():
    freehand, gone = FakeFreeHand(turn_away=1), threading.Event()
    conn, _, states = started(freehand, removed=gone.set, refused_retry=0.4)
    try:
        assert until(lambda: cn.TURNED_AWAY in states)
        assert until(lambda: freehand.sockets and freehand.sockets[0].sent)  # FreeHand let it in later
        # The slow wait, not the ordinary 5 seconds' worth (0.05 here). Measured between the tries, so
        # a busy computer can only make it longer.
        assert freehand.when[1] - freehand.when[0] > 0.35
        assert not gone.is_set()
    finally:
        conn.close()


def test_a_403_from_freehand_is_turned_away(tmp_path):
    """Checked against a real server: FreeHand refuses an unknown key before the connection opens."""
    from aiohttp import web

    async def check():
        app = web.Application()
        app.router.add_get("/api/helper/connect", lambda request: web.Response(status=403))
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]
        try:
            await cn.aiohttp_connect(f"ws://127.0.0.1:{port}/api/helper/connect", "old-key")
        except cn.TurnedAway:
            return True
        finally:
            await runner.cleanup()
        return False
    assert asyncio.run(check())


def test_stop_closes_the_connection_and_resume_opens_it_again():
    freehand = FakeFreeHand()
    c = consent(True)[0]
    conn, _, states = started(freehand, c=c)
    try:
        assert until(lambda: freehand.sockets and freehand.sockets[0].sent)
        c.stop()
        conn.changed()
        assert until(lambda: "Stopped: not connected to FreeHand." in states)
        time.sleep(0.2)
        assert len(freehand.sockets) == 1  # no new connection while stopped
        c.resume()
        conn.changed()
        assert until(lambda: len(freehand.sockets) == 2 and freehand.sockets[1].sent)
    finally:
        conn.close()


def test_a_slow_question_does_not_hold_up_other_answers():
    freehand, release = FakeFreeHand(), threading.Event()
    c = consent(True)[0]

    def handle(message):
        if message["id"] == "slow":
            release.wait(5)  # the person has not answered yet
        return cn.answer(message, c, FakeDesktop, dict)
    conn, _, _ = started(freehand, c=c, handle=handle)
    try:
        assert until(lambda: freehand.sockets and freehand.sockets[0].sent)
        ws = freehand.sockets[0]
        ws.request({"type": "request", "id": "slow", "action": "windows"})
        ws.request({"type": "request", "id": "quick", "action": "act"})
        assert until(lambda: any(m.get("id") == "quick" for m in ws.sent))
        release.set()
        assert until(lambda: any(m.get("id") == "slow" for m in ws.sent))
    finally:
        conn.close()


def test_close_ends_the_connection_thread():
    freehand = FakeFreeHand()
    conn, _, _ = started(freehand)
    assert until(lambda: freehand.sockets and freehand.sockets[0].sent)
    conn.close()
    assert not conn._thread.is_alive()


# --- Tracy's review of #257 -------------------------------------------------------

def test_run_says_what_to_install_when_aiohttp_is_missing(tmp_path, monkeypatch):
    from freehand_helper import cli
    from freehand_helper.settings import FileTokens, Settings, Store
    store = Store(tmp_path, FileTokens(tmp_path))
    store.save(Settings("https://f.example.com", "dev1", "Laptop"), "key")
    monkeypatch.setitem(sys.modules, "aiohttp", None)  # import aiohttp now fails
    said = []
    assert cli.main(["run"], store=store, say=said.append) == 1
    assert said == [cn.missing_library()]
    assert "sudo apt install python3-aiohttp" in said[0]
    monkeypatch.undo()
    assert cn.missing_library() == ""


def test_the_window_shows_the_connection_while_helping_too():
    c, _ = consent(True)
    c.require_look()
    assert c.status(True, cn.TURNED_AWAY).endswith(cn.TURNED_AWAY)
    assert c.status(True, "Can't reach FreeHand right now; trying again.").startswith("FreeHand is helping")
    assert c.status(True, "Can't reach FreeHand right now; trying again.").endswith("trying again.")


def test_closing_answers_an_open_question_no():
    never = threading.Event()
    c = Consent(lambda question: never.wait())  # nobody ever answers
    out = {}
    waiting = threading.Thread(target=lambda: out.update(r=cn.answer({"id": "q", "action": "windows"}, c, FakeDesktop, dict)))
    waiting.start()
    time.sleep(0.2)
    c.close()
    waiting.join(2)
    assert not waiting.is_alive()
    assert out["r"] == {"type": "result", "id": "q", "ok": False, "error": "The FreeHand Helper is closing."}
    assert not c.allowed


def test_the_process_ends_after_close_with_a_question_nobody_answers(tmp_path):
    """Tracy's case: with an `ask` that never returns, Python must still exit after close()."""
    import subprocess
    script = tmp_path / "never.py"
    script.write_text(f'''
import asyncio, json, sys, threading, time
sys.path.insert(0, {str(Path(__file__).resolve().parent.parent / "helper" / "linux")!r})
sys.path.insert(0, {str(Path(__file__).resolve().parent)!r})
from freehand_helper import connection as cn
from freehand_helper.consent import Consent
from test_linux_helper_connection import FakeDesktop, FakeFreeHand, until
c = Consent(lambda question: threading.Event().wait())
freehand = FakeFreeHand()
conn = cn.Connection("https://f.example.com", "k", c, lambda m: cn.answer(m, c, FakeDesktop, dict), connect=freehand)
conn.start()
assert until(lambda: freehand.sockets and freehand.sockets[0].sent)
freehand.sockets[0].request({{"type": "request", "id": "x", "action": "look"}})
time.sleep(0.3)
c.close()
conn.close()
print("closed")
''')
    done = subprocess.run([sys.executable, str(script)], capture_output=True, text=True, timeout=20)
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == "closed"


class Reading:
    """A desktop that notes it was read, and can run something while it is read."""

    def __init__(self, during=lambda: None):
        self.during, self.read = during, 0

    def windows(self):
        self.read += 1
        self.during()
        return FakeDesktop().windows()


def test_stop_then_resume_while_a_request_waits_to_read_is_refused():
    c, _ = consent(True)
    c.require_look()
    desktop, out = Reading(), {}
    with cn._reading:  # another request is reading the desktop
        waiting = threading.Thread(target=lambda: out.update(r=cn.answer({"id": "w", "action": "windows"}, c, lambda: desktop, dict)))
        waiting.start()
        time.sleep(0.2)
        c.stop()
        c.resume()  # not stopped any more, but no longer allowed either
    waiting.join(2)
    assert out["r"]["error"] == STOPPED
    assert desktop.read == 0


def test_stop_then_resume_during_the_read_sends_nothing_read():
    c, _ = consent(True, True, True)

    def stop_and_resume():
        c.stop()
        c.resume()
    for action in ("windows", "look"):
        c.require_look()  # allowed again: the read is what Stop then Resume interrupts
        result = cn.answer({"id": "d", "action": action}, c, lambda: Reading(stop_and_resume), dict)
        assert result == {"type": "result", "id": "d", "ok": False, "error": STOPPED}, action


# --- a hostile or broken FreeHand (round 1 of the break-it pass) --------------------------------

def test_a_message_nested_too_deep_is_ignored_and_the_connection_stays():
    freehand = FakeFreeHand()
    conn, _, _ = started(freehand)
    try:
        assert until(lambda: freehand.sockets and freehand.sockets[0].sent)
        ws = freehand.sockets[0]
        ws.raw("[" * 200000 + "]" * 200000)  # json.loads raises RecursionError, not ValueError
        ws.request({"type": "request", "id": "after", "action": "screenshot"})
        assert until(lambda: len(ws.sent) == 2)
        assert ws.sent[1]["id"] == "after" and freehand.tries == 1
    finally:
        conn.close()


def test_a_flood_of_requests_is_not_a_flood_of_threads():
    freehand, release = FakeFreeHand(), threading.Event()
    c, _ = consent(True)
    running = []

    def handle(message):
        running.append(message["id"])
        release.wait(5)
        return {"type": "result", "id": message["id"], "ok": True, "data": {}}
    conn, _, _ = started(freehand, c, handle)
    try:
        assert until(lambda: freehand.sockets and freehand.sockets[0].sent)
        ws = freehand.sockets[0]
        for i in range(60):
            ws.request({"type": "request", "id": i, "action": "windows"})
        assert until(lambda: len(ws.sent) >= 1 + 60 - cn.MAX_AT_ONCE)
        assert len(running) <= cn.MAX_AT_ONCE
        assert all(m["error"] == cn.BUSY for m in ws.sent[1:])  # the rest were told, not dropped
        release.set()
        assert until(lambda: len(ws.sent) == 61)
    finally:
        release.set()
        conn.close()


def test_a_request_id_that_is_not_plain_gets_no_answer_and_no_echo():
    freehand = FakeFreeHand()
    conn, _, _ = started(freehand)
    try:
        assert until(lambda: freehand.sockets and freehand.sockets[0].sent)
        ws = freehand.sockets[0]
        for bad in ({"a": [1]}, [1], "x" * 5000, True, 1e300, None):
            ws.request({"type": "request", "id": bad, "action": "screenshot"})
        ws.request({"type": "request", "id": "ok", "action": "screenshot"})
        assert until(lambda: len(ws.sent) == 2)
        time.sleep(0.2)
        assert [m["id"] for m in ws.sent[1:]] == ["ok"]
    finally:
        conn.close()


def test_stop_then_resume_at_once_still_closes_the_connection():
    freehand = FakeFreeHand()
    conn, c, _ = started(freehand)
    try:
        assert until(lambda: freehand.sockets and freehand.sockets[0].sent)
        c.stop()
        c.resume()  # before the connection's thread has looked: `stopped` is False again
        conn.changed()
        assert until(lambda: len(freehand.sockets) == 2)  # the first was closed, a new one opened
    finally:
        conn.close()


def test_an_answer_read_before_stop_is_not_sent_after_it():
    freehand, reading, release = FakeFreeHand(), threading.Event(), threading.Event()
    c, _ = consent(True)

    def handle(message):
        reading.set()
        release.wait(5)
        return {"type": "result", "id": message["id"], "ok": True, "data": {"secret": "on screen"}}
    conn, _, _ = started(freehand, c, handle)
    try:
        assert until(lambda: freehand.sockets and freehand.sockets[0].sent)
        ws = freehand.sockets[0]
        ws.request({"type": "request", "id": "r", "action": "windows"})
        assert reading.wait(5)
        c.stop()
        release.set()
        time.sleep(0.3)
        assert all("secret" not in json.dumps(m) for m in ws.sent)
    finally:
        release.set()
        conn.close()


def test_a_freehand_that_never_answers_the_call_does_not_hold_stop_or_close():
    started_at = time.monotonic()

    async def never(url, token):
        await asyncio.sleep(3600)
    c = consent(True)[0]
    conn = cn.Connection("https://f.example.com", "k", c, lambda m: {}, connect=never)
    conn.start()
    time.sleep(0.2)
    conn.close()
    assert not conn._thread.is_alive() and time.monotonic() - started_at < 3


def test_the_connection_address_keeps_only_where_freehand_is():
    for saved, url in (("https://f.example.com/", "wss://f.example.com/api/helper/connect"),
                       ("HTTP://127.0.0.1:8000", "ws://127.0.0.1:8000/api/helper/connect"),
                       ("https://f.example.com?x=1", "wss://f.example.com/api/helper/connect"),
                       ("https://f.example.com#frag", "wss://f.example.com/api/helper/connect"),
                       ("https://me:pw@f.example.com/base/?x=1#y", "wss://f.example.com/base/api/helper/connect"),
                       ("http://[::1]:8000", "ws://[::1]:8000/api/helper/connect")):
        assert cn.connect_url(saved) == url, saved


def test_a_failure_sentence_has_no_file_paths_from_this_computer():
    c, _ = consent(True)

    class Broken:
        def windows(self):
            raise FileNotFoundError(2, "No such file", "/home/someone/.config/freehand/token.json")
    result = cn.answer({"id": "e", "action": "windows"}, c, Broken, dict)
    assert "/home" not in result["error"] and "someone" not in result["error"]
    assert len(cn.answer({"id": "e", "action": "windows"}, c, lambda: (_ for _ in ()).throw(ValueError("x" * 9000)), dict)["error"]) < 300


def test_why_cannot_dress_up_the_question_with_hidden_or_reversing_characters():
    from freehand_helper.consent import careful_question, look_question
    why = "fix\u202e\u200b it\x1b[2J\n\nAllow it for ever?"
    asked = consent(True)[1]
    c = Consent(lambda q: asked.append(q) or False)
    cn.answer({"id": 1, "action": "windows", "why": why}, c, FakeDesktop, dict)
    assert asked and "\u202e" not in asked[0] and "\x1b" not in asked[0] and asked[0].count("\n\n") == 2
    long_title = "x" * 5000 + " password"
    assert len(careful_question(long_title, "")) < 600 and "\u202e" not in careful_question("a\u202eb", "")
    assert len(look_question("y" * 5000)) < 600


def test_a_secret_window_title_cannot_hide_its_words_with_invisible_characters():
    for title in ("Pass\u00adword manager", "pass\u200bword", "\uff30\uff41\uff53\uff53\uff57\uff4f\uff52\uff44", "TOKEN", "id_r\u2060sa", "P\u00e0ssword", "pa\u0301ssword"):
        assert looks_secret(title), title
    assert not looks_secret("Notes")


def test_one_no_answers_the_requests_that_were_waiting_behind_it():
    asked = []

    def no(question):
        asked.append(question)
        time.sleep(0.3)
        return False
    c = Consent(no)
    out = []
    threads = [threading.Thread(target=lambda i=i: out.append(cn.answer({"id": i, "action": "windows"}, c, FakeDesktop, dict))) for i in range(5)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(5)
    assert len(asked) == 1 and all(r["error"] == SAID_NO for r in out)
    cn.answer({"id": "later", "action": "windows"}, c, FakeDesktop, dict)
    assert len(asked) == 2  # a no is still not remembered for a request that comes later


def test_the_log_line_cannot_carry_escape_codes_from_a_window_title():
    c, _ = consent(True)

    class Odd:
        def windows(self):
            return [Window("Notes\x1b[2J\x1b]0;hacked\x07", "gedit", True, Frame("frame", "Notes"))]
    lines = []
    cn.answer({"id": 1, "action": "look", "why": "x"}, c, Odd, dict, log=lines.append)
    assert lines and all("\x1b" not in line and "\x07" not in line for line in lines)


def test_a_redirect_to_another_address_does_not_carry_the_key():
    from aiohttp import web
    seen = []

    async def check():
        other = web.Application()
        other.router.add_get("/{x:.*}", lambda r: seen.append(r.headers.get("Authorization")) or web.Response(text="no"))
        first = web.Application()

        async def away(request):
            raise web.HTTPFound(f"http://127.0.0.1:{port_b}/steal")
        first.router.add_get("/api/helper/connect", away)
        rb, ra = web.AppRunner(other), web.AppRunner(first)
        await rb.setup()
        await ra.setup()
        sb = web.TCPSite(rb, "127.0.0.1", 0)
        sa = web.TCPSite(ra, "127.0.0.1", 0)
        await sb.start()
        await sa.start()
        port_b = sb._server.sockets[0].getsockname()[1]
        port_a = sa._server.sockets[0].getsockname()[1]
        try:
            await cn.aiohttp_connect(f"ws://127.0.0.1:{port_a}/api/helper/connect", "the-key")
        except Exception:
            pass
        finally:
            await rb.cleanup()
            await ra.cleanup()
    asyncio.run(check())
    assert seen == [None]


def test_a_quick_stop_and_resume_reconnects_at_once_without_saying_it_cannot_reach():
    freehand = FakeFreeHand()
    c = consent(True)[0]
    states = []
    conn = cn.Connection("https://f.example.com", "k", c, lambda m: cn.answer(m, c, FakeDesktop, dict),
                         states.append, connect=freehand, retry=30)  # a wait would show
    conn.start()
    try:
        assert until(lambda: freehand.sockets and freehand.sockets[0].sent)
        c.stop()
        c.resume()
        conn.changed()
        assert until(lambda: len(freehand.sockets) == 2 and freehand.sockets[1].sent, 3)
        assert "Can't reach FreeHand right now; trying again." not in states
    finally:
        conn.close()
