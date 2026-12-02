"""Central configuration. Everything sensitive comes from environment variables."""
import json
import logging
import os
import secrets
from pathlib import Path

log = logging.getLogger("quickdrop")

BASE_DIR = Path(__file__).resolve().parent.parent


def load_dotenv(path: Path) -> dict:
    """Read KEY=VALUE lines from a .env file into the environment (no extra package needed).
    Real environment variables win, and empty values are ignored, so a half-filled .env is safe."""
    applied: dict = {}
    if not path.exists():
        return applied
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key, value = key.strip(), value.strip().strip('"').strip("'")
        if key and value and key not in os.environ:
            os.environ[key] = value
            applied[key] = value
    return applied


load_dotenv(BASE_DIR / ".env")  # makes `.env` work the same on Windows, Mac and Linux
DATABASE_URL = os.getenv("DATABASE_URL", f"sqlite:///{BASE_DIR / 'quickdrop.db'}")
BASE_URL = os.getenv("BASE_URL") or os.getenv("RENDER_EXTERNAL_URL") or "http://localhost:8000"
BASE_URL = BASE_URL.rstrip("/")
FORCE_HTTPS = os.getenv("FORCE_HTTPS", "false").lower() == "true"

SECRET_KEY = os.getenv("SECRET_KEY", "")
if not SECRET_KEY:
    # Dev convenience only: sessions will not survive a restart.
    SECRET_KEY = secrets.token_urlsafe(48)
    log.warning("SECRET_KEY not set: using a temporary key. Set SECRET_KEY before any real use.")

TOKEN_TTL_MINUTES = 120
COMMISSION_RATE = 0.18          # pilot assumption from the proposal; deducted from the runner's payout
PRICE_FLOOR_KES = 100           # minimum errand price
MAX_ERRAND_WEIGHT_KG = 10       # pilot limit for on-foot runners
DECLARED_VALUE_CAP_KES = 20000  # storage liability cap used in the pilot
MAX_STORAGE_HOURS = 24 * 30
PIN_MAX_ATTEMPTS = 5            # wrong PIN guesses allowed per errand / booking
PENDING_PAYMENT_MINUTES = 10    # an unanswered M-Pesa prompt is marked expired after this
AUTO_CREATE_TABLES = os.getenv("AUTO_CREATE_TABLES", "true").lower() == "true"  # false in production: use Alembic

# Proof-of-delivery photos and retention (privacy: keep personal data no longer than needed)
UPLOAD_DIR = Path(os.getenv("UPLOAD_DIR", str(BASE_DIR / "uploads")))
MAX_PHOTO_BYTES = 6 * 1024 * 1024
PROOF_PHOTO_REQUIRED = os.getenv("PROOF_PHOTO_REQUIRED", "true").lower() == "true"
PHOTO_RETENTION_DAYS = int(os.getenv("PHOTO_RETENTION_DAYS", "30"))
CHAT_RETENTION_DAYS = int(os.getenv("CHAT_RETENTION_DAYS", "90"))
NOTIFICATION_RETENTION_DAYS = int(os.getenv("NOTIFICATION_RETENTION_DAYS", "90"))

# M-Pesa (Safaricom Daraja). "mock" needs no credentials and is the default for development and tests.
MPESA_PROVIDER = os.getenv("MPESA_PROVIDER", "mock")            # mock | daraja
MPESA_ENV = os.getenv("MPESA_ENV", "sandbox")                   # sandbox | production
MPESA_BASE_URL = "https://api.safaricom.co.ke" if MPESA_ENV == "production" else "https://sandbox.safaricom.co.ke"
MPESA_CONSUMER_KEY = os.getenv("MPESA_CONSUMER_KEY", "")
MPESA_CONSUMER_SECRET = os.getenv("MPESA_CONSUMER_SECRET", "")
MPESA_SHORTCODE = os.getenv("MPESA_SHORTCODE", "")              # collects customer payments (STK push)
MPESA_PASSKEY = os.getenv("MPESA_PASSKEY", "")
MPESA_TRANSACTION_TYPE = os.getenv("MPESA_TRANSACTION_TYPE", "CustomerPayBillOnline")  # or CustomerBuyGoodsOnline
MPESA_PARTY_B = os.getenv("MPESA_PARTY_B", "") or MPESA_SHORTCODE  # the till number for Buy Goods
MPESA_B2C_SHORTCODE = os.getenv("MPESA_B2C_SHORTCODE", "") or MPESA_SHORTCODE
MPESA_INITIATOR_NAME = os.getenv("MPESA_INITIATOR_NAME", "")
MPESA_INITIATOR_PASSWORD = os.getenv("MPESA_INITIATOR_PASSWORD", "")
MPESA_CERT_PATH = os.getenv("MPESA_CERT_PATH", "")              # Safaricom public certificate (.cer / .pem)
MPESA_SECURITY_CREDENTIAL = os.getenv("MPESA_SECURITY_CREDENTIAL", "")  # or give the pre-encrypted value directly
# Daraja documentation and community packages disagree on the B2C version. Confirm against your sandbox portal.
MPESA_B2C_PATH = os.getenv("MPESA_B2C_PATH", "/mpesa/b2c/v1/paymentrequest")
MPESA_CALLBACK_SECRET = os.getenv("MPESA_CALLBACK_SECRET", "")  # long random string placed in the callback URLs
SMS_PROVIDER = os.getenv("SMS_PROVIDER", "stub")


def validate_payments() -> None:
    """Fail fast at start-up if M-Pesa is switched on but not fully configured (names only, never values)."""
    if MPESA_PROVIDER != "daraja":
        return
    need = {"MPESA_CONSUMER_KEY": MPESA_CONSUMER_KEY, "MPESA_CONSUMER_SECRET": MPESA_CONSUMER_SECRET,
            "MPESA_SHORTCODE": MPESA_SHORTCODE, "MPESA_PASSKEY": MPESA_PASSKEY, "MPESA_CALLBACK_SECRET": MPESA_CALLBACK_SECRET,
            "MPESA_INITIATOR_NAME": MPESA_INITIATOR_NAME,
            "MPESA_INITIATOR_PASSWORD or MPESA_SECURITY_CREDENTIAL": MPESA_INITIATOR_PASSWORD or MPESA_SECURITY_CREDENTIAL}
    missing = [k for k, v in need.items() if not v]
    if missing:
        raise RuntimeError("MPESA_PROVIDER=daraja but these settings are missing: " + ", ".join(missing))
    if not BASE_URL.startswith("https://") and MPESA_ENV == "production":
        raise RuntimeError("BASE_URL must be a public https URL in production so Safaricom can reach the callbacks.")

# Versions are stored with every consent so we can prove what a person agreed to.
DOC_VERSIONS = {
    "terms": "2026-11-02-draft",
    "privacy": "2026-11-02-draft",
    "refunds": "2026-11-02-draft",
    "cookies": "2026-11-02-draft",
}


def load_business() -> dict:
    data = json.loads((BASE_DIR / "business.json").read_text(encoding="utf-8"))
    data.pop("_note", None)
    return data


def business_complete(business: dict | None = None) -> bool:
    business = business or load_business()
    return not any(str(v).strip().startswith("[") for v in business.values())
