import os
import secrets
import tempfile

if "DATABASE_URL" not in os.environ:
    os.environ["DATABASE_URL"] = f"sqlite:///{tempfile.mkdtemp()}/test.db"
os.environ.setdefault("UPLOAD_DIR", tempfile.mkdtemp())
os.environ.setdefault("MPESA_CALLBACK_SECRET", "test-callback-secret-0123456789")
os.environ.setdefault("SECRET_KEY", "test-secret-key-for-tests-only-0123456789abcdef")

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app import emailer, security, sms  # noqa: E402
from app.db import Base, SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402
from app.models import Depot, StorageUnit, User  # noqa: E402
from app.security import hash_password  # noqa: E402

PASSWORD = "a-long-test-password"


@pytest.fixture
def client():
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    security._FAILS.clear()
    emailer.OUTBOX.clear()
    sms.OUTBOX.clear()
    import shutil
    from app import config
    shutil.rmtree(config.UPLOAD_DIR, ignore_errors=True)
    with SessionLocal() as db:
        d = Depot(name="Test Depot", zone="A", address_text="Test address")
        db.add(d)
        db.flush()
        for size, n in {"small": 2, "medium": 1, "large": 1}.items():
            for i in range(n):
                db.add(StorageUnit(depot_id=d.id, size=size, label=f"{size[0].upper()}{i + 1}"))
        db.commit()
    with TestClient(app) as c:
        yield c


def register(client, phone="0711000001", role="customer", name="Amina Wanjiru", **over):
    body = {"full_name": name, "phone": phone, "password": PASSWORD, "role": role,
            "accept_terms": True, "accept_privacy": True, "confirm_18_plus": True}
    body.update(over)
    r = client.post("/api/auth/register", json=body)
    assert r.status_code == 201, r.text
    return {"Authorization": "Bearer " + r.json()["token"]}, r.json()["user"]


def staff(client, phone, role):
    with SessionLocal() as db:
        db.add(User(full_name=f"Test {role}", phone="+254" + phone[1:], password_hash=hash_password(PASSWORD), role=role,
                    unsubscribe_token=secrets.token_urlsafe(16)))
        db.commit()
    r = client.post("/api/auth/login", json={"phone": phone, "password": PASSWORD})
    assert r.status_code == 200, r.text
    return {"Authorization": "Bearer " + r.json()["token"]}


def verified_runner(client, phone="0722000001"):
    admin = staff(client, "0700999999", "admin") if not hasattr(client, "_admin") else client._admin
    client._admin = admin
    h, u = register(client, phone=phone, role="runner", name="Peter Otieno")
    r = client.post(f"/api/admin/runners/{u['id']}/verify", json={"verification_ref": "CHK-001"}, headers=admin)
    assert r.status_code == 200, r.text
    return h, u


ERRAND = {"title": "Collect a parcel", "description": "Blue bag", "pickup_text": "Country Bus office",
          "dropoff_text": "Kimathi House", "pickup_zone": "A", "dropoff_zone": "A", "weight_kg": 1,
          "offered_price": 400, "confirm_allowed_items": True}


def jpeg_bytes(size=(64, 48), exif_gps=False) -> bytes:
    import io
    from PIL import Image
    im = Image.new("RGB", size, (200, 30, 30))
    buf = io.BytesIO()
    if exif_gps:  # a photo that carries GPS location metadata
        exif = Image.Exif()
        exif[0x8825] = {1: "S", 2: (1.0, 17.0, 0.0), 3: "E", 4: (36.0, 49.0, 0.0)}  # GPS IFD
        exif[0x010F] = "TestCam"
        im.save(buf, "JPEG", exif=exif)
    else:
        im.save(buf, "JPEG")
    return buf.getvalue()


def upload_photo(client, rh, errand_id, kind="delivery", data=None):
    return client.post(f"/api/errands/{errand_id}/photos?kind={kind}", content=data or jpeg_bytes(),
                       headers={**rh, "Content-Type": "image/jpeg"})


def paid_errand(client, ch, rh, runner_id=None, price=400):
    e = client.post("/api/errands", json={**ERRAND, "offered_price": price}, headers=ch).json()
    bid = client.post(f"/api/errands/{e['id']}/bids", json={"price": price}, headers=rh)
    assert bid.status_code == 201, bid.text
    bids = client.get(f"/api/errands/{e['id']}/bids", headers=ch).json()
    assert client.post(f"/api/errands/{e['id']}/accept", json={"bid_id": bids[0]["bid_id"]}, headers=ch).status_code == 200
    pay = client.post(f"/api/errands/{e['id']}/pay", headers=ch)
    assert pay.status_code == 200 and pay.json()["status"] == "succeeded", pay.text
    pin = client.get(f"/api/errands/{e['id']}/pin", headers=ch).json()["delivery_pin"]
    return e["id"], pin


def deliver(client, ch, rh, errand_id, pin):
    """Runner picks up, adds the delivery photo and enters the PIN."""
    assert client.post(f"/api/errands/{errand_id}/pickup", headers=rh).status_code == 200
    assert upload_photo(client, rh, errand_id).status_code == 201
    return client.post(f"/api/errands/{errand_id}/complete", json={"pin": pin}, headers=rh)


class FakeDaraja:
    """Stands in for Safaricom: records every request and answers like Daraja does."""
    def __init__(self):
        self.calls: list[tuple[str, str, dict]] = []
        self.query_response: dict = {"errorCode": "500.001.1001", "errorMessage": "The transaction is being processed"}
        self.n = 0

    def handler(self, request):
        import json
        import httpx
        body = json.loads(request.content) if request.content else {}
        self.calls.append((request.method, request.url.path, body))
        path = request.url.path
        if path == "/oauth/v1/generate":
            return httpx.Response(200, json={"access_token": "tok", "expires_in": "3599"})
        self.n += 1
        if path == "/mpesa/stkpush/v1/processrequest":
            return httpx.Response(200, json={"MerchantRequestID": f"MR{self.n}", "CheckoutRequestID": f"ws_CO_{self.n}", "ResponseCode": "0"})
        if path == "/mpesa/stkpushquery/v1/query":
            return httpx.Response(200, json=self.query_response)
        if "/b2c/" in path:
            return httpx.Response(200, json={"ConversationID": f"AG_{self.n}", "OriginatorConversationID": f"OC_{self.n}", "ResponseCode": "0"})
        return httpx.Response(404, json={})

    def sent(self, path_part):
        return [c[2] for c in self.calls if path_part in c[1]]


@pytest.fixture
def daraja(monkeypatch):
    import httpx
    from app import config, payments
    for k, v in {"MPESA_SHORTCODE": "174379", "MPESA_PASSKEY": "test-passkey", "MPESA_CONSUMER_KEY": "key", "MPESA_CONSUMER_SECRET": "secret",
                 "MPESA_INITIATOR_NAME": "testapi", "MPESA_SECURITY_CREDENTIAL": "ENCRYPTED==", "MPESA_B2C_SHORTCODE": "600000",
                 "MPESA_PARTY_B": "174379", "BASE_URL": "https://quickdrop.example"}.items():
        monkeypatch.setattr(config, k, v)
    fake = FakeDaraja()
    monkeypatch.setattr(payments, "provider", payments.DarajaMpesa(httpx.Client(transport=httpx.MockTransport(fake.handler), base_url="https://sandbox.example")))
    return fake


def stk_callback(checkout_id, code=0, amount=400, receipt="QKA1B2C3D4", desc="The service request is processed successfully."):
    cb = {"MerchantRequestID": "MR", "CheckoutRequestID": checkout_id, "ResultCode": code, "ResultDesc": desc}
    if code == 0:
        cb["CallbackMetadata"] = {"Item": [{"Name": "Amount", "Value": amount}, {"Name": "MpesaReceiptNumber", "Value": receipt},
                                           {"Name": "TransactionDate", "Value": 20261102101500}, {"Name": "PhoneNumber", "Value": "0722000***"}]}  # masked, as Safaricom now sends it
    return {"Body": {"stkCallback": cb}}


def b2c_result(orig_id, code=0, tx="QKB9Z8Y7X6"):
    return {"Result": {"ResultType": 0, "ResultCode": code, "ResultDesc": "ok" if code == 0 else "The initiator information is invalid.",
                       "OriginatorConversationID": orig_id, "ConversationID": "AG_x", "TransactionID": tx}}
