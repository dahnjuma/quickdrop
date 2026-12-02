from app.db import SessionLocal
from app.models import ConsentRecord, Errand, LedgerEntry, StorageBooking, User, utcnow
from app import emailer
from sqlalchemy import select
from datetime import timedelta

from .conftest import ERRAND, PASSWORD, deliver, jpeg_bytes, paid_errand, register, staff, upload_photo, verified_runner


# ---------- registration & consent ----------
def test_registration_needs_each_consent(client):
    base = {"full_name": "Amina W", "phone": "0711000001", "password": PASSWORD}
    for missing in ("accept_terms", "accept_privacy", "confirm_18_plus"):
        body = {**base, "accept_terms": True, "accept_privacy": True, "confirm_18_plus": True, missing: False}
        assert client.post("/api/auth/register", json=body).status_code == 422
    assert client.post("/api/auth/register", json=base).status_code == 422  # nothing is pre-ticked


def test_marketing_is_off_by_default_and_logged(client):
    h, u = register(client)
    assert u["marketing_email_opt_in"] is False
    with SessionLocal() as db:
        recs = {c.purpose: c for c in db.scalars(select(ConsentRecord))}
    assert recs["terms"].granted and recs["privacy"].granted and recs["adult_18_plus"].granted
    assert recs["marketing_email"].granted is False
    assert recs["terms"].document_version


def test_marketing_opt_in_needs_email(client):
    r = client.post("/api/auth/register", json={"full_name": "A B", "phone": "0711000002", "password": PASSWORD,
                    "accept_terms": True, "accept_privacy": True, "confirm_18_plus": True, "marketing_email_opt_in": True})
    assert r.status_code == 422


def test_duplicate_phone_gives_generic_message(client):
    register(client)
    r = client.post("/api/auth/register", json={"full_name": "X Y", "phone": "0711000001", "password": PASSWORD,
                    "accept_terms": True, "accept_privacy": True, "confirm_18_plus": True})
    assert r.status_code == 409 and "already" in r.json()["detail"].lower()


def test_login_throttle(client):
    register(client)
    for _ in range(5):
        assert client.post("/api/auth/login", json={"phone": "0711000001", "password": "wrong-password"}).status_code == 401
    assert client.post("/api/auth/login", json={"phone": "0711000001", "password": PASSWORD}).status_code == 429


# ---------- errands ----------
def test_price_floor_and_guide(client):
    ch, _ = register(client)
    assert client.post("/api/errands", json={**ERRAND, "offered_price": 50}, headers=ch).status_code == 422
    g = client.post("/api/errands/quote", json={"pickup_zone": "A", "dropoff_zone": "C", "weight_kg": 5}).json()
    assert g["floor"] == 100 and g["band_low"] <= g["suggested"] <= g["band_high"]
    low = client.post("/api/errands", json={**ERRAND, "offered_price": 100}, headers=ch).json()
    assert low["below_guide"] is True


def test_errand_requires_item_confirmation(client):
    ch, _ = register(client)
    assert client.post("/api/errands", json={**ERRAND, "confirm_allowed_items": False}, headers=ch).status_code == 422


def test_full_errand_flow_fees_are_transparent(client):
    ch, _ = register(client)
    rh, ru = verified_runner(client)
    b = client.post("/api/errands", json=ERRAND, headers=ch).json()
    bid = client.post(f"/api/errands/{b['id']}/bids", json={"price": 400}, headers=rh).json()
    assert bid["you_would_earn"]["runner_payout"] == 328 and bid["you_would_earn"]["platform_commission"] == 72
    assert bid["you_would_earn"]["additional_customer_fees"] == 0
    bids = client.get(f"/api/errands/{b['id']}/bids", headers=ch).json()
    assert bids[0]["runner"] == "Peter O."  # first name + initial only
    acc = client.post(f"/api/errands/{b['id']}/accept", json={"bid_id": bids[0]["bid_id"]}, headers=ch).json()
    assert acc["fees"]["customer_pays"] == 400
    pay = client.post(f"/api/errands/{b['id']}/pay", headers=ch).json()
    assert pay["status"] == "succeeded"
    pin = client.get(f"/api/errands/{b['id']}/pin", headers=ch).json()["delivery_pin"]
    assert len(pin) == 6 and client.get(f"/api/errands/{b['id']}/pin", headers=rh).status_code == 403  # only the customer
    assert client.post(f"/api/errands/{b['id']}/complete", json={"pin": pin}, headers=rh).status_code == 409  # must pick up first
    assert client.post(f"/api/errands/{b['id']}/pickup", headers=rh).status_code == 200
    wrong = "000000" if pin != "000000" else "111111"
    assert client.post(f"/api/errands/{b['id']}/complete", json={"pin": wrong}, headers=rh).status_code == 422
    assert client.post(f"/api/errands/{b['id']}/complete", json={"pin": pin}, headers=rh).status_code == 409  # delivery photo needed
    assert upload_photo(client, rh, b["id"]).status_code == 201
    done = client.post(f"/api/errands/{b['id']}/complete", json={"pin": pin}, headers=rh)
    assert done.status_code == 200 and done.json()["status"] == "completed"
    with SessionLocal() as db:
        k = {l.kind: l.amount for l in db.scalars(select(LedgerEntry))}
    assert k["errand_payment_in"] == 400 and k["errand_payout"] + k["errand_commission"] == 400


def test_customer_phone_never_shown_to_runner(client):
    ch, _ = register(client)
    rh, _ = verified_runner(client)
    client.post("/api/errands", json=ERRAND, headers=ch)
    text = client.get("/api/errands/open", headers=rh).text
    assert "+254711000001" not in text and "Amina Wanjiru" not in text


def test_unverified_runner_cannot_see_or_bid(client):
    ch, _ = register(client)
    rh, _ = register(client, phone="0722000009", role="runner")
    e = client.post("/api/errands", json=ERRAND, headers=ch).json()
    assert client.get("/api/errands/open", headers=rh).status_code == 403
    assert client.post(f"/api/errands/{e['id']}/bids", json={"price": 300}, headers=rh).status_code == 403


def test_payment_failure_does_not_charge(client):
    ch, _ = register(client, phone="0711000000")  # numbers ending 0000 simulate a failed M-Pesa charge
    rh, _ = verified_runner(client)
    e = client.post("/api/errands", json=ERRAND, headers=ch).json()
    client.post(f"/api/errands/{e['id']}/bids", json={"price": 400}, headers=rh)
    bid_id = client.get(f"/api/errands/{e['id']}/bids", headers=ch).json()[0]["bid_id"]
    client.post(f"/api/errands/{e['id']}/accept", json={"bid_id": bid_id}, headers=ch)
    assert client.post(f"/api/errands/{e['id']}/pay", headers=ch).status_code == 402
    with SessionLocal() as db:
        assert db.get(Errand, e["id"]).status == "awaiting_payment"
        assert db.scalars(select(LedgerEntry)).first() is None


def test_cancel_refunds_before_pickup_but_not_after(client):
    ch, _ = register(client)
    rh, _ = verified_runner(client)
    eid, _ = paid_errand(client, ch, rh)
    r = client.post(f"/api/errands/{eid}/cancel", headers=ch).json()
    assert r["refunded_kes"] == 400
    eid2, _ = paid_errand(client, ch, rh)
    client.post(f"/api/errands/{eid2}/pickup", headers=rh)
    assert client.post(f"/api/errands/{eid2}/cancel", headers=ch).status_code == 409


def test_dispute_refund_by_admin(client):
    ch, _ = register(client)
    rh, _ = verified_runner(client)
    eid, _ = paid_errand(client, ch, rh)
    client.post(f"/api/errands/{eid}/pickup", headers=rh)
    d = client.post(f"/api/errands/{eid}/dispute", json={"reason": "Item never arrived at the drop-off."}, headers=ch)
    assert d.status_code == 201
    admin = client._admin
    assert len(client.get("/api/admin/disputes", headers=admin).json()) == 1
    assert client.post(f"/api/admin/disputes/{d.json()['dispute_id']}/resolve", json={"outcome": "refund"}, headers=admin).status_code == 200
    with SessionLocal() as db:
        assert db.get(Errand, eid).status == "cancelled"
        assert "errand_refund" in {l.kind for l in db.scalars(select(LedgerEntry))}
    assert client.get("/api/admin/disputes", headers=ch).status_code == 403


def test_ratings_are_only_from_real_participants_once(client):
    ch, _ = register(client)
    rh, _ = verified_runner(client)
    eid, pin = paid_errand(client, ch, rh)
    assert client.post(f"/api/errands/{eid}/rating", json={"stars": 5}, headers=ch).status_code == 409  # not completed
    assert deliver(client, ch, rh, eid, pin).status_code == 200
    outsider, _ = register(client, phone="0733000001", name="Out Sider")
    assert client.post(f"/api/errands/{eid}/rating", json={"stars": 1}, headers=outsider).status_code == 404
    assert client.post(f"/api/errands/{eid}/rating", json={"stars": 5, "comment": "Quick"}, headers=ch).status_code == 201
    assert client.post(f"/api/errands/{eid}/rating", json={"stars": 5}, headers=ch).status_code == 409
    e2, _ = paid_errand(client, ch, rh)
    bids = client.get(f"/api/errands/{e2}/bids", headers=ch).json()
    assert bids[0]["average_rating"] == 5.0 and bids[0]["rating_count"] == 1


def test_only_one_route_can_create_ratings(client):
    from app.main import app
    ops = [(path, method) for path, item in app.openapi()["paths"].items() for method in item if "rating" in path]
    assert ops == [("/api/errands/{errand_id}/rating", "post")]  # no admin or bulk path exists, so reviews cannot be fabricated


# ---------- storage ----------
def test_storage_tariff_examples(client):
    q = lambda s, h: client.post("/api/storage/quote", json={"size": s, "hours": h}).json()["fee"]  # noqa: E731
    assert q("small", 1) == 100 and q("small", 4) == 100 and q("small", 5) == 200
    assert q("small", 24) == 200 and q("small", 30) == 400 and q("small", 168) == 1000
    assert q("large", 25) == 900 and q("medium", 168 * 2) == 3000


def book(client, ch, **over):
    body = {"depot_id": 1, "size": "small", "hours": 4, "declared_value": 5000, "items_description": "Shopping",
            "confirm_allowed_items": True}
    body.update(over)
    return client.post("/api/storage/bookings", json=body, headers=ch)


def test_storage_validation(client):
    ch, _ = register(client)
    assert book(client, ch, confirm_allowed_items=False).status_code == 422
    assert book(client, ch, declared_value=20001).status_code == 422
    assert book(client, ch, hours=0).status_code == 422
    assert book(client, ch, depot_id=99).status_code == 404


def test_storage_full_flow_and_capacity(client):
    ch, _ = register(client)
    att = staff(client, "0700888888", "attendant")
    b = book(client, ch).json()
    assert b["fee"] == 100 and b["additional_fees"] == 0
    assert client.post(f"/api/storage/bookings/{b['id']}/pay", headers=ch).json()["status"] == "succeeded"
    paid = client.get(f"/api/storage/bookings/{b['id']}/access", headers=ch).json()
    assert len(paid["access_pin"]) == 6 and paid["booking_code"] == b["booking_code"]
    book2 = book(client, ch).json()
    client.post(f"/api/storage/bookings/{book2['id']}/pay", headers=ch)
    assert book(client, ch).status_code == 409  # only 2 small units
    assert client.get("/api/depots").json()[0]["available"]["small"] == 0
    # attendant desk
    assert client.post("/api/storage/attendant/check-in", json={"booking_code": b["booking_code"]}, headers=ch).status_code == 403
    assert client.post("/api/storage/attendant/check-in", json={"booking_code": b["booking_code"]}, headers=att).status_code == 200
    wrong = "000000" if paid["access_pin"] != "000000" else "111111"
    assert client.post("/api/storage/attendant/release", json={"booking_code": b["booking_code"], "pin": wrong}, headers=att).status_code == 422
    assert client.post("/api/storage/attendant/release", json={"booking_code": b["booking_code"], "pin": paid["access_pin"]}, headers=att).status_code == 200
    assert client.get("/api/depots").json()[0]["available"]["small"] == 1


def test_storage_cancel_and_expiry_refund(client):
    ch, _ = register(client)
    b = book(client, ch).json()
    client.post(f"/api/storage/bookings/{b['id']}/pay", headers=ch)
    assert client.post(f"/api/storage/bookings/{b['id']}/cancel", headers=ch).json()["refunded_kes"] == 100
    b2 = book(client, ch).json()
    client.post(f"/api/storage/bookings/{b2['id']}/pay", headers=ch)
    with SessionLocal() as db:  # nobody turned up within 2 hours
        row = db.get(StorageBooking, b2["id"])
        row.ends_at = utcnow() - timedelta(minutes=1)
        db.commit()
    mine = client.get("/api/storage/bookings/mine", headers=ch).json()
    assert [x["status"] for x in mine if x["id"] == b2["id"]] == ["expired"]
    with SessionLocal() as db:
        assert len([l for l in db.scalars(select(LedgerEntry)) if l.kind == "storage_refund"]) == 2


def test_overstay_is_charged_before_release(client):
    ch, _ = register(client)
    att = staff(client, "0700888888", "attendant")
    b = book(client, ch).json()
    client.post(f"/api/storage/bookings/{b['id']}/pay", headers=ch)
    pin = client.get(f"/api/storage/bookings/{b['id']}/access", headers=ch).json()["access_pin"]
    client.post("/api/storage/attendant/check-in", json={"booking_code": b["booking_code"]}, headers=att)
    with SessionLocal() as db:
        row = db.get(StorageBooking, b["id"])
        row.ends_at = utcnow() - timedelta(hours=30)
        db.commit()
    assert client.get("/api/storage/bookings/mine", headers=ch).json()[0]["overstay_due"] == 400
    assert client.post("/api/storage/attendant/release", json={"booking_code": b["booking_code"], "pin": pin}, headers=att).status_code == 402
    assert client.post(f"/api/storage/bookings/{b['id']}/pay-overstay", headers=ch).json()["status"] == "succeeded"
    assert client.post("/api/storage/attendant/release", json={"booking_code": b["booking_code"], "pin": pin}, headers=att).status_code == 200


# ---------- privacy rights ----------
def test_export_contains_only_own_data(client):
    ch, _ = register(client)
    other, _ = register(client, phone="0733000002", name="Other Person")
    client.post("/api/errands", json=ERRAND, headers=other)
    text = client.get("/api/me/data", headers=ch).text
    assert "+254711000001" in text and "+254733000002" not in text and "Other Person" not in text
    assert "attachment" in client.get("/api/me/data", headers=ch).headers["content-disposition"]


def test_rectification(client):
    ch, _ = register(client)
    r = client.patch("/api/me", json={"full_name": "Amina Njeri", "email": "amina@example.com"}, headers=ch).json()
    assert r["name"] == "Amina Njeri" and r["email"] == "amina@example.com"
    r = client.patch("/api/me", json={"clear_email": True}, headers=ch).json()
    assert r["email"] is None and r["marketing_email_opt_in"] is False


def test_account_deletion_blocked_then_allowed_and_scrubs_data(client):
    ch, cu = register(client)
    rh, _ = verified_runner(client)
    eid, pin = paid_errand(client, ch, rh)
    assert client.post("/api/me/delete", json={"password": PASSWORD}, headers=ch).status_code == 409
    assert deliver(client, ch, rh, eid, pin).status_code == 200
    assert client.post("/api/me/delete", json={"password": "wrong-password-x"}, headers=ch).status_code == 403
    assert client.post("/api/me/delete", json={"password": PASSWORD}, headers=ch).status_code == 200
    with SessionLocal() as db:
        u = db.get(User, cu["id"])
        assert u.phone is None and u.email is None and u.password_hash is None and u.full_name == "Deleted user" and u.deleted_at
        e = db.get(Errand, eid)
        assert e.pickup_text == "[removed]" and e.description == ""
        assert db.scalars(select(LedgerEntry)).first() is not None  # accounting records kept, without personal details
        assert db.scalars(select(ConsentRecord).where(ConsentRecord.user_id == cu["id"])).first() is None
    assert client.get("/api/auth/me", headers=ch).status_code == 401
    assert client.post("/api/auth/login", json={"phone": "0711000001", "password": PASSWORD}).status_code == 401
    register(client)  # the number can be used again


# ---------- consent withdrawal & email ----------
def test_marketing_email_rules_and_unsubscribe(client):
    ch, u = register(client, email="amina@example.com", marketing_email_opt_in=True)
    with SessionLocal() as db:
        user = db.get(User, u["id"])
        token = user.unsubscribe_token
        assert emailer.send_marketing(user, "Offers", "Hello") is True
        assert emailer.send_transactional(user, "Receipt", "Thanks") is True
    mk, tx = emailer.OUTBOX
    assert f"/unsubscribe/{token}" in mk["body"] and mk["headers"]["List-Unsubscribe"] and mk["headers"]["List-Unsubscribe-Post"]
    assert "unsubscribe" not in tx["body"].lower()
    assert "Nairobi" in mk["body"]  # sender postal address
    page = client.get(f"/unsubscribe/{token}")
    assert page.status_code == 200 and "unsubscribed" in page.text.lower()
    with SessionLocal() as db:
        assert emailer.send_marketing(db.get(User, u["id"]), "More offers", "Hi") is False
    assert client.get("/unsubscribe/not-a-real-token").status_code == 200  # no information leak
    assert client.post(f"/unsubscribe/{token}").json()["unsubscribed"] is True


def test_consent_toggle_is_logged_both_ways(client):
    ch, _ = register(client, email="a@example.com")
    assert client.put("/api/me/consents", json={"marketing_email_opt_in": True}, headers=ch).json()["marketing_email_opt_in"] is True
    assert client.put("/api/me/consents", json={"marketing_email_opt_in": False}, headers=ch).json()["marketing_email_opt_in"] is False
    with SessionLocal() as db:
        grants = [c.granted for c in db.scalars(select(ConsentRecord).where(ConsentRecord.purpose == "marketing_email").order_by(ConsentRecord.id))]
    assert grants == [False, True, False]


def test_marketing_needs_an_email_address(client):
    ch, _ = register(client)
    assert client.put("/api/me/consents", json={"marketing_email_opt_in": True}, headers=ch).status_code == 422


def test_errand_data_has_the_price_the_ui_shows_on_the_pay_button(client):
    ch, _ = register(client)
    rh, _ = verified_runner(client)
    e = client.post("/api/errands", json=ERRAND, headers=ch).json()
    client.post(f"/api/errands/{e['id']}/bids", json={"price": 350}, headers=rh)
    bid_id = client.get(f"/api/errands/{e['id']}/bids", headers=ch).json()[0]["bid_id"]
    client.post(f"/api/errands/{e['id']}/accept", json={"bid_id": bid_id}, headers=ch)
    mine = client.get("/api/errands/mine", headers=ch).json()[0]
    assert mine["status"] == "awaiting_payment" and mine["agreed_price"] == 350 and mine["fees"]["customer_pays"] == 350
