# portfolio-saas

Real-time portfolio tracker for the Iranian market (BRS gold/currency/crypto +
TSETMC stocks). Multi-user from day one: **prices are global, not per-user**, so
one fetch updates everyone's valuation and fetch cost is O(sources), not O(users).

This is the only project in the repository; `.github/workflows/` stays at the
repo root because GitHub requires it.

**Stack:** React (Vite, Tailwind, echarts) · Django REST · PostgreSQL/TimescaleDB
· Redis · Celery · Docker Compose. Pricing lives in
`backend/portfolio/live/extractor.py`, parity-checked against a frozen oracle
under `backend/tests/legacy_oracle/`. Unit/price policy and warehouse
safeguards: [`docs/REFERENCE.md`](docs/REFERENCE.md).

## Quick start (dev)

```bash
# from portfolio-saas/ — .env is gitignored; fill in your BRS + TSETMC keys
cp .env.example .env
docker compose up --build
```

- Frontend: http://localhost:5173 · API: http://localhost:8000/api/
- Demo users seeded on first boot (DEBUG only): **demopro@portfolio.local /
  demopro12345**, **demofree@portfolio.local / demofree12345**,
  **admin@portfolio.local / admin12345**.

### Without Docker

```bash
# backend (needs local Postgres + Redis)
cd backend && pip install -r requirements.txt -r requirements-dev.txt
export POSTGRES_HOST=localhost POSTGRES_USER=$USER POSTGRES_DB=postgres
export REDIS_URL=redis://localhost:6379/1 CELERY_BROKER_URL=redis://localhost:6379/2
python manage.py migrate && python manage.py seed_assets && python manage.py seed_demo
python manage.py runserver
celery -A config worker -l info &  celery -A config beat -l info &

# tests — local Postgres required (DISTINCT ON; sqlite cannot run them)
python -m pytest -q
ruff check .                 # correctness lint (undefined names, dead imports)

# frontend (proxies /api to :8000)
cd frontend && npm install && npm run dev
npm run lint                 # eslint; catches the missing import Vite will not
npx playwright test          # e2e, needs E2E_EMAIL / E2E_PASSWORD
```

Both linters run in CI and are correctness-only — no style rules. Their configs
(`backend/ruff.toml`, `frontend/eslint.config.js`) explain which rules are on
and, more usefully, which are deliberately off.

## Mobile app

iOS and Android wrap this same frontend with Capacitor (package id
`ir.parhambm.holdings`). Release builds call `https://portfolio.parhambm.ir`;
set `VITE_API_URL` at build time only to target a staging HTTPS server.

```bash
cd frontend && npm ci
npm run build:mobile     # Vite build + sync into ios/ and android/ — rerun after every frontend change
npm run ios              # opens Xcode: set the signing team, then build
npm run android          # opens Android Studio
```

- Mobile sign-in uses `/api/auth/mobile/*`: the refresh token lives in Keychain /
  Keystore secure storage, the access token only in memory.
- Offline, the app shows a read-only snapshot (totals, holdings, 30-day chart),
  encrypted and unlocked by device PIN/biometrics. Editing needs a connection.
- Signing keys, keystores and provisioning profiles never go in Git.
  - iOS: Xcode → Signing & Capabilities → your team, then Archive → TestFlight.
  - Android: make an upload key once
    (`keytool -genkeypair -keystore ~/holdings-upload.jks -keyalg RSA -keysize 2048 -validity 10000 -alias holdings`),
    then put `storeFile` (absolute path), `storePassword`, `keyAlias`, `keyPassword`
    in `frontend/android/keystore.properties` (gitignored; `app/build.gradle` reads it).
    `cd android && ./gradlew :app:bundleRelease` → upload
    `app/build/outputs/bundle/release/app-release.aab` to the Play internal track.
- `mobile.yml` builds the Android debug APK on every PR. It and `audit.yml` (pip-audit +
  npm audit) are separate workflows on purpose: `deploy.yml` waits on the whole CI run,
  so anything inside `ci.yml` gates production.

## Docs

Only living docs are kept; finished plans and dated audits live in git history.

| File | Read it when |
|---|---|
| [`ARCHITECTURE.md`](ARCHITECTURE.md) | you need the layering and where code belongs |
| [`docs/REFERENCE.md`](docs/REFERENCE.md) | touching prices/units, warehouse safeguards, latency, operator commands |
| [`docs/DESIGN.md`](docs/DESIGN.md) | building or restyling any page |
| [`docs/STORAGE-POLICY.md`](docs/STORAGE-POLICY.md) | changing anything that stores data |
| [`docs/QUOTA.md`](docs/QUOTA.md) | touching BrsApi calls or quota |
| [`docs/DATA-SOURCES.md`](docs/DATA-SOURCES.md) | adding or changing a price origin |
| [`docs/CODAL-DIRECT-MIGRATION.md`](docs/CODAL-DIRECT-MIGRATION.md) | working on Codal (plan in progress; delete once phase 2 ships) |

## Layout

```
portfolio-saas/
├── docker-compose.yml            # dev (Vite + gunicorn/uvicorn)
├── docker-compose.prod.yml       # prod (frontend joins vps-edge)
├── docs/REFERENCE.md             # price units, warehouse safeguards, data provenance
├── backend/
│   ├── config/                   # Django project: settings, urls, celery,
│   │                             #   health, api.py (JSON + error translation),
│   │                             #   observability.py (request id, Sentry, alerts)
│   ├── accounts/                 # User model + JWT auth
│   ├── portfolio/                # the user-portfolio domain:
│   │   ├── models.py             #   Asset, Account, Holding, Price, Snapshot, LedgerEntry
│   │   ├── services/             #   valuation, ledger, performance, returns,
│   │   │                         #   diagnostics, optimization
│   │   ├── live/                 #   price loop (fetcher, extractor, redis_client)
│   │   └── tasks.py              #   Celery heartbeat fetch_and_publish
│   ├── marketdata/               # market-history warehouse, a separate bounded
│   │   │                         # context: symbol-keyed, no user FKs
│   │   ├── models.py             #   history tables + Codal announcements
│   │   ├── fetchers.py           #   every BrsApi endpoint client
│   │   ├── endpoints.py          #   the endpoint registry they validate against
│   │   ├── ingest.py + tasks.py  #   payload->rows + the sync schedule
│   │   ├── archive.py + quota.py #   gap-driven backfill under a request budget
│   │   ├── calendars.py          #   which days a market was actually open
│   │   └── admin_api.py          #   staff-only /api/admin/* Ops console backend
│   └── tests/                    # thematic suites, one per bounded concern
└── frontend/src/                 # pages/ · components/ui.jsx + charts.jsx
                                  # api.js + useApi.js (the one fetch pattern)
```

Each app has **one** squashed schema migration (`0001_squashed`); marketdata adds
`0002_storage_tuning` for autovacuum triggers and the TimescaleDB tick hypertable.

## Why it scales

Gold, USD, KAMA etc. have one price for everyone. The fetcher makes a bounded set
of provider calls (BRS gold/crypto/commodity + TSETMC symbols/options/ETF NAV, in
parallel), writes one `Price` row per asset, and every user's valuation reflects
it on their next read.

- **Latest prices** come from a Postgres `DISTINCT ON` over an `(asset, fetched_at)`
  index, then cached in Redis (`prices:latest`).
- **Valuation** is pure arithmetic (holdings × latest prices), no per-user network calls.
- **Write rate is bounded** by schedule frequency: one net-worth `Snapshot` per
  user per fetch (`bulk_create`), independent of how often prices move.

## Price loop

Celery beat ticks `fetch_and_publish` → fetch → atomic write of `Price` +
per-user `Snapshot` rows → bust the `prices:latest` and returns caches. The task
enforces its own cadence from whether the TSE is open (`marketdata/market_state.py`),
so it runs far more often during a session than overnight. The frontend polls
`/api/valuation/` every 60s.

The task keeps the `fetch_and_publish` name for beat-schedule stability; it no
longer publishes (the SSE view and Redis fan-out were removed — nothing
subscribed). `manage.py fetch_prices` runs the same body manually. Staleness is
watched at `/api/health/prices/` (503 when the freshest price is older than 15
min); an on-VPS cron restarts Celery on failure.

Three Celery services: `live` (price loop and lightweight producers), `archive`
(warehouse backfill plus Codal extraction), and `beat`.

## Accounts

Every API request needs a JWT; tokenless requests get 401. There are no
subscription tiers — every endpoint is available to any authenticated user. An
"account" is a named portfolio group ("Main", "Brokerage", "Cash"); the Iranian
market has no Plaid equivalent, so v1 uses manual or imported holdings.
Password reset emails need SMTP (`EMAIL_HOST` and friends); without it the
request still returns 200 and the send is logged as failed.

## Phone sign-in

People can sign up and sign in with an Iranian mobile number and a one-time code,
beside email and password. It is **off by default** until an SMS account exists;
while it is off the sign-in page looks as before and the endpoints answer 404.

To turn it on:

1. Open an account at [Kavenegar](https://console.kavenegar.com/membership/signup),
   buy credit, and have the "advanced service" (`خدمات پیشرفته`) enabled. Code
   messages need it.
2. In the panel's verification section make a template with an English name and no
   spaces or `_`, for example `portfoliologin`. Its text must contain `%token`,
   for example `کد ورود پورتفولیو: %token`. Wait until it is approved.
3. Put these in `.env.production` on the server, with the real key and name:
   `PHONE_SIGN_IN_ENABLED=1`, `SMS_SENDER=kavenegar`, `KAVENEGAR_API_KEY=…`,
   `KAVENEGAR_TEMPLATE=…`.
4. Deploy, then sign in once with your own phone.

To try it on a laptop with Docker: `PHONE_SIGN_IN_ENABLED=1 docker compose up`.
Without Docker, also set `SMS_SENDER=pretend`, `ENVIRONMENT=dev` and
`DJANGO_DEBUG=1`: the environment counts as production unless told otherwise, and
there the pretend sender refuses to work. No SMS is sent; the code is appended to
`pretend-sms.txt` in the backend's temp folder (or `SMS_PRETEND_FILE`).

| Rule | Value |
|---|---|
| Code | 6 digits, 3 minutes, single use, 5 tries, only its hash is kept |
| New code for one number | after 60 seconds; at most 5 an hour and 10 a day |
| One internet address | 20 codes and 60 tries an hour |
| Whole site | 300 codes a day, which caps the bill |

Phone sign-up does not wait for the mail account: sign-up counts as open when either
email or a real SMS sender works, `REGISTRATION_OPEN` is 1 and the disk has room.

These limits are defaults in `backend/config/settings.py`. Production passes only the
four settings above, so changing a limit there means changing that file.

A member who joined by email and types their number on the sign-in page gets a new,
empty account; the page tells them to sign in with email first. Someone who already
did it can delete the empty account from its account menu, with a code. That frees
the number, and they can then add it to their email account.

A code is sent whether or not the number has an account, and only a right code
reveals which. The site-wide ceiling has a price: someone who burns through it
stops phone sign-in for everybody until the next day; email still works.

What a member without an email address can do:

- **Lost password:** there is none. A new code is the way back in.
- **Lost phone:** only the operator can help, by changing the number in Django admin
  after checking who is asking. A member with an email signs in with it, and can
  replace or remove the number from the account menu.
- **Delete the account:** a fresh code to the number stands in for the password.
- **Export:** the file carries the number and leaves the email blank.
- **Sign out everywhere:** works as for everyone else.

Turning the feature off again locks these members out until it is back on. In the
database they hold a random `…@phone.invalid` address, which is never shown or mailed.

To reuse it in another app copy `accounts/phone.py` and `accounts/sms.py`: the first
needs only Django's cache and settings, the second one HTTP call.

## Example portfolio

A visitor can look around a made-up portfolio without signing up. It is **off by
default**, because the right to show the market feed to people without an account
is not confirmed: the holdings are invented, but their prices are the real feed.

To turn it on:

1. Add `DEMO_ENABLED: ${DEMO_ENABLED:-0}` beside `REGISTRATION_OPEN` in
   `docker-compose.prod.yml`. Production passes only the settings listed there.
2. Put `DEMO_ENABLED=1` in `.env.production` and deploy.
3. Build the portfolio once: `python manage.py seed_showcase --public-demo`.
   Add `--reset` to rebuild it later.

The public page then shows a button for it. To turn it off, set `DEMO_ENABLED=0`
and deploy; demo sessions already open stop at their next request.

There is no password. `backend/accounts/demo.py` lists the reads a visitor may
make, and the server refuses everything else. All visitors share one member's
request limit (`USER_THROTTLE`), so a busy demo slows itself and not members.

## API summary

Every path needs a JWT unless marked `–`. The `/api/market/*` read surface was
removed; the warehouse is now read only through the analytics and optimization
services.

| Method | Path | Auth | Notes |
|---|---|---|---|
| POST | `/api/auth/register/` · `/api/auth/login/` | – | create account / JWT pair |
| POST | `/api/auth/password-reset/` · `/confirm/` | – | email a reset link / set the new password |
| POST | `/api/auth/phone/code/` · `/phone/sign-in/` | – | send a code / spend it: signs in, or up (404 while it is off) |
| POST/DELETE | `/api/auth/phone/link/code/` · `/phone/link/` | JWT | add or remove a number, with the password |
| POST | `/api/auth/phone/delete-code/` | JWT | the code that deletes an account without a password |
| POST | `/api/token/refresh/` | refresh | new access token |
| POST | `/api/auth/demo/` | – | read-only token for the example portfolio (404 while it is off) |
| GET | `/api/auth/me/` | JWT | current user |
| GET | `/api/explore/candles/<symbol>/` | JWT | open/high/low/close for a share, fund, currency, gold or crypto symbol. `step`: `day`, `week` (Saturday to Friday), `month` (Jalali), or `5m`, `15m`, `60m` for one `day` whose trades are stored. `series`: `unadjusted` or `adjusted` (daily rows of shares only; held back, with `held_back` saying so, while `ADJUSTED_CANDLE_REBASE` is off). `days`: 90, 365, 1825, 3650, `all`. Worked out on request, never stored |
| GET | `/api/assets/` | JWT | asset catalog |
| GET/POST | `/api/accounts/` | JWT | list / create accounts |
| GET/PATCH/DELETE | `/api/accounts/<id>/` | JWT | account detail |
| GET/POST | `/api/accounts/<id>/holdings/` | JWT | list / add holding |
| GET/PATCH/DELETE | `/api/accounts/<id>/holdings/<id>/` | JWT | edit / remove holding |
| GET/POST | `/api/accounts/<id>/ledger/` | JWT | ledger entries |
| POST | `/api/accounts/<id>/ledger/<id>/reverse/` | JWT | append-only reversal |
| POST | `/api/accounts/<id>/trades/` | JWT | buy / sell |
| GET | `/api/accounts/<id>/performance/?basis=` | JWT | TWR / XIRR / cost basis |
| GET | `/api/valuation/` | JWT | live net worth across accounts |
| GET | `/api/valuation/changes/` | JWT | change and Toman effect of every holding over the last session, 30, 90 and 365 days, with 28 trend points, the causes of each total and the held companies' filings of the week; `?account=` |
| GET | `/api/snapshots/?days=` | JWT | net-worth history (for charts) |
| GET/POST | `/api/alerts/` | JWT | list / set a price or filing alert |
| PATCH/DELETE | `/api/alerts/<id>/` | JWT | pause or resume / delete an alert |
| GET | `/api/alerts/options/` | JWT | assets and companies an alert can be set on |
| GET/POST | `/api/alerts/messages/` · `/messages/read/` · `/unread/` | JWT | messages alerts left / mark read / count |
| GET | `/api/insights/` | JWT | concentration / gold band / net-worth trend |
| GET | `/api/analytics/` | JWT | risk diagnostics + correlation |
| GET | `/api/optimization/my-optimal/` · `/frontier/` · `/best-overall/` | JWT | optimizer surfaces |
| GET/POST | `/api/admin/*` | staff | Ops console (overview, workflows, archive states, asset evidence) |
| POST | `/api/perf/usage/` | – | one anonymous visit, example or week-two event; daily totals only |
| GET | `/api/health/` · `/api/health/ready/` · `/api/health/prices/` | – | liveness / readiness / feed staleness |

## Production

Portfolio keeps its own private database, Redis, backend, frontend and Celery
workers. Only its frontend joins the existing `vps-edge` Docker network. TLS
termination is a VPS-wide reverse proxy at `/opt/apps/vps-edge` and is not
shipped from this repository.

```bash
cp .env.production.example .env.production
chmod 600 .env.production

# The reverse proxy must already be running (docker network vps-edge).
scripts/deploy.sh
docker compose -f docker-compose.prod.yml exec backend python manage.py seed_assets
curl https://portfolio.example.com/api/health/            # -> ok
```

**When to merge.** Every merge to `main` deploys within about 20 minutes. The site
stays up: the new backend and frontend start beside the old ones and take over once
they answer. Two things still pause:

- **Live prices**, for about a minute in every release, while the workers restart.
- **The whole app**, for about a minute, when a release carries a migration or changes
  the database, cache or queue container. The page still opens but its data does not
  load. The run's page on GitHub says "This release pauses the site" and why.

So merge off-hours: Thursday or Friday, or after 12:30 Tehran time on a market day. A
rollback (`deploy.yml`, manual run with the previous SHA) may run at any time.
`.github/workflows/release-test.yml` runs real releases on a throwaway machine and
fails if pretend visitors notice an ordinary one.

**Error reports (Sentry).** Off unless configured. The backend reads `SENTRY_DSN`
from `.env.production`; the browser bundle gets its DSN at build time from the
repository variable `VITE_SENTRY_DSN`. Both send the member's numeric id only,
never an email or IP (`send_default_pii` stays off).

**MinIO image.** MinIO stores the Codal files. Its publisher withdrew the image that
both compose files name, so Docker Hub and quay.io refuse it (checked 2026-12-23).
We keep the same bytes, for 64-bit Intel/AMD servers, in two places:

- **GHCR, private:** `ghcr.io/parhambeik/portfolio-minio`. `scripts/deploy.sh` restores
  from it only when the server has no MinIO image. A new server needs
  `docker login ghcr.io` first, with a ParhamBeik token that has `read:packages`.
- **The USB drive:** `scripts/pull_vps_archive_to_usb.sh` saves it once, under
  `vps-archive/images/`. Use this when GHCR cannot be reached: copy the file to the
  server and run `docker load -i minio-RELEASE.2024-10-13T13-34-11Z-amd64.tar`.

A new development machine can use either copy; pulled from GHCR, it must be tagged with
the name in `docker-compose.yml`. This version gets no more security fixes, so never
publish its port. Moving to a maintained fork means comparing every file's checksum first.

The storage baseline keeps the live PostgreSQL and MinIO data on the VPS. A nightly encrypted dump stays on the same disk; the second copy goes to an external USB drive by hand. Both that and the restore steps are in [`docs/BACKUP-RUNBOOK.md`](docs/BACKUP-RUNBOOK.md).
