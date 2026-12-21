"""The page is patient with a patchy connection (Dec 2026, a real phone).

Through Tailscale, some of a phone's requests came back "bad gateway".
One of them was "who am I?", and the page put the sign-in screen in front
of someone who was signed in. The rest left parts of the page empty.

These run the page's own functions in Node.js, with a pretend FreeHand
that fails first and answers later. Like tests/test_page_scripts.py they
need Node.js, which GitHub's runners have; without it, they say so.
"""
import json
import re
import shutil
import subprocess
from pathlib import Path

PAGE = (Path(__file__).parent.parent / "freehand" / "static" / "index.html").read_text(encoding="utf-8")


def function_text(name: str) -> str:
    """One of the page's functions, as written (it ends at the first
    closing brace at its own indent)."""
    found = re.search(rf"^( *)function {name}\(.*?^\1\}}$", PAGE, flags=re.S | re.M)
    assert found, f"the page has no function {name}"
    return found.group(0)


def run(script: str, tmp_path) -> dict:
    node = shutil.which("node")
    assert node, "This test needs Node.js (https://nodejs.org) to run the page's scripts."
    path = tmp_path / "check.js"
    path.write_text(script, encoding="utf-8")
    done = subprocess.run([node, str(path)], capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr[:1500]
    return json.loads(done.stdout.strip().splitlines()[-1])


# Waits are made instant, and counted, so the tests are quick and can say how long the page would wait.
PRELUDE = """
var waited = [];
var realTimeout = setTimeout;
setTimeout = function(fn, ms) { waited.push(ms); return realTimeout(fn, 0); };
function answer(status, type, body) {
  return { ok: status >= 200 && status < 300, status: status,
           headers: { get: function(name) { return name.toLowerCase() === 'content-type' ? type : null; } },
           json: function() { return Promise.resolve(body || {}); } };
}
var plan = [], asked = 0;
function fetch(url, options) {
  asked++;
  var next = plan.length > 1 ? plan.shift() : plan[0];
  return next === 'no connection' ? Promise.reject(new TypeError('Failed to fetch')) : Promise.resolve(next);
}
"""


def ask(tmp_path, plan: str, method: str = "GET", options: str = "{}"):
    script = PRELUDE + function_text("fetchPatiently") + f"""
plan = {plan};
fetchPatiently('/api/tasks', {options}, '{method}', 2).then(
  function(res) {{ console.log(JSON.stringify({{ status: res.status, asked: asked, waited: waited }})); }},
  function(err) {{ console.log(JSON.stringify({{ failed: String(err.message), asked: asked, waited: waited }})); }});
"""
    return run(script, tmp_path)


BAD_GATEWAY = "answer(502, 'text/plain')"
FINE = "answer(200, 'application/json')"


def test_a_lookup_that_hits_a_bad_gateway_is_asked_again(tmp_path):
    got = ask(tmp_path, f"[{BAD_GATEWAY}, {FINE}]")
    assert got == {"status": 200, "asked": 2, "waited": [500]}


def test_a_lookup_that_cant_connect_is_asked_again(tmp_path):
    got = ask(tmp_path, f"['no connection', 'no connection', {FINE}]")
    assert got == {"status": 200, "asked": 3, "waited": [500, 1500]}


def test_it_gives_up_after_three_tries_and_says_what_happened(tmp_path):
    assert ask(tmp_path, f"[{BAD_GATEWAY}]") == {"status": 502, "asked": 3, "waited": [500, 1500]}
    assert ask(tmp_path, "['no connection']") == {"failed": "Failed to fetch", "asked": 3, "waited": [500, 1500]}


def test_something_that_changes_things_is_never_sent_twice(tmp_path):
    """Sending an email or approving something twice would be worse than
    saying it didn't work."""
    for method in ("POST", "PUT", "DELETE"):
        assert ask(tmp_path, f"[{BAD_GATEWAY}, {FINE}]", method) == {"status": 502, "asked": 1, "waited": []}
        assert ask(tmp_path, f"['no connection', {FINE}]", method) == {"failed": "Failed to fetch", "asked": 1, "waited": []}


def test_freehands_own_errors_are_not_asked_again(tmp_path):
    """FreeHand's errors come as JSON ("the memory service isn't running"):
    asking again would only make the page slower to say so."""
    for own in ("answer(502, 'application/json')", "answer(503, 'application/json')", "answer(500, 'text/plain')",
                "answer(404, 'application/json')", "answer(401, 'application/json')"):
        got = ask(tmp_path, f"[{own}, {FINE}]")
        assert got["asked"] == 1 and got["waited"] == [], own


def test_a_request_the_page_cancelled_itself_is_left_alone(tmp_path):
    got = ask(tmp_path, f"['no connection', {FINE}]", options="{ signal: { aborted: true } }")
    assert got == {"failed": "Failed to fetch", "asked": 1, "waited": []}


def test_every_request_the_page_makes_goes_through_it():
    body = function_text("apiFetchNow")
    assert "return fetchPatiently(url, options, method, 2).then(" in body
    assert "fetch(url, options)" not in body


# ── "Who am I?" not getting through isn't "not signed in" ────────────

WHO = """
var box = { hidden: true }, text = { textContent: '' };
var document = { getElementById: function(id) { return id === 'cant-reach' ? box : id === 'cant-reach-text' ? text : null; } };
var shownWhile = [];
function apiFetch(url) {
  shownWhile.push(!box.hidden);
  var next = plan.length > 1 ? plan.shift() : plan[0];
  if (next === 'no connection') return Promise.reject(new TypeError('Failed to fetch'));
  if (next === 'signed out') return Promise.reject(new Error('signed out'));
  return Promise.resolve(next);
}
"""


def who(tmp_path, plan: str):
    script = PRELUDE + WHO + function_text("cantReach") + function_text("askWhoIAm") + f"""
plan = {plan};
askWhoIAm().then(function(me) {{
  realTimeout(function() {{
    console.log(JSON.stringify({{ me: me, shownWhile: shownWhile, noticeLeftUp: !box.hidden, said: text.textContent, waited: waited }}));
  }}, 20);
}});
"""
    return run(script, tmp_path)


ME = "answer(200, 'application/json', { id: 'owner', owner: true })"


def test_signed_in_and_answered_at_once_nothing_is_said(tmp_path):
    got = who(tmp_path, f"[{ME}]")
    assert got["me"] == {"id": "owner", "owner": True}
    assert got["shownWhile"] == [False] and got["noticeLeftUp"] is False and got["said"] == ""


def test_not_getting_through_says_so_keeps_asking_and_then_carries_on(tmp_path):
    got = who(tmp_path, f"['no connection', answer(502, 'text/plain'), answer(504, 'text/plain'), {ME}]")
    assert got["me"] == {"id": "owner", "owner": True}, "it must end up signed in, not at the sign-in screen"
    assert got["shownWhile"] == [False, True, True, True]  # the notice went up after the first failure
    assert got["noticeLeftUp"] is False  # and came down when FreeHand answered
    assert "isn't answering" in got["said"] and "still signed in" in got["said"]
    assert got["waited"].count(5000) == 3


def test_freehand_saying_youre_not_signed_in_still_shows_the_sign_in_screen(tmp_path):
    for refused in ("answer(401, 'application/json')", "answer(403, 'application/json')", "'signed out'"):
        got = who(tmp_path, f"[{refused}]")
        assert got["me"] is None and got["noticeLeftUp"] is False and 5000 not in got["waited"], refused


def test_the_page_starts_by_asking_patiently_and_has_somewhere_to_say_so():
    assert "return askWhoIAm()" in function_text("whoAmI")
    assert re.search(r'<div id="cant-reach" class="update-notice" hidden>\s*<p id="cant-reach-text" role="status"></p>', PAGE)


# ── A sign-in link, pasted ───────────────────────────────────────────

def test_the_sign_in_screen_says_what_to_do_and_takes_a_pasted_link():
    """Someone at this screen on her phone asked "must I do anything?",
    and couldn't type her name: it was a list to choose from. Now the name
    is typed, so strangers who reach the screen aren't shown who's here."""
    screen = PAGE[PAGE.index('<section id="sign-in"'):PAGE.index('<p id="signed-in-as"')]
    assert "Type your name, then press Send me a code." in screen
    assert '<label for="sign-in-name">Your name, as FreeHand knows you</label>' in screen
    assert '<input type="text" id="sign-in-name" autocomplete="username"' in screen
    assert "sign-in-people" not in PAGE and "/api/sign-in/people" not in PAGE and 'type = \'radio\'' not in screen
    assert "postJson('/api/sign-in/code', { name: who })" in PAGE
    assert "postJson('/api/sign-in/check', { name: typedName(), code: code })" in PAGE
    assert "signInSay(d.message + ' Type the code in below.');" in PAGE     # FreeHand's own words, the same for everyone
    assert 'id="sign-in-code" inputmode="numeric" autocomplete="one-time-code" maxlength="12"' in screen  # 8 digits and a space
    assert '<summary>I have a sign-in link</summary>' in screen
    assert '<label for="sign-in-link">The sign-in link</label>' in screen
    assert '<button type="button" id="sign-in-link-use">Sign in with the link</button>' in screen


SAVE = """
var shown = [], signIn = { hidden: %s };
var document = { getElementById: function(id) { return id === 'sign-in' ? signIn : null; } };
var location = { reload: function() {} };
var REFUSED_SAVE_MSG = 'Not saved', last401WarnAt = 0, lastRefusedSaveAt = 0;
function storedApiKey() { return ''; }
function storedSession() { return ''; }
function forgetSession() {}
function showSignedOut() {}
function showStatus(text) { shown.push(text); }
function fetchPatiently() { return Promise.resolve(answer(401, 'application/json')); }
"""


def refused_save(tmp_path, sign_in_hidden: str):
    script = PRELUDE + SAVE % sign_in_hidden + function_text("apiFetchNow") + """
apiFetchNow('/api/timezone', { method: 'POST' }).then(
  function() { console.log(JSON.stringify({ refused: false, shown: shown })); },
  function(err) { console.log(JSON.stringify({ refused: err.message, shown: shown, noted: lastRefusedSaveAt > 0 })); });
"""
    return run(script, tmp_path)


def test_the_sign_in_screen_isnt_covered_by_not_saved(tmp_path):
    """The page saves the time zone by itself as it opens. On a phone that
    hadn't signed in yet, "Not saved" in red sat on top of the sign-in
    buttons."""
    assert refused_save(tmp_path, "false") == {"refused": "unauthorized", "shown": [], "noted": True}


def test_anywhere_else_a_refused_save_still_says_not_saved(tmp_path):
    assert refused_save(tmp_path, "true") == {"refused": "unauthorized", "shown": ["Not saved"], "noted": True}


PASTE = """
var said = [], posted = [], stored = [], reloaded = 0, handlers = {};
var box = { value: '', focus: function() {}, addEventListener: function() {} };
var use = { addEventListener: function(kind, fn) { handlers[kind] = fn; } };
var document = { getElementById: function(id) { return id === 'sign-in-link-use' ? use : id === 'sign-in-link' ? box : null; } };
var location = { reload: function() { reloaded++; } };
function signInSay(text) { said.push(text); }
function storeSession(token) { stored.push(token); }
function postJson(url, body) {
  posted.push([url, body.link]);
  return body.link === 'TOKEN_abcdefghijklmnopqrstuvwxyz-0123456789_ABCD'
    ? Promise.resolve({ session: 'a-session' }) : Promise.reject(new Error('That sign-in link has been used or has run out.'));
}
"""


def paste(tmp_path, text: str):
    start = PAGE.index("// A sign-in link, pasted:")
    block = PAGE[PAGE.index("(function() {", start):PAGE.index("document.getElementById('sign-out')", start)]
    script = PASTE + block + f"""
box.value = {json.dumps(text)};
handlers.click();
setTimeout(function() {{ console.log(JSON.stringify({{ said: said, posted: posted, stored: stored, reloaded: reloaded }})); }}, 20);
"""
    return run(script, tmp_path)


def test_a_pasted_link_signs_in_whichever_way_it_was_copied(tmp_path):
    token = "TOKEN_abcdefghijklmnopqrstuvwxyz-0123456789_ABCD"
    for text in (f"https://my-pc.tail1234.ts.net/#sign-in={token}", f"  http://192.168.1.20:8000/#sign-in={token}\n",
                 f"Your FreeHand sign-in link, for this device. It works once, for 15 minutes:\nhttps://x.ts.net/#sign-in={token}\nIf you",
                 token):
        got = paste(tmp_path, text)
        assert got["posted"] == [["/api/sign-in/link", token]], text
        assert got["stored"] == ["a-session"] and got["reloaded"] == 1 and got["said"][-1] == "Signed in."


def test_something_that_isnt_a_link_is_never_sent_and_says_so(tmp_path):
    for text in ("", "hello", "https://my-pc.tail1234.ts.net/", "123456"):
        got = paste(tmp_path, text)
        assert got["posted"] == [] and got["reloaded"] == 0, text
        assert "doesn't look like a sign-in link" in got["said"][-1]


def test_a_used_link_says_so_and_doesnt_sign_in(tmp_path):
    got = paste(tmp_path, "https://x.ts.net/#sign-in=some-other-token-that-was-used-already")
    assert got["stored"] == [] and got["reloaded"] == 0
    assert got["said"][-1] == "That sign-in link has been used or has run out."
