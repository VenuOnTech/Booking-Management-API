# Booking Management System API

Production-ready REST API for managing service catalogs, providers, weekly availability, and timezone-safe appointment bookings. Built with **FastAPI**, **SQLAlchemy 2.x**, **Pydantic v2**, **Alembic**, and **PostgreSQL 16**.

## Key Features

- **Authentication & Authorization:** Argon2id password hashing (`pwdlib[argon2]`), stateless HS256 JWT tokens (`PyJWT`), case-insensitive emails, live database user lookup (`get_current_user`), and role-based / owner-based guards (`client`, `provider`, `admin`).
- **Database-Enforced Integrity:** Alembic-managed schema with `TIMESTAMPTZ` audit columns, `CHECK` constraints, `CASCADE`/`RESTRICT` foreign keys, and a PostgreSQL `btree_gist` exclusion constraint (`ex_appointments_no_overlap`) that prevents double-booking at the database level—even under concurrent requests.
- **Timezone-Aware Booking Engine:** Requires offset-aware `start_at` inputs, normalizes timestamps to UTC for storage, validates working hours in each provider's IANA `timezone` (`ZoneInfo`), snapshots `price_cents`, and enforces valid status transitions (`pending` → `confirmed` → `completed`, or `cancelled`, which releases the slot).
- **Automated Test Suite:** `pytest` integration tests running against real PostgreSQL with per-test savepoint rollback so dev data stays clean.

## Tech Stack

- **Runtime & Framework:** Python 3.13, FastAPI, Uvicorn, Pydantic v2
- **Database:** PostgreSQL 16 (`btree_gist`), SQLAlchemy 2.x, `psycopg` v3, Alembic
- **Security:** `pwdlib[argon2]`, `PyJWT`, `email-validator`
- **Testing:** `pytest`, `httpx`

## Project Structure

```text
app/
  core/       # config, database engine/session, security (Argon2/JWT), dependencies (RBAC)
  models/     # SQLAlchemy ORM models (users, providers, services, provider_services, availability_rules, appointments)
  schemas/    # Pydantic request/response DTOs and validation
  routers/    # auth, services, providers, appointments
  main.py     # FastAPI app and router wiring
tests/
  conftest.py # savepoint-rolled-back PostgreSQL test fixtures
  test_api.py # health, auth, RBAC, availability, overlap, and lifecycle tests