"""M-Pesa providers.

MockMpesa  : instant, no credentials. Default for development and tests.
DarajaMpesa: Safaricom Daraja (sandbox or production). STK push to collect, B2C to pay out and refund.
             Results arrive later on our callback URLs, so nothing here assumes an instant answer.

Phone numbers ending in 0000 make the mock fail a charge, so the failure path can be tried."""
import base64
import logging
import secrets
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

import httpx

from . import config

log = logging.getLogger("quickdrop.mpesa")
EAT = timezone(timedelta(hours=3))

FRIENDLY = {
    "1": "Your M-Pesa balance is too low.",
    "1032": "The payment request was cancelled.",
    "1037": "The payment request timed out. Please try again.",
    "2001": "The M-Pesa PIN entered was not correct.",
}


def friendly(code: str | None) -> str:
    return FRIENDLY.get(str(code), "Payment was not completed. You have not been charged.")


@dataclass
class Init:
    ok: bool
    ref: str | None = None
    ref2: str | None = None
    message: str = ""


@dataclass
class Outcome:
    success: bool
    receipt: str | None = None
    code: str = ""
    desc: str = ""


class MockMpesa:
    synchronous = True

    def initiate_charge(self, phone: str, amount: int, reference: str, description: str) -> Init:
        return Init(True, "MOCKCO" + secrets.token_hex(5), "MOCKMR" + secrets.token_hex(3))

    def charge_outcome(self, phone: str, amount: int) -> Outcome:
        if phone.endswith("0000"):
            return Outcome(False, None, "1032", "Request cancelled by user")
        return Outcome(True, "MOCK" + secrets.token_hex(4).upper(), "0", "Success")

    def initiate_payout(self, phone: str, amount: int, reference: str, remarks: str) -> Init:
        return Init(True, "MOCKB2C" + secrets.token_hex(5), "MOCKCV" + secrets.token_hex(3))

    def payout_outcome(self, phone: str, amount: int) -> Outcome:
        return Outcome(True, "MOCK" + secrets.token_hex(4).upper(), "0", "Success")

    def query_charge(self, checkout_id: str) -> Outcome | None:
        return None


class DarajaMpesa:
    synchronous = False

    def __init__(self, client: httpx.Client | None = None):
        self.http = client or httpx.Client(base_url=config.MPESA_BASE_URL, timeout=20)
        self._token: str | None = None
        self._expires = 0.0

    # ----- plumbing -----
    def _headers(self) -> dict:
        if not self._token or time.time() > self._expires - 30:
            r = self.http.get("/oauth/v1/generate", params={"grant_type": "client_credentials"},
                              auth=(config.MPESA_CONSUMER_KEY, config.MPESA_CONSUMER_SECRET))
            r.raise_for_status()
            data = r.json()
            self._token = data["access_token"]
            self._expires = time.time() + int(data.get("expires_in", 3599))
        return {"Authorization": f"Bearer {self._token}"}

    def _post(self, path: str, payload: dict) -> tuple[int, dict]:
        r = self.http.post(path, json=payload, headers=self._headers())
        try:
            return r.status_code, r.json()
        except ValueError:
            return r.status_code, {}

    @staticmethod
    def _msisdn(phone: str) -> str:
        return phone.lstrip("+")

    @staticmethod
    def _timestamp() -> str:
        return datetime.now(EAT).strftime("%Y%m%d%H%M%S")

    def _password(self, ts: str) -> str:
        return base64.b64encode(f"{config.MPESA_SHORTCODE}{config.MPESA_PASSKEY}{ts}".encode()).decode()

    def _security_credential(self) -> str:
        if config.MPESA_SECURITY_CREDENTIAL:
            return config.MPESA_SECURITY_CREDENTIAL
        from cryptography import x509
        from cryptography.hazmat.primitives.asymmetric import padding
        with open(config.MPESA_CERT_PATH, "rb") as fh:
            data = fh.read()
        cert = x509.load_pem_x509_certificate(data) if b"BEGIN" in data else x509.load_der_x509_certificate(data)
        return base64.b64encode(cert.public_key().encrypt(config.MPESA_INITIATOR_PASSWORD.encode(), padding.PKCS1v15())).decode()

    @staticmethod
    def _cb(path: str) -> str:
        return f"{config.BASE_URL}{path}/{config.MPESA_CALLBACK_SECRET}"

    # ----- collect from the customer (STK push) -----
    def initiate_charge(self, phone: str, amount: int, reference: str, description: str) -> Init:
        ts = self._timestamp()
        payload = {"BusinessShortCode": config.MPESA_SHORTCODE, "Password": self._password(ts), "Timestamp": ts,
                   "TransactionType": config.MPESA_TRANSACTION_TYPE, "Amount": int(amount),
                   "PartyA": self._msisdn(phone), "PartyB": config.MPESA_PARTY_B, "PhoneNumber": self._msisdn(phone),
                   "CallBackURL": self._cb("/api/mpesa/stk"), "AccountReference": reference[:12],
                   "TransactionDesc": description[:13]}
        try:
            status, data = self._post("/mpesa/stkpush/v1/processrequest", payload)
        except httpx.HTTPError as exc:
            log.warning("STK push could not reach Safaricom: %s", type(exc).__name__)
            return Init(False, message="We could not reach M-Pesa. Please try again.")
        if status == 200 and str(data.get("ResponseCode")) == "0":
            return Init(True, data.get("CheckoutRequestID"), data.get("MerchantRequestID"))
        log.warning("STK push rejected: status=%s code=%s", status, data.get("errorCode") or data.get("ResponseCode"))
        return Init(False, message="M-Pesa did not accept the request. Please try again.")

    def query_charge(self, checkout_id: str) -> Outcome | None:
        """Ask Safaricom what happened (used when the callback has not arrived). None = still processing."""
        ts = self._timestamp()
        try:
            status, data = self._post("/mpesa/stkpushquery/v1/query", {
                "BusinessShortCode": config.MPESA_SHORTCODE, "Password": self._password(ts), "Timestamp": ts,
                "CheckoutRequestID": checkout_id})
        except httpx.HTTPError:
            return None
        if "ResultCode" not in data:  # e.g. "The transaction is being processed"
            return None
        code = str(data["ResultCode"])
        if code == "0":
            return Outcome(True, None, "0", str(data.get("ResultDesc", ""))[:200])
        if code == "4999":
            return None
        return Outcome(False, None, code, str(data.get("ResultDesc", ""))[:200])

    # ----- pay out / refund (B2C) -----
    def initiate_payout(self, phone: str, amount: int, reference: str, remarks: str) -> Init:
        payload = {"InitiatorName": config.MPESA_INITIATOR_NAME, "SecurityCredential": self._security_credential(),
                   "CommandID": "BusinessPayment", "Amount": int(amount), "PartyA": config.MPESA_B2C_SHORTCODE,
                   "PartyB": self._msisdn(phone), "Remarks": remarks[:100],
                   "QueueTimeOutURL": self._cb("/api/mpesa/b2c/timeout"), "ResultURL": self._cb("/api/mpesa/b2c/result"),
                   "Occasion": reference[:100]}
        if "/v3/" in config.MPESA_B2C_PATH:
            payload["OriginatorConversationID"] = str(uuid.uuid4())
        try:
            status, data = self._post(config.MPESA_B2C_PATH, payload)
        except (httpx.HTTPError, OSError, ValueError) as exc:
            log.warning("B2C request failed: %s", type(exc).__name__)
            return Init(False, message="We could not reach M-Pesa. The payout will be retried by our team.")
        if status == 200 and str(data.get("ResponseCode")) == "0":
            return Init(True, data.get("OriginatorConversationID") or payload.get("OriginatorConversationID"), data.get("ConversationID"))
        log.warning("B2C rejected: status=%s code=%s", status, data.get("errorCode") or data.get("ResponseCode"))
        return Init(False, message="M-Pesa did not accept the payout request.")


def build_provider():
    config.validate_payments()
    return DarajaMpesa() if config.MPESA_PROVIDER == "daraja" else MockMpesa()


provider = build_provider()
