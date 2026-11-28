# LedgerCore — Requirements Specification

**Version:** 0.1  
**Status:** Draft  
**Project:** Payment Processing & Double-Entry Ledger System

## 1. Project Overview

LedgerCore is a simulated payment processing platform that
provides user wallets, financial transfers and a double-entry
accounting ledger.

The system aims to demonstrate financial correctness,
transaction safety, concurrency control, idempotency and
financial reconciliation.

The application will initially support INR-denominated
individual wallets and peer-to-peer transfers.

No real banking, UPI or card networks will be integrated.

## 2. Functional Requirements

### FR-01: User Management

- Users can register using an email address and password.
- Email addresses must be unique.
- Passwords must be securely hashed.
- Users can authenticate using JWT.
- Users can access only their own wallet and transaction data.

### FR-02: Wallet Management

- Every registered user receives one INR wallet.
- Every wallet has a unique identifier.
- Every wallet is associated with a ledger account.
- Wallets have an active or suspended status.
- Suspended wallets cannot initiate financial operations.

### FR-03: Deposits

- The system supports simulated wallet deposits.
- Deposits must be initiated through an authorised system
  or administrative operation.
- Every successful deposit must generate corresponding
  double-entry ledger records.

### FR-04: Withdrawals

- Users can withdraw available funds from their wallets.
- Withdrawals must not exceed the available balance.
- Every successful withdrawal must generate corresponding
  ledger entries.
- Concurrent withdrawals must not cause overspending.

### FR-05: Peer-to-Peer Transfers

- Users can transfer funds to another user's wallet.
- Transfers require a valid recipient and positive amount.
- Insufficient funds must result in rejection.
- Both wallets must be updated consistently.
- Every successful transfer must generate a balanced
  journal transaction.

### FR-06: Balance Inquiry

- Users can retrieve their current wallet balance.
- Initially, balances will be calculated from posted
  ledger entries.
- Only posted financial entries contribute to balances.

### FR-07: Transaction History

- Users can retrieve their transaction history.
- Users can inspect individual transactions.
- Transaction history must support pagination.
- Users cannot access another user's private transactions.

### FR-08: Idempotency

- Financial operations must support idempotency keys.
- Repeated requests with the same key and payload must
  return the original operation result.
- Reusing a key with a different payload must be rejected.
- Concurrent requests using the same key must not create
  duplicate financial operations.

### FR-09: Reversals

- Eligible completed transactions can be reversed.
- Original journal entries must remain unchanged.
- Reversals must create compensating journal entries.
- A transaction cannot be reversed more than once.
- Reversal operations must satisfy available-funds rules.

### FR-10: Reconciliation

The system must provide reconciliation functionality
to check:

- Every posted journal transaction is balanced.
- Journal entries reference valid ledger accounts.
- Wallet balances agree with ledger calculations.
- Payments have corresponding journal transactions.
- Reversal relationships are valid.

## 3. Non-Functional Requirements

### NFR-01: Financial Integrity

Every posted journal transaction must have equal total
debits and credits.

### NFR-02: Atomicity

Financial operations must either complete entirely
or roll back entirely.

### NFR-03: Concurrency Safety

Concurrent financial operations must not cause
overspending or inconsistent ledger records.

### NFR-04: Monetary Precision

Monetary calculations must use decimal arithmetic.
Floating-point numbers must never be used for money.

### NFR-05: Auditability

Posted journal entries must be immutable.
Corrections must use compensating transactions.

### NFR-06: Security

Financial APIs must require authentication and
appropriate authorization.

### NFR-07: Reliability

The system must handle request retries, transaction
failures and database errors safely.

### NFR-08: Testability

Automated tests must cover financial logic,
database transactions, API behaviour and concurrency.

Concurrency tests must run against PostgreSQL.

## 4. Initial Technology Stack

- Python 3.11+
- Django
- Django REST Framework
- PostgreSQL
- Docker and Docker Compose
- pytest
- GitHub Actions
- uv

## 5. Out of Scope

The initial version will not include:

- Merchant payments.
- Real banking or UPI integration.
- Foreign exchange.
- Multiple currencies.
- Microservices.
- Kafka or RabbitMQ.
- Kubernetes.
- A separate frontend application.

## 6. Architectural Direction

LedgerCore will initially use a modular monolithic
architecture.

The double-entry ledger will be the authoritative
record of financial activity.

Wallet balances will initially be derived from ledger
entries. A transactionally maintained balance column
may be introduced later as a performance optimisation.

PostgreSQL will provide transactional guarantees,
constraints and row-level locking.

## 7. Completion Criteria

The project will be considered feature-complete when:

- Wallet creation and authenticated operations work.
- Deposits, withdrawals and transfers work.
- Double-entry accounting invariants are enforced.
- Concurrent spending cannot cause overdrafts.
- Idempotency handles retries and conflicting requests.
- Reversals preserve financial history.
- Reconciliation detects inconsistencies.
- Automated tests pass against PostgreSQL.
- Docker Compose provides reproducible setup.
- GitHub Actions executes automated checks.
- Architecture and financial design decisions are documented.