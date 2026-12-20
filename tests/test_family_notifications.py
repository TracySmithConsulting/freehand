"""Notifications in a family (Tracy's choices, 20 December 2026):

- A parent's own device is told when their child is waiting for a yes, when
  FreeHand is worried about the child, and of the weekly summary, unless
  their chat app was told. In a few words that a child may read too.
- Each person chooses which kinds they're notified about. A worry isn't
  one of them: a parent is always told.
- A child's own device may have notifications only if a parent ticked the
  box. Then: their reminders, and "a parent has answered". Never in their
  quiet hours.
"""
import asyncio
import base64
import contextlib
import os
import re
from datetime import datetime, timezone
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi.testclient import TestClient

from core import agent_config, children, notices, people, security, sessions, web_push
from server import MEMBER_ROUTES, SESSION_HEADER, app, get_or_create_api_key

PAGE = (Path(__file__).resolve().parent.parent / "freehand" / "static" / "index.html").read_text(encoding="utf-8")
CHILD = {"name": "Lerato", "role": "child", "parents": ["owner", "sipho"], "age_band": "under_13",
         "daily_messages": 50, "consent": True}
NOW = datetime(2026, 11, 19, 10, 0, tzinfo=timezone.utc)


def subscription(name):
    point = ec.generate_private_key(ec.SECP256R1()).public_key().public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)

    def b64(data):
        return base64.urlsafe_b64encode(data).rstrip(b"=").decode()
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
    """Every notification FreeHand would send to a device, once it's decided
    the person may be told: who, and in what words."""
    asked = []
    real = web_push._ready

    def ready(person, title, body, url, tag, kind=""):
        if web_push._may_tell(person, kind):
            asked.append({"person": person, "title": title, "body": body, "url": url, "tag": tag, "kind": kind})
        return [], b""
    monkeypatch.setattr(web_push, "_ready", ready)
    assert real is not ready
    return asked


@pytest.fixture
def phoned(monkeypatch):
    sent = []

    async def fake_send(channel, to, text):
        sent.append((channel, to, text))
        return True
    monkeypatch.setattr(notices, "_send", fake_send)
    return sent


@pytest.fixture
def family(phoned):
    """Tracy (the owner, no chat app), Sipho (Telegram), their child Lerato, and Aunt Zodwa."""
    s = agent_config._load_settings()
    s.update(owner_name="Tracy", timezone="Africa/Johannesburg",
             people=[{"id": "sipho", "name": "Sipho", "role": "member", "telegram": ["555"]},
                     {"id": "aunt", "name": "Aunt Zodwa", "role": "member"}])
    agent_config._save_settings(s)
    owner = TestClient(app, headers={"X-API-Key": get_or_create_api_key()})
    r = owner.post("/api/people", json=CHILD)
    assert r.status_code == 200, r.text
    return owner


def allow(family, yes=True, **change):
    r = family.put("/api/people/lerato", json={**CHILD, "notifications": yes, **change})
    assert r.status_code == 200, r.text


def childs_request():
    with as_person("lerato"):
        held = security.intercept_action(
            "oauth_access", "open example.com/sweets", {"tool": "navigate", "args": {"url": "https://example.com/sweets"},
                                                        "needs_owner": True, "parents": ["owner", "sipho"]},
            None, None, force_confirm=True)
        asyncio.run(children.ask_parents(held["approval_id"], "open example.com/sweets"))
    return held["approval_id"]


# ── A parent's own device ────────────────────────────────────────────

def test_a_child_waiting_notifies_the_parent_with_no_chat_app_and_not_what_for(family, told, phoned):
    childs_request()
    assert [to for _, to, _ in phoned] == ["555"]                      # Sipho, on Telegram: told there
    (asked,) = told                                                    # Tracy: on her devices
    assert asked["person"] == "owner" and asked["kind"] == "children"
    assert asked["title"] == "Lerato is waiting for your yes" and asked["body"] == "Open FreeHand to see what for."
    assert "example" not in asked["title"] + asked["body"] and "sweets" not in asked["title"] + asked["body"]
    assert asked["url"] == "/#command"


def test_the_child_isnt_notified_of_their_own_waiting_request(family, told):
    allow(family)
    childs_request()
    assert [asked["person"] for asked in told] == ["owner"]


def test_a_worry_names_the_child_and_never_says_worried_or_why(family, told, phoned):
    with as_person("lerato"):
        asyncio.run(children.raise_alert("She said someone at school hits her.", False, now=NOW))
    (asked,) = told
    assert asked["person"] == "owner"
    assert asked["title"] == "Please open FreeHand about Lerato" and asked["body"] == "There's a message for you."
    shown = (asked["title"] + asked["body"]).lower()
    for private in ("worr", "school", "hit", "danger", "childline"):
        assert private not in shown
    # And what it's about is waiting inside FreeHand.
    with as_person("owner"):
        assert "someone at school hits her" in notices.unseen()[0]["text"]


def test_when_a_parent_is_the_danger_no_parents_device_is_told(family, told):
    with as_person("lerato"):
        asyncio.run(children.raise_alert("Her dad hits her.", True, now=NOW))
    assert told == []


def test_a_worry_cant_be_switched_off_but_requests_can(family, told):
    assert [k["id"] for k in web_push.choices("owner")] == ["yes", "notices", "children"]
    web_push.choose("owner", "children", False)
    childs_request()
    assert told == []
    with as_person("lerato"):
        asyncio.run(children.raise_alert("She said someone at school hits her.", False, now=NOW))
    assert [asked["title"] for asked in told] == ["Please open FreeHand about Lerato"]


def test_the_weekly_summary_notifies_with_its_name_only(family, told, phoned):
    allow(family, yes=False, oversight="summary")
    from datetime import timedelta
    children.record("What is photosynthesis?", {"text": "x"}, "lerato", NOW)
    assert asyncio.run(children.send_weekly_summaries(NOW)) == 0       # the first week starts now
    assert asyncio.run(children.send_weekly_summaries(NOW + timedelta(days=8))) == 1
    (asked,) = told
    assert asked == {"person": "owner", "title": "Lerato's week with FreeHand", "body": "Open FreeHand to read it.",
                     "url": "/#command", "tag": "week-lerato", "kind": "children"}


def test_a_notification_going_wrong_never_stops_the_parents_being_told(family, monkeypatch, phoned):
    def broken(*a, **k):
        raise RuntimeError("no notifications today")
    monkeypatch.setattr(web_push, "send_soon", broken)
    approval = childs_request()
    with as_person("owner"):
        assert f"#{approval}" in notices.unseen()[0]["text"]
    with as_person("lerato"):
        out = asyncio.run(children.raise_alert("She said someone at school hits her.", False, now=NOW))
    assert out["told"] is True


# ── Which kinds each person wants ────────────────────────────────────

def test_everything_is_on_until_someone_says_otherwise_and_its_theirs_alone(family, told):
    assert all(kind["on"] for kind in web_push.choices("owner"))
    web_push.choose("owner", "notices", False)
    assert {k["id"]: k["on"] for k in web_push.choices("owner")} == {"yes": True, "notices": False, "children": True}
    assert all(kind["on"] for kind in web_push.choices("sipho"))
    asyncio.run(notices.deliver("Phone the dentist.", "Dentist"))                       # the owner's: not wanted
    asyncio.run(notices.deliver("Fetch Lerato at 3.", "School run", person="aunt"))    # the aunt's: still wanted
    security.intercept_action("oauth_access", "send an email", {"tool": "send_email"}, None, None, force_confirm=True)
    assert [(asked["person"], asked["kind"]) for asked in told] == [("aunt", "notices"), ("owner", "yes")]
    web_push.choose("owner", "notices", True)
    asyncio.run(notices.deliver("Phone the dentist.", "Dentist"))
    assert told[-1]["title"] == "Dentist"


def test_only_a_parent_is_offered_their_childrens_kind_and_a_child_their_own(family):
    assert [k["id"] for k in web_push.choices("sipho")] == ["yes", "notices", "children"]
    assert [k["id"] for k in web_push.choices("aunt")] == ["yes", "notices"]
    assert [k["id"] for k in web_push.choices("lerato")] == ["notices", "answered"]
    with pytest.raises(ValueError):
        web_push.choose("aunt", "children", False)
    with pytest.raises(ValueError):
        web_push.choose("owner", "everything", False)


def test_the_test_notification_is_always_sent_whatever_is_switched_off(family, told):
    for kind in ("yes", "notices", "children"):
        web_push.choose("owner", kind, False)
    web_push.send("owner", "FreeHand can notify this device")
    assert len(told) == 1


def test_anyone_signed_in_chooses_their_own_kinds(family):
    for route in (("GET", "/api/push/choices"), ("POST", "/api/push/choices")):
        assert route in MEMBER_ROUTES
    aunt = TestClient(app, headers={SESSION_HEADER: sessions.start("aunt", "Android phone, Chrome")})
    assert [k["label"] for k in aunt.get("/api/push/choices").json()["kinds"]] == [
        "When FreeHand needs my yes", "A reminder, or a job's result"]
    r = aunt.post("/api/push/choices", json={"kind": "yes", "on": False})
    assert r.status_code == 200 and r.json()["kinds"][0] == {"id": "yes", "label": "When FreeHand needs my yes", "on": False}
    assert all(kind["on"] for kind in family.get("/api/push/choices").json()["kinds"])   # the owner's are untouched
    assert aunt.post("/api/push/choices", json={"kind": "children", "on": False}).status_code == 400
    assert TestClient(app).get("/api/push/choices").status_code == 401


def test_someone_who_leaves_takes_their_choices_with_them(family):
    web_push.choose("aunt", "yes", False)
    people.remove_person("aunt")
    assert web_push._off("aunt") == set()


# ── A child's own device ─────────────────────────────────────────────

def test_a_parent_ticks_the_box_and_only_then_can_the_childs_device_switch_on(family):
    hers = subscription("hers")
    child = TestClient(app, headers={SESSION_HEADER: sessions.start("lerato", "Android phone, Chrome")})
    assert child.post("/api/push/subscribe", json={"subscription": hers}).status_code == 400
    allow(family)
    assert children.rules("lerato")["notifications"] is True
    assert child.get("/api/me").json()["may_notify"] is True
    assert child.post("/api/push/subscribe", json={"subscription": hers}).status_code == 200
    assert web_push.is_on("lerato", hers["endpoint"])
    listed = next(p for p in family.get("/api/people").json()["people"] if p["id"] == "lerato")
    assert listed["child"]["notifications"] is True


def test_the_box_is_off_unless_ticked_and_only_a_real_yes_counts(family):
    assert children.rules("lerato")["notifications"] is False
    for not_a_yes in ("true", 1, "on", None):
        allow(family, yes=not_a_yes)
        assert children.rules("lerato")["notifications"] is False


def test_unticking_ends_the_childs_notifications_at_once_and_says_why(family):
    allow(family)
    hers = subscription("hers")
    child = TestClient(app, headers={SESSION_HEADER: sessions.start("lerato", "Android phone, Chrome")})
    assert child.post("/api/push/subscribe", json={"subscription": hers}).status_code == 200
    allow(family, yes=False)
    assert not web_push.is_on("lerato", hers["endpoint"])
    assert web_push.record()[0]["what"] == "Notifications ended, because a parent switched them off."
    assert child.post("/api/push/subscribe", json={"subscription": hers}).status_code == 400


def test_saving_a_childs_other_limits_leaves_their_notifications_alone(family):
    allow(family)
    hers = subscription("hers")
    web_push.subscribe("lerato", hers, session=sessions.name_of(sessions.start("lerato", "Android phone, Chrome")))
    allow(family, daily_messages=20)
    assert web_push.is_on("lerato", hers["endpoint"])


def test_the_child_is_told_a_parent_has_answered_and_not_what(family, told):
    allow(family)
    approval = childs_request()
    told.clear()
    with as_person("owner"):
        security.handle_approval(approval, "deny")
    (asked,) = told
    assert asked["person"] == "lerato" and asked["kind"] == "answered"
    assert asked["title"] == "A parent has answered" and asked["body"] == "Open FreeHand to see."
    shown = (asked["title"] + asked["body"]).lower()
    for private in ("no", "denied", "yes", "example", "sweets"):
        assert not re.search(rf"\b{private}\b", shown), private


def test_the_child_cancelling_their_own_request_notifies_nobody(family, told):
    allow(family)
    approval = childs_request()
    told.clear()
    with as_person("lerato"):
        security.handle_approval(approval, "deny")
    assert told == []


def test_a_grown_ups_own_answer_notifies_nobody(family, told):
    held = security.intercept_action("oauth_access", "send an email", {"tool": "send_email"}, None, None, force_confirm=True)
    told.clear()
    security.handle_approval(held["approval_id"], "approve")
    assert told == []


def test_a_child_whose_parent_hasnt_allowed_it_is_never_notified_even_with_a_device_kept(family, told):
    web_push.subscribe("lerato", subscription("old"), session=sessions.name_of(sessions.start("lerato", "x")))
    asyncio.run(notices.deliver("Homework is due.", "Homework", person="lerato"))
    assert told == []
    allow(family)
    asyncio.run(notices.deliver("Homework is due.", "Homework", person="lerato"))
    assert [(asked["person"], asked["title"]) for asked in told] == [("lerato", "Homework")]


def test_a_child_is_never_notified_in_their_quiet_hours(family, told, monkeypatch):
    allow(family, quiet_from="21:00", quiet_to="06:00")
    monkeypatch.setattr(children, "in_quiet_hours", lambda child_id, now=None: True)
    approval = childs_request()
    told.clear()
    with as_person("owner"):
        security.handle_approval(approval, "approve")
    web_push.send("lerato", "FreeHand can notify this device")
    assert told == []
    monkeypatch.setattr(children, "in_quiet_hours", lambda child_id, now=None: False)
    web_push.send("lerato", "FreeHand can notify this device")
    assert len(told) == 1


def test_growing_out_of_being_a_child_drops_the_parents_tick(family):
    allow(family)
    assert family.put("/api/people/lerato", json={"name": "Lerato", "role": "member"}).status_code == 200
    entry = next(p for p in agent_config._load_settings()["people"] if p["id"] == "lerato")
    assert "notifications" not in entry
    assert [k["id"] for k in web_push.choices("lerato")] == ["yes", "notices"]


# ── The page ─────────────────────────────────────────────────────────

def test_the_parents_tick_box_says_what_it_means_before_its_ticked():
    form = PAGE[PAGE.index('<fieldset id="person-child"'):PAGE.index('<div id="person-child-consent">')]
    assert re.search(r'<label><input type="checkbox" id="person-notifications" aria-describedby="person-notifications-hint">\s*'
                     r"Their own phone or tablet may get notifications from FreeHand</label>", form)
    hint = " ".join(form[form.index('id="person-notifications-hint"'):].split())
    for said in ("Off unless you tick this.", "never in their quiet hours",
                 "Google's or Apple's notification service will know that their device uses FreeHand",
                 "It can't read what FreeHand sends.", "their devices stop being notified at once"):
        assert said in hint, said
    assert "checked" not in form[form.index('id="person-notifications"'):][:60]        # not ticked for them
    assert "body.notifications = !!el('person-notifications').checked;" in PAGE
    assert "el('person-notifications').checked = !!(c && c.notifications);" in PAGE


def test_the_choices_are_ticks_with_words_beside_the_switch_shown_only_while_its_on():
    footer = PAGE[PAGE.index('<footer class="site-footer">'):PAGE.index("</footer>")]
    assert '<details id="notify-kinds" hidden>' in footer
    assert "<summary>What FreeHand notifies me about</summary>" in footer
    assert "<legend>Notify me, on all my devices:</legend>" in footer
    assert "you're always notified" in footer and 'id="notify-kinds-worry" hidden' in footer
    assert "kinds.hidden = !on;" in PAGE
    start = PAGE.index("function loadKinds() {")
    code = PAGE[start:PAGE.index("function switchOn() {", start)]
    assert "box.type = 'checkbox';" in code and "document.createTextNode(' ' + kind.label)" in code
    assert "box.checked = !box.checked;" in code and "'Not saved. Try again in a moment.'" in code   # a failed save isn't shown as saved
    assert "disabled" not in code


def test_a_childs_page_offers_notifications_only_if_a_parent_allowed_it():
    assert "if (me.child && !me.may_notify) return;" in PAGE
