"""Email sending stub. In the proof of concept messages go to the log and an in-memory outbox.

Rules enforced here:
 * marketing email only goes to people who opted in, have an address, and have not unsubscribed;
 * every marketing email carries a visible unsubscribe link and List-Unsubscribe headers;
 * transactional email (receipts, security notices) carries no marketing."""
import logging

from . import config
from .models import User

log = logging.getLogger("quickdrop.email")
OUTBOX: list[dict] = []


def _footer(user: User, marketing: bool) -> str:
    b = config.load_business()
    lines = ["", "--", f"{b['trading_name']}, a {b['operator_brand']} service", b["physical_address"]]
    if marketing:
        lines.append(f"Unsubscribe any time: {config.BASE_URL}/unsubscribe/{user.unsubscribe_token}")
    return "\n".join(lines)


def send_transactional(user: User, subject: str, body: str) -> bool:
    if not user.email:
        return False
    OUTBOX.append({"to": user.email, "subject": subject, "body": body + _footer(user, False), "headers": {}, "marketing": False})
    log.info("transactional email queued (stub)")
    return True


def send_marketing(user: User, subject: str, body: str) -> bool:
    if not (user.email and user.marketing_email_opt_in) or user.deleted_at:
        return False
    link = f"{config.BASE_URL}/unsubscribe/{user.unsubscribe_token}"
    OUTBOX.append({
        "to": user.email, "subject": subject, "body": body + _footer(user, True), "marketing": True,
        "headers": {"List-Unsubscribe": f"<{link}>", "List-Unsubscribe-Post": "List-Unsubscribe=One-Click"},
    })
    log.info("marketing email queued (stub)")
    return True
