"""A phone number is checked before FreeHand answers it as someone
(core/number_check.py): phone companies give old numbers to new people."""
import asyncio
import re
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

import server
from core import agent_config, conversation, gateway, mail_out, newcomers, number_check, people, sessions, web_push

THANDI = "27821234567@s.whatsapp.net"
MINE = "27831112222@s.whatsapp.net"


class World:
    def __init__(self):
        self.ran, self.whatsapp, self.telegram, self.told, self.n = [], [], [], [], 0

    def write(self, text="What's on my list?", jid=THANDI, **more):
        self.n += 1

        async def go():
            out = await gateway.handle_whatsapp_message(jid, text, f"check-{self.n}", **more)
            while gateway._background_tasks:
                await asyncio.gather(*list(gateway._background_tasks))
            return out
        return asyncio.run(go())

    def code(self):
        return re.search(r"there: (\d{3} \d{3})", self.telegram[-1][1]).group(1)


@pytest.fixture
def world(monkeypatch):
    w = World()

    async def route(text, source="", caller_id=""):
        w.ran.append((people.current(), text))
        return "Milk and bread."

    async def whatsapp(jid, text):
        w.whatsapp.append((jid, text))
        return True

    async def telegram(chat, text, quiet=False):
        w.telegram.append((chat, text))
        return True
    monkeypatch.setattr(gateway, "_route_to_agent", route)
    monkeypatch.setattr(gateway, "_whatsapp_send_message", whatsapp)
    monkeypatch.setattr(gateway, "_telegram_send_message", telegram)
    monkeypatch.setattr(web_push, "send_soon", lambda person, title, body="", **k: w.told.append((person, title, body)))
    gateway._seen_deliveries.clear()
    gateway._background_tasks.clear()
    newcomers.clear()
    settings()
    yield w
    newcomers.clear()


def settings(telegram=("555",), **more):
    s = agent_config._load_settings()
    s.update({"api_key": "the-key", "whatsapp_allow_from": ["+27 83 111 2222"], "people": [
        {"id": "thandi", "name": "Thandi", "role": "member", "telegram": list(telegram), "whatsapp": ["+27 82 123 4567"]},
        {"id": "sam", "name": "Sam", "role": "member"}], **more})
    agent_config._save_settings(s)


def owner():
    return TestClient(server.app, headers={"X-API-Key": "the-key"})


def test_a_code_on_telegram_opens_the_number(world):
    assert world.write("Read me my messages") == {"ok": True, "checking": True}
    assert world.ran == []  # nothing reached the AI
    assert world.telegram[0][0] == "555" and "ends in 4567" in world.telegram[0][1]
    first = world.whatsapp[0][1]
    assert "sent a code to your Telegram" in first
    assert world.code() not in first and "Thandi" not in first  # a stranger may be reading it
    world.write(world.code())
    assert world.whatsapp[-1][1] == number_check.AGAIN and world.ran == []
    assert world.write()["queued"] and world.ran == [("thandi", "What's on my list?")]
    assert owner().get("/api/number-checks").json() == {"numbers": []}


def test_wrong_codes_run_out(world):
    world.write()
    right = world.code().replace(" ", "")
    wrong = "111111" if right != "111111" else "222222"
    for _ in range(number_check.CODE_TRIES):
        world.write(wrong)
    world.write(right)  # that code is finished
    assert world.whatsapp[-1][1] != number_check.AGAIN
    for _ in range(30):
        world.write(wrong)
    assert len(world.whatsapp) <= number_check.REPLIES_A_DAY
    assert len(world.telegram) <= number_check.CODES_A_DAY
    world.write(world.code())
    assert world.ran == [] and number_check.AGAIN not in [t for _, t in world.whatsapp]


def test_a_code_runs_out_and_works_once(world, monkeypatch):
    world.write()
    old = world.code()
    real = number_check.time.time
    monkeypatch.setattr(number_check.time, "time", lambda: real() + number_check.CODE_MINUTES * 60 + 1)
    world.write(old)
    assert len(world.telegram) == 2 and world.whatsapp[-1][1] != number_check.AGAIN
    world.write(world.code())
    assert world.whatsapp[-1][1] == number_check.AGAIN


def test_by_email_when_theres_no_telegram(world, monkeypatch):
    sent = []
    settings(telegram=())
    s = agent_config._load_settings()
    s["people"][0]["email"] = "thandi@example.com"
    agent_config._save_settings(s)
    monkeypatch.setattr(mail_out, "configured", lambda: True)
    monkeypatch.setattr(mail_out, "send", lambda to, title, body: sent.append((to, body)) or True)
    world.write()
    assert sent[0][0] == "thandi@example.com" and "sent a code to your email address" in world.whatsapp[0][1]


def test_the_owner_says_yes(world):
    settings(telegram=(), telegram_allow_from=["999"])
    world.write()
    assert "whoever looks after this FreeHand" in world.whatsapp[0][1]
    assert world.told == [("owner", "A phone number to check", "Open FreeHand to see whose it is.")]
    assert world.telegram[0][0] == "999" and "Thandi" not in world.telegram[0][1]
    world.write()
    assert len(world.told) == 1 and len(world.telegram) == 1  # told once
    asked = owner().get("/api/number-checks").json()["numbers"]
    assert [(n["name"], n["shown"], n["you"], n["quiet"]) for n in asked] == [("Thandi", "+27821234567", False, False)]
    r = owner().post("/api/number-checks", json={"person": "thandi", "number": "27821234567", "theirs": True}).json()
    assert r == {"done": True, "numbers": []} and world.whatsapp[-1] == (THANDI, number_check.AGAIN)
    world.write()
    assert world.ran == [("thandi", "What's on my list?")]


def test_the_owner_says_no(world):
    world.write()
    r = owner().post("/api/number-checks", json={"person": "thandi", "number": "27821234567", "theirs": False}).json()
    assert r == {"done": True, "numbers": []}
    assert people.get("thandi")["whatsapp"] == [] and people.get("thandi")["telegram"] == ["555"]
    assert world.write()["skipped"] == "allow_from"
    assert owner().post("/api/number-checks", json={"person": "thandi", "number": "27821234567",
                                                    "theirs": True}).json()["done"] is False


def test_a_number_that_went_quiet_is_asked_again(world, monkeypatch):
    number_check.checked("thandi", THANDI)
    now = number_check._now()
    monkeypatch.setattr(number_check, "_now", lambda: now + timedelta(days=number_check.QUIET_DAYS - 1))
    assert world.write()["queued"]  # and from here it counts again
    monkeypatch.setattr(number_check, "_now", lambda: now + timedelta(days=2 * number_check.QUIET_DAYS - 2))
    assert world.write()["queued"]
    monkeypatch.setattr(number_check, "_now", lambda: now + timedelta(days=4 * number_check.QUIET_DAYS))
    assert world.write()["checking"]
    assert owner().get("/api/number-checks").json()["numbers"][0]["quiet"] is True


def test_numbers_in_use_before_this_arrived_arent_asked(world):
    conversation.add_turn("whatsapp:27821234567:3@s.whatsapp.net", "hi", "Hello!", person="thandi")
    conversation.add_turn(f"whatsapp:{MINE}|team:anna", "hi", "Hello!")
    assert world.write()["queued"]
    assert world.write(jid=MINE)["queued"]


def test_someone_elses_past_with_a_number_doesnt_count(world):
    """Sam gets Thandi's old number."""
    conversation.add_turn(f"whatsapp:{THANDI}", "hi", "Hello!", person="thandi")
    s = agent_config._load_settings()
    s["people"][0]["whatsapp"], s["people"][1]["whatsapp"] = [], ["+27 82 123 4567"]
    agent_config._save_settings(s)
    assert world.write()["checking"]


def test_the_owners_own_number_is_checked_but_not_their_own_chat(world):
    assert world.write(jid=MINE)["checking"]
    assert "open its page" in world.whatsapp[0][1]
    assert owner().get("/api/number-checks").json()["numbers"][0]["you"] is True
    assert world.write(jid=MINE, from_self=True)["queued"]  # "Message yourself", on the linked phone
    owner().post("/api/number-checks", json={"person": "owner", "number": "27831112222", "theirs": False})
    assert agent_config._load_settings()["whatsapp_allow_from"] == []


def test_a_voice_note_waits_too(world):
    assert world.write("", audio={"data_b64": "eA=="})["checking"] and world.ran == []


def test_someone_added_from_the_list_of_newcomers_isnt_asked_again(world):
    new = "27845556666@s.whatsapp.net"
    assert world.write(jid=new)["skipped"] == "allow_from"
    assert owner().post("/api/people", json={"name": "Bongani", "whatsapp": ["27845556666"]}).status_code == 200
    assert world.write(jid=new)["queued"] and world.ran[-1][0] == "bongani"


def test_signing_in_with_a_code_from_that_phone_is_enough(world, monkeypatch):
    settings(telegram=())
    assert asyncio.run(sessions.send_code("thandi")) == {"sent_to": "WhatsApp"}
    code = re.search(r"code is (\d{4} \d{4})", world.whatsapp[-1][1]).group(1)
    assert sessions.check_code("thandi", code)["session"]
    assert world.write()["queued"]


def test_removing_someone_forgets_their_numbers(world):
    number_check.checked("thandi", THANDI)
    number_check.forget_person("thandi")
    assert world.write()["checking"]
    s = agent_config._load_settings()
    s["people"] = []
    agent_config._save_settings(s)
    assert number_check.waiting() == []


def test_only_the_owner_decides(world):
    world.write()
    thandi = {server.SESSION_HEADER: sessions.start("thandi")}
    web = TestClient(server.app)
    body = {"person": "thandi", "number": "27821234567", "theirs": True}
    assert web.get("/api/number-checks", headers=thandi).status_code == 403
    assert web.post("/api/number-checks", headers=thandi, json=body).status_code == 403
    assert web.post("/api/number-checks", json=body).status_code == 401
    assert owner().post("/api/number-checks", json={**body, "theirs": "yes"}).status_code == 400
