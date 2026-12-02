# Deploying QuickDrop

This guide takes you from your GitHub repository to a running, HTTPS-secured server with M-Pesa. Do the sandbox steps first and go live only after real testing.

## 1. GitHub
1. Create a **private** repository and push the code (see the main README).
2. The workflows in `.github/workflows` run automatically on GitHub (open the **Actions** tab):
   - `ci.yml`: tests on SQLite and PostgreSQL, checks that the database migrations match the models, scans dependencies for known vulnerabilities, and builds the Docker image. Make it a required check under *Settings > Branches > Branch protection*.
   - `release.yml`: when you push a version tag (`git tag v0.2.0 && git push origin v0.2.0`) it builds the image and publishes it to `ghcr.io/<your-org>/<repo>`.
   - Dependabot opens pull requests for outdated or vulnerable dependencies.

## 2. Test M-Pesa in the sandbox (your own machine)
1. Start a public tunnel so Safaricom can reach you: `ngrok http 8000` (or `cloudflared tunnel --url http://localhost:8000`). Note the `https://...` address.
2. Put this in `.env` (values come from your Daraja sandbox app and test credentials page):
   ```
   MPESA_PROVIDER=daraja
   MPESA_ENV=sandbox
   BASE_URL=https://<your-tunnel-address>
   MPESA_CONSUMER_KEY=...        MPESA_CONSUMER_SECRET=...
   MPESA_SHORTCODE=...           MPESA_PASSKEY=...
   MPESA_INITIATOR_NAME=...      MPESA_SECURITY_CREDENTIAL=...      # or MPESA_INITIATOR_PASSWORD + MPESA_CERT_PATH
   MPESA_CALLBACK_SECRET=<a long random string: python -c "import secrets; print(secrets.token_urlsafe(40))">
   ```
3. Check credentials: `python scripts/mpesa_sandbox_check.py`, then `--stk 07XXXXXXXX` (a KES 1 prompt) and `--b2c 07XXXXXXXX`.
4. Run the app (`uvicorn app.main:app`) and do a full errand in the browser. Watch the log: you should see the STK callback arrive and the errand turn "Paid".
5. **B2C version:** Daraja documentation and community packages disagree on whether B2C is `/mpesa/b2c/v1/...` or `/v3/...`. The default is `v1`. If the sandbox rejects the request, set `MPESA_B2C_PATH=/mpesa/b2c/v3/paymentrequest` (the app then also sends the extra `OriginatorConversationID` field that v3 expects).
6. The app never trusts the phone number in a callback (Safaricom masks it); it matches payments by `CheckoutRequestID`.

## 3. Put it on a server
Needs: a Linux server (2 vCPU / 2 GB is enough for a pilot), a domain name whose DNS A record points at the server, and Docker.
```bash
git clone https://github.com/<your-org>/<repo>.git /opt/quickdrop && cd /opt/quickdrop
cp .env.example .env      # edit: SECRET_KEY, DB_PASSWORD, DOMAIN, BASE_URL=https://<DOMAIN>, MPESA_*  (never commit .env)
docker compose -f deploy/docker-compose.prod.yml --env-file .env up -d --build
docker compose -f deploy/docker-compose.prod.yml exec app python scripts/seed.py --admin-phone 07XXXXXXXX --admin-password '<long password>'
```
Caddy obtains the HTTPS certificate automatically. Check `https://<DOMAIN>/api/health`: `business_details_complete` stays `false` until you fill in `business.json`.

To use the image published by `release.yml` instead of building: `docker login ghcr.io` (with a token that has `read:packages`), set `APP_IMAGE=ghcr.io/<your-org>/<repo>:v0.2.0` in `.env`, and run `docker compose ... pull && ... up -d`.

The `worker` container runs the scheduled upkeep every 5 minutes: it frees unpaid holds, refunds reservations nobody collected, checks payments whose callback never arrived, sends reminders, and **deletes photos, chats and notifications after their retention period**. Keep it running.

## 4. Going live with M-Pesa (production)
- Complete Safaricom's Go-Live process for your paybill or till, and have B2C enabled with funded float. Refunds and runner payouts are paid out of that B2C account, so keep it funded.
- Set `MPESA_ENV=production`, the production shortcode/passkey/credentials, and encrypt the initiator password with the **production** certificate.
- Restrict `/api/mpesa/*` to Safaricom's published IP ranges in `deploy/Caddyfile` (an example is commented there). The URLs also contain `MPESA_CALLBACK_SECRET`; treat it like a password and rotate it if it leaks.
- Reconcile the ledger against the M-Pesa statements weekly. Use **Admin > Payments needing attention** for failed payouts.

## 5. Operations
- **Backups:** `deploy/backup.sh` (database + photos). Schedule it with cron and copy the output off the server. Test a restore.
- **Updates:** `git pull` (or pull the new image), then `docker compose ... up -d --build`. Migrations run automatically at start.
- **Schema changes:** change a model, run `alembic revision --autogenerate -m "describe change"`, review the file, commit it. CI fails if you forget.
- **Secrets:** only in `.env` on the server. Rotate `SECRET_KEY` only when no errand or booking is in progress (it signs sessions and derives PINs).
- **Monitoring:** point an uptime checker at `/api/health`; watch container logs (`docker compose logs -f app worker`).
- **Scaling later:** the login throttle is in memory, so run one app container, or move it to Redis before running several.
