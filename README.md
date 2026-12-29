# Production-Ready Booking Management API

A REST API for managing users, services, providers, weekly availability, and timezone-safe appointments. It uses FastAPI, PostgreSQL, SQLAlchemy, Alembic, and Pydantic to provide authentication, role-based access, and database-enforced booking integrity.

[![FastAPI](https://img.shields.io/badge/FastAPI-0.169-009688?logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![Python](https://img.shields.io/badge/Python-3.13-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![PostgreSQL](https://img.shields.io/badge/PostgreSQL-16-4169E1?logo=postgresql&logoColor=white)](https://www.postgresql.org/)

## Features

- Argon2 password hashing and stateless HS256 JWT authentication
- `client`, `provider`, and `admin` roles with route-level permissions
- Service catalog management for administrators
- Provider profiles, IANA timezones, and provider-service assignments
- Weekly availability rules using local wall-clock times
- UTC-normalized appointments with provider-timezone validation
- PostgreSQL overlap prevention for concurrent bookings
- Validated status transitions and automatic OpenAPI documentation
- Docker Compose support and PostgreSQL integration tests

## Tech Stack

| Area | Technology |
| --- | --- |
| Runtime | Python 3.13 |
| API | FastAPI, Uvicorn |
| Validation | Pydantic v2, email-validator |
| Database | PostgreSQL 16, SQLAlchemy 2.1, psycopg 3 |
| Migrations | Alembic |
| Security | pwdlib with Argon2, PyJWT |
| Testing | pytest, HTTPX, FastAPI TestClient |

## Project Structure

```text
app/
├── core/        # Settings, database, security, and RBAC dependencies
├── models/      # SQLAlchemy ORM models and database constraints
├── routers/     # Authentication, services, providers, and appointments
├── schemas/     # Pydantic request and response models
└── main.py      # FastAPI application and router wiring
alembic/         # Database migrations
tests/           # PostgreSQL integration tests
docker-compose.yml
Dockerfile
.env.example
```

## Environment Variables  
Create .env from the template:

```Dotenv
POSTGRES_USER=appointment
POSTGRES_PASSWORD=change-this-password
POSTGRES_DB=appointment_db
DATABASE_URL=postgresql+psycopg://appointment:change-this-password@localhost:5432/appointment_db
SECRET_KEY=replace-with-a-long-random-secret
DEBUG=false
JWT_ALGORITHM=HS256
APP_NAME=FastAPI App
APP_VERSION=1.0.0
ACCESS_TOKEN_EXPIRE_MINUTES=30
```
SECRET_KEY signs JWT access tokens and should be a strong random value in deployed environments.

When Docker Compose starts the API, it overrides DATABASE_URL with the internal db service host.

## Run with Docker Compose
```bash
cp .env.example .env
# Set POSTGRES_USER, POSTGRES_PASSWORD, POSTGRES_DB, DATABASE_URL, and SECRET_KEY

docker compose up --build
```

The API runs at http://localhost:8000. The container applies Alembic migrations before starting Uvicorn.

Useful endpoints:

- Swagger UI: http://localhost:8000/docs
- ReDoc: http://localhost:8000/redoc
- OpenAPI JSON: http://localhost:8000/openapi.json
- Health check: http://localhost:8000/health

Stop the services:

```bash
docker compose down
```
Remove local PostgreSQL data:

```bash
docker compose down -v
```

## Run Locally
Requires Python 3.13 and PostgreSQL 16.

```bash
python -m venv .venv
source .venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt
cp .env.example .env

alembic upgrade head
uvicorn app.main:app --reload
```

Update .env before starting the application. The database user must be allowed to create the btree_gist PostgreSQL extension.

## API Overview

### Authentication
| Method | Endpoint | Access | Description
| --- | --- | --- | --- |
| POST	| /auth/register |	Public	| Register a client account
| POST |	/auth/login	| Public	| Log in with email and password
| GET |	/auth/me |	Authenticated	| Return the current user

Login example:

```bash
curl -X POST http://localhost:8000/auth/login \
  -H "Content-Type: application/x-www-form-urlencoded" \
  -d "username=user@example.com&password=change-this-password"
```

Send the returned token as Authorization: Bearer <access_token>.

## Services
| Method	| Endpoint |	Access |	Description
| --- | --- | --- | --- |
GET	| /services	| Public |	List active services
GET	| /services/{service_id} |	Public |	Get a service
| POST	| /services |	Admin |	Create a service
PATCH	| /services/{service_id} |	Admin |	Update a service
| DELETE |	/services/{service_id} |	Admin |	Deactivate a service

## Providers
| Method |	Endpoint |	Access |	Description
| --- | --- | --- | --- |
| GET | /providers |	Public |	List active providers
| GET |	/providers/{provider_id} |	Public |	Get a provider
| POST |	/providers |	Admin |	Create a provider profile
| PATCH |	/providers/{provider_id} |	Admin or provider owner | 	Update a provider profile
| DELETE |	/providers/{provider_id} | Admin |	Deactivate a provider
| GET |	/providers/{provider_id}/services |	Public |	List active provider services
| POST	| /providers/{provider_id}/services/{service_id} | Admin or provider owner |	Link a service
| DELETE | 	/providers/{provider_id}/services/{service_id}	| Admin or provider owner |	Unlink a service
| GET |	/providers/{provider_id}/availability	| Public |	List availability rules
| POST |	/providers/{provider_id}/availability	| Admin or provider owner |	Add an availability rule
| DELETE	| /providers/{provider_id}/availability/{rule_id}	| Admin or provider owner	| Deactivate an availability rule

Availability `day_of_week` values range from `0` (Monday) through `6` (Sunday). Times must be timezone-offset-free wall-clock values, such as `09:00:00`.

### Appointments
| Method |	Endpoint |	Access	| Description
| --- | --- | --- | --- |
| GET |	/appointments |	Authenticated |	List accessible appointments
| GET |	/appointments/{appointment_id} |	Owner, provider, or admin	| Get an appointment
| POST |	/appointments	| Authenticated |	Create an appointment
| PATCH |	/appointments/{appointment_id}/status | 	Client, provider, or admin as allowed |	Update appointment status

Example:

```JSON
{
  "provider_id": 1,
  "service_id": 1,
  "start_at": "2026-12-30T10:00:00+05:30",
  "notes": "First appointment"
}
```

`start_at` must include a timezone offset or `Z`. The API converts it to UTC and validates it against the provider's IANA timezone and availability. The service duration determines `end_at`, and the price is snapshotted from the service at booking time.

## Booking and Permission Rules
`client`: can book appointments and cancel appointments they own

`provider`: can confirm or complete appointments for their provider profile

`admin`: can manage services, provider profiles, and any appointment status

Public registration always creates a `client`. Create an administrator through an external administrative process or promote a user directly:

```SQL
UPDATE users
SET role = 'admin'
WHERE email = 'admin@example.com';
```

Creating a provider profile through the API changes a user's role from `client` to `provider`.

### Status Lifecycle
```Text
pending -> confirmed -> completed
pending -> cancelled
confirmed -> cancelled
```

Cancelled and completed appointments cannot transition further. Pending and confirmed appointments hold a slot; cancelled appointments release it.

### Conflict Prevention
PostgreSQL uses a tstzrange exclusion constraint with provider_id and time-range overlap checks. Only pending and confirmed appointments participate, so overlapping requests receive 409 Conflict even when submitted concurrently.

## Database Migrations
Create and apply a migration after changing SQLAlchemy models:

```bash
alembic revision --autogenerate -m "describe the change"
alembic upgrade head
```
Inspect migration status or roll back the latest revision:

```bash
alembic current
alembic history
alembic downgrade -1
```

## Testing
Tests use PostgreSQL and isolate changes with SQLAlchemy savepoints.

```bash
pytest -v
```

Run a focused test:

```bash
pytest tests/test_api.py -v
```

The suite covers health checks, authentication, duplicate emails, RBAC, provider and service setup, availability, overlap prevention, back-to-back bookings, timezone behavior, and appointment lifecycle transitions.

## Health Check
GET /health returns 200 when PostgreSQL is reachable:

```JSON
{
  "status": "ok",
  "message": "Database connection successful"
}
```

It returns 503 if the database is unavailable.
