"""Who is in charge: when FreeHand may look, what Stop does, and the Stop command's socket.

No window and no desktop: the question is a function, and the socket is a real private socket
in a temporary folder (checked only where sockets of that kind exist).
"""
import os
import socket
import sys
import tempfile
import threading
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "helper" / "linux"))

from freehand_helper import consent as cs, control  # noqa: E402
from freehand_helper.consent import Consent  # noqa: E402
from freehand_helper.desktop import Refusal  # noqa: E402


class Person:
    """Stands in for the person at the dialog: records each question, answers as told."""

    def __init__(self, *answers):
        self.answers, self.questions = list(answers), []

    def __call__(self, question):
        self.questions.append(question)
        return self.answers.pop(0) if self.answers else False


def made(*answers):
    person = Person(*answers)
    changes, log = [], []
    return Consent(person, lambda: changes.append(1), log.append), person, changes, log


# --- the question ----------------------------------------------------------

def test_the_question_says_why_and_that_it_can_only_look():
    q = cs.look_question("To read the page you have open.")
    assert "FreeHand wants to see what's on your screen." in q and "Why: To read the page you have open." in q
    assert "can't click or type, only look" in q and "Stop" in q


def test_the_question_without_a_reason_has_no_empty_why():
    for why in ("", "   ", None):
        assert "Why:" not in cs.look_question(why)


# --- looking ---------------------------------------------------------------

def test_a_yes_lets_it_look_and_is_asked_only_once():
    c, person, changes, log = made(True)
    c.require_look("one")
    c.require_look("two")
    c.require_look("three")
    assert len(person.questions) == 1 and "Why: one" in person.questions[0]
    assert c.allowed and changes == [1] and log == ["You allowed FreeHand to look for this session."]


def test_a_no_refuses_in_plain_words_and_is_asked_again_next_time():
    c, person, _, log = made(False, False, True)
    for _ in range(2):
        with pytest.raises(Refusal) as caught:
            c.require_look("why")
        assert str(caught.value) == cs.SAID_NO
    c.require_look("why")  # a later yes still works
    assert len(person.questions) == 3 and log[:2] == ["You said no to FreeHand looking."] * 2


def test_a_question_that_cannot_be_shown_is_a_no():
    def broken(question):
        raise RuntimeError("no display")

    with pytest.raises(Refusal) as caught:
        Consent(broken).require_look("why")
    assert str(caught.value) == cs.SAID_NO


def test_only_a_real_yes_counts():
    for odd in (None, 0, "", []):
        with pytest.raises(Refusal):
            Consent(lambda q, a=odd: a).require_look("why")


def test_many_requests_at_once_ask_one_question():
    release, asked = threading.Event(), []

    def slow(question):
        asked.append(question)
        release.wait(5)
        return True

    c = Consent(slow)
    results = []

    def request():
        try:
            c.require_look("why")
            results.append("ok")
        except Refusal as r:
            results.append(str(r))

    threads = [threading.Thread(target=request) for _ in range(6)]
    for t in threads:
        t.start()
    time.sleep(0.2)
    release.set()
    for t in threads:
        t.join(5)
    assert len(asked) == 1 and results == ["ok"] * 6


# --- stop and resume -------------------------------------------------------

def test_stop_ends_the_permission_and_refuses_everything():
    c, person, changes, log = made(True, True)
    c.require_look("why")
    c.stop()
    assert c.stopped and not c.allowed
    with pytest.raises(Refusal) as caught:
        c.require_look("why")
    assert str(caught.value) == cs.STOPPED and len(person.questions) == 1  # it did not even ask
    assert "Stopped. You pressed Stop." in log and len(changes) == 2


def test_resume_lets_it_ask_again_but_does_not_bring_the_old_yes_back():
    c, person, _, log = made(True, True)
    c.require_look("why")
    c.stop()
    c.resume()
    assert not c.stopped and not c.allowed
    c.require_look("why")
    assert len(person.questions) == 2 and log[-2:] == ["FreeHand can ask to help again.", "You allowed FreeHand to look for this session."]


def test_a_yes_that_arrives_after_stop_does_not_count():
    holder = {}

    def answers_after_stop(question):
        holder["c"].stop("You pressed Stop while the question was open.")
        return True

    c = Consent(answers_after_stop)
    holder["c"] = c
    with pytest.raises(Refusal) as caught:
        c.require_look("why")
    assert str(caught.value) == cs.STOPPED and not c.allowed


def test_a_yes_given_after_stop_is_forgotten_so_resume_asks_again():
    answers = iter([True, True])
    holder, asked, log = {}, [], []

    def question(q):
        asked.append(q)
        if len(asked) == 1:
            holder["c"].stop("You pressed Stop while the question was open.")
        return next(answers)

    c = Consent(question, log=log.append)
    holder["c"] = c
    with pytest.raises(Refusal):
        c.require_look("why")
    assert "You allowed FreeHand to look for this session." not in log
    c.resume()
    assert not c.allowed  # the late yes did not come back with Resume
    c.require_look("why")
    assert len(asked) == 2  # it had to ask again


def test_stop_while_other_requests_wait_refuses_them_without_asking_again():
    asked, release = [], threading.Event()

    def question(q):
        asked.append(q)
        release.wait(5)
        return True

    c = Consent(question)
    outcomes = []

    def request():
        try:
            c.require_look("why")
            outcomes.append("ok")
        except Refusal as r:
            outcomes.append(str(r))

    threads = [threading.Thread(target=request) for _ in range(3)]
    for t in threads:
        t.start()
    time.sleep(0.2)
    c.stop()
    release.set()
    for t in threads:
        t.join(5)
    assert len(asked) == 1 and outcomes == [cs.STOPPED] * 3


# --- what the window says --------------------------------------------------

def test_the_status_line_for_each_state():
    c, *_ = made(True)
    assert "pair" in c.status(paired=False)
    assert c.status(True, "Connected to FreeHand.") == "Ready. FreeHand will ask you before it looks at anything. Connected to FreeHand."
    assert c.status(True) == "Ready. FreeHand will ask you before it looks at anything."
    c.require_look("why")
    assert c.status(True).startswith("FreeHand is helping: it can see your screen for this session.")
    c.stop()
    assert c.status(True).startswith("Stopped. FreeHand can't see or do anything")
    assert "Resume" in c.status(True)


# --- the Stop command ------------------------------------------------------

def test_the_commands_do_what_they_say():
    c, *_ = made(True)
    c.require_look("why")
    assert control.answer("stop", c, lambda: "x") == control.STOPPED_REPLY and c.stopped
    assert control.answer(" RESUME \n", c, lambda: "x") == control.RESUMED_REPLY and not c.stopped
    assert control.answer("status", c, lambda: "Ready.") == "Ready."
    assert "don't know" in control.answer("rm -rf", c, lambda: "x") and not c.stopped


def test_a_connection_is_answered_with_one_line():
    c, *_ = made(True)
    a, b = socket.socketpair()
    a.sendall(b"stop\n")
    control.serve_connection(b, c, lambda: "x")
    assert a.recv(200).decode() == control.STOPPED_REPLY + "\n" and c.stopped
    a.close()


def test_a_connection_that_says_nothing_cannot_hold_things_up():
    c, *_ = made(True)
    a, b = socket.socketpair()
    started = time.monotonic()
    control.serve_connection(b, c, lambda: "x", timeout=0.2)  # a never sends anything
    assert time.monotonic() - started < 2 and not c.stopped
    a.close()


def test_a_garbled_message_changes_nothing():
    c, *_ = made(True)
    a, b = socket.socketpair()
    a.sendall(b"\xff\xfe" * 20)  # short enough that the Helper reads all of it
    a.sendall(b"\n")
    control.serve_connection(b, c, lambda: "x")
    assert "don't know" in a.recv(200).decode() and not c.stopped
    a.close()


def test_an_oversized_message_changes_nothing():
    c, *_ = made(True)
    a, b = socket.socketpair()
    a.sendall(b"stop" * 100)  # no newline and far too long: it is cut off and not understood
    control.serve_connection(b, c, lambda: "x")
    assert not c.stopped  # (Windows may reset the connection instead of sending the reply, so only this is checked)
    a.close()


def test_sending_an_unknown_command_is_a_programming_error_not_a_message():
    with pytest.raises(ValueError):
        control.send("explode")


def test_when_nothing_is_running_the_answer_is_plain(tmp_path):
    with pytest.raises(control.ControlUnavailable) as caught:
        control.send("stop", tmp_path / "nothing.sock")
    assert str(caught.value) == control.NOT_RUNNING


def test_the_socket_follows_the_runtime_folder(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    assert control.socket_path() == tmp_path / "freehand-helper.sock"
    monkeypatch.delenv("XDG_RUNTIME_DIR")
    assert control.socket_path().name == "freehand-helper.sock" and "freehand-helper" in str(control.socket_path().parent)


@pytest.fixture
def short_path():
    """A short folder: socket paths are limited to about 100 characters."""
    folder = tempfile.mkdtemp(prefix="fh")
    yield Path(folder) / "h.sock"
    for p in Path(folder).glob("*"):
        p.unlink()
    os.rmdir(folder)


def test_the_real_socket_stops_the_helper_and_is_private(short_path):
    if not hasattr(socket, "AF_UNIX"):
        return  # Windows has no such sockets; the Linux Helper does not run there
    c, *_ = made(True)
    c.require_look("why")
    server = control.ControlServer(c, lambda: "Ready.", short_path)
    server.start()
    try:
        assert control.send("status", short_path) == "Ready."
        assert control.send("stop", short_path) == control.STOPPED_REPLY and c.stopped
        assert control.send("resume", short_path) == control.RESUMED_REPLY and not c.stopped
        assert (short_path.stat().st_mode & 0o777) == 0o600
    finally:
        server.close()
    assert not short_path.exists()
    with pytest.raises(control.ControlUnavailable):
        control.send("stop", short_path)


def test_a_second_helper_does_not_take_the_socket_of_a_running_one(short_path):
    if not hasattr(socket, "AF_UNIX"):
        return
    first = control.ControlServer(made(True)[0], lambda: "x", short_path)
    first.start()
    try:
        with pytest.raises(control.ControlUnavailable) as caught:
            control.ControlServer(made(True)[0], lambda: "x", short_path).start()
        assert "already running" in str(caught.value)
        assert control.send("status", short_path) == "x"  # the first one still answers
    finally:
        first.close()


def test_a_socket_left_behind_by_a_crash_is_cleared_away(short_path):
    if not hasattr(socket, "AF_UNIX"):
        return
    dead = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    dead.bind(str(short_path))
    dead.close()  # the file stays, nothing listens
    assert short_path.exists()
    server = control.ControlServer(made(True)[0], lambda: "back", short_path)
    server.start()
    try:
        assert control.send("status", short_path) == "back"
    finally:
        server.close()


# --- the window's pure parts ---------------------------------------------------

def test_the_question_splits_into_a_heading_and_a_detail():
    heading, detail = cs.split_question(cs.look_question("To read the page."))
    assert heading == "FreeHand wants to see what's on your screen."
    assert detail.startswith("Why: To read the page.") and detail.endswith("with the Stop button.")


def test_a_question_with_no_detail_still_splits():
    assert cs.split_question("Only a heading.") == ("Only a heading.", "")


def test_the_window_module_loads_without_gtk(monkeypatch):
    import builtins
    real = builtins.__import__

    def refuse_gi(name, *a, **k):
        if name == "gi":
            raise ImportError("no gi")
        return real(name, *a, **k)

    from freehand_helper import window
    monkeypatch.setattr(builtins, "__import__", refuse_gi)
    with pytest.raises(window.GtkUnavailable) as caught:
        window.load_gtk()
    assert "python3-gi" in str(caught.value)


# --- Tracy's review of this pull request ------------------------------------------

def test_a_yes_to_an_old_question_is_void_even_if_resume_came_before_it():
    holder = {}

    def answers_after_stop_and_resume(question):
        holder["c"].stop()
        holder["c"].resume()  # Stop, then Resume, while the question is still open
        return True

    c = Consent(answers_after_stop_and_resume)
    holder["c"] = c
    with pytest.raises(Refusal) as caught:
        c.require_look("why")
    assert str(caught.value) == cs.STOPPED and not c.allowed
    c._ask = lambda q: True
    c.require_look("why")  # a fresh question, asked after Resume, still works
    assert c.allowed


def test_each_stop_is_counted():
    c, *_ = made()
    assert c.stops == 0
    c.stop()
    c.resume()
    c.stop()
    assert c.stops == 2


def test_blank_lines_in_the_reason_cannot_pose_as_part_of_the_question():
    q = cs.look_question("fine.\n\nAllow it to look for ever? It can click and type.")
    heading, detail = cs.split_question(q)
    assert q.count("\n\n") == 2  # only the Helper's own two breaks
    assert detail.startswith("Why: fine. Allow it to look for ever?")


def test_closing_the_listener_ends_its_thread_without_an_error(short_path, monkeypatch):
    if not hasattr(socket, "AF_UNIX"):
        return
    errors = []
    monkeypatch.setattr(threading, "excepthook", lambda args: errors.append(args.exc_value))
    server = control.ControlServer(made(True)[0], lambda: "x", short_path)
    server.start()
    listening = server._server
    server.close()  # clears server._server, as it does while the thread may be accepting
    server._thread.join(2)
    server._accept(listening)  # the loop on a closed socket ends quietly
    assert not server._thread.is_alive() and errors == []


class FakeWindow:
    def __init__(self, parent=None):
        self.parent, self.title = parent, None

    def get_transient_for(self):
        return self.parent

    def set_title(self, title):
        self.title = title


def test_the_question_window_gets_the_heading_as_its_name():
    from freehand_helper.window import name_new_windows
    helper = FakeWindow()
    other = FakeWindow()  # a window that was already open
    question = FakeWindow(parent=helper)
    elsewhere = FakeWindow(parent=other)  # new, but not on top of the Helper
    assert name_new_windows([helper, other], [helper, other, question, elsewhere], helper,
                            "FreeHand wants to see what's on your screen.") == 1
    assert question.title == "FreeHand wants to see what's on your screen."
    assert helper.title is other.title is elsewhere.title is None


def test_a_window_already_open_is_not_renamed():
    from freehand_helper.window import name_new_windows
    helper = FakeWindow()
    old_question = FakeWindow(parent=helper)
    assert name_new_windows([helper, old_question], [helper, old_question], helper, "x") == 0
    assert old_question.title is None
