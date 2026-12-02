"""Check your Daraja sandbox credentials from your own machine.

  export MPESA_PROVIDER=daraja MPESA_ENV=sandbox MPESA_CONSUMER_KEY=... MPESA_CONSUMER_SECRET=... \
         MPESA_SHORTCODE=174379 MPESA_PASSKEY=... MPESA_CALLBACK_SECRET=any-long-random-string \
         MPESA_INITIATOR_NAME=... MPESA_SECURITY_CREDENTIAL=... BASE_URL=https://your-public-url
  python scripts/mpesa_sandbox_check.py                    # 1. gets an access token
  python scripts/mpesa_sandbox_check.py --stk 0712345678   # 2. sends a KES 1 STK push to that phone
  python scripts/mpesa_sandbox_check.py --b2c 0712345678   # 3. sends a KES 10 B2C payout (needs the B2C settings)

For the callbacks to arrive, BASE_URL must be a public https address that reaches this app
(locally, run `ngrok http 8000` or `cloudflared tunnel --url http://localhost:8000`)."""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import config  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--stk")
    ap.add_argument("--b2c")
    a = ap.parse_args()
    if config.MPESA_PROVIDER != "daraja":
        print("Set MPESA_PROVIDER=daraja (and the other MPESA_* settings) first. See the comment at the top of this file.")
        return 2
    from app.payments import DarajaMpesa
    from app.schemas import normalize_phone
    d = DarajaMpesa()
    try:
        d._headers()
        print(f"OK: got an access token from {config.MPESA_BASE_URL}")
    except Exception as exc:  # noqa: BLE001
        print(f"FAILED to get a token ({type(exc).__name__}). Check MPESA_CONSUMER_KEY / MPESA_CONSUMER_SECRET and MPESA_ENV.")
        return 1
    if a.stk:
        r = d.initiate_charge(normalize_phone(a.stk), 1, "QDCHECK", "QuickDrop")
        print("STK push:", "accepted, CheckoutRequestID " + str(r.ref) if r.ok else "rejected: " + r.message)
        print(f"Callback URL used: {config.BASE_URL}/api/mpesa/stk/<secret>")
    if a.b2c:
        r = d.initiate_payout(normalize_phone(a.b2c), 10, "QDCHECK", "QuickDrop test")
        print("B2C:", "accepted, id " + str(r.ref) if r.ok else "rejected: " + r.message)
        print(f"B2C path in use: {config.MPESA_B2C_PATH}  (change MPESA_B2C_PATH if Safaricom's portal shows a different version)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
