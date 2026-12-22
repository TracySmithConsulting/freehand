"""The Linux Helper's pairing: address rules, where the key is kept, and the commands.

No network, no keyring and no desktop: the server is a function, the keyring is a fake.
"""
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "helper" / "linux"))

from freehand_helper import address, cli, pairing, settings  # noqa: E402
from freehand_helper.address import ASK, OK, REFUSE, check_address  # noqa: E402
from freehand_helper.settings import FileTokens, KeyringTokens, Settings, Store  # noqa: E402

GOOD_REPLY = {"ok": True, "device_id": "ab12cd", "token": "TOKEN-SECRET-123", "name": "Laptop"}


# --- addresses -------------------------------------------------------------

@pytest.mark.parametrize("typed,url", [
    ("https://freehand.example.com", "https://freehand.example.com"),
    ("https://freehand.example.com/", "https://freehand.example.com"),
    ("  https://freehand.example.com  ", "https://freehand.example.com"),
    ("freehand.example.com", "https://freehand.example.com"),  # no scheme: encrypted unless it is local
    ("https://freehand.example.com:8443", "https://freehand.example.com:8443"),
])
def test_an_https_address_is_fine_and_tidied(typed, url):
    assert check_address(typed) == address.Address(url, OK)


@pytest.mark.parametrize("typed", ["http://localhost:8000", "localhost:8000", "http://127.0.0.1:8000", "http://[::1]:8000"])
def test_plain_http_to_this_computer_is_fine(typed):
    result = check_address(typed)
    assert result.verdict == OK and result.url.startswith("http://")


@pytest.mark.parametrize("typed", [
    "http://192.168.1.20:8000", "http://10.0.0.5", "http://172.16.0.1", "http://172.31.255.1",
    "http://nas.local:8000", "192.168.1.20:8000", "http://[fd12:3456::1]",
])
def test_plain_http_on_the_home_network_asks_first(typed):
    result = check_address(typed)
    assert result.verdict == ASK and "isn't encrypted" in result.message and result.url.startswith("http://")


@pytest.mark.parametrize("typed", ["http://freehand.example.com", "http://8.8.8.8", "http://172.32.0.1", "http://172.15.0.1",
                                   "http://192.169.1.1", "http://11.0.0.1"])
def test_plain_http_over_the_internet_is_refused(typed):
    result = check_address(typed)
    assert result.verdict == REFUSE and "https://" in result.message


@pytest.mark.parametrize("typed", ["", "   ", "ftp://example.com", "https://", "https://exa mple.com/x?y=1", "https://example.com/some/path",
                                   "https://example.com:notaport"])
def test_things_that_are_not_an_address_are_refused_in_plain_words(typed):
    result = check_address(typed)
    assert result.verdict == REFUSE and "doesn't look like an address" in result.message


def test_a_host_that_only_starts_like_a_private_address_is_not_one():
    assert check_address("http://192.168.1.20.example.com").verdict == REFUSE
    assert check_address("http://localhost.example.com").verdict == REFUSE


# --- where the key is kept -------------------------------------------------

def test_the_key_file_is_private_and_round_trips(tmp_path):
    tokens = FileTokens(tmp_path / "cfg")
    assert tokens.get() == ""
    tokens.set("TOKEN-SECRET-123")
    assert tokens.get() == "TOKEN-SECRET-123"
    if os.name == "posix":
        assert (tokens.path.stat().st_mode & 0o777) == 0o600
        assert (tokens.path.parent.stat().st_mode & 0o777) == 0o700


def test_a_changed_key_replaces_the_old_one_and_clear_removes_it(tmp_path):
    tokens = FileTokens(tmp_path)
    tokens.set("one")
    tokens.set("two")
    assert tokens.get() == "two"
    tokens.clear()
    tokens.clear()  # clearing twice is fine
    assert tokens.get() == ""
    assert not list(tmp_path.glob("*.tmp"))


class FakeSecret:
    """Enough of libsecret for the keyring store."""

    COLLECTION_DEFAULT = "default"
    SchemaFlags = SimpleNamespace(NONE=0)
    SchemaAttributeType = SimpleNamespace(STRING=0)
    Schema = SimpleNamespace(new=lambda name, flags, attrs: SimpleNamespace(name=name, attrs=attrs))

    def __init__(self, locked=False):
        self.items, self.locked = {}, locked

    def _check(self):
        if self.locked:
            raise RuntimeError("the keyring is locked")

    def password_lookup_sync(self, schema, attributes, cancellable):
        self._check()
        return self.items.get(tuple(sorted(attributes.items())))

    def password_store_sync(self, schema, attributes, collection, label, password, cancellable):
        self._check()
        self.items[tuple(sorted(attributes.items()))] = password
        return True

    def password_clear_sync(self, schema, attributes, cancellable):
        self._check()
        self.items.pop(tuple(sorted(attributes.items())), None)
        return True


def test_the_keyring_keeps_the_key_under_a_name_that_only_this_helper_uses():
    secret = FakeSecret()
    tokens = KeyringTokens(secret)
    assert tokens.get() == ""
    tokens.set("TOKEN-SECRET-123")
    assert tokens.get() == "TOKEN-SECRET-123"
    assert list(secret.items) == [(("application", "freehand-helper"), ("what", "device token"))]
    tokens.clear()
    assert tokens.get() == ""


def test_a_keyring_that_refuses_to_store_is_an_error_not_silence():
    secret = FakeSecret()
    secret.password_store_sync = lambda *a: False
    with pytest.raises(OSError):
        KeyringTokens(secret).set("x")


def test_the_keyring_is_used_when_it_works(tmp_path):
    chosen = settings.choose_tokens(tmp_path, keyring=lambda: KeyringTokens(FakeSecret()))
    assert isinstance(chosen, KeyringTokens)


def test_a_locked_or_missing_keyring_falls_back_to_the_private_file(tmp_path):
    assert isinstance(settings.choose_tokens(tmp_path, keyring=lambda: KeyringTokens(FakeSecret(locked=True))), FileTokens)

    def missing():
        raise ImportError("no gi")

    assert isinstance(settings.choose_tokens(tmp_path, keyring=missing), FileTokens)


# --- settings --------------------------------------------------------------

def test_the_key_is_never_written_to_the_settings_file(tmp_path):
    store = Store(tmp_path, FileTokens(tmp_path))
    store.save(Settings("https://f.example.com", "ab12cd", "Laptop"), "TOKEN-SECRET-123")
    assert "TOKEN-SECRET-123" not in store.path.read_text()
    assert store.load() == Settings("https://f.example.com", "ab12cd", "Laptop") and store.token() == "TOKEN-SECRET-123"
    if os.name == "posix":
        assert (store.path.stat().st_mode & 0o777) == 0o600


def test_nothing_saved_means_not_paired(tmp_path):
    store = Store(tmp_path, FileTokens(tmp_path))
    assert not store.load().paired and store.token() == ""


def test_a_damaged_settings_file_means_not_paired_not_a_crash(tmp_path):
    (tmp_path / "settings.json").write_text("{not json")
    assert not Store(tmp_path, FileTokens(tmp_path)).load().paired
    (tmp_path / "settings.json").write_text("[1, 2]")
    assert not Store(tmp_path, FileTokens(tmp_path)).load().paired


def test_forget_removes_the_key_and_the_id_but_keeps_the_address(tmp_path):
    store = Store(tmp_path, FileTokens(tmp_path))
    store.save(Settings("https://f.example.com", "ab12cd", "Laptop"), "TOKEN-SECRET-123")
    store.forget()
    assert store.token() == "" and store.load() == Settings("https://f.example.com", "", "Laptop")
    assert not store.load().paired


def test_the_key_is_kept_before_the_settings_that_point_at_it(tmp_path):
    class Refuses(FileTokens):
        def set(self, token):
            raise OSError("no room")

    store = Store(tmp_path, Refuses(tmp_path))
    with pytest.raises(OSError):
        store.save(Settings("https://f.example.com", "ab12cd", "Laptop"), "x")
    assert not store.load().paired  # never half paired


def test_the_config_folder_follows_xdg(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    assert settings.config_dir() == tmp_path / "freehand-helper"


# --- pairing ---------------------------------------------------------------

def test_a_good_code_gives_settings_and_a_key():
    sent = []

    def post(url, body):
        sent.append((url, body))
        return 200, GOOD_REPLY

    paired = pairing.pair("https://f.example.com", " 734-219 ", " Laptop ", post)
    assert sent == [("https://f.example.com/api/helper/pair", {"code": "734-219", "name": "Laptop"})]
    assert paired.settings == Settings("https://f.example.com", "ab12cd", "Laptop") and paired.token == "TOKEN-SECRET-123"


def test_the_server_may_tidy_the_name():
    paired = pairing.pair("https://f", "1", "x", lambda u, b: (200, {**GOOD_REPLY, "name": "Tidied"}))
    assert paired.settings.name == "Tidied"


def test_a_code_with_no_digits_is_not_sent():
    sent = []
    with pytest.raises(pairing.PairingFailed) as caught:
        pairing.pair("https://f", "abc", "x", lambda u, b: sent.append(1) or (200, GOOD_REPLY))
    assert "734-219" in str(caught.value) and sent == []


def test_freehands_own_words_are_passed_on_when_the_code_is_wrong():
    reply = {"detail": "That code didn't work. Codes last ten minutes; get a new one in FreeHand."}
    with pytest.raises(pairing.PairingFailed) as caught:
        pairing.pair("https://f", "111-111", "x", lambda u, b: (403, reply))
    assert str(caught.value) == reply["detail"]


def test_an_unreachable_freehand_is_said_plainly():
    def down(url, body):
        raise OSError("name not known")

    with pytest.raises(pairing.PairingFailed) as caught:
        pairing.pair("https://f.example.com", "734-219", "x", down)
    assert "Couldn't reach FreeHand at https://f.example.com" in str(caught.value)


@pytest.mark.parametrize("status,reply", [
    (200, {}), (200, {"ok": True}), (200, {"ok": False, "token": "t", "device_id": "d"}),
    (404, {}), (500, {"detail": "boom"}), (200, {"token": "", "device_id": "d"}),
])
def test_a_reply_that_is_not_a_key_is_never_taken_for_one(status, reply):
    with pytest.raises(pairing.PairingFailed):
        pairing.pair("https://f", "734-219", "x", lambda u, b: (status, reply))


def test_a_wrong_address_that_answers_with_a_web_page_is_explained():
    with pytest.raises(pairing.PairingFailed) as caught:
        pairing.pair("https://f.example.com", "734-219", "x", lambda u, b: (200, {}))
    assert "right address" in str(caught.value)


# --- the commands ----------------------------------------------------------

class Run:
    """Drive the command line with typed answers and a fake FreeHand."""

    def __init__(self, tmp_path, answers=(), reply=(200, GOOD_REPLY)):
        self.store = Store(tmp_path, FileTokens(tmp_path))
        self.answers, self.said, self.asked, self.posts = list(answers), [], [], []
        self.reply = reply

    def ask(self, prompt):
        self.asked.append(prompt)
        return self.answers.pop(0)

    def post(self, url, body):
        self.posts.append((url, body))
        if isinstance(self.reply, Exception):
            raise self.reply
        return self.reply

    def run(self, *argv):
        self.code = cli.main(list(argv), store=self.store, ask=self.ask, post=self.post, say=self.said.append)
        return self.code

    @property
    def out(self):
        return "\n".join(self.said)


def test_pair_with_everything_on_the_line(tmp_path):
    r = Run(tmp_path)
    assert r.run("pair", "--server", "https://f.example.com", "--code", "734-219", "--name", "Laptop") == 0
    assert r.asked == [] and 'Paired with FreeHand as "Laptop"' in r.out
    assert r.store.load().paired and r.store.token() == "TOKEN-SECRET-123"
    assert "TOKEN-SECRET-123" not in r.out  # the key is never shown


def test_pair_asks_for_what_is_missing(tmp_path):
    r = Run(tmp_path, ["f.example.com", "734-219"])
    assert r.run("pair", "--name", "Laptop") == 0
    assert r.posts[0] == ("https://f.example.com/api/helper/pair", {"code": "734-219", "name": "Laptop"})


def test_a_second_pairing_offers_the_saved_address_and_name(tmp_path):
    r = Run(tmp_path)
    r.run("pair", "--server", "https://f.example.com", "--code", "1", "--name", "Laptop")
    r2 = Run(tmp_path, ["", "2"])
    r2.store = r.store
    assert r2.run("pair") == 0
    assert "Enter for https://f.example.com" in r2.asked[0]
    assert r2.posts[0] == ("https://f.example.com/api/helper/pair", {"code": "2", "name": "Laptop"})


def test_the_name_defaults_to_this_computers_name(tmp_path, monkeypatch):
    monkeypatch.setattr(cli.socket, "gethostname", lambda: "kings-laptop")
    r = Run(tmp_path)
    r.run("pair", "--server", "https://f.example.com", "--code", "1")
    assert r.posts[0][1]["name"] == "kings-laptop"


def test_an_internet_address_without_https_is_refused_and_nothing_is_sent(tmp_path):
    r = Run(tmp_path)
    assert r.run("pair", "--server", "http://f.example.com", "--code", "1") == 1
    assert "https://" in r.out and r.posts == [] and not r.store.load().paired


def test_a_home_network_address_asks_and_the_default_is_no(tmp_path):
    r = Run(tmp_path, [""])
    assert r.run("pair", "--server", "http://192.168.1.20:8000", "--code", "1") == 1
    assert "[y/N]" in r.asked[0] and r.posts == [] and "Nothing changed" in r.out


def test_a_home_network_address_pairs_when_the_person_says_yes(tmp_path):
    r = Run(tmp_path, ["y"])
    assert r.run("pair", "--server", "http://192.168.1.20:8000", "--code", "1", "--name", "L") == 0
    assert r.posts[0][0] == "http://192.168.1.20:8000/api/helper/pair"


def test_a_wrong_code_says_what_freehand_said(tmp_path):
    r = Run(tmp_path, reply=(403, {"detail": "That code didn't work."}))
    assert r.run("pair", "--server", "https://f.example.com", "--code", "1") == 1
    assert "Pairing didn't work. That code didn't work." in r.out and not r.store.load().paired


def test_an_unreachable_freehand_leaves_nothing_saved(tmp_path):
    r = Run(tmp_path, reply=OSError("down"))
    assert r.run("pair", "--server", "https://f.example.com", "--code", "1") == 1
    assert "Couldn't reach FreeHand" in r.out and not r.store.load().paired


def test_a_computer_that_cannot_keep_its_key_says_so_and_saves_nothing(tmp_path):
    class Refuses(FileTokens):
        def set(self, token):
            raise OSError("disk full")

    r = Run(tmp_path)
    r.store = Store(tmp_path, Refuses(tmp_path))
    assert r.run("pair", "--server", "https://f.example.com", "--code", "1") == 1
    assert "could not keep its key" in r.out and not r.store.load().paired


def test_status_before_and_after(tmp_path):
    r = Run(tmp_path)
    assert r.run("status") == 0 and "Not paired" in r.out
    r.run("pair", "--server", "https://f.example.com", "--code", "1", "--name", "Laptop")
    r.said.clear()
    r.run("status")
    assert r.out == 'Paired with FreeHand at https://f.example.com as "Laptop".'


def test_unpair_asks_and_the_default_is_no(tmp_path):
    r = Run(tmp_path, ["", "y"])
    r.run("pair", "--server", "https://f.example.com", "--code", "1", "--name", "Laptop")
    assert r.run("unpair") == 0 and r.store.load().paired and "Nothing changed" in r.out
    assert r.run("unpair") == 0 and not r.store.load().paired and r.store.token() == "" and "Unpaired." in r.out


def test_unpair_when_not_paired(tmp_path):
    r = Run(tmp_path)
    assert r.run("unpair") == 0 and "not paired" in r.out and r.asked == []


@pytest.mark.parametrize("argv", [["nonsense"], ["pair", "--wat"], ["pair", "--server"], ["pair", "--code", "--name", "x"]])
def test_wrong_commands_get_the_usage_and_exit_2(tmp_path, argv):
    r = Run(tmp_path)
    assert r.run(*argv) == 2 and r.posts == []


def test_help_and_no_arguments(tmp_path):
    assert Run(tmp_path).run("--help") == 0
    r = Run(tmp_path)
    assert r.run() == 2 and "pair" in r.out


# --- against FreeHand's real pairing endpoint (through its test client) ----

@pytest.fixture
def real_freehand():
    from fastapi.testclient import TestClient

    import server
    from core import helper_hub

    helper_hub._codes.clear()
    helper_hub._bad.clear()
    helper_hub._connected.clear()
    if helper_hub._path().exists():
        helper_hub._path().unlink()
    client = TestClient(server.app)
    keyed = TestClient(server.app, headers={"X-API-Key": server.get_or_create_api_key()})

    def post(url, body):
        reply = client.post(url.replace("http://testserver", ""), json=body)
        return reply.status_code, reply.json()

    yield SimpleNamespace(post=post, new_code=lambda: keyed.post("/api/helper/pair-code").json()["code"], hub=helper_hub)
    helper_hub._connected.clear()


def test_the_real_freehand_gives_this_helper_a_key(real_freehand):
    code = real_freehand.new_code()
    paired = pairing.pair("http://testserver", code, "Linux laptop", real_freehand.post)
    assert paired.settings.name == "Linux laptop" and paired.settings.device_id and paired.token
    assert real_freehand.hub.device_for_token(paired.token)["name"] == "Linux laptop"  # the key is the one FreeHand knows


def test_the_real_freehand_takes_the_code_as_the_person_types_it(real_freehand):
    code = real_freehand.new_code()
    assert code[3] == "-"
    pairing.pair("http://testserver", f"  {code} ", "x", real_freehand.post)  # with the dash and spaces


def test_the_real_freehand_uses_a_code_once_and_says_why_it_failed(real_freehand):
    code = real_freehand.new_code()
    pairing.pair("http://testserver", code, "x", real_freehand.post)
    with pytest.raises(pairing.PairingFailed) as caught:
        pairing.pair("http://testserver", code, "x", real_freehand.post)
    assert "didn't work" in str(caught.value)


def test_the_whole_command_against_the_real_freehand(real_freehand, tmp_path):
    r = Run(tmp_path)
    r.post = real_freehand.post
    code = real_freehand.new_code()
    assert r.run("pair", "--server", "http://localhost", "--code", code, "--name", "Linux laptop") == 0
    assert r.store.load().name == "Linux laptop" and real_freehand.hub.device_for_token(r.store.token())


# --- Tracy's review of this pull request ---------------------------------------

def test_an_address_with_a_space_in_it_is_not_an_address():
    for typed in ("my server", "https://my server", "https://host.example.com/ x", "https://a.example.com\nb"):
        assert address.check_address(typed).verdict == address.REFUSE


def test_a_password_in_the_address_is_refused_not_saved():
    for typed in ("https://user:pass@host.example.com", "https://user@host.example.com", "user:pass@host.example.com"):
        checked = address.check_address(typed)
        assert checked.verdict == address.REFUSE and checked.message == address.NO_PASSWORD and checked.url == ""


def test_something_that_is_not_a_web_server_gets_a_plain_message():
    import http.client

    for oops in (http.client.BadStatusLine("garbage"), http.client.InvalidURL("nonnumeric port"), ValueError("unknown url type")):
        def post(url, body, oops=oops):
            raise oops

        with pytest.raises(pairing.PairingFailed) as caught:
            pairing.pair("https://f.example.com", "734-219", "Laptop", post)
        assert "doesn't look like FreeHand" in str(caught.value)


def test_a_keyring_that_refuses_the_key_falls_back_to_the_private_file(tmp_path):
    class Refuses(KeyringTokens):
        def set(self, token):
            raise RuntimeError("GLib.Error: the keyring said no")

    store = Store(tmp_path, Refuses(FakeSecret()))
    store.save(Settings("https://f.example.com", "ab12cd", "Laptop"), "TOKEN-SECRET-123")
    assert store.token() == "TOKEN-SECRET-123" and store.load().paired  # kept, and not half paired
    assert (tmp_path / "token").read_text().strip() == "TOKEN-SECRET-123"


def test_a_key_saved_in_the_file_is_found_and_cleared_when_a_keyring_works_later(tmp_path):
    FileTokens(tmp_path).set("OLD-KEY")  # saved earlier, when there was no keyring
    (tmp_path / "settings.json").write_text('{"server": "https://f.example.com", "device_id": "ab12cd", "name": "L"}')
    store = Store(tmp_path, KeyringTokens(FakeSecret()))
    assert store.token() == "OLD-KEY"  # still found, so status says paired
    store.forget()
    assert store.token() == "" and not (tmp_path / "token").exists()  # unpair cleared both places


def test_a_new_key_in_the_keyring_removes_an_old_copy_in_the_file(tmp_path):
    FileTokens(tmp_path).set("OLD-KEY")
    store = Store(tmp_path, KeyringTokens(FakeSecret()))
    store.save(Settings("https://f.example.com", "ab12cd", "L"), "NEW-KEY")
    assert store.token() == "NEW-KEY" and not (tmp_path / "token").exists()


def test_a_keyring_that_fails_to_read_or_clear_does_not_stop_the_file_being_used(tmp_path):
    class Broken(KeyringTokens):
        def get(self):
            raise RuntimeError("locked")

        def clear(self):
            raise RuntimeError("locked")

    FileTokens(tmp_path).set("FILE-KEY")
    store = Store(tmp_path, Broken(FakeSecret()))
    assert store.token() == "FILE-KEY"
    store.forget()
    assert store.token() == ""


def test_ctrl_d_or_ctrl_c_at_a_question_ends_politely(tmp_path):
    for stop in (EOFError(), KeyboardInterrupt()):
        r = Run(tmp_path)

        def ask(prompt, stop=stop):
            raise stop

        r.ask = ask
        assert r.run("pair") == 1 and "Nothing changed" in r.out
        assert not r.store.load().paired


# --- Tracy's second look --------------------------------------------------------

class Stubborn(KeyringTokens):
    """A keyring that already holds a key and will neither take a new one nor let the old one go."""

    def __init__(self, old="OLD-KEY"):
        super().__init__(FakeSecret())
        super().set(old)

    def set(self, token):
        raise RuntimeError("GLib.Error: the keyring said no")

    def clear(self):
        raise RuntimeError("GLib.Error: the keyring said no")


def test_a_new_key_in_the_file_is_used_even_if_the_keyring_keeps_an_old_one(tmp_path):
    store = Store(tmp_path, Stubborn())
    store.save(Settings("https://f.example.com", "ab12cd", "L"), "NEW-KEY")
    assert store.token() == "NEW-KEY"
    assert Store(tmp_path, Stubborn()).token() == "NEW-KEY"  # and on the next run, too


def test_the_note_of_where_the_key_is_moves_back_when_the_keyring_works_again(tmp_path):
    Store(tmp_path, Stubborn()).save(Settings("https://f.example.com", "ab12cd", "L"), "FILE-KEY")
    store = Store(tmp_path, KeyringTokens(FakeSecret()))
    store.save(Settings("https://f.example.com", "ab12cd", "L"), "KEYRING-KEY")
    assert store.token() == "KEYRING-KEY" and not (tmp_path / "token").exists()
    assert '"key_in": "keyring"' in store.path.read_text()


def test_unpair_says_so_when_the_keyring_will_not_let_go(tmp_path):
    r = Run(tmp_path, answers=["y"])
    r.store = Store(tmp_path, Stubborn())
    r.store.save(Settings("https://f.example.com", "ab12cd", "L"), "NEW-KEY")
    assert r.run("unpair") == 0
    assert "would not let go" in r.out and "Passwords and Keys" in r.out
    assert not r.store.load().paired and not (tmp_path / "token").exists()


def test_unpair_with_a_working_keyring_just_says_unpaired(tmp_path):
    r = Run(tmp_path, answers=["y"])
    r.store = Store(tmp_path, KeyringTokens(FakeSecret()))
    r.store.save(Settings("https://f.example.com", "ab12cd", "L"), "KEY")
    assert r.run("unpair") == 0 and r.said[-1] == "Unpaired." and r.store.token() == ""
