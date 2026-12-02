# QuickDrop (proof of concept)

Errands and storage for the Nairobi CBD, a service line of LogiCore Global Freight. FastAPI + PostgreSQL back end, plain HTML/CSS/JavaScript front end with no third-party code.

**Features:** errand marketplace with bidding, M-Pesa payments (Daraja STK push, B2C payouts and refunds, callbacks, reconciliation), proof-of-delivery photos (location data stripped), in-app chat, notifications (in-app, email, SMS hooks), storage depots with codes and PINs, admin tools, privacy tools (export, delete, consent).

## Run it (VS Code, Windows / Mac / Linux)

1. In VS Code: **File > Open Folder** and choose the `quickdrop` folder (the one that contains `app`, `static` and `requirements.txt`).
2. Open the terminal: **Terminal > New Terminal**.
3. Create and activate a virtual environment:
   ```
   python -m venv .venv
   .venv\Scripts\Activate.ps1          # Windows PowerShell  (if blocked, see below)
   .venv\Scripts\activate.bat          # Windows Command Prompt
   source .venv/bin/activate            # Mac / Linux
   ```
   Windows only: if PowerShell says scripts are disabled, run `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned` once, then activate again. Use `py` instead of `python` if `python` is not found.
4. `pip install -r requirements.txt`
5. `python scripts/seed.py --demo` (creates the local database, depots and demo accounts)
6. `uvicorn app.main:app --reload`, then open http://localhost:8000

No database server or settings are needed for this first run: it uses a local SQLite file and a pretend M-Pesa. Stop the server with Ctrl+C.

To change settings (M-Pesa, PostgreSQL, retention), copy `.env.example` to `.env` and fill in values. `.env` is read automatically and is never committed to Git.

With Docker and PostgreSQL instead: `docker compose up --build`. To run the scheduled upkeep locally: `python -m app.housekeeping --loop`.

## Real M-Pesa, GitHub Actions and deployment
See **DEPLOYMENT.md**. In short: set `MPESA_PROVIDER=daraja` with your sandbox credentials, expose the app with ngrok, run `python scripts/mpesa_sandbox_check.py`.

## Try the flow
1. Create a customer account and a runner account (runners wait for approval).
2. Log in as admin and approve the runner. 3. Customer posts an errand with a price.
4. Runner bids; customer accepts and pays (M-Pesa prompt; instant with the mock). The customer can view the delivery PIN in the errand.
5. Runner marks picked up, uploads a delivery photo and enters the PIN: the runner is paid (B2C), the commission is booked. Both sides can chat and get notifications along the way.
6. Storage: customer reserves a unit and pays; depot attendant checks in and releases with booking code + PIN.

## Tests
`python -m pytest` runs 80 tests: business rules (pricing, escrow, refunds, capacity, overstay), privacy rights (export, deletion, consent), and the compliance checks (no external scripts, CSP, alt text, colour contrast, no pre-ticked boxes, no unsupported claims). They pass on SQLite and PostgreSQL 16. Safaricom is simulated in the tests (request shapes, callbacks, lost callbacks, late approvals, failed payouts); the real sandbox must be tried with your credentials. To use PostgreSQL: `DATABASE_URL=postgresql+psycopg://... python -m pytest`.

## Layout
`app/` API (routers, models, pricing, payments, payment_service, notify, photos, housekeeping, legal texts) · `migrations/` Alembic · `deploy/` production Docker, Caddy, backups · `.github/` CI, release, Dependabot · `static/` front end · `business.json` your company details · `scripts/seed.py` · `COMPLIANCE.md` status of the 20-point launch checklist.

Read `COMPLIANCE.md` first: it lists what you still need to fill in or get reviewed before real users touch this.
