"""Notifications on a phone or another device: when FreeHand sends one,
who may switch them on, and the page and worker that show them
(core/web_push.py does the sending; tests/test_web_push.py checks that).

- Something waiting for a yes, a reminder or a job's result notifies the
  person's devices, unless it already went to their chat app.
- What shows on a locked screen is brief: never what the yes is for.
- Anyone signed in switches their own device on; a child's sign-in can't yet.
- Signing a device out ends its notifications.
"""
import asyncio
import base64
import contextlib
import os
import re
import threading
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi.testclient import TestClient

from core import agent_config, notices, people, security, sessions, web_push
from server import MEMBER_ROUTES, SESSION_HEADER, app, get_or_create_api_key

STATIC = Path(__file__).resolve().parent.parent / "freehand" / "static"
PAGE = (STATIC / "index.html").read_text(encoding="utf-8")
WORKER = (STATIC / "sw.js").read_text(encoding="utf-8")
CHILD = {"name": "Lerato", "role": "child", "parents": ["owner"], "age_band": "under_13",
         "daily_messages": 50, "consent": True}


def b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def subscription(name="abc"):
    """What a browser hands the page when notifications are switched on."""
    point = ec.generate_private_key(ec.SECP256R1()).public_key().public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    return {"endpoint": f"https://fcm.googleapis.com/fcm/send/{name}",
            "keys": {"p256dh": b64(point), "auth": b64(os.urandom(16))}}


@contextlib.contextmanager
def as_person(person_id):
    token = people.set_current(person_id)
    try:
        yield
    finally:
        people.reset(token)


@pytest.fixture
def told(monkeypatch):
    """Every notification FreeHand asks for, instead of sending it."""
    asked = []
    monkeypatch.setattr(web_push, "send_soon",
                        lambda person, title, body="", url="/", tag="", urgent=False, kind="": asked.append(
                            {"person": person, "title": title, "body": body, "url": url, "tag": tag,
                             "urgent": urgent, "kind": kind}))
    return asked


@pytest.fixture
def chat_app(monkeypatch):
    record = {"sent": [], "works": True}

    async def fake_send(channel, to, text):
        record["sent"].append((channel, to, text))
        return record["works"]
    monkeypatch.setattr(notices, "_send", fake_send)
    return record


@pytest.fixture
def owner():
    return TestClient(app, headers={"X-API-Key": get_or_create_api_key()})


def signed_in(person_id, device="Android phone, Chrome"):
    token = sessions.start(person_id, device)
    return TestClient(app, headers={SESSION_HEADER: token}), token


def needs_a_yes(source=None, caller=None):
    return security.intercept_action("oauth_access", "send an email to the school about Lerato's allergy",
                                     {"tool": "send_email"}, source, caller, force_confirm=True)


# ── When FreeHand needs a yes ────────────────────────────────────────

def test_something_waiting_for_a_yes_notifies_the_persons_devices_and_says_nothing_of_what(told):
    held = needs_a_yes()
    assert held["status"] == "pending"
    (asked,) = told
    assert asked["person"] == "owner" and asked["urgent"] is True
    assert asked["title"] == "FreeHand needs your yes"
    assert asked["body"] == "Open FreeHand to see what it's asking."
    shown = asked["title"] + asked["body"]
    for private in ("email", "school", "Lerato", "allergy"):
        assert private not in shown
    assert asked["url"] == "/#command"                       # where what's waiting is shown


def test_three_things_waiting_show_as_one_notification(told):
    for _ in range(3):
        needs_a_yes()
    assert {asked["tag"] for asked in told} == {"approval"}


def test_its_the_person_whose_yes_it_is_who_is_notified(told):
    thandi = people.add_person("Thandi")["id"]
    with as_person(thandi):
        needs_a_yes()
    assert [asked["person"] for asked in told] == [thandi]


@pytest.mark.parametrize("source", ["telegram", "slack", "whatsapp"])
def test_asked_from_a_chat_app_the_yes_is_asked_for_there_not_twice(told, monkeypatch, source):
    monkeypatch.setattr(security, "_send_external_approval", lambda *a, **k: None)
    needs_a_yes(source, "555")
    assert told == []


def test_a_childs_waiting_request_doesnt_notify_the_child(owner, told):
    assert owner.post("/api/people", json=CHILD).status_code == 200
    with as_person("lerato"):
        needs_a_yes()
    assert told == []


def test_a_notification_going_wrong_never_stops_the_asking(monkeypatch):
    def broken(*a, **k):
        raise RuntimeError("no notifications today")
    monkeypatch.setattr(web_push, "send_soon", broken)
    assert needs_a_yes()["status"] == "pending"
    assert asyncio.run(notices.deliver("Phone the dentist.", "Dentist"))["web"]


# ── A reminder, or a job's result ────────────────────────────────────

def test_a_reminder_notifies_with_its_title_only(told):
    out = asyncio.run(notices.deliver("Phone Dr Naidoo on 011 555 0199 about the test results.", "Phone the doctor"))
    (asked,) = told
    assert asked["person"] == "owner" and asked["title"] == "Phone the doctor"
    assert asked["body"] == "Open FreeHand to read it." and asked["url"] == "/#command"
    assert asked["tag"] == f"notice-{out['web']}" and asked["urgent"] is False
    assert "Naidoo" not in asked["title"] + asked["body"] and "results" not in asked["title"] + asked["body"]


def test_a_notice_with_no_title_still_says_something(told):
    asyncio.run(notices.deliver("Done."))
    assert told[0]["title"] == "FreeHand has something for you"


def test_a_result_that_reached_the_chat_app_isnt_sent_twice(told, chat_app):
    asyncio.run(notices.deliver("The weather: sunny.", "Weather", target={"channel": "telegram", "to": "111"}))
    assert len(chat_app["sent"]) == 1 and told == []


def test_a_result_the_chat_app_didnt_take_goes_to_the_devices_instead(told, chat_app):
    chat_app["works"] = False
    asyncio.run(notices.deliver("The weather: sunny.", "Weather", target={"channel": "telegram", "to": "111"}))
    assert [asked["title"] for asked in told] == ["Weather"]


def test_a_members_reminder_notifies_the_member(told):
    thandi = people.add_person("Thandi")["id"]
    asyncio.run(notices.deliver("Fetch the children at 3.", "School run", person=thandi))
    assert [asked["person"] for asked in told] == [thandi]


def test_from_the_reminder_to_the_notification_service(monkeypatch):
    """The whole way, with only the notification service itself faked."""
    posts = []
    monkeypatch.setattr(web_push, "_post", lambda endpoint, body, headers: posts.append((endpoint, body)) or 201)
    web_push.subscribe("owner", subscription("mine"))
    asyncio.run(notices.deliver("Phone the dentist on 011 555 0100.", "Dentist"))
    for thread in threading.enumerate():
        if thread.name == "freehand-notify":
            thread.join(timeout=10)
    ((endpoint, body),) = posts
    assert endpoint.endswith("/mine") and b"Dentist" not in body and b"011" not in body   # sealed


# ── Switching them on: anyone signed in, for their own device ────────

def test_a_browser_is_given_freehands_public_key_and_never_the_private_one(owner):
    r = owner.get("/api/push/key")
    assert r.status_code == 200 and r.json() == {"key": web_push.public_key()}
    private = web_push._key_path().read_text(encoding="utf-8")
    assert r.json()["key"] not in private


def test_nobody_who_isnt_signed_in_gets_anywhere():
    stranger = TestClient(app)
    assert stranger.get("/api/push/key").status_code == 401
    for path in ("/api/push/subscribe", "/api/push/unsubscribe", "/api/push/test"):
        assert stranger.post(path, json={"subscription": subscription()}).status_code == 401, path


def test_a_member_switches_their_own_device_on_and_off(monkeypatch):
    thandi = people.add_person("Thandi")["id"]
    client, _ = signed_in(thandi)
    for route in (("GET", "/api/push/key"), ("POST", "/api/push/subscribe"),
                  ("POST", "/api/push/unsubscribe"), ("POST", "/api/push/test")):
        assert route in MEMBER_ROUTES
    mine = subscription("thandis")
    assert client.get("/api/push/key").status_code == 200
    assert client.post("/api/push/subscribe", json={"subscription": mine}).json() == {"on": True}
    assert web_push.is_on(thandi, mine["endpoint"]) and not web_push.is_on("owner", mine["endpoint"])
    assert client.post("/api/push/unsubscribe", json={"endpoint": mine["endpoint"]}).json() == {"on": False}
    assert not web_push.is_on(thandi, mine["endpoint"])


def test_nobody_can_switch_off_someone_elses_device(owner):
    thandi = people.add_person("Thandi")["id"]
    client, _ = signed_in(thandi)
    owners = subscription("owners")
    assert owner.post("/api/push/subscribe", json={"subscription": owners}).status_code == 200
    client.post("/api/push/unsubscribe", json={"endpoint": owners["endpoint"]})
    assert web_push.is_on("owner", owners["endpoint"])


def test_an_address_that_isnt_a_notification_service_is_refused_in_plain_words(owner):
    """Or anyone signed in could make FreeHand send requests inside its own network."""
    inside = {**subscription(), "endpoint": "http://hindsight:8888/v1/default/banks"}
    r = owner.post("/api/push/subscribe", json={"subscription": inside})
    assert r.status_code == 400 and "doesn't know this browser's notification service" in r.json()["detail"]
    assert owner.post("/api/push/subscribe", json={}).status_code == 400


def test_a_childs_sign_in_cant_have_notifications_unless_a_parent_allowed_it(owner):
    assert owner.post("/api/people", json=CHILD).status_code == 200
    client, _ = signed_in("lerato")
    assert client.get("/api/me").json()["may_notify"] is False
    r = client.post("/api/push/subscribe", json={"subscription": subscription("hers")})
    assert r.status_code == 400 and r.json()["detail"] == "A parent hasn't allowed notifications for your sign-in. Ask them."
    assert not web_push.is_on("lerato", "https://fcm.googleapis.com/fcm/send/hers")


def test_the_test_notification_goes_to_the_one_who_asked_and_says_how_it_went(owner, monkeypatch):
    posts = []
    monkeypatch.setattr(web_push, "_post", lambda endpoint, body, headers: posts.append(endpoint) or 201)
    assert owner.post("/api/push/test").json() == {"sent": 0, "gone": 0, "failed": 0}
    thandi = people.add_person("Thandi")["id"]
    client, _ = signed_in(thandi)
    client.post("/api/push/subscribe", json={"subscription": subscription("thandis")})
    owner.post("/api/push/subscribe", json={"subscription": subscription("owners")})
    assert client.post("/api/push/test").json() == {"sent": 1, "gone": 0, "failed": 0}
    assert posts == ["https://fcm.googleapis.com/fcm/send/thandis"]


# ── A device's notifications end with its sign-in ────────────────────

def test_signing_out_forgets_the_devices_notifications_at_once():
    thandi = people.add_person("Thandi")["id"]
    client, _ = signed_in(thandi)
    mine = subscription("thandis")
    client.post("/api/push/subscribe", json={"subscription": mine})
    assert client.post("/api/sign-out").status_code == 200
    assert not web_push.is_on(thandi, mine["endpoint"])


def test_the_owner_signing_a_device_out_forgets_its_notifications_too(owner):
    thandi = people.add_person("Thandi")["id"]
    phone, _ = signed_in(thandi, "iPhone, Safari")
    tablet, _ = signed_in(thandi, "iPad, Safari")
    on_phone, on_tablet = subscription("phone"), subscription("tablet")
    phone.post("/api/push/subscribe", json={"subscription": on_phone})
    tablet.post("/api/push/subscribe", json={"subscription": on_tablet})
    device = next(d for d in sessions.devices(thandi) if d["device"] == "iPhone, Safari")
    assert sessions.end_device(thandi, device["id"]) is True
    assert not web_push.is_on(thandi, on_phone["endpoint"]) and web_push.is_on(thandi, on_tablet["endpoint"])
    sessions.end_all(thandi)
    assert not web_push.is_on(thandi, on_tablet["endpoint"])


def test_signing_in_again_on_the_same_device_carries_on(monkeypatch):
    """The page says "still on" each time it opens; the device then belongs to the new sign-in."""
    monkeypatch.setattr(web_push, "_post", lambda endpoint, body, headers: 201)
    thandi = people.add_person("Thandi")["id"]
    first, token = signed_in(thandi)
    mine = subscription("thandis")
    first.post("/api/push/subscribe", json={"subscription": mine})
    second, _ = signed_in(thandi)
    second.post("/api/push/subscribe", json={"subscription": mine})
    sessions.end(token)
    assert web_push.send(thandi, "x")["sent"] == 1


def test_a_shared_tablet_notifies_whoever_switched_it_on_last(monkeypatch):
    monkeypatch.setattr(web_push, "_post", lambda endpoint, body, headers: 201)
    thandi, sam = people.add_person("Thandi")["id"], people.add_person("Sam")["id"]
    tablet = subscription("tablet")
    signed_in(thandi)[0].post("/api/push/subscribe", json={"subscription": tablet})
    signed_in(sam)[0].post("/api/push/subscribe", json={"subscription": tablet})
    assert web_push.send(thandi, "x")["sent"] == 0 and web_push.send(sam, "x")["sent"] == 1


# ── The page ─────────────────────────────────────────────────────────

def test_the_switch_is_at_the_foot_of_every_page_so_members_reach_it_too():
    footer = PAGE[PAGE.index('<footer class="site-footer">'):PAGE.index("</footer>")]
    assert '<p id="notify-here" hidden>' in footer
    assert '<button type="button" class="secondary" id="notify-toggle" hidden></button>' in footer
    assert 'id="notify-test" hidden>Send a test notification</button>' in footer
    assert "data-owner-only" not in footer
    assert "'Notify me on this device'" in PAGE and "'Stop notifying this device'" in PAGE


def test_where_it_cant_work_the_page_says_why_and_shows_no_dead_button():
    start = PAGE.index("window.setUpNotifications = (function() {")
    code = PAGE[start:PAGE.index("// ---- Signing in as a person ----", start)]
    for why in ("It needs an address that starts with https.",
                "first add FreeHand to the home screen",
                "This browser can\\'t show FreeHand\\'s notifications.",
                "This FreeHand can\\'t notify devices yet.",
                "are blocked in this browser\\'s settings"):
        assert why in code, why
    assert "disabled" not in code                      # nothing greyed out that can't explain itself
    assert "show(why, '')" in code and "show(BLOCKED, '')" in code
    assert "if (me.child && !me.may_notify) return;" in code


def test_the_page_asks_permission_only_from_a_press():
    """An iPhone refuses a page that asks by itself, and nobody likes one that does."""
    assert PAGE.count("Notification.requestPermission(") == 1
    start = PAGE.index("function switchOn() {")
    assert "Notification.requestPermission()" in PAGE[start:start + 300]
    # Called from the two buttons' presses, and nowhere else.
    assert PAGE.count("press(switchOn, 'Switching notifications on...');") == 2
    assert PAGE.count("switchOn") == 3                                          # those two, and where it's written
    press = PAGE[PAGE.index("function press(what, saying) {"):][:700]
    assert "what().then(done, done);" in press                                  # run there and then, in the press itself


def test_a_second_press_before_the_first_has_finished_does_nothing():
    """Two quick presses used to switch one browser on twice (Dec 2026, Tracy's own computer)."""
    press = PAGE[PAGE.index("function press(what, saying) {"):][:700]
    assert "if (!worker || working) return;" in press and "working = true;" in press
    assert "working = false;" in press[press.index("function done() {"):]
    assert press.index("showStatus(saying, 'success');") < press.index("what().then(done, done);")   # says it's working, at once
    assert "toggle.setAttribute('aria-busy', 'true');" in press and "toggle.removeAttribute('aria-busy');" in press
    assert "disabled" not in press                       # never greyed out: it would lose the screen reader's place


def test_switching_on_or_off_brings_the_owners_lists_up_to_date():
    """The record said "Nothing yet." after notifications had just been switched on (Dec 2026)."""
    press = PAGE[PAGE.index("function press(what, saying) {"):][:700]
    assert "if (me && me.owner && loadOtherDevices.lists) loadOtherDevices.lists();" in press
    assert '<details class="stack-top" id="od-notify-lately">' in PAGE
    assert "lately.addEventListener('toggle', function() { if (lately.open) refreshLists(); });" in PAGE
    assert "if (location.hash === '#other-devices') refreshLists();" in PAGE
    refresh = PAGE[PAGE.index("function refreshLists() {"):][:500]
    assert "renderDevices(" in refresh and "renderNotifications(" in refresh
    assert "render(d)" not in refresh                    # not the address box: someone may be typing in it


def notify_code():
    start = PAGE.index("window.setUpNotifications = (function() {")
    return PAGE[start:PAGE.index("// ---- Signing in as a person ----", start)]


def test_the_button_stops_saying_busy_while_the_browsers_question_waits():
    """The button stayed "busy" for as long as the browser's own question went unanswered,
    and that question is easily missed (Dec 2026, Tracy's own computer)."""
    code = notify_code()
    on = code[code.index("function switchOn() {"):code.index("function switchOff() {")]
    assert "setTimeout(function() { if (mine === presses) sayWhereToLook(); }, 6000);" in on
    assert on.count("clearTimeout(nudge);") == 2                       # whether the browser answers or fails
    where = code[code.index("function sayWhereToLook() {"):code.index("function switchOn() {")]
    assert "working = false;" in where and "toggle.removeAttribute('aria-busy');" in where
    assert "show(ASKING, 'Notify me on this device');" in where        # stays on the page, with the button to ask again
    assert "showStatus(ASKING, 'success');" in where                   # and is read out
    asking = " ".join(code[code.index("var ASKING = "):code.index("var SLOW_FREEHAND")].split())
    for words in ("Your browser is asking whether FreeHand may notify you on this device.",
                  "by the address", "a small bell", "Choose Allow", "the F6 key moves to the question"):
        assert words in asking, words
    # The answer still counts when it comes, and the page says it's working again.
    assert on.index("if (!working) {") < on.index("return keepOn();")
    assert "toggle.setAttribute('aria-busy', 'true');" in on


def test_pressing_again_while_the_question_waits_asks_again_and_switches_on_once():
    code = notify_code()
    press = code[code.index("function press(what, saying) {"):][:700]
    assert "presses++;" in press
    on = code[code.index("function switchOn() {"):code.index("function switchOff() {")]
    assert "var mine = presses;" in on
    # The earlier press stops there, before anything is switched on or said.
    assert on.index("if (mine !== presses) return new Promise(function() {});") < on.index("if (allowed !== 'granted')")


def test_no_step_of_switching_on_or_off_can_wait_for_ever():
    """A browser or a connection that never answers: FreeHand gives up and says what didn't answer."""
    code = notify_code()
    within = code[code.index("function within(seconds, step, tooSlow) {"):code.index("function keepOn() {")]
    assert "setTimeout(function() { no(new Error(tooSlow)); }, seconds * 1000);" in within
    assert within.count("clearTimeout(timer);") == 2
    keep = code[code.index("function keepOn() {"):code.index("function loadKinds() {")]
    for step in ("within(20, apiFetch('/api/push/key').then(answer), SLOW_FREEHAND)",
                 "within(10, worker.pushManager.getSubscription(), SLOW_BROWSER)",
                 "within(10, sub ? sub.unsubscribe() : null, SLOW_BROWSER)",
                 "within(30, worker.pushManager.subscribe(",
                 "within(20, post('/api/push/subscribe', { subscription: sub.toJSON() }), SLOW_FREEHAND)"):
        assert step in keep, step
    off = code[code.index("function switchOff() {"):code.index("function offerOnce() {")]
    for step in ("within(10, worker.pushManager.getSubscription(), SLOW_BROWSER)",
                 "within(20, post('/api/push/unsubscribe', { endpoint: sub.endpoint }), SLOW_FREEHAND)",
                 "within(10, sub.unsubscribe(), SLOW_BROWSER)"):
        assert step in off, step
    # Nothing in the browser is asked for without a limit.
    assert code.count("pushManager.getSubscription()") == 3
    assert code.count("within(10, worker.pushManager.getSubscription()") == 2 and "within(10, asked, SLOW_BROWSER)" in code
    assert code.count("pushManager.subscribe(") == 1 and code.count("sub.unsubscribe()") == 2
    for words in ("FreeHand took too long to answer. Try again in a moment.",
                  "This browser took too long to answer. Try again in a moment.",
                  "Check that this device is on the internet, then try again."):
        assert words in code, words


def test_switching_off_says_so_only_when_it_happened():
    code = notify_code()
    off = code[code.index("function switchOff() {"):code.index("function offerOnce() {")]
    assert "'Notifications couldn\\'t be switched off. '" in off
    # Not being able to tell FreeHand doesn't stop the browser's side being switched off.
    assert off.index("SLOW_FREEHAND).catch(function() {})") < off.index("sub.unsubscribe()")


def test_the_switch_is_still_offered_when_the_browser_doesnt_say_how_things_stand():
    assert ".catch(function() { if (worker) showState(); });" in notify_code()


def test_a_browser_that_answers_late_still_counts():
    """Just started, Chrome took 18 seconds to say notifications were on. The
    page had stopped listening after 10, and said they were off."""
    code = notify_code()
    late = code[code.index("var before = presses;"):code.index(".catch(function() { if (worker) showState(); });")]
    assert "within(10, asked, SLOW_BROWSER).then(carryOn, function() {" in late
    # The switch is offered meanwhile; a press since then wins.
    assert late.index("showState();\n              return asked.then(") > 0
    assert "return asked.then(function(sub) { return presses === before ? carryOn(sub) : null; });" in late


def test_the_offer_from_the_home_screen_can_be_put_away_and_comes_once():
    notice = PAGE[PAGE.index('<div id="notify-notice"'):][:600]
    assert "hidden" in notice.split(">", 1)[0]
    assert '<p id="notify-notice-text" role="status"></p>' in notice
    assert 'id="notify-yes">Yes, notify me on this device</button>' in notice and 'id="notify-later">Not now</button>' in notice
    assert "localStorage.setItem('freehand_notify_later', '1')" in PAGE
    assert "if (!alreadyAnApp() || Notification.permission !== 'default' || saidLater()) return;" in PAGE


def test_the_owners_page_says_where_each_device_switches_them_on():
    section = PAGE[PAGE.index('<section id="other-devices"'):][:1500]
    assert 'at the bottom of FreeHand\'s page on that device' in " ".join(section.split())


def test_the_page_tells_freehand_its_still_on_only_for_whoever_switched_it_on():
    assert "localStorage.setItem('freehand_notify_person', who())" in PAGE
    assert "if (!sub || Notification.permission !== 'granted' || !mine()) { showState(); offerOnce(); return null; }" in PAGE


# ── The worker ───────────────────────────────────────────────────────

def test_the_worker_always_shows_something_when_woken():
    start = WORKER.index("self.addEventListener('push'")
    code = WORKER[start:WORKER.index("self.addEventListener('notificationclick'")]
    assert code.count("self.registration.showNotification(") == 1 and "event.waitUntil(" in code
    assert "try { said = (event.data && event.data.json()) || {}; } catch (e) {}" in code   # even if it can't be read
    assert "'FreeHand has something for you'" in code and "if (" not in code.split("event.waitUntil(")[1]


def test_pressing_a_notification_only_ever_opens_freehand():
    code = WORKER[WORKER.index("self.addEventListener('notificationclick'"):]
    assert "event.notification.close();" in code
    assert "if (asked.origin === self.location.origin) target = asked;" in code
    assert "self.clients.openWindow(target.href)" in code and code.count("openWindow(") == 1
    assert "open[i].focus()" in code
    # And the page only goes where FreeHand has pages.
    assert "if (/^#[a-z-]+$/.test(e.data.page || '') && location.hash !== e.data.page) location.hash = e.data.page;" in PAGE


def test_the_worker_still_keeps_nothing_of_what_it_shows():
    code = WORKER[WORKER.index("self.addEventListener('push'"):]
    for keeps in ("caches.", "indexedDB", "fetch("):
        assert keeps not in code, keeps


# ── What the owner sees of it (Phones and other devices) ─────────────

def test_the_owners_page_says_which_devices_have_notifications_on(owner):
    thandi = people.add_person("Thandi")["id"]
    phone, _ = signed_in(thandi, "iPhone, Safari")
    tablet, _ = signed_in(thandi, "iPad, Safari")
    phone.post("/api/push/subscribe", json={"subscription": subscription("phone")})
    devices = {d["device"]: d["notifies"] for d in owner.get("/api/other-devices").json()["devices"]}
    assert devices == {"iPhone, Safari": True, "iPad, Safari": False}
    assert "(dev.notifies ? ' Notifications are on.' : '')" in PAGE


def test_the_owners_page_says_what_happened_lately_newest_first_in_plain_words(owner):
    thandi = people.add_person("Thandi")["id"]
    phone, _ = signed_in(thandi)
    mine = subscription("phone")
    phone.post("/api/push/subscribe", json={"subscription": mine}, headers={"user-agent": "Mozilla/5.0 (Linux; Android 14) Chrome/130 Mobile"})
    phone.post("/api/push/unsubscribe", json={"endpoint": mine["endpoint"]})
    lately = owner.get("/api/other-devices").json()["notifications"]
    assert [line["what"] for line in lately] == ["Notifications switched off on the device.", "Notifications switched on."]
    assert set(lately[0]) == {"at", "name", "device", "what"} and lately[0]["name"] == "Thandi"
    assert "Android" in lately[0]["device"]
    assert "phone" not in str(lately).replace("Android phone", "") and "fcm" not in str(lately)   # never the device's address


def test_only_the_owner_sees_the_record():
    thandi = people.add_person("Thandi")["id"]
    client, _ = signed_in(thandi)
    assert client.get("/api/other-devices").status_code == 403


def test_the_record_is_a_plain_list_tucked_away_on_the_owners_page():
    section = PAGE[PAGE.index('<section id="other-devices"'):]
    section = section[:section.index("</section>")]
    assert "<summary>What happened with notifications lately</summary>" in section
    assert '<ul id="od-notify-record"></ul>' in section and '<p id="od-notify-none" class="empty-state">Nothing yet.</p>' in section
    assert "Never what a notification said." in section
    assert "item.textContent = when + ': ' + line.name + ', ' + line.device + '. ' + line.what;" in PAGE   # text, never markup
