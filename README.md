# Lumoney — 路明理财

Your Money, Intelligently Managed.

Lumoney is a local-first finance application with a DeepSeek Expense Vision Agent. Phase 3 supports multi-document receipt, invoice and bank/card statement extraction from JPG/JPEG/PNG/WEBP images and multi-page PDFs. Every transaction requires manual review before it can enter the ledger.

## Existing AI service

The Expense Vision Agent uses DeepSeek `deepseek-flash`. The API key is read only from the server environment. TLS certificate verification is always enabled (certifi first, system trust store fallback). Documents are sent only after a signed-in user chooses AI recognition; uploads are processed in memory and are not persisted by the application.

## Phase 2: database and accounts

Phase 2 adds SQLAlchemy persistence, Alembic migrations, Argon2id password hashing, opaque server-side sessions, CSRF checks, and per-user data isolation.

- SQLite is the local development default.
- PostgreSQL is required for production using `postgresql+psycopg://`.
- Production startup fails closed unless PostgreSQL, a strong `SESSION_SECRET`, `DATA_ENCRYPTION_KEY`, HTTPS trusted origins, Secure cookies, and an HTTPS public URL plus SMTP mail delivery are configured.
- Production schema changes must be applied with Alembic; the app never auto-creates production tables.
- Session tokens are random; only HMAC digests are stored. Cookies are HttpOnly and SameSite=Lax, and Secure in production.
- Authenticated state-changing requests require a CSRF header and same-origin validation.
- Authentication endpoints have a basic per-process rate limiter. Production should add a shared edge rate limiter.

### Local setup

Python 3.9+ is required.

```sh
python3 -m pip install -r requirements.txt
cp .env.example .env
# Edit .env and set AI_API_KEY and a long random SESSION_SECRET; .env is loaded automatically.
python3 -m alembic upgrade head
python3 server.py
```

The development server can create missing SQLite tables and encrypt legacy local rows automatically. For a fresh local environment, applying the Alembic migration first is recommended. If no `DATA_ENCRYPTION_KEY` is supplied in development, a random local key is created at `data/.data_encryption_key` and excluded from Git.

### Authentication and account API

- `POST /api/auth/register` — create an unverified account and send a verification email when SMTP is configured; it does not create a session.
- `POST /api/auth/login` — sign in.
- `GET /api/auth/session` — current account and CSRF token.
- `POST /api/auth/logout` — revoke the current session.
- `POST /api/auth/verification/request` — public resend endpoint; accepts an email address and returns a generic response to prevent account enumeration.
- `GET /api/auth/verify?token=...` — consume a one-time email verification link.
- `POST /api/auth/password-reset/request` — request a password reset (generic response avoids account enumeration).
- `POST /api/auth/password-reset/complete` — consume a one-time reset token and revoke existing sessions.
- `GET /api/transactions` — list only the authenticated user's records.
- `POST /api/transactions/import-local` — idempotently import browser records.
- `POST /api/transactions/sync` — upsert the authenticated user's local records.
- `DELETE /api/transactions/{id}` — delete only a record owned by the authenticated user.
- `GET/POST /api/settings` — read or update the authenticated user's settings.

Legacy browser records are retained until a signed-in user imports them. Import is idempotent by account and record ID; the application does not silently delete browser records. The initial account sync imports local records and then loads that account's database records.

### Email and external services

Email verification and password-reset flows are implemented through an optional SMTP STARTTLS provider. Configure an HTTPS `PUBLIC_APP_URL`, `SMTP_HOST`, `SMTP_PORT`, `SMTP_FROM`, and provider credentials (`SMTP_USERNAME` / `SMTP_PASSWORD`) to enable delivery. The local `.env.example` uses a localhost URL and intentionally does not enable real email delivery until you set a real HTTPS callback URL. Without those settings, development accounts are explicitly marked unverified and the app does not pretend an email was sent. Production requires SMTP configuration and blocks unverified users from financial data. Verification links expire after 24 hours; password-reset links expire after 30 minutes and are single-use.

Stripe, exchange rates, and AI scan quotas are not part of Phase 2.

## Phase 3: document ingestion and extraction

- Upload up to 10 documents per request, with a 12 MB per-file limit and 32 MB combined raw-file limit.
- Supported formats: genuine JPEG, PNG, WEBP, GIF and PDF. PDFs are rendered page-by-page in memory with PyMuPDF; encrypted PDFs are rejected and PDFs are limited to 8 pages.
- The model is prompted to identify document type and language automatically, including mixed-language documents, and to extract individual completed transactions from every page.
- The extraction schema is validated server-side. Currency is assigned from the user's region setting, never inferred by the model.
- Duplicate candidates are flagged for review, never silently removed. Recurring purchases with identical merchant/date/amount can therefore be flagged as possible duplicates.
- `/api/extract` requires an authenticated session and CSRF validation, and is rate-limited per user and IP. The legacy single-image request shape remains accepted for authenticated clients.
- Extraction returns `saved: false`; no transaction is written to the database until the user confirms it through the existing review flow.
- Original uploads are not written to disk or retained after the request. Images/PDF pages are transmitted to the configured DeepSeek endpoint for processing.
- PDF processing requires `PyMuPDF` from `requirements.txt`. Run `python3 -m pip install -r requirements.txt` after updating the project.

## Tests

```sh
python3 -m unittest discover -s tests -v
python3 -m py_compile server.py database.py auth_security.py auth_service.py
```

The existing AI tests do not require a real DeepSeek key and do not call the external API.


## Phase 4: global currency and reference-rate conversion

- The account setting currency is the preferred display currency; region remains independent and determines the default currency assigned to newly scanned documents.
- Original transaction amounts and ISO currency codes remain unchanged in local storage and the database. Converted values are computed on demand and never written into the ledger.
- Frankfurter v2 provides blended institutional reference rates without an API key. The service uses a bounded in-process cache (6 hours for latest rates, 30 days for historical dates), validates provider payloads, and verifies TLS certificates.
- Monthly dashboard totals convert confirmed transactions using the historical reference rate closest to each transaction date. The UI shows the provider and whether all transactions were converted. Missing rates are excluded and surfaced as unavailable; no guessed rates or silent original-currency sums are used.
- GET /api/currency/currencies returns the provider-supported ISO currency catalogue. POST /api/currency/convert is a read-only conversion endpoint (maximum 5,000 records and 45 calendar days per request). GET /api/currency/rates?base=CAD&quote=USD&date=YYYY-MM-DD returns a reference rate and observation date.
- Rates are indicative reference rates, not card-network, bank, cash-exchange, or guaranteed execution prices. Provider outages and unsupported currency pairs are reported rather than hidden.


## Phase 5: real analytics, budgets, reports, and manual entry

- Analytics now derives monthly cash flow, category totals, savings rate, and merchant rankings from confirmed ledger records. The period selector supports the most recent 6 or 12 months; currency conversions are loaded in month-sized batches for the most recent 12 months.
- Refunds reduce net spending; income is counted separately; transfers are excluded from income and expense totals. Unavailable currency conversions are excluded rather than guessed.
- Budgets can be created per category in the preferred display currency, show actual monthly category spending and remaining/over-limit amounts, and convert the saved budget cap when the preferred display currency changes. Signed-in budgets are synced through account settings and encrypted at rest; guest-mode budgets remain in browser local storage.
- Reports use actual confirmed records for the current month and include CSV export with original transaction amounts/currencies and browser Print / Save as PDF.
- The Transactions page Add transaction button opens a two-choice dialog: Manually enter or AI identify. Manual entry supports expense, income, refund, and transfer, an original currency selector, date, category, description, and merchant. It uses the same duplicate warning and ledger/cloud-sync path as reviewed AI transactions.
- Manual entries are saved immediately as confirmed records. AI identification continues to require the existing sign-in, upload, review, and confirmation workflow.


## Phase 6 — Tax center

- Sales-tax calculator supports tax-inclusive extraction and tax-exclusive addition, multiple named tax components, and editable regional profiles.
- Canadian presets are provided for provinces and territories; the initial profile is British Columbia (GST 5% + PST 7%). Rates can be edited to match the transaction, date, and taxable supply.
- Manual transaction review accepts optional sales-tax details. The ledger stores the tax breakdown and total paid, and the account API validates the calculation before syncing.
- Tax details survive account sync and are included in CSV/JSON exports. The Tax Center summarizes recorded tax for the current month.
- Income-tax planner estimates annual tax and a monthly reserve using user-entered annual income, deductions, and an effective tax rate. It deliberately does not pretend to calculate statutory brackets or a filing liability.
- Tax profiles sync with signed-in account settings; guest profiles remain in browser storage.
- SQLite development startup adds the new tax columns without deleting existing records. Production uses Alembic revision 0002_transaction_tax.
- Important: tax presets are planning defaults, not authoritative tax determinations. Taxability, place-of-supply, exemptions, credits, thresholds, and tax rates can vary by date and transaction. Income-tax output is a simplified estimate, not tax, legal, or accounting advice.

### Automatic local sales-tax defaults

- First-time region suggestions use the browser's time-zone setting (no GPS permission or exact location collection). Canadian time zones suggest a province/territory; the user can confirm or change it in Settings.
- Canadian province/territory defaults load automatically in Tax Center and the transaction review form: GST/HST plus PST/QST where applicable. The current rate table follows the CRA's published GST/HST and provincial-rate table (including Nova Scotia's 14% HST effective April 1, 2025).
- Manual expense entry and AI receipt review default to calculating the saved local tax profile; users can turn it off for exempt/zero-rated purchases. Existing transaction tax components are retained when reviewed or edited.
- Automatic standard VAT/GST presets are available for a broad list of countries; Canadian provinces/territories and US states have additional presets. US local rates use population-weighted averages, not exact city or ZIP-level quotes. Countries with multi-rate or regional tax systems require manual verification.
- Location is a tax-default suggestion, not a legal place-of-supply determination. Cross-border, online, exempt, zero-rated, vehicle, accommodation and other special supplies may use different rules.


### Global sales-tax presets (2026 reference)

Lumoney includes standard VAT/GST presets for a broad set of countries using the OECD Consumption Tax Trends 2026 standard-rate table. These are defaults for ordinary taxable supplies, not a determination of taxability. The US includes all states and DC with state rates plus population-weighted average local rates from Tax Foundation's July 2026 table; these are explicitly estimates and must not be represented as an exact city or ZIP-code quote. Select a home country and, for the US, a state and optional city note in Settings. Tax Center components remain editable for city/district adjustments. Some countries have multiple standard rates or regional systems (including China, India and Brazil); their preset is a simplified estimate and requires manual verification. Source references: [OECD Consumption Tax Trends 2026](https://www.oecd.org/en/publications/consumption-tax-trends-2026_1597a636-en/full-report/countries-with-vat_17ca6d22.html) and [Tax Foundation US State and Local Sales Tax Rates, Midyear 2026](https://taxfoundation.org/data/all/state/2026-sales-tax-rates-midyear/).


## Account security and encrypted financial data

- Account identity is the normalized email address plus a password. Passwords are stored only as Argon2id hashes; passwords are never reversibly encrypted or committed to source control.
- Email verification is mandatory in every environment before login and before any financial API is accessible. Verification links are single-use and expire after 24 hours. Password-reset links are single-use, expire after 30 minutes, and revoke all active sessions. SMTP delivery must be configured; resend responses do not disclose whether an email is registered.
- Server-side transaction details (description, merchant, amount, currency, transaction date, category, tax amount/details and status) and tax profiles are encrypted at rest using AES-256-GCM with per-record associated data. Plaintext legacy columns are scrubbed after migration. Authenticated transaction caches are removed from browser local storage after account sync; while signed in, records are held in memory and synced to the encrypted server store. Guest-mode records and guest-only budgets still use browser local storage, which is not encrypted by this server-side key. Authentication identifiers and opaque transaction IDs remain available for account isolation and idempotency.
- Development creates `data/.data_encryption_key` with owner-only file permissions if `DATA_ENCRYPTION_KEY` is not supplied. This file is ignored by Git. Back it up securely; losing it makes encrypted records unrecoverable. Production must set `DATA_ENCRYPTION_KEY` to a URL-safe base64 encoding of 32 cryptographically random bytes. Never commit the key.
- For GitHub deployment, add `DATA_ENCRYPTION_KEY`, `SESSION_SECRET`, `DATABASE_URL`, `APP_ORIGINS`, `PUBLIC_APP_URL`, `SMTP_HOST`, `SMTP_PORT`, `SMTP_USERNAME`, `SMTP_PASSWORD`, and `SMTP_FROM` as GitHub Actions / deployment environment secrets. Inject them into the runtime environment; do not write secrets into workflow YAML or `.env.example`. `SMTP_STARTTLS=true` is required. `PUBLIC_APP_URL` and allowed origins must use HTTPS in production.
- Production schema upgrade: `alembic upgrade head` with `DATA_ENCRYPTION_KEY` set before deploying the new application. The `0003_encrypt_financial_data` migration encrypts existing rows before scrubbing plaintext. Back up the database and key together before migration. Never rotate or replace the key without a planned re-encryption migration.
