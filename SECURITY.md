# Security

What protects VocalPreset, how to check it, and what's still needed before it goes live.
Built against the **OWASP API Security Top 10 (2023)**, the OWASP FastAPI, Authentication, Session Management and
Password Storage cheat sheets.

## Status

- **Local only.** It runs on `127.0.0.1:8092` behind no proxy and has not been deployed.
- **Tests:** `.venv/bin/python -m pytest -q tests` runs 75 tests. 40 of them are security tests in `tests/test_api_security.py`.
- **Rollback point:** the git tag `pre-hardening-20261121-015156`, plus a tarball on Google Drive (see [Rollback](#rollback)).

## Accounts and roles

| | Guest (no account) | User | Admin |
|---|---|---|---|
| Upload a vocal, see the analysis, pick a sound | yes, 6 uploads per hour per IP | yes | yes |
| **Fix** (the processing step) | asked to sign up | 1 free once the email is confirmed, then 1 credit per new take | free |
| Re-mix or export a take already paid for | n/a | free | free |
| `/admin` panel and `/api/v1/admin/*` | no | no | yes |

- **Sign-in methods:** email and password, or Google. Google turns on when `VP_GOOGLE_*` is set.
- **Guest uploads move into the account** when the guest signs up or logs in.
- **The first admin comes from the server shell**, never over HTTP:
  ```
  .venv/bin/python -m server.cli create-admin you@example.com
  ```

## Controls, mapped to the OWASP API Top 10

### API1 Broken object-level authorization
- Every take query goes through `deps.owner_filter`. A take belongs to one user, or to one guest cookie.
- Someone else's take answers **404**, the same as a missing take, so IDs can't be probed.
- Take IDs carry 128 random bits.
- Downloads (`/api/v1/files/*`) check the owner too, even when someone has the URL.

### API2 Broken authentication
- **Password hashing:** Argon2id with 46 MiB, t=2, p=1, above the OWASP floor. Hashes upgrade automatically on login.
- **Password rules (NIST 800-63B style):**
  - 10 to 128 characters.
  - No common passwords and no passwords containing the email's name.
  - No forced symbol mix.
- **Brute force:**
  - Per-IP throttle: 20 logins per 15 minutes.
  - A per-account ceiling across all IPs.
  - The account locks after 5 wrong passwords. Each further lock doubles, up to 24 hours, and the owner gets an email.
- **No account enumeration:**
  - Login fails with one generic message.
  - An unknown email is checked against a dummy hash, so it takes the same time as a wrong password.
  - Sign-up and forgot-password give the same answer whether or not the email exists.
- **Email verification** is required before the free mix, so new accounts can't farm free mixes. Google accounts are already verified.
- **Reset links:** single use, valid for 1 hour, stored hashed. A reset revokes every session.

### Sessions
- The session token is random, and the database keeps only its SHA-256, so a database leak can't log anyone in.
- **Cookie flags:**
  - HttpOnly and SameSite=Lax.
  - With HTTPS: `Secure` and the `__Host-` prefix.
- **Lifetime:** 14 days absolute, 72 hours idle.
- **Rotation:** a new token on every login (no session fixation).
- **Revocation:**
  - Logging out revokes the session server-side.
  - Changing the password, or an admin disabling the account, revokes every session.

### CSRF
- Every write must carry a double-submit token: the `X-CSRF-Token` header must match the `csrf` cookie.
- When the browser sends an `Origin` header, it must be our own.
- No CORS is allowed at all.
- The Razorpay webhook is exempt; it is checked by HMAC signature instead.

### API3 Object property-level authorization
- Request bodies are Pydantic models with `extra="forbid"`, so a client can't slip in fields like `charged` or `role`.
- Responses drop server-only fields: file paths, the guest owner and the internal timestamps.

### API4 Unrestricted resource consumption
- **Request size:** the body is capped by Content-Length before it's read, and the cap is enforced again while streaming.
- **Global rate limit:** 600 requests per minute per IP.
- **Per-route limits:** uploads, key detection, fix, mix, sign-up and password reset each have their own.
- **CPU-heavy renders:**
  - Run in a bounded pool (`VP_MAX_CONCURRENT_JOBS`, default 2) with a capped queue (`VP_MAX_QUEUED_JOBS`, default 20).
  - When the queue is full, the API returns `503 Retry-After` and nobody is charged.
- **Per-account limits:** one mix at a time per user, and one upload analysing at a time per guest.
- **Anonymous guests never trigger the minutes-long AI restoration.**
- **Uploads expire and are deleted:** guest uploads after 24 hours, account uploads after 7 days. Files with no take are deleted after an hour.

### API5 Broken function-level authorization
- `/admin` routes check the admin role server-side on every call.
- Admins can't demote or disable themselves.
- Every admin action is audited.

### API6 Sensitive business flows
- **Charging:** the user row is locked (`SELECT … FOR UPDATE`), so double-clicks can't use one credit twice.
- **Refunds:** a failed render refunds automatically.
- **Payments:**
  - The client only ever sends a plan ID. The price comes from the database, in paise, never as a float.
  - Credits are granted only after a valid Razorpay HMAC signature.
  - Granting is idempotent per payment, so replays credit nothing.
  - One user can't claim another user's order.

### API7 SSRF
- The only outbound calls go to fixed URLs: Google, Razorpay and the local key service.
- ffmpeg decoding refuses playlists, concat lists and network protocols (your friend's hardening, kept; tests in `tests/test_security.py`).

### API8 Security misconfiguration
- **Security headers on every response:**
  - A strict CSP (`default-src 'self'`, `frame-ancestors 'none'`, `object-src 'none'`).
  - `nosniff`, `X-Frame-Options DENY`, `Referrer-Policy` and `Permissions-Policy`.
  - HSTS when served over HTTPS.
  - `no-store` on API responses.
- `TrustedHostMiddleware` refuses unknown `Host` headers.
- `/api/docs` and the OpenAPI schema are off in production.
- **Errors:** 500s return a generic message and are logged with a request ID. Validation errors are short and never include stack traces or paths.
- The server binds to `127.0.0.1` only.

### API9 Inventory
- Everything lives under `/api/v1`. Anything else under `/api` returns a JSON 404.
- `/api/v1/health` is liveness; `/api/v1/ready` checks the database and Redis.

### API10 Unsafe consumption of other APIs
- Google ID tokens are verified (issuer, audience, nonce and expiry via Google's JWKS), with PKCE and a signed state cookie.
- Razorpay webhooks are checked by HMAC.

## Database security

- **Its own database** (`vocalpreset`) in its own schema (`vp`). PUBLIC access is revoked, and it is separate from every other database on the server.
- **Two roles:**
  - `vocalpreset_owner` owns the schema and only runs migrations (Alembic).
  - `vocalpreset_app` is what the app uses. It can only read and write rows: it can't create, alter, drop or truncate tables, and it can't touch `public`.
  - The app role has a 15-second statement timeout and a 30-second idle-transaction timeout.
- **Append-only history:** the app role has no UPDATE or DELETE on `credit_ledger` and `audit_log` (migration 0002).
- **Queries:** parameterized through SQLAlchemy only, never built as strings.
- **Secrets:** only in `.env` (mode 600, git-ignored). `.env.example` has no real values.
- **Audit log:** logins, failures, lockouts, resets, sign-ups, charges, payments and admin actions. It never stores passwords or tokens, and emails are masked.

## Before going live (not done yet)

- [ ] **HTTPS reverse proxy** (Caddy or nginx) in front of `127.0.0.1:8092`. Set:
  - `VP_ENV=production`
  - `VP_PUBLIC_URL=https://your.domain`
  - `VP_ALLOWED_HOSTS=["your.domain"]`
  - `VP_TRUST_PROXY=true`

  The app refuses to start in production without HTTPS.
- [ ] **Its own Postgres server**, or a managed one, with TLS (`?sslmode=require`), daily backups and point-in-time recovery. Locally it shares Postgres with Colonel: the app role can *connect* to other databases there (0 readable tables, verified) because their PUBLIC connect wasn't revoked.
- [ ] **Redis password:** `redis://:password@host:6379/0` and bound to a private network.
- [ ] **Fresh secrets for production:** `VP_SECRET_KEY`, both database passwords and a new Redis password. Never reuse local ones.
- [ ] **SMTP** (`VP_SMTP_URL`). Without it, verification emails stay in `out/mail/` and no real user can confirm.
- [ ] **Razorpay live keys and webhook** (`payment.captured`, `order.paid` pointing to `/api/v1/billing/webhook`). Test with test keys first.
- [ ] **Google OAuth client**, with the redirect URI `https://your.domain/api/v1/auth/google/callback`.
- [ ] **Real prices** in Admin → Plans. The current ₹49 / ₹199 / ₹499 are placeholders.
- [ ] **Legal pages:** privacy policy, terms and refund policy (needed for Razorpay KYC and the DPDP Act 2023), plus a way to delete an account.
- [ ] **Monitoring:** uptime checks on `/api/v1/ready`, plus log shipping and alerts on 5xx and `account_locked` spikes.
- [ ] **Run the server as a non-root user** (systemd or Docker), with the data folder at mode `0700`.

## Rollback

```
cd ~/VocalPreset
git checkout main                    # friend's code before hardening (branch production-hardening has this work)
# or exactly the pre-hardening state:
git checkout pre-hardening-20261121-015156
```

- **Full copy:** Google Drive, `My Drive/Mac-Backups-2026-10-24/VocalPreset/VocalPreset-pre-hardening-20261121-015156.tar.gz`. It contains the code, the git history and the exact Python package list (`.venv`, `models/`, `node_modules` and `out/` are excluded because they can be reinstalled).
- **Database:** `vocalpreset` and `vocalpreset_test` are new and the old code doesn't use them. To remove them:
  ```
  dropdb vocalpreset; dropdb vocalpreset_test; dropuser vocalpreset_app; dropuser vocalpreset_owner
  ```
