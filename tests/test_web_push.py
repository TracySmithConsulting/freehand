"""Notifications on a phone or another device: sending them (core/web_push.py).

- The encryption gives exactly the standard's own worked example (RFC 8291).
- Only the device a message is for can read it, and no two are sealed alike.
- FreeHand proves who it is to the notification service (RFC 8292).
- Only known notification services are ever sent to.
- A notification is brief, and never an error for whoever caused it.
- A device that's signed out, or that its service says is gone, is forgotten.
"""
import base64
import json
import os
import struct
import sys
import time

import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from core import people, sessions, web_push


def b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


class Device:
    """A phone's side of it: the keys its browser makes, and reading what arrives."""

    def __init__(self, endpoint="https://fcm.googleapis.com/fcm/send/abc123"):
        self.private = ec.generate_private_key(ec.SECP256R1())
        self.point = web_push._point(self.private.public_key())
        self.auth = os.urandom(16)
        self.endpoint = endpoint

    @property
    def subscription(self) -> dict:
        return {"endpoint": self.endpoint, "keys": {"p256dh": b64(self.point), "auth": b64(self.auth)}}

    def read(self, body: bytes) -> bytes:
        salt, (record_size, id_length) = body[:16], struct.unpack(">IB", body[16:21])
        sender_point, sealed = body[21:21 + id_length], body[21 + id_length:]
        assert record_size == 4096 and id_length == 65

        def derive(length, salt_, info, material):
            return HKDF(algorithm=hashes.SHA256(), length=length, salt=salt_, info=info).derive(material)

        shared = self.private.exchange(
            ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), sender_point))
        material = derive(32, self.auth, b"WebPush: info\x00" + self.point + sender_point, shared)
        key = derive(16, salt, b"Content-Encoding: aes128gcm\x00", material)
        nonce = derive(12, salt, b"Content-Encoding: nonce\x00", material)
        plain = AESGCM(key).decrypt(nonce, sealed, None)
        assert plain.endswith(b"\x02")
        return plain[:-1]


@pytest.fixture
def service(monkeypatch):
    """The notification services, faked: what they were handed, and what they answer."""
    record = {"posts": [], "answer": 201}

    def fake_post(endpoint, body, headers):
        record["posts"].append({"endpoint": endpoint, "body": body, "headers": headers})
        answer = record["answer"]
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(web_push, "_post", fake_post)
    return record


# ── The encryption ───────────────────────────────────────────────────

def test_the_encryption_gives_the_standards_own_worked_example():
    """RFC 8291, section 5 and appendix A, to the byte."""
    sender = ec.derive_private_key(
        int.from_bytes(unb64("yfWPiYE-n46HLnH0KqZOF1fJJU3MYrct3AELtAQ-oRw"), "big"), ec.SECP256R1())
    body = web_push.encrypt(
        b"When I grow up, I want to be a watermelon",
        "BCVxsr7N_eNgVRqvHtD0zTZsEc6-VV-JvLexhqUzORcxaOzi6-AYWXvTBHm4bjyPjs7Vd8pZGH6SRpkNtoIAiw4",
        "BTBZMqHH6r4Tts7J_aSIgg",
        _sender=sender, _salt=unb64("DGv6ra1nlYgDCS1FRnbzlw"),
    )
    assert b64(body) == (
        "DGv6ra1nlYgDCS1FRnbzlwAAEABBBP4z9KsN6nGRTbVYI_c7VJSPQTBtkgcy27ml"
        "mlMoZIIgDll6e3vCYLocInmYWAmS6TlzAC8wEqKK6PBru3jl7A_yl95bQpu6cVPT"
        "pK4Mqgkf1CXztLVBSt2Ks3oZwbuwXPXLWyouBWLVWGNWQexSgSxsj_Qulcy4a-fN"
    )


def test_the_device_it_was_sealed_for_can_read_it_and_another_cant():
    mine, yours = Device(), Device()
    body = web_push.encrypt("FreeHand needs your yes".encode(), b64(mine.point), b64(mine.auth))
    assert mine.read(body) == b"FreeHand needs your yes"
    with pytest.raises(Exception):
        yours.read(body)


def test_no_two_messages_are_sealed_alike():
    device = Device()
    one = web_push.encrypt(b"same words", b64(device.point), b64(device.auth))
    two = web_push.encrypt(b"same words", b64(device.point), b64(device.auth))
    assert one != two and one[:16] != two[:16] and one[21:86] != two[21:86]   # a new salt and a new key each time


def test_keys_that_arent_a_devices_are_refused():
    device = Device()
    off_the_curve = b64(b"\x04" + b"\x01" * 64)
    for p256dh, auth in [("", b64(device.auth)), (b64(device.point[:64]), b64(device.auth)),
                         (b64(device.point), b64(device.auth[:15])), (off_the_curve, b64(device.auth))]:
        with pytest.raises(ValueError):
            web_push.encrypt(b"hi", p256dh, auth)
    with pytest.raises(ValueError, match="Too long"):
        web_push.encrypt(b"x" * (web_push.MAX_MESSAGE + 1), b64(device.point), b64(device.auth))


# ── FreeHand's key, and proving who's sending ────────────────────────

def test_freehands_key_is_made_once_and_kept_private():
    first = web_push.public_key()
    assert first == web_push.public_key() and len(unb64(first)) == 65 and unb64(first)[0] == 4
    path = web_push._key_path()
    assert set(json.loads(path.read_text(encoding="utf-8"))) == {"private"}
    if sys.platform != "win32":
        assert (path.stat().st_mode & 0o777) == 0o600


def test_the_proof_is_signed_names_the_service_and_runs_out_within_a_day():
    header = web_push._proof("https://updates.push.services.mozilla.com/wpush/v2/abc?x=1")
    assert header.startswith("vapid t=") and header.endswith(", k=" + web_push.public_key())
    token = header[len("vapid t="):header.index(", k=")]
    head, claims, signature = token.split(".")
    assert json.loads(unb64(head)) == {"typ": "JWT", "alg": "ES256"}
    said = json.loads(unb64(claims))
    assert said["aud"] == "https://updates.push.services.mozilla.com"      # the service, not the whole address
    assert 0 < said["exp"] - time.time() <= 24 * 60 * 60
    assert said["sub"].startswith("https://")
    raw = unb64(signature)
    assert len(raw) == 64
    public = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), unb64(web_push.public_key()))
    public.verify(encode_dss_signature(int.from_bytes(raw[:32], "big"), int.from_bytes(raw[32:], "big")),
                  f"{head}.{claims}".encode(), ec.ECDSA(hashes.SHA256()))   # raises if it isn't FreeHand's


def test_the_proof_names_freehands_own_address_when_it_has_one():
    from core import agent_config
    agent_config._save_settings({"devices_address": "https://freehand.example.ts.net"})
    assert web_push._contact() == "https://freehand.example.ts.net"
    agent_config._save_settings({"devices_address": "http://192.168.1.20:8000"})
    assert web_push._contact() == web_push.CONTACT       # not https: no use to a service


# ── Only known notification services ─────────────────────────────────

@pytest.mark.parametrize("endpoint", [
    "https://fcm.googleapis.com/fcm/send/dQw4:APA91b",
    "https://web.push.apple.com/QGuQyavXutnMH",
    "https://updates.push.services.mozilla.com/wpush/v2/gAAAA",
    "https://wns2-by3p.notify.windows.com/w/?token=BQYAAAD",
    "https://FCM.googleapis.com:443/fcm/send/x",
])
def test_the_browsers_own_services_are_accepted(endpoint):
    assert web_push.allowed_endpoint(endpoint) is True


@pytest.mark.parametrize("endpoint", [
    "", None, "fcm.googleapis.com/fcm/send/x",
    "http://fcm.googleapis.com/fcm/send/x",                # not https
    "https://hindsight:8888/v1/banks", "https://127.0.0.1/x", "https://192.168.1.1/x", "https://localhost/x",
    "https://example.com/fcm.googleapis.com", "https://fcm.googleapis.com.example.com/x",
    "https://notfcm.googleapis.com/x", "https://googleapis.com/x",
    "https://fcm.googleapis.com@example.com/x", "https://user:pw@fcm.googleapis.com/x",
    "https://fcm.googleapis.com:8443/x", "https://fcm.googleapis.com:notaport/x",
    "https://fcm.googleapis.com/x y", "https://fcm.googleapis.com/" + "x" * 2000,
])
def test_anything_else_is_refused(endpoint):
    assert web_push.allowed_endpoint(endpoint) is False


def test_switching_on_says_plainly_why_it_cant(service):
    device = Device(endpoint="http://workbench:8080/run")
    with pytest.raises(ValueError, match="doesn't know this browser's notification service"):
        web_push.subscribe("owner", device.subscription)
    good = Device()
    for broken in ({"endpoint": good.endpoint}, {"endpoint": good.endpoint, "keys": {"p256dh": "x", "auth": "y"}}, None):
        with pytest.raises(ValueError):
            web_push.subscribe("owner", broken)
    assert web_push.send("owner", "FreeHand needs your yes") == {"sent": 0, "gone": 0, "failed": 0}
    assert service["posts"] == []


# ── Sending ──────────────────────────────────────────────────────────

def test_a_notification_reaches_every_device_of_the_person_sealed_and_brief(service):
    phone, tablet = Device(), Device(endpoint="https://web.push.apple.com/tablet")
    web_push.subscribe("owner", phone.subscription)
    web_push.subscribe("owner", tablet.subscription)
    out = web_push.send("owner", "FreeHand needs your yes", "Open FreeHand to see what it's asking.",
                        url="/#approvals", tag="approval-7", urgent=True)
    assert out == {"sent": 2, "gone": 0, "failed": 0}
    by_endpoint = {p["endpoint"]: p for p in service["posts"]}
    assert set(by_endpoint) == {phone.endpoint, tablet.endpoint}
    for device in (phone, tablet):
        post = by_endpoint[device.endpoint]
        assert b"FreeHand" not in post["body"]                      # nothing readable on the way
        assert json.loads(device.read(post["body"])) == {
            "title": "FreeHand needs your yes", "body": "Open FreeHand to see what it's asking.",
            "url": "/#approvals", "tag": "approval-7"}
        headers = post["headers"]
        assert headers["Content-Encoding"] == "aes128gcm" and headers["Urgency"] == "high"
        assert headers["TTL"] == str(24 * 60 * 60) and headers["Authorization"].startswith("vapid t=")
        assert len(post["body"]) <= 4096


def test_long_words_are_cut_so_a_notification_always_fits(service):
    phone = Device()
    web_push.subscribe("owner", phone.subscription)
    assert web_push.send("owner", "T" * 5000, "B" * 5000, url="/" + "u" * 5000, tag="g" * 5000)["sent"] == 1
    said = json.loads(phone.read(service["posts"][0]["body"]))
    assert (len(said["title"]), len(said["body"]), len(said["url"]), len(said["tag"])) == (120, 300, 300, 60)


def test_only_that_persons_devices_are_told(service):
    thandi = people.add_person("Thandi")["id"]
    hers = Device(endpoint="https://fcm.googleapis.com/fcm/send/hers")
    web_push.subscribe(thandi, hers.subscription, session=sessions.name_of(sessions.start(thandi, "Android phone, Chrome")))
    web_push.subscribe("owner", Device().subscription)
    assert web_push.send(thandi, "FreeHand has something for you")["sent"] == 1
    assert [p["endpoint"] for p in service["posts"]] == [hers.endpoint]


def test_a_device_its_service_says_is_gone_is_forgotten(service):
    phone = Device()
    web_push.subscribe("owner", phone.subscription)
    for answer in (410, 404):
        web_push.subscribe("owner", phone.subscription)
        service["answer"] = answer
        assert web_push.send("owner", "x") == {"sent": 0, "gone": 1, "failed": 0}
        assert web_push.is_on("owner", phone.endpoint) is False
    service["posts"].clear()
    assert web_push.send("owner", "x") == {"sent": 0, "gone": 0, "failed": 0}
    assert service["posts"] == []


@pytest.mark.parametrize("answer", [500, 429, 403, OSError("no internet"), RuntimeError("anything")])
def test_a_service_having_trouble_is_never_an_error_and_the_device_is_kept(service, answer):
    phone = Device()
    web_push.subscribe("owner", phone.subscription)
    service["answer"] = answer
    assert web_push.send("owner", "x") == {"sent": 0, "gone": 0, "failed": 1}
    assert web_push.is_on("owner", phone.endpoint) is True


def test_a_device_thats_signed_out_isnt_told_and_is_forgotten(service):
    thandi = people.add_person("Thandi")["id"]
    token = sessions.start(thandi, "iPhone, Safari")
    phone = Device(endpoint="https://web.push.apple.com/hers")
    web_push.subscribe(thandi, phone.subscription, session=sessions.name_of(token))
    assert web_push.send(thandi, "x")["sent"] == 1
    sessions.end(token)
    service["posts"].clear()
    assert web_push.send(thandi, "x") == {"sent": 0, "gone": 0, "failed": 0}
    assert service["posts"] == [] and web_push.is_on(thandi, phone.endpoint) is False


def test_someone_elses_sign_in_doesnt_keep_a_device_going(service):
    thandi, sam = people.add_person("Thandi")["id"], people.add_person("Sam")["id"]
    sams = sessions.name_of(sessions.start(sam, "Android phone, Chrome"))
    web_push.subscribe(thandi, Device().subscription, session=sams)
    assert web_push.send(thandi, "x")["sent"] == 0 and service["posts"] == []


def test_the_owners_own_computer_needs_no_sign_in_but_a_member_does(service):
    thandi = people.add_person("Thandi")["id"]
    web_push.subscribe("owner", Device().subscription)                      # with FreeHand's own key
    web_push.subscribe(thandi, Device(endpoint="https://fcm.googleapis.com/fcm/send/t").subscription)
    assert web_push.send("owner", "x")["sent"] == 1
    assert web_push.send(thandi, "x")["sent"] == 0


def test_switching_off_stops_it_and_only_for_your_own_device(service):
    thandi = people.add_person("Thandi")["id"]
    phone = Device()
    web_push.subscribe("owner", phone.subscription)
    assert web_push.unsubscribe(thandi, phone.endpoint) is False and web_push.is_on("owner", phone.endpoint)
    assert web_push.unsubscribe("owner", phone.endpoint) is True
    assert web_push.send("owner", "x")["sent"] == 0


def test_switching_on_again_doesnt_notify_twice(service):
    phone = Device()
    web_push.subscribe("owner", phone.subscription)
    web_push.subscribe("owner", phone.subscription)
    assert web_push.send("owner", "x")["sent"] == 1


def test_send_soon_doesnt_wait_for_the_service(service):
    import threading
    phone = Device()
    web_push.subscribe("owner", phone.subscription)
    web_push.send_soon("owner", "FreeHand needs your yes")
    for thread in threading.enumerate():
        if thread.name == "freehand-notify":
            thread.join(timeout=10)
    assert len(service["posts"]) == 1


# ── The sending itself, with nothing faked ───────────────────────────
# Everything above fakes _post. The first version of it used a library that
# FreeHand in Docker doesn't have, and no test noticed (Dec 2026).

@pytest.fixture
def local_service():
    """A stand-in notification service on this computer: answers what it's told to."""
    import http.server
    import threading
    record = {"answer": 201, "got": []}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            record["got"].append({"path": self.path, "body": body, "headers": {k.lower(): v for k, v in self.headers.items()}})
            self.send_response(record["answer"])
            if record["answer"] in (301, 302, 307, 308):
                self.send_header("Location", f"http://127.0.0.1:{self.server.server_port}/elsewhere")
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    record["url"] = f"http://127.0.0.1:{server.server_port}/send/abc"
    yield record
    server.shutdown()
    server.server_close()


def test_the_message_really_is_handed_over_with_its_headers(local_service):
    headers = {"Authorization": "vapid t=x, k=y", "Content-Encoding": "aes128gcm",
               "Content-Type": "application/octet-stream", "TTL": "86400", "Urgency": "high"}
    assert web_push._post(local_service["url"], b"\x00sealed\xff", headers) == 201
    (got,) = local_service["got"]
    assert got["path"] == "/send/abc" and got["body"] == b"\x00sealed\xff"
    for name, value in headers.items():
        assert got["headers"][name.lower()] == value, name


@pytest.mark.parametrize("answer", [404, 410, 429, 500])
def test_a_services_no_comes_back_as_its_number_not_an_error(local_service, answer):
    local_service["answer"] = answer
    assert web_push._post(local_service["url"], b"x", {}) == answer


@pytest.mark.parametrize("answer", [301, 302, 307, 308])
def test_being_sent_elsewhere_is_never_followed(local_service, answer):
    local_service["answer"] = answer
    assert web_push._post(local_service["url"], b"x", {}) == answer
    assert [got["path"] for got in local_service["got"]] == ["/send/abc"]


def test_sending_needs_nothing_freehand_in_docker_doesnt_have():
    """Only Python's own modules, `cryptography` and FreeHand's own code."""
    import ast
    from pathlib import Path
    tree = ast.parse(Path(web_push.__file__).read_text(encoding="utf-8"))
    used = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            used.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            used.add(node.module.split(".")[0])
    assert used - set(sys.stdlib_module_names) == {"cryptography", "core"}


# ── A short record of what happened ──────────────────────────────────
# A phone's notifications once stopped and nothing said why (Dec 2026).

def whats(person=None):
    return [line["what"] for line in web_push.record() if person in (None, line["person"])]


def test_switching_on_and_off_is_noted_with_whose_device_and_never_its_address(service):
    phone = Device()
    web_push.subscribe("owner", phone.subscription, device="Android phone, Chrome")
    web_push.unsubscribe("owner", phone.endpoint)
    off, on = web_push.record()
    assert (on["what"], off["what"]) == ("Notifications switched on.", "Notifications switched off on the device.")
    assert on["person"] == "owner" and on["device"] == "Android phone, Chrome" and on["at"].endswith("Z")
    kept = str(web_push.record())
    assert "abc123" not in kept and "fcm.googleapis.com" not in kept and b64(phone.point) not in kept


def test_the_page_saying_still_on_isnt_noted_each_time(service):
    phone = Device()
    for _ in range(5):
        web_push.subscribe("owner", phone.subscription)
    assert whats() == ["Notifications switched on."]


def test_a_device_passing_to_someone_else_is_noted_as_theirs(service):
    thandi = people.add_person("Thandi")["id"]
    tablet = Device()
    web_push.subscribe("owner", tablet.subscription)
    web_push.subscribe(thandi, tablet.subscription, session=sessions.name_of(sessions.start(thandi, "iPad, Safari")))
    assert whats(thandi) == ["Notifications switched on."]


def test_a_service_saying_gone_is_noted_by_whose_service_it_was(service):
    web_push.subscribe("owner", Device().subscription)
    web_push.subscribe("owner", Device(endpoint="https://web.push.apple.com/abc").subscription)
    service["answer"] = 410
    web_push.send("owner", "x")
    said = whats()
    for whose in ("Google", "Apple"):
        assert (f"Notifications ended, because {whose}'s notification service said this device "
                "no longer has them.") in said


def test_signing_out_is_noted_as_why_notifications_ended(service):
    thandi = people.add_person("Thandi")["id"]
    token = sessions.start(thandi, "iPhone, Safari")
    web_push.subscribe(thandi, Device().subscription, session=sessions.name_of(token), device="iPhone, Safari")
    sessions.end(token)
    assert whats(thandi)[0] == "Notifications ended, because the device was signed out or its sign-in ran out."


@pytest.mark.parametrize("answer, noted", [
    (403, "A notification wasn't sent: Google's notification service answered 403."),
    (500, "A notification wasn't sent: Google's notification service answered 500."),
    (OSError("no internet"), "A notification wasn't sent: Google's notification service couldn't be reached."),
    (RuntimeError("x"), "A notification wasn't sent: something went wrong in FreeHand (RuntimeError)."),
])
def test_a_notification_that_wasnt_sent_is_noted_with_why(service, answer, noted):
    web_push.subscribe("owner", Device().subscription)
    service["answer"] = answer
    web_push.send("owner", "Phone the doctor", "a private line")
    assert whats()[0] == noted
    assert "doctor" not in str(web_push.record()) and "private" not in str(web_push.record())


def test_a_service_down_all_afternoon_is_noted_once_not_every_time(service):
    web_push.subscribe("owner", Device().subscription)
    service["answer"] = 503
    for _ in range(6):
        web_push.send("owner", "x")
    assert whats().count("A notification wasn't sent: Google's notification service answered 503.") == 1
    service["answer"] = 201
    assert web_push.send("owner", "x")["sent"] == 1 and len(whats()) == 2      # a notification that arrives isn't noted


def test_the_record_keeps_only_the_latest(service, monkeypatch):
    monkeypatch.setattr(web_push, "RECORD_KEPT", 6)
    phone = Device()
    for _ in range(5):
        web_push.subscribe("owner", phone.subscription)
        web_push.unsubscribe("owner", phone.endpoint)
    assert len(web_push.record(100)) == 6 and whats()[0] == "Notifications switched off on the device."


def test_nothing_about_someone_who_has_left_is_kept(service):
    thandi = people.add_person("Thandi")["id"]
    phone = Device()
    web_push.subscribe(thandi, phone.subscription, session=sessions.name_of(sessions.start(thandi, "iPhone, Safari")))
    web_push.subscribe("owner", Device(endpoint="https://fcm.googleapis.com/fcm/send/mine").subscription)
    people.remove_person(thandi)
    assert whats(thandi) == [] and not web_push.is_on(thandi, phone.endpoint)
    assert whats("owner") == ["Notifications switched on."]


def test_noting_going_wrong_never_stops_a_notification(service, monkeypatch):
    import sqlite3

    def broken(*a, **k):
        raise sqlite3.OperationalError("disk full")
    web_push.subscribe("owner", Device().subscription)
    monkeypatch.setattr(web_push, "_note", broken)
    service["answer"] = 500
    assert web_push.send("owner", "x") == {"sent": 0, "gone": 0, "failed": 1}
    service["answer"] = 410
    assert web_push.send("owner", "x") == {"sent": 0, "gone": 1, "failed": 0}


# ── One browser is one device ────────────────────────────────────────
# "Notify me on this device" pressed twice in a hurry left FreeHand with
# two addresses for one browser (Dec 2026, Tracy's own computer).

def on_for(person):
    return [row["endpoint"] for row in web_push._devices(person)]


def test_a_new_address_from_the_same_sign_in_replaces_the_old_one(service):
    thandi = people.add_person("Thandi")["id"]
    session = sessions.name_of(sessions.start(thandi, "Android phone, Chrome"))
    first, second = Device(endpoint="https://fcm.googleapis.com/fcm/send/first"), Device(endpoint="https://fcm.googleapis.com/fcm/send/second")
    web_push.subscribe(thandi, first.subscription, session=session, device="Android phone, Chrome")
    web_push.subscribe(thandi, second.subscription, session=session, device="Android phone, Chrome")
    assert on_for(thandi) == [second.endpoint]
    assert web_push.send(thandi, "x")["sent"] == 1 and len(service["posts"]) == 1      # told once, not twice
    assert whats(thandi) == ["Notifications switched on."]                             # and noted once


def test_on_freehands_own_computer_the_same_kind_of_browser_replaces_itself(service):
    first, second = Device(endpoint="https://fcm.googleapis.com/fcm/send/first"), Device(endpoint="https://fcm.googleapis.com/fcm/send/second")
    edge = Device(endpoint="https://wns2-db5p.notify.windows.com/w/?token=abc")
    web_push.subscribe("owner", first.subscription, device="Windows computer, Chrome")
    web_push.subscribe("owner", edge.subscription, device="Windows computer, Edge")
    web_push.subscribe("owner", second.subscription, device="Windows computer, Chrome")
    assert sorted(on_for("owner")) == sorted([second.endpoint, edge.endpoint])          # another browser is another device


def test_devices_that_cant_be_told_apart_are_all_kept(service):
    web_push.subscribe("owner", Device(endpoint="https://fcm.googleapis.com/fcm/send/one").subscription)
    web_push.subscribe("owner", Device(endpoint="https://fcm.googleapis.com/fcm/send/two").subscription)
    assert len(on_for("owner")) == 2


def test_replacing_never_touches_another_sign_in_or_another_person(service):
    thandi, sam = people.add_person("Thandi")["id"], people.add_person("Sam")["id"]
    phone = sessions.name_of(sessions.start(thandi, "Android phone, Chrome"))
    tablet = sessions.name_of(sessions.start(thandi, "Android phone, Chrome"))        # the same kind of device
    sams = sessions.name_of(sessions.start(sam, "Android phone, Chrome"))
    web_push.subscribe(thandi, Device(endpoint="https://fcm.googleapis.com/fcm/send/phone").subscription, session=phone, device="Android phone, Chrome")
    web_push.subscribe(thandi, Device(endpoint="https://fcm.googleapis.com/fcm/send/tablet").subscription, session=tablet, device="Android phone, Chrome")
    web_push.subscribe(sam, Device(endpoint="https://fcm.googleapis.com/fcm/send/sams").subscription, session=sams, device="Android phone, Chrome")
    web_push.subscribe("owner", Device(endpoint="https://fcm.googleapis.com/fcm/send/owners").subscription, device="Android phone, Chrome")
    web_push.subscribe(thandi, Device(endpoint="https://fcm.googleapis.com/fcm/send/phone-again").subscription, session=phone, device="Android phone, Chrome")
    assert sorted(e.rsplit("/", 1)[1] for e in on_for(thandi)) == ["phone-again", "tablet"]
    assert len(on_for(sam)) == 1 and len(on_for("owner")) == 1


def test_saying_still_on_keeps_the_day_it_was_switched_on(service):
    import sqlite3
    from core import database
    phone = Device()
    web_push.subscribe("owner", phone.subscription)
    conn = sqlite3.connect(str(database.DB_PATH))
    conn.execute("UPDATE push_devices SET created_at = '2026-12-01T08:00:00Z'")
    conn.commit()
    web_push.subscribe("owner", phone.subscription)
    assert conn.execute("SELECT created_at FROM push_devices").fetchone()[0] == "2026-12-01T08:00:00Z"
    conn.close()
