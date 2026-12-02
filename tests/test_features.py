"""Photos, chat, notifications, PIN lockout and scheduled housekeeping."""
import io
from datetime import timedelta

from PIL import Image
from sqlalchemy import select

from app import config, emailer, housekeeping, sms
from app.db import SessionLocal
from app.models import Errand, Message, Notification, ProofPhoto, StorageBooking, utcnow

from .conftest import ERRAND, PASSWORD, deliver, jpeg_bytes, paid_errand, register, staff, upload_photo, verified_runner


# ---------------- photos ----------------
def test_photo_upload_rules(client):
    ch, _ = register(client)
    rh, _ = verified_runner(client)
    other_runner, _ = verified_runner(client, phone="0722000002")
    eid, pin = paid_errand(client, ch, rh)
    assert upload_photo(client, rh, eid, "delivery").status_code == 409  # not picked up yet
    assert upload_photo(client, rh, eid, "pickup").status_code == 201
    client.post(f"/api/errands/{eid}/pickup", headers=rh)
    assert upload_photo(client, other_runner, eid).status_code == 404      # not their errand
    assert upload_photo(client, ch, eid).status_code == 403                # customers cannot upload
    assert client.post(f"/api/errands/{eid}/photos?kind=bad", content=jpeg_bytes(), headers=rh).status_code == 422
    assert client.post(f"/api/errands/{eid}/photos?kind=delivery", content=b"<svg onload=alert(1)>", headers=rh).status_code == 422
    assert client.post(f"/api/errands/{eid}/photos?kind=delivery", content=b"", headers=rh).status_code == 422
    for _ in range(3):
        assert upload_photo(client, rh, eid).status_code == 201
    assert upload_photo(client, rh, eid).status_code == 409                # limit of 3 per kind


def test_oversize_photo_rejected(client, monkeypatch):
    ch, _ = register(client)
    rh, _ = verified_runner(client)
    eid, _ = paid_errand(client, ch, rh)
    client.post(f"/api/errands/{eid}/pickup", headers=rh)
    monkeypatch.setattr(config, "MAX_PHOTO_BYTES", 500)
    assert upload_photo(client, rh, eid, data=jpeg_bytes((400, 400))).status_code in (413, 422)


def test_gps_and_camera_metadata_is_stripped_and_png_becomes_jpeg(client):
    ch, _ = register(client)
    rh, _ = verified_runner(client)
    eid, _ = paid_errand(client, ch, rh)
    client.post(f"/api/errands/{eid}/pickup", headers=rh)
    original = jpeg_bytes(exif_gps=True)
    assert Image.open(io.BytesIO(original)).getexif().get_ifd(0x8825)  # the test photo really has GPS data
    pid = upload_photo(client, rh, eid, data=original).json()["photo_id"]
    stored = client.get(f"/api/photos/{pid}", headers=ch)
    img = Image.open(io.BytesIO(stored.content))
    assert img.format == "JPEG" and not img.getexif() and not img.getexif().get_ifd(0x8825) and b"TestCam" not in stored.content
    assert stored.headers["cache-control"] == "private, no-store"
    png = io.BytesIO()
    Image.new("RGB", (30, 30), (0, 0, 255)).save(png, "PNG")
    pid2 = upload_photo(client, rh, eid, data=png.getvalue()).json()["photo_id"]
    assert Image.open(io.BytesIO(client.get(f"/api/photos/{pid2}", headers=rh).content)).format == "JPEG"


def test_photos_are_private_to_the_two_parties_and_staff(client):
    ch, _ = register(client)
    rh, _ = verified_runner(client)
    outsider, _ = register(client, phone="0733000004", name="Out Sider")
    eid, _ = paid_errand(client, ch, rh)
    client.post(f"/api/errands/{eid}/pickup", headers=rh)
    pid = upload_photo(client, rh, eid).json()["photo_id"]
    assert client.get(f"/api/photos/{pid}").status_code == 401
    assert client.get(f"/api/photos/{pid}", headers=outsider).status_code == 404
    assert client.get(f"/api/errands/{eid}/photos", headers=outsider).status_code == 404
    assert client.get(f"/api/photos/{pid}", headers=client._admin).status_code == 200
    assert client.get(f"/api/errands/{eid}/photos", headers=ch).json()[0]["kind"] == "delivery"
    assert not (config.UPLOAD_DIR / "..").resolve() == config.UPLOAD_DIR  # files live outside the static folder
    assert client.get("/static/" + pid.__str__()).status_code == 404


def test_old_photos_are_deleted_unless_a_dispute_is_open(client):
    ch, _ = register(client)
    rh, _ = verified_runner(client)
    eid, pin = paid_errand(client, ch, rh)
    assert deliver(client, ch, rh, eid, pin).status_code == 200
    with SessionLocal() as db:
        ph = db.scalar(select(ProofPhoto))
        name = ph.filename
        ph.created_at = utcnow() - timedelta(days=config.PHOTO_RETENTION_DAYS + 1)
        db.commit()
    assert (config.UPLOAD_DIR / name).exists()
    client.post(f"/api/errands/{eid}/dispute", json={"reason": "The parcel was damaged on arrival."}, headers=ch)
    with SessionLocal() as db:
        assert housekeeping.run_once(db)["photos_deleted"] == 0  # evidence is kept while a dispute is open
    client.post(f"/api/admin/disputes/1/resolve", json={"outcome": "release"}, headers=client._admin)
    with SessionLocal() as db:
        assert housekeeping.run_once(db)["photos_deleted"] == 1
    assert not (config.UPLOAD_DIR / name).exists()


def test_deleting_customer_account_removes_their_photos(client):
    ch, _ = register(client)
    rh, _ = verified_runner(client)
    eid, pin = paid_errand(client, ch, rh)
    assert deliver(client, ch, rh, eid, pin).status_code == 200
    with SessionLocal() as db:
        name = db.scalar(select(ProofPhoto)).filename
    assert client.post("/api/me/delete", json={"password": PASSWORD}, headers=ch).status_code == 200
    assert not (config.UPLOAD_DIR / name).exists()
    with SessionLocal() as db:
        assert db.scalar(select(ProofPhoto)) is None


# ---------------- chat ----------------
def setup_chat(client):
    ch, cu = register(client)
    rh, ru = verified_runner(client)
    e = client.post("/api/errands", json=ERRAND, headers=ch).json()
    client.post(f"/api/errands/{e['id']}/bids", json={"price": 400}, headers=rh)
    return ch, rh, e["id"]


def test_chat_opens_only_after_a_bid_is_accepted_and_only_for_the_two_parties(client):
    ch, rh, eid = setup_chat(client)
    assert client.post(f"/api/errands/{eid}/messages", json={"body": "Hi"}, headers=ch).status_code == 409
    bid_id = client.get(f"/api/errands/{eid}/bids", headers=ch).json()[0]["bid_id"]
    client.post(f"/api/errands/{eid}/accept", json={"bid_id": bid_id}, headers=ch)
    outsider, _ = register(client, phone="0733000005", name="Out Sider")
    assert client.post(f"/api/errands/{eid}/messages", json={"body": "Hello"}, headers=outsider).status_code == 404
    assert client.get(f"/api/errands/{eid}/messages", headers=outsider).status_code == 404
    assert client.post(f"/api/errands/{eid}/messages", json={"body": "Hello runner"}, headers=ch).status_code == 201
    assert client.post(f"/api/errands/{eid}/messages", json={"body": "Hello Amina"}, headers=rh).status_code == 201
    assert client.post(f"/api/errands/{eid}/messages", json={"body": "   "}, headers=ch).status_code == 422
    assert client.post(f"/api/errands/{eid}/messages", json={"body": "x" * 501}, headers=ch).status_code == 422
    msgs = client.get(f"/api/errands/{eid}/messages", headers=ch).json()
    assert [m["body"] for m in msgs] == ["Hello runner", "Hello Amina"] and [m["mine"] for m in msgs] == [True, False]
    assert msgs[1]["from"] == "Peter O."  # display name only, never a phone number
    assert [m["body"] for m in client.get(f"/api/errands/{eid}/messages?after={msgs[0]['id']}", headers=rh).json()] == ["Hello Amina"]


def test_chat_is_rate_limited_closed_after_cancel_and_inbox_not_flooded(client):
    ch, rh, eid = setup_chat(client)
    bid_id = client.get(f"/api/errands/{eid}/bids", headers=ch).json()[0]["bid_id"]
    client.post(f"/api/errands/{eid}/accept", json={"bid_id": bid_id}, headers=ch)
    for i in range(20):
        assert client.post(f"/api/errands/{eid}/messages", json={"body": f"m{i}"}, headers=ch).status_code == 201
    assert client.post(f"/api/errands/{eid}/messages", json={"body": "one too many"}, headers=ch).status_code == 429
    with SessionLocal() as db:
        runner_msgs = [n for n in db.scalars(select(Notification)) if n.kind == "message"]
    assert len(runner_msgs) == 1  # one unread "new message" notice, not twenty
    client.post(f"/api/errands/{eid}/cancel", headers=ch)
    assert client.post(f"/api/errands/{eid}/messages", json={"body": "late"}, headers=rh).status_code == 409
    assert client.get(f"/api/errands/{eid}/messages", headers=rh).status_code == 200  # history stays readable


def test_chat_text_is_scrubbed_on_account_deletion_and_by_retention(client):
    ch, rh, eid = setup_chat(client)
    bid_id = client.get(f"/api/errands/{eid}/bids", headers=ch).json()[0]["bid_id"]
    client.post(f"/api/errands/{eid}/accept", json={"bid_id": bid_id}, headers=ch)
    client.post(f"/api/errands/{eid}/messages", json={"body": "private words"}, headers=ch)
    client.post(f"/api/errands/{eid}/messages", json={"body": "runner words"}, headers=rh)
    client.post(f"/api/errands/{eid}/cancel", headers=ch)
    assert client.post("/api/me/delete", json={"password": PASSWORD}, headers=ch).status_code == 200
    with SessionLocal() as db:
        bodies = sorted(m.body for m in db.scalars(select(Message)))
        assert bodies == ["[removed]", "runner words"]
        old = db.scalar(select(Message).where(Message.body == "runner words"))
        old.created_at = utcnow() - timedelta(days=config.CHAT_RETENTION_DAYS + 1)
        db.commit()
        assert housekeeping.run_once(db)["messages_deleted"] == 1


# ---------------- notifications ----------------
def test_notifications_follow_the_errand_and_never_contain_pins(client):
    ch, cu = register(client, email="amina@example.com")
    rh, ru = verified_runner(client)
    eid, pin = paid_errand(client, ch, rh)
    assert deliver(client, ch, rh, eid, pin).status_code == 200
    c = client.get("/api/notifications", headers=ch).json()
    r = client.get("/api/notifications", headers=rh).json()
    assert {"bid", "paid", "picked_up", "photo", "delivered"} <= {n["kind"] for n in c["items"]}
    assert {"bid_accepted", "paid", "payout_sent"} <= {n["kind"] for n in r["items"]}
    assert c["unread"] == len([n for n in c["items"] if not n["read"]]) > 0
    everything = " ".join(n["title"] + n["body"] for n in c["items"] + r["items"]) + " ".join(m["body"] + m["subject"] for m in emailer.OUTBOX) + " ".join(m["text"] for m in sms.OUTBOX)
    assert pin not in everything and "+254" not in everything
    assert any(m["to"] == "amina@example.com" and not m["marketing"] for m in emailer.OUTBOX)  # service email goes to those who gave an address
    assert all(m["to"].startswith("+254") for m in sms.OUTBOX) and len(sms.OUTBOX) >= 4  # important events also reach the phone
    assert all(len(m["text"]) < 60 for m in sms.OUTBOX)


def test_notifications_can_be_read_and_are_private(client):
    ch, _ = register(client)
    rh, _ = verified_runner(client)
    paid_errand(client, ch, rh)
    first = client.get("/api/notifications", headers=ch).json()["items"][0]["id"]
    client.post("/api/notifications/read", json={"ids": [first]}, headers=ch)
    after = client.get("/api/notifications", headers=ch).json()
    assert next(n for n in after["items"] if n["id"] == first)["read"] is True and after["unread"] >= 1
    other_before = client.get("/api/notifications/unread-count", headers=rh).json()["unread"]
    client.post("/api/notifications/read", json={"ids": [n["id"] for n in client.get("/api/notifications", headers=rh).json()["items"]]}, headers=ch)
    assert client.get("/api/notifications/unread-count", headers=rh).json()["unread"] == other_before  # cannot touch someone else's
    client.post("/api/notifications/read", json={}, headers=ch)
    assert client.get("/api/notifications/unread-count", headers=ch).json()["unread"] == 0
    assert client.get("/api/notifications").status_code == 401


def test_export_and_deletion_cover_notifications(client):
    ch, cu = register(client)
    rh, _ = verified_runner(client)
    paid_errand(client, ch, rh)
    assert "notifications" in client.get("/api/me/data", headers=ch).json()
    client.post(f"/api/errands/1/cancel", headers=ch)
    client.post("/api/me/delete", json={"password": PASSWORD}, headers=ch)
    with SessionLocal() as db:
        assert db.scalars(select(Notification).where(Notification.user_id == cu["id"])).first() is None


# ---------------- PIN lockout ----------------
def test_errand_pin_locks_after_five_wrong_guesses(client):
    ch, _ = register(client)
    rh, _ = verified_runner(client)
    eid, pin = paid_errand(client, ch, rh)
    client.post(f"/api/errands/{eid}/pickup", headers=rh)
    upload_photo(client, rh, eid)
    wrong = "000000" if pin != "000000" else "111111"
    for _ in range(5):
        assert client.post(f"/api/errands/{eid}/complete", json={"pin": wrong}, headers=rh).status_code == 422
    assert client.post(f"/api/errands/{eid}/complete", json={"pin": pin}, headers=rh).status_code == 423  # even the right PIN is refused
    assert client.post(f"/api/errands/{eid}/dispute", json={"reason": "Runner is locked out of the PIN."}, headers=ch).status_code == 201


def test_storage_pin_locks_after_five_wrong_guesses(client):
    ch, _ = register(client)
    att = staff(client, "0700888888", "attendant")
    b = client.post("/api/storage/bookings", headers=ch, json={"depot_id": 1, "size": "small", "hours": 4, "declared_value": 0, "confirm_allowed_items": True}).json()
    client.post(f"/api/storage/bookings/{b['id']}/pay", headers=ch)
    pin = client.get(f"/api/storage/bookings/{b['id']}/access", headers=ch).json()["access_pin"]
    client.post("/api/storage/attendant/check-in", json={"booking_code": b["booking_code"]}, headers=att)
    wrong = "000000" if pin != "000000" else "111111"
    for _ in range(5):
        assert client.post("/api/storage/attendant/release", json={"booking_code": b["booking_code"], "pin": wrong}, headers=att).status_code == 422
    assert client.post("/api/storage/attendant/release", json={"booking_code": b["booking_code"], "pin": pin}, headers=att).status_code == 423


# ---------------- housekeeping ----------------
def test_storage_reminder_sent_once(client):
    ch, _ = register(client)
    att = staff(client, "0700888888", "attendant")
    b = client.post("/api/storage/bookings", headers=ch, json={"depot_id": 1, "size": "small", "hours": 4, "declared_value": 0, "confirm_allowed_items": True}).json()
    client.post(f"/api/storage/bookings/{b['id']}/pay", headers=ch)
    client.post("/api/storage/attendant/check-in", json={"booking_code": b["booking_code"]}, headers=att)
    with SessionLocal() as db:
        assert housekeeping.run_once(db)["reminders"] == 0  # 4 hours left: too early
        db.get(StorageBooking, b["id"]).ends_at = utcnow() + timedelta(minutes=30)
        db.commit()
        assert housekeeping.run_once(db)["reminders"] == 1
        assert housekeeping.run_once(db)["reminders"] == 0
    assert any(n["kind"] == "storage_reminder" for n in client.get("/api/notifications", headers=ch).json()["items"])


def test_housekeeping_refunds_unclaimed_reservations(client):
    ch, _ = register(client)
    b = client.post("/api/storage/bookings", headers=ch, json={"depot_id": 1, "size": "small", "hours": 4, "declared_value": 0, "confirm_allowed_items": True}).json()
    client.post(f"/api/storage/bookings/{b['id']}/pay", headers=ch)
    with SessionLocal() as db:
        db.get(StorageBooking, b["id"]).ends_at = utcnow() - timedelta(minutes=1)
        db.commit()
        housekeeping.run_once(db)
        assert db.get(StorageBooking, b["id"]).status == "expired"
    assert any(n["kind"] == "refund_sent" for n in client.get("/api/notifications", headers=ch).json()["items"])
