# LedgerCore

**A simulated payment-processing backend built around a double-entry accounting ledger.**

LedgerCore is a Django REST Framework application for managing INR-denominated wallets and processing deposits, withdrawals, peer-to-peer transfers, and payment reversals. Its main engineering focus is not simply exposing payment endpoints, but preserving financial consistency when operations fail, are retried, or execute concurrently.

> **Scope:** LedgerCore is an educational, simulated payment system. Deposits and withdrawals are represented using an internal settlement-clearing ledger account. The application does not connect to banks, UPI, card networks, or external payment processors, and it does not move real money.

## Contents

- [Core capabilities](#core-capabilities)
- [Architecture](#architecture)
- [Accounting model](#accounting-model)
- [Payment flows](#payment-flows)
- [Reliability and engineering decisions](#reliability-and-engineering-decisions)
- [API](#api)
- [Technology stack](#technology-stack)
- [Local setup](#local-setup)
- [Running tests](#running-tests)
- [Ledger reconciliation](#ledger-reconciliation)
- [Project structure](#project-structure)
- [Current scope and limitations](#current-scope-and-limitations)

## Core capabilities

- Email-based user accounts and JWT authentication.
- One wallet per user, associated with a dedicated customer ledger account.
- Simulated deposits, customer withdrawals, and wallet-to-wallet transfers.
- Double-entry journal posting with debit/credit balancing checks.
- Ledger-derived wallet balances; no separately maintained wallet-balance column.
- Request idempotency using client-supplied keys and canonical request hashes.
- PostgreSQL row-level locking to protect balance checks and payment operations from concurrent spending.
- Staff-authorised payment reversals recorded as compensating journal transactions.
- Paginated, user-scoped transaction history.
- A reconciliation service and Django management command for checking ledger consistency.
- Integration and concurrency tests, with GitHub Actions CI running against PostgreSQL.

## Architecture

LedgerCore is a **modular monolith**: one Django application with separate modules for users, wallets, payments, and the ledger. The modules have distinct responsibilities, while payment services coordinate the database operations that must succeed or fail together.

```mermaid
flowchart TD
    Client[API client]
    API[DRF views and serializers]
    PaymentService[Payment services]
    WalletService[Wallet services]
    LedgerService[Ledger posting and balance services]
    DB[(PostgreSQL)]

    Client --> API
    API --> PaymentService
    API --> WalletService
    PaymentService --> WalletService
    PaymentService --> LedgerService
    LedgerService --> DB
    WalletService --> DB
    PaymentService --> DB
```

### Main modules

| Module | Responsibility |
|---|---|
| `apps.users` | Custom user model and authentication identity. |
| `apps.wallets` | Wallet ownership, status, provisioning, and balance access. |
| `apps.payments` | Payment records, idempotency records, payment workflows, API serializers, views, and routes. |
| `apps.ledger` | Ledger accounts, journal transactions, journal entries, posting, account-balance calculation, and reconciliation. |
| `config` | Django settings, root URL configuration, and application entry points. |

The API layer handles HTTP concerns: authentication, permissions, input validation, and response serialization. Business operations live in service functions so they can be reused outside HTTP requests and tested independently of the views.

## Accounting model

The ledger is the financial source of truth. A wallet points to a customer ledger account; the wallet's balance is calculated from that account's posted journal entries instead of being maintained as a mutable balance field on the wallet.

### Main records

- **LedgerAccount** — identifies an accounting account, its type, currency, status, and whether it is a system account.
- **Payment** — represents the business operation: transfer, deposit, or withdrawal, together with its amount, participants, status, and audit information.
- **JournalTransaction** — groups the accounting entries for a payment. Original and reversal journals are represented separately.
- **JournalEntry** — records a debit or credit against a ledger account for a positive amount.
- **Wallet** — links a user to their customer liability ledger account.
- **IdempotencyRecord** — associates an initiating user and idempotency key with a request hash and the resulting payment.

### Double-entry invariant

Every **posted** journal transaction must balance:

\[
\sum \text{Debits} = \sum \text{Credits}
\]

A journal is not considered successfully posted merely because a payment record exists. The journal-posting service validates the entries and updates the journal and payment state as part of the same database transaction.

LedgerCore uses the normal-balance convention below:

| Account type | Normal balance | Balance calculation |
|---|---|---|
| Asset | Debit | Debits − Credits |
| Expense | Debit | Debits − Credits |
| Liability | Credit | Credits − Debits |
| Equity | Credit | Credits − Debits |
| Income | Credit | Credits − Debits |

Customer wallet accounts are **liabilities** in this model. A credit increases the amount owed to the wallet holder; a debit decreases it.

### Example: wallet transfer of ₹500

| Account | Debit | Credit |
|---|---:|---:|
| Alice's wallet liability | ₹500 | — |
| Bob's wallet liability | — | ₹500 |
| **Total** | **₹500** | **₹500** |

The two entries represent one movement of value. They are not independent balance updates.

## Payment flows

All amounts are represented using decimal values (`DecimalField` in Django / numeric storage in PostgreSQL), not binary floating-point arithmetic. The initial implementation supports INR.

### 1. Transfer

1. Validate the amount and reject self-transfers.
2. Lock the source and destination wallets in a deterministic primary-key order.
3. Verify the initiating user owns the source wallet and that both wallets and their ledger accounts are active and compatible.
4. Check the source wallet's ledger-derived balance.
5. Create a pending payment and post the matching journal entries in the same atomic operation.
6. Mark the payment completed only after journal posting succeeds.

The sender's liability account is debited and the recipient's liability account is credited.

### 2. Deposit

Deposits are **simulated and staff-initiated**. The service validates the staff user, destination wallet, customer ledger account, and system settlement-clearing account.

| Account | Debit | Credit |
|---|---:|---:|
| Settlement-clearing asset | Amount | — |
| Customer wallet liability | — | Amount |

This records the internal accounting representation of a deposit; it is not evidence of an external bank transfer.

### 3. Withdrawal

A customer can withdraw only from their own active wallet. The service checks both the customer's available wallet balance and the settlement-clearing account before posting:

| Account | Debit | Credit |
|---|---:|---:|
| Customer wallet liability | Amount | — |
| Settlement-clearing asset | — | Amount |

### 4. Reversal

A completed payment is not undone by editing or deleting its original journal entries. An authorised staff member requests a reversal with a reason. LedgerCore creates a new reversal journal linked to the original journal, with every debit changed to a credit and every credit changed to a debit for the same account and amount.

Before posting, the reversal service calculates the projected normal balance of each affected account and rejects a reversal that would make an account's normal balance negative. For example, a transfer cannot be reversed if the recipient has already spent enough of the received funds that the reversal would overdraw their wallet.

The payment retains its original identity and is marked `REVERSED`; reversal actor, reason, and timestamp are recorded for auditability. The normal service workflow does not rewrite the original journal to perform a reversal. However, database-level immutability against arbitrary direct SQL or ORM updates/deletes is not yet enforced with database triggers or restricted database roles.

## Reliability and engineering decisions

### Ledger-derived balances instead of a mutable wallet balance

A separate `wallet.balance` field would create two representations of the same financial fact: the stored balance and the sum of ledger activity. Every write would need to keep them perfectly synchronised, and a partial failure or missed update could make them disagree.

LedgerCore instead calculates a wallet balance from its ledger account's posted journal entries. This keeps the journal as the source of truth and avoids introducing a cache-invalidation problem in the initial version. The trade-off is that aggregate balance queries become more expensive as the ledger grows; a transactional balance projection could be introduced later and reconciled against the ledger if performance requires it.

### Atomic payment posting

Payment creation, journal creation, journal entries, and the final payment-state transition are coordinated using Django's `transaction.atomic()` boundaries. The intended invariant is all-or-nothing: a failed posting must not leave a completed payment with only part of its accounting record committed.

### Concurrency control with PostgreSQL row locks

A balance check followed by a debit is vulnerable to a race if two requests read the same balance concurrently. LedgerCore uses `select_for_update()` within atomic transactions to lock the wallet and relevant ledger-account rows before making decisions based on their balances.

When multiple wallets or ledger accounts need locking, the service orders them by primary key. Consistent lock ordering reduces the chance of deadlocks between operations that touch the same records in different combinations.

Concurrency tests use separate worker threads and database connections against PostgreSQL. SQLite is not an equivalent substitute for these tests because its locking behaviour does not provide PostgreSQL's row-level `SELECT FOR UPDATE` semantics.

### Idempotency for client retries

A client may time out after the server commits a payment but before the response reaches the client. Retrying without protection could create a second payment.

Payment-creation endpoints require an `Idempotency-Key` header. The record is scoped to the initiating user. The service builds a canonical request payload from the operation, amount, currency, and relevant wallet identifiers, serialises it deterministically, and stores its SHA-256 hash.

- Same user + same key + same request payload: return the payment associated with the existing idempotency record.
- Same user + same key + different request payload: reject the request rather than treating it as a retry.
- New key: reserve the idempotency record and associate it with the payment created by the operation.

A database uniqueness constraint on the user/key pair provides the persistence-level guard against duplicate reservations. The idempotency record and payment are written within the payment operation's transaction.

### Reversals instead of destructive edits

Changing historical entries would erase the original accounting event and make it difficult to explain how an account reached its current balance. A compensating journal preserves the original transaction and records the correction as a separate, linked event.

### PostgreSQL as the test database

The concurrency guarantees depend on database locking behaviour, so the integration and concurrency suite is intended to run against PostgreSQL. The GitHub Actions workflow provisions PostgreSQL for CI rather than silently substituting SQLite.

### Reconciliation as an operational integrity check

The reconciliation service is read-only. It checks for conditions such as:

- Posted journals with fewer than two entries or unequal debit and credit totals.
- Draft journals that remain persisted.
- Completed or reversed payments without the expected posted original journal.
- Reversed payments without a correctly linked, posted reversal journal.
- Reversal entries that do not exactly invert the original entries.
- Posted journals attached to payments in incompatible states.
- Idempotency records whose payment association or initiating user is inconsistent.

Run the report through the Django management command:

```bash
uv run python manage.py reconcile_ledger
```

The command prints a structured report. It exits successfully when no issues are found and returns a non-zero exit status when reconciliation detects inconsistencies, which makes it suitable for invocation by automation.

## API

All payment and wallet endpoints require JWT authentication unless otherwise stated. Obtain an access token and send it as a bearer token:

```http
Authorization: Bearer <access-token>
```

### Authentication

| Method | Endpoint | Purpose |
|---|---|---|
| `POST` | `/api/token/` | Obtain an access and refresh token using the user's email and password. |
| `POST` | `/api/token/refresh/` | Obtain a new access token using a refresh token. |

Example token request:

```bash
curl -X POST http://localhost:8000/api/token/ \
  -H 'Content-Type: application/json' \
  -d '{"email":"user@example.com","password":"your-password"}'
```

### Wallets

| Method | Endpoint | Purpose |
|---|---|---|
| `GET` | `/api/wallets/me/` | Retrieve the authenticated user's wallet, including its ledger-derived balance. |

### Payments

| Method | Endpoint | Purpose | Access |
|---|---|---|---|
| `GET` | `/api/payments/history/` | Paginated transaction history for the authenticated user's wallet. | Authenticated user |
| `POST` | `/api/payments/transfers/` | Transfer funds to another wallet. | Wallet owner |
| `POST` | `/api/payments/withdrawals/` | Withdraw funds from the authenticated user's wallet. | Wallet owner |
| `POST` | `/api/payments/deposits/` | Create a simulated deposit to a wallet. | Staff only |
| `POST` | `/api/payments/<payment_id>/reverse/` | Reverse a completed payment. | Staff only |

Payment-creation requests require an `Idempotency-Key` header.

#### Transfer example

```bash
curl -X POST http://localhost:8000/api/payments/transfers/ \
  -H "Authorization: Bearer $ACCESS_TOKEN" \
  -H 'Content-Type: application/json' \
  -H 'Idempotency-Key: transfer-client-request-001' \
  -d '{
    "destination_wallet_id": "<recipient-wallet-uuid>",
    "amount": "125.00"
  }'
```

#### Withdrawal example

```bash
curl -X POST http://localhost:8000/api/payments/withdrawals/ \
  -H "Authorization: Bearer $ACCESS_TOKEN" \
  -H 'Content-Type: application/json' \
  -H 'Idempotency-Key: withdrawal-client-request-001' \
  -d '{"amount":"50.00"}'
```

#### Deposit example (staff only)

```bash
curl -X POST http://localhost:8000/api/payments/deposits/ \
  -H "Authorization: Bearer $STAFF_ACCESS_TOKEN" \
  -H 'Content-Type: application/json' \
  -H 'Idempotency-Key: deposit-client-request-001' \
  -d '{
    "destination_wallet_id": "<wallet-uuid>",
    "amount": "500.00"
  }'
```

#### Reversal example (staff only)

```bash
curl -X POST http://localhost:8000/api/payments/<payment-uuid>/reverse/ \
  -H "Authorization: Bearer $STAFF_ACCESS_TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{"reason":"Administrative reversal"}'
```

Transaction history is paginated. The pagination size can be selected using the `page_size` query parameter, subject to the API's configured maximum.

## Technology stack

| Area | Technology |
|---|---|
| Language | Python 3.12 (project requires Python 3.11 or newer) |
| Backend | Django, Django REST Framework |
| Authentication | djangorestframework-simplejwt (JWT) |
| Database | PostgreSQL 17 |
| Database driver | psycopg 3 |
| Dependency management | uv (`pyproject.toml` and `uv.lock`) |
| Testing | pytest, pytest-django, pytest-cov |
| Local database environment | Docker Compose (PostgreSQL service) |
| CI | GitHub Actions |

## Local setup

### Prerequisites

- Python 3.11 or newer (the project is developed and tested with Python 3.12).
- [uv](https://docs.astral.sh/uv/).
- Docker Engine and Docker Compose, to run the PostgreSQL service using the repository's Compose configuration.
- Git.

### 1. Clone the repository

```bash
git clone <repository-url>
cd ledgercore
```

### 2. Configure environment variables

Copy the example environment file:

```bash
cp .env.example .env
```

Set a fresh `SECRET_KEY` in `.env`. Do not commit `.env` or use the example values as production credentials. The application reads its database configuration from these variables:

```dotenv
SECRET_KEY=replace-with-a-generated-secret
DEBUG=True
ALLOWED_HOSTS=localhost,127.0.0.1

POSTGRES_DB=ledgercore
POSTGRES_USER=ledgercore
POSTGRES_PASSWORD=change_me
DB_HOST=localhost
DB_PORT=5432
```

Use a strong, private password for any non-disposable database. The values above are illustrative local-development settings; they are not production secrets.

### 3. Install dependencies

```bash
uv sync --locked --group dev
```

`uv.lock` records the resolved dependency versions. `--locked` verifies that the lockfile matches `pyproject.toml` without rewriting it, while `--group dev` includes the project's development and test dependencies.

### 4. Start PostgreSQL

```bash
docker compose up -d db
```

This starts the PostgreSQL service defined in `docker-compose.yml`. In the current development setup, Django itself runs locally in your Python environment; the application has not been packaged as a Docker container.

### 5. Apply migrations and create the system account

```bash
uv run python manage.py migrate
uv run python scripts/seed_system_accounts.py
```

The seed script provisions the system settlement-clearing account used by simulated deposits and withdrawals. It should be run before processing those operations.

### 6. Create a staff user and start Django

```bash
uv run python manage.py createsuperuser
uv run python manage.py runserver
```

The API is then available at `http://localhost:8000/`.

A wallet must be provisioned for a user before that user can use wallet operations. Wallet provisioning is handled by the wallet service and the project's development provisioning script.

## Running tests

Start PostgreSQL first, then run:

```bash
uv run pytest tests/ -v
```

The test suite includes integration tests for wallet and payment APIs, transaction history, reversals, and reconciliation, as well as concurrency tests for competing withdrawals, competing transfers, and simultaneous requests using the same idempotency key.

Concurrency tests need PostgreSQL so they exercise real database transactions and row-level locks. They use transactional database access and separate worker-thread connections rather than relying on SQLite's different locking behaviour.

## Continuous integration

GitHub Actions runs the project checks on pushes and pull requests. The workflow provisions PostgreSQL 17 and a Python 3.12 environment, installs the locked dependencies, and runs:

```bash
uv sync --locked --group dev
uv run python manage.py check
uv run python manage.py makemigrations --check --dry-run
uv run python manage.py migrate --noinput
uv run pytest -v
```

This checks Django configuration, detects model changes that are missing migrations, applies migrations to a clean CI database, and runs the test suite against PostgreSQL.

## Project structure

```text
ledgercore/
├── apps/
│   ├── users/
│   ├── wallets/
│   ├── payments/
│   └── ledger/
├── config/
├── scripts/
│   └── seed_system_accounts.py
├── tests/
│   ├── integration/
│   └── concurrency/
├── .github/
│   └── workflows/
│       └── ci.yml
├── docker-compose.yml
├── manage.py
├── pyproject.toml
├── uv.lock
└── .env.example
```

## Current scope and limitations

LedgerCore is a deliberately bounded backend project, not a production banking platform.

- INR is the supported currency; foreign exchange and multi-currency accounting are out of scope.
- Deposits and withdrawals are simulated using an internal settlement-clearing account. There is no integration with banks, UPI, cards, or payment gateways.
- The wallet balance is calculated from journal entries. No cached balance projection has been added; this favours a single source of truth over read performance at the current scale.
- The Django application currently runs in the local Python environment. Docker Compose is used for PostgreSQL; the Django service has not been containerised.
- The system is synchronous. Background workers, message brokers, notifications, and an outbox pipeline are not included.
- Posted journal entries are treated as historical records by the application workflows, but hard database-level immutability (for example, triggers or restricted database roles) is not implemented.
- The project has not been presented as production-deployed or independently security-audited.

These constraints are intentional: the project concentrates on accounting correctness, transaction boundaries, concurrency, retry safety, and auditability before adding distributed infrastructure.
