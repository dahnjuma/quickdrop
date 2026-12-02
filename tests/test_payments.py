"""M-Pesa (Daraja) behaviour with Safaricom's HTTP API and callbacks simulated."""
import base64
from datetime import timedelta

import pytest
from sqlalchemy import select

from app import config, payment_service, payments
from app.db import SessionLocal
from app.models import Errand, LedgerEntry, Notification, Payment, StorageBooking, utcnow

from .conftest import ERRAND, b2c_result, deliver, register, stk_callback, verified_runner

SECRET = lambda: config.MPESA_CALLBACK_SECRET  # noqa: E731


def accepted_errand(client, ch, rh, price=400):
    e = client.post("/api/errands", json={**ERRAND, "offered_price": price}, headers=ch).json()
    client.post(f"/api/errands/{e['id']}/bids", json={"price": price}, headers=rh)
    bid_id = client.get(f"/api/errands/{e['id']}/bids", headers=ch).json()[0]["bid_id"]
    client.post(f"/api/errands/{e['id']}/accept", json={"bid_id": bid_id}, headers=ch)
    return e["id"]


def post_cb(client, path, payload, secret=None):
    return client.post(f"/api/mpesa/{path}/{secret or SECRET()}", json=payload)


def out_ref(nth=-1):
    with SessionLocal() as db:
        return db.scalars(select(Payment).where(Payment.direction == "out").order_by(Payment.id)).all()[nth].provider_ref


def errand_status(eid):
    with SessionLocal() as db:
        return db.get(Errand, eid).status


def test_stk_push_request_shape_and_pending_until_callback(client, daraja):
    ch, _ = register(client)
    rh, _ = verified_runner(client)
    eid = accepted_errand(client, ch, rh)
    r = client.post(f"/api/errands/{eid}/pay", headers=ch)
    assert r.status_code == 200 and r.json()["status"] == "pending" and "M-Pesa PIN" in r.json()["message"]
    assert errand_status(eid) == "awaiting_payment"  # not paid until Safaricom says so
    assert client.get(f"/api/errands/{eid}/pin", headers=ch).status_code == 404
    sent = daraja.sent("stkpush/v1/processrequest")[0]
    assert sent["Amount"] == 400 and sent["PartyA"] == "254711000001" and sent["PhoneNumber"] == "254711000001"
    assert sent["BusinessShortCode"] == "174379" and sent["TransactionType"] == "CustomerPayBillOnline"
    assert base64.b64decode(sent["Password"]).decode() == "174379test-passkey" + sent["Timestamp"] and len(sent["Timestamp"]) == 14
    assert sent["CallBackURL"] == f"https://quickdrop.example/api/mpesa/stk/{SECRET()}"
    assert len(sent["AccountReference"]) <= 12 and len(sent["TransactionDesc"]) <= 13
    # a second tap while the prompt is open does not send a second prompt
    assert client.post(f"/api/errands/{eid}/pay", headers=ch).json()["payment_id"] == r.json()["payment_id"]
    assert len(daraja.sent("stkpush/v1/processrequest")) == 1


def test_callback_settles_once_even_if_repeated(client, daraja):
    ch, _ = register(client)
    rh, _ = verified_runner(client)
    eid = accepted_errand(client, ch, rh)
    client.post(f"/api/errands/{eid}/pay", headers=ch)
    assert post_cb(client, "stk", stk_callback("ws_CO_1")).json()["ResultCode"] == 0
    post_cb(client, "stk", stk_callback("ws_CO_1"))  # Safaricom may repeat itself
    assert errand_status(eid) == "in_progress"
    with SessionLocal() as db:
        assert len([x for x in db.scalars(select(LedgerEntry)) if x.kind == "errand_payment_in"]) == 1
        assert db.scalar(select(Payment)).receipt == "QKA1B2C3D4"
        paid = [n for n in db.scalars(select(Notification)) if n.kind == "paid"]
    assert len(paid) == 2  # customer and runner, once each
    assert len(client.get(f"/api/errands/{eid}/pin", headers=ch).json()["delivery_pin"]) == 6


def test_callback_security_and_bad_input(client, daraja):
    ch, _ = register(client)
    rh, _ = verified_runner(client)
    eid = accepted_errand(client, ch, rh)
    client.post(f"/api/errands/{eid}/pay", headers=ch)
    assert post_cb(client, "stk", stk_callback("ws_CO_1"), secret="wrong-secret").status_code == 404
    assert errand_status(eid) == "awaiting_payment"
    assert post_cb(client, "stk", stk_callback("ws_CO_does_not_exist")).status_code == 200  # unknown payment is ignored
    assert client.post(f"/api/mpesa/stk/{SECRET()}", content=b"not json").status_code == 200
    assert errand_status(eid) == "awaiting_payment"
    # amount that does not match what we asked for is rejected, not accepted
    post_cb(client, "stk", stk_callback("ws_CO_1", amount=1))
    assert errand_status(eid) == "awaiting_payment"
    with SessionLocal() as db:
        assert db.scalar(select(Payment)).status == "failed"


def test_cancelled_prompt_can_be_retried(client, daraja):
    ch, _ = register(client)
    rh, _ = verified_runner(client)
    eid = accepted_errand(client, ch, rh)
    pid = client.post(f"/api/errands/{eid}/pay", headers=ch).json()["payment_id"]
    post_cb(client, "stk", stk_callback("ws_CO_1", code=1032, desc="Request cancelled by user"))
    status = client.get(f"/api/payments/{pid}", headers=ch).json()
    assert status["status"] == "failed" and "cancelled" in status["message"]
    assert errand_status(eid) == "awaiting_payment"
    assert client.post(f"/api/errands/{eid}/pay", headers=ch).json()["status"] == "pending"  # new prompt
    assert len(daraja.sent("stkpush/v1/processrequest")) == 2
    other, _ = register(client, phone="0733000003", name="Other One")
    assert client.get(f"/api/payments/{pid}", headers=other).status_code == 404


def test_money_arriving_after_cancel_is_refunded(client, daraja):
    ch, _ = register(client)
    rh, _ = verified_runner(client)
    eid = accepted_errand(client, ch, rh)
    client.post(f"/api/errands/{eid}/pay", headers=ch)
    assert client.post(f"/api/errands/{eid}/cancel", headers=ch).status_code == 200  # customer gives up while prompt is open
    post_cb(client, "stk", stk_callback("ws_CO_1"))  # ...but approves it on the phone anyway
    assert errand_status(eid) == "cancelled"
    refund = daraja.sent("/b2c/")[0]
    assert refund["Amount"] == 400 and refund["PartyB"] == "254711000001" and refund["CommandID"] == "BusinessPayment"
    assert refund["InitiatorName"] == "testapi" and refund["SecurityCredential"] == "ENCRYPTED==" and refund["PartyA"] == "600000"
    assert refund["ResultURL"].endswith(f"/api/mpesa/b2c/result/{SECRET()}")
    post_cb(client, "b2c/result", b2c_result(out_ref()))
    with SessionLocal() as db:
        assert "errand_refund" in {x.kind for x in db.scalars(select(LedgerEntry))}
        assert any(n.kind == "refund_sent" for n in db.scalars(select(Notification)))


def test_payout_failure_goes_to_admin_and_can_be_retried(client, daraja):
    ch, _ = register(client)
    rh, ru = verified_runner(client)
    eid = accepted_errand(client, ch, rh)
    client.post(f"/api/errands/{eid}/pay", headers=ch)
    post_cb(client, "stk", stk_callback("ws_CO_1"))
    pin = client.get(f"/api/errands/{eid}/pin", headers=ch).json()["delivery_pin"]
    done = deliver(client, ch, rh, eid, pin)
    assert done.status_code == 200 and done.json()["payout_status"] == "pending"
    payout = daraja.sent("/b2c/")[0]
    assert payout["Amount"] == 328 and payout["PartyB"] == "254722000001"  # price less the 18% commission
    post_cb(client, "b2c/result", b2c_result(out_ref(), code=2001))
    admin = client._admin
    todo = client.get("/api/admin/payments/attention", headers=admin).json()
    assert len(todo) == 1 and todo[0]["status"] == "failed" and todo[0]["amount"] == 328
    assert client.get("/api/admin/payments/attention", headers=ch).status_code == 403
    r = client.post(f"/api/admin/payments/{todo[0]['payment_id']}/retry", headers=admin)
    assert r.status_code == 200 and len(daraja.sent("/b2c/")) == 2
    assert client.get("/api/admin/payments/attention", headers=admin).json() == []  # old one is closed, new one is pending
    post_cb(client, "b2c/result", b2c_result(out_ref()))
    with SessionLocal() as db:
        kinds = [x.kind for x in db.scalars(select(LedgerEntry))]
    assert kinds.count("errand_payout") == 1 and "errand_commission" in kinds
    assert client.post(f"/api/admin/payments/{todo[0]['payment_id']}/retry", headers=admin).status_code == 404  # cannot pay twice


def test_lost_callback_is_recovered_by_status_query(client, daraja):
    ch, _ = register(client)
    rh, _ = verified_runner(client)
    eid = accepted_errand(client, ch, rh)
    pid = client.post(f"/api/errands/{eid}/pay", headers=ch).json()["payment_id"]
    with SessionLocal() as db:  # 30 seconds have passed and no callback came
        db.get(Payment, pid).created_at = utcnow() - timedelta(seconds=30)
        db.commit()
    assert client.get(f"/api/payments/{pid}", headers=ch).json()["status"] == "pending"  # Safaricom says: still processing
    daraja.query_response = {"ResultCode": "0", "ResultDesc": "The service request is processed successfully."}
    assert client.get(f"/api/payments/{pid}", headers=ch).json()["status"] == "succeeded"
    assert errand_status(eid) == "in_progress"


def test_unanswered_prompt_expires_and_late_approval_still_counts(client, daraja):
    ch, _ = register(client)
    rh, _ = verified_runner(client)
    eid = accepted_errand(client, ch, rh)
    pid = client.post(f"/api/errands/{eid}/pay", headers=ch).json()["payment_id"]
    with SessionLocal() as db:
        db.get(Payment, pid).created_at = utcnow() - timedelta(minutes=11)
        db.commit()
    assert client.get(f"/api/payments/{pid}", headers=ch).json()["status"] == "expired"
    post_cb(client, "stk", stk_callback("ws_CO_1"))  # approved after we gave up: must not be lost
    assert errand_status(eid) == "in_progress"


def test_storage_payment_via_callback_and_late_payment_refund(client, daraja):
    ch, _ = register(client)
    b = client.post("/api/storage/bookings", headers=ch, json={"depot_id": 1, "size": "small", "hours": 4, "declared_value": 0, "confirm_allowed_items": True}).json()
    assert client.post(f"/api/storage/bookings/{b['id']}/pay", headers=ch).json()["status"] == "pending"
    post_cb(client, "stk", stk_callback("ws_CO_1", amount=100))
    assert client.get(f"/api/storage/bookings/{b['id']}/access", headers=ch).status_code == 200
    # second booking: the customer cancels while the prompt is open, then approves anyway
    b2 = client.post("/api/storage/bookings", headers=ch, json={"depot_id": 1, "size": "small", "hours": 4, "declared_value": 0, "confirm_allowed_items": True}).json()
    client.post(f"/api/storage/bookings/{b2['id']}/pay", headers=ch)
    client.post(f"/api/storage/bookings/{b2['id']}/cancel", headers=ch)
    post_cb(client, "stk", stk_callback("ws_CO_2", amount=100, receipt="QKZ"))
    with SessionLocal() as db:
        assert db.get(StorageBooking, b2["id"]).status == "cancelled"
    assert daraja.sent("/b2c/")[0]["Amount"] == 100  # refunded automatically


def test_security_credential_is_encrypted_with_safaricom_certificate(monkeypatch, tmp_path):
    from datetime import datetime, timezone
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import padding, rsa
    from cryptography.x509.oid import NameOID
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "test")])
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key()).serial_number(1)
            .not_valid_before(datetime(2020, 1, 1, tzinfo=timezone.utc)).not_valid_after(datetime(2040, 1, 1, tzinfo=timezone.utc)).sign(key, hashes.SHA256()))
    path = tmp_path / "cert.cer"
    path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    monkeypatch.setattr(config, "MPESA_SECURITY_CREDENTIAL", "")
    monkeypatch.setattr(config, "MPESA_CERT_PATH", str(path))
    monkeypatch.setattr(config, "MPESA_INITIATOR_PASSWORD", "Initiator-Pass-1")
    token = payments.DarajaMpesa()._security_credential()
    assert key.decrypt(base64.b64decode(token), padding.PKCS1v15()) == b"Initiator-Pass-1"


def test_daraja_mode_refuses_to_start_half_configured(monkeypatch):
    monkeypatch.setattr(config, "MPESA_PROVIDER", "daraja")
    for k in ("MPESA_CONSUMER_KEY", "MPESA_PASSKEY", "MPESA_CALLBACK_SECRET"):
        monkeypatch.setattr(config, k, "")
    with pytest.raises(RuntimeError) as err:
        config.validate_payments()
    assert "MPESA_CONSUMER_KEY" in str(err.value) and "MPESA_PASSKEY" in str(err.value)


def test_safaricom_unreachable_does_not_charge_or_crash(client, monkeypatch):
    import httpx
    from app import payments as pm
    def boom(request):
        if request.url.path == "/oauth/v1/generate":
            return httpx.Response(200, json={"access_token": "t", "expires_in": "3599"})
        raise httpx.ConnectError("down")
    monkeypatch.setattr(pm, "provider", pm.DarajaMpesa(httpx.Client(transport=httpx.MockTransport(boom), base_url="https://x.example")))
    ch, _ = register(client)
    rh, _ = verified_runner(client)
    eid = accepted_errand(client, ch, rh)
    r = client.post(f"/api/errands/{eid}/pay", headers=ch)
    assert r.status_code == 402 and errand_status(eid) == "awaiting_payment"
