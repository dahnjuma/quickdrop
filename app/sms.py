"""SMS sender stub. Messages are logged (last 3 digits of the number only) and kept in OUTBOX for tests.
To go live, add a provider (for example Africa's Talking) behind send() and set SMS_PROVIDER.
Only short service messages are sent (payment received, delivered, refund): never marketing, PINs or personal details."""
import logging

log = logging.getLogger("quickdrop.sms")
OUTBOX: list[dict] = []


def send(phone: str, text: str) -> bool:
    OUTBOX.append({"to": phone, "text": text})
    log.info("SMS queued (stub) to ***%s", phone[-3:])
    return True
