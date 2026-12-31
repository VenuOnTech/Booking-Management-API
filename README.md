# Booking Management API

A production-oriented booking and scheduling API built with FastAPI and PostgreSQL.

The system provides authentication, role-based access, timezone-safe scheduling, availability overrides, service and provider management, appointment rescheduling, audit events, idempotent booking requests, and concurrent booking protection.

[![FastAPI](https://img.shields.io/badge/FastAPI-0.169-009688?logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![Python](https://img.shields.io/badge/Python-3.13-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![PostgreSQL](https://img.shields.io/badge/PostgreSQL-16-4169E1?logo=postgresql&logoColor=white)](https://www.postgresql.org/)

## Features

- Argon2 password hashing and JWT authentication
- Bearer token and HTTP-only cookie authentication
- Login lockout and account recovery
- Registration and login rate limiting
- `client`, `provider`, and `admin` roles
- Admin CLI for creating or promoting users
- Service management with currency support
- Provider profiles and IANA timezone support
- Weekly availability rules, including overnight schedules
- Availability overrides for blocked or extra hours
- Available-slot discovery
- Lead-time and booking-horizon rules
- Configurable appointment buffers
- Pending appointment holds with automatic expiration
- Idempotent appointment creation
- Appointment rescheduling and status lifecycle enforcement
- Appointment audit event history
- PostgreSQL overlap protection for concurrent requests
- Cursor-based appointment pagination
- Security headers, CORS configuration, and request IDs
- Structured JSON request logging
- Browser frontend for booking and management
- Docker Compose deployment
- GitHub Actions CI/CD pipeline
- PostgreSQL integration and concurrency tests

## Technology Stack

| Area | Technology |
| --- | --- |
| Language | Python 3.13 |
| API Framework | FastAPI |
| Server | Uvicorn |
| Database | PostgreSQL 16 |
| ORM | SQLAlchemy 2.1 |
| Migrations | Alembic |
| Validation | Pydantic v2 |
| Authentication | PyJWT, pwdlib, Argon2 |
| Rate Limiting | SlowAPI |
| Database Driver | psycopg 3 |
| Frontend | HTML, CSS, JavaScript |
| Testing | pytest, HTTPX |
| Containerization | Docker, Docker Compose |
| CI/CD | GitHub Actions |

## Project Structure

```text
app/
├── cli.py                 # Administrative CLI commands
├── core/
│   ├── config.py          # Environment-based settings
│   ├── database.py        # SQLAlchemy engine and sessions
│   ├── dependencies.py    # Authentication and role dependencies
│   ├── limiter.py         # API rate limiting
│   ├── notifications.py   # Booking event notifications
│   ├── scheduling.py      # Slot generation and scheduling rules
│   └── security.py        # Password and JWT helpers
├── models/                # SQLAlchemy database models
├── routers/
│   ├── appointments.py    # Booking, rescheduling, status, and events
│   ├── auth.py            # Registration, login, logout, and identity
│   ├── providers.py       # Providers, availability, overrides, and slots
│   └── services.py        # Service catalog
├── schemas/               # Pydantic request and response models
└── main.py                # Application setup and health endpoints
alembic/                   # Database migrations
frontend/                  # Browser user interface
tests/                     # API, security, domain, and concurrency tests
.github/workflows/ci.yml   # Quality, test, and Docker CI jobs
docker-compose.yml
Dockerfile
.env.example
requirements.txt
pyproject.toml
```
## Environment Variables
Copy the environment template:

```bash
cp .env.example .env
```
Example configuration:

```Dotenv
# PostgreSQL
POSTGRES_USER=appointment
POSTGRES_PASSWORD=change-this-password
POSTGRES_DB=appointment_db
POSTGRES_HOST=localhost
POSTGRES_PORT=5432
DATABASE_URL=

# Application
APP_NAME=FastAPI App
APP_VERSION=1.0.0
ENV=development
DEBUG=false
SECRET_KEY=replace-with-a-long-random-secret
JWT_ALGORITHM=HS256
ACCESS_TOKEN_EXPIRE_MINUTES=30
AUTH_COOKIE_NAME=access_token
COOKIE_SECURE=false
CORS_ORIGINS=

# Authentication protection
MAX_FAILED_LOGIN_ATTEMPTS=5
ACCOUNT_LOCKOUT_MINUTES=15
RATE_LIMIT_ENABLED=true
RATE_LIMIT_STORAGE_URI=memory://
RATE_LIMIT_LOGIN=5/minute
RATE_LIMIT_REGISTER=5/hour
RATE_LIMIT_APPOINTMENTS=20/minute

# Scheduling policy
PENDING_TTL_MINUTES=15
MAX_PENDING_PER_CLIENT=3
MIN_LEAD_TIME_MINUTES=60
MAX_BOOKING_HORIZON_DAYS=90
BUFFER_MINUTES=0
DEFAULT_SLOT_STEP_MINUTES=30
```

`DATABASE_URL` may be omitted when the individual `POSTGRES_*` settings are provided.

Set `ENV=production` and `COOKIE_SECURE=true` when deploying behind HTTPS.

Do not use development secrets or database passwords in production.

## Run with Docker Compose

```bash
cp .env.example .env
docker compose up --build
```

Docker Compose starts:

1. A PostgreSQL migration job
2. A PostgreSQL database
3. Two Uvicorn API workers

The API and browser frontend are available at:

Application: `http://localhost:8000`

Swagger UI: `http://localhost:8000/docs`

ReDoc: `http://localhost:8000/redoc`

OpenAPI JSON: `http://localhost:8000/openapi.json`

Liveness: `http://localhost:8000/live`

Readiness: `http://localhost:8000/ready`

Health: `http://localhost:8000/health`

Stop the services:

```bash
docker compose down
```

Remove database data:

```bash
docker compose down -v
```

## Run Locally
Python 3.13 and PostgreSQL 16 are required.

```bash
python -m venv .venv
source .venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt
cp .env.example .env
```

Update `.env`, then apply migrations:

```bash
alembic upgrade head
uvicorn app.main:app --reload
```

The PostgreSQL user must be able to create the btree_gist extension required by the appointment overlap constraint.

## Browser Interface
The FastAPI application serves a responsive browser frontend from `frontend/`.

It includes:

- Service and provider browsing
- Service-provider linking
- Appointment booking
- Appointment status management
- Weekly availability management
- Availability override management
- Login, logout, and registration
- Role-aware navigation
- API health status

The frontend uses the API's cookie-based or bearer-token authentication.

## Authentication
### Register
```HTTP
POST /auth/register
Content-Type: application/json
```

```JSON
{
  "email": "user@example.com",
  "full_name": "Example User",
  "password": "change-this-password"
}
```

Registration creates a `client` account.

### Login
```bash
curl -X POST http://localhost:8000/auth/login \
  -H "Content-Type: application/x-www-form-urlencoded" \
  -d "username=user@example.com&password=change-this-password"
```
A successful login returns a bearer token and sets an HTTP-only authentication cookie.

### Logout
```HTTP
POST /auth/logout
Authorization: Bearer <token>
```

Logout increments the user's token version. Previously issued bearer and cookie tokens stop working immediately.

### Current User
```HTTP
GET /auth/me
Authorization: Bearer <token>
```

Authentication is accepted through either the bearer header or the configured HTTP-only cookie.

## API Endpoints
### Health
| Method |	Endpoint | Description |
| -- | -- | -- |
| `GET` |	`/live` |	Reports whether the application is running
| `GET` |	`/ready` |	Checks PostgreSQL connectivity
| `GET` |	`/health` |	Alias for the readiness endpoint

### Authentication
| Method |	Endpoint |	Access |	Description |
| -- | -- | -- | -- |
| `POST` |	`/auth/register` |	Public |	Register a client
| `POST` |	`/auth/login` |	Public	| Authenticate with email and password
| `POST` |	`/auth/logout` |	Authenticated |	Revoke the user's tokens
| `GET` |	`/auth/me` |	Authenticated |	Return the current user

### Services
| Method |	Endpoint |	Access |	Description |
| -- | -- | -- | -- |
| `GET` |	`/services` |	Public |	List active services
| `GET` |	`/services/{service_id}` |	Public |	Get a service
| `POST` |	`/services` |	Admin |	Create a service
| `PATCH` |	`/services/{service_id}` |	Admin |	 Update a service
|`DELETE` |	`/services/{service_id}` |	Admin |	Deactivate a service

Services include a duration, price in minor currency units, and a three-letter currency code.

Example:

```JSON
{
  "name": "Haircut",
  "description": "Standard haircut",
  "duration_minutes": 30,
  "price_cents": 2500,
  "currency": "USD"
}
```

Currency codes are normalized to uppercase and validated as three-letter codes.

### Providers
| Method |	Endpoint |	Access |	Description |
| -- | -- | -- | -- |
| `GET`	| `/providers` |	Public |	List active providers
| `GET`	| `/providers/{provider_id}` |	Public |	Get a provider
| `POST` |	`/providers` |	Admin |	Create a provider profile
| `PATCH` |	`/providers/{provider_id}` |	Admin or provider owner |	Update a provider
| `DELETE` |	`/providers/{provider_id}` |	Admin |	Deactivate a provider
| `GET` |	`/providers/{provider_id}/services` |	 Public |	List provider services
| `POST` |  `/providers/{provider_id}/services/{service_id}` |	Admin or provider owner |	Link a service
| `DELETE` |	`/providers/{provider_id}/services/{service_id}`	 | Admin or provider owner |	Unlink a service

Creating a provider profile automatically promotes the associated user from client to provider.

### Availability Rules
| Method |	Endpoint |	Access |	Description |
| -- | -- | -- | -- |
| `GET` |	`/providers/{provider_id}/availability` |	Public |	List weekly availability rules
| `POST` |	`/providers/{provider_id}/availability` |	Admin or provider owner |	Add a weekly rule
| `DELETE` | `/providers/{provider_id}/availability/{rule_id}` |	Admin or provider owner |	Deactivate a rule

Example overnight rule:

```JSON
{
  "day_of_week": 5,
  "start_time": "22:00:00",
  "end_time": "02:00:00"
}
```

Python weekday values are used:

- `0`: Monday
- `1`: Tuesday
- `2`: Wednesday
- `3`: Thursday
- `4`: Friday
- `5`: Saturday
- `6`: Sunday

A rule whose end time is earlier than or equal to its start time is treated as overnight.

Rules with upcoming appointments cannot be deactivated unless ?force=true is supplied.

### Availability Overrides
| Method |	Endpoint	| Access |	Description |
| -- | -- | -- | -- |
| `GET` |	`/providers/{provider_id}/overrides` |	Public |	List overrides
| `POST` |	`/providers/{provider_id}/overrides`	| Admin or provider owner	| Create a blocked or extra-hours override
| `DELETE` |	`/providers/{provider_id}/overrides/{override_id}	` | Admin or provider owner |	Remove an override

Example blocked override:

```JSON
{
  "start_at": "2026-12-30T10:00:00+05:30",
  "end_at": "2026-12-30T11:00:00+05:30",
  "is_available": false,
  "reason": "Lunch"
}
```

Example extra-hours override:

```JSON
{
  "start_at": "2026-12-30T12:00:00+05:30",
  "end_at": "2026-12-30T13:00:00+05:30",
  "is_available": true,
  "reason": "Extra evening hours"
}
```

Blocked overrides take precedence over weekly rules and extra-hours overrides.

Creating a blocked override rejects upcoming overlapping appointments unless ?force=true is supplied.

### Available Slots
```HTTP
GET /providers/{provider_id}/slots?service_id=1&date=2026-12-30
```

Optional:

```Text
step_minutes=30
```

The result contains UTC start and end timestamps plus provider-local ISO timestamps.

Slot calculation considers:

- Weekly availability rules
- Overnight schedules
- DST transitions
- Availability overrides
- Existing pending and confirmed appointments
- Service duration
- Buffer time
- Minimum lead time
- Maximum booking horizon
- Configured slot step

### Appointments
| Method |	Endpoint |	Access |	Description |
| -- | -- | -- | -- |
| `GET`	| `/appointments` |	Authenticated |	List accessible appointments
| `GET` |	`/appointments/{appointment_id}` |	Owner, provider, or admin |	Get an appointment
| `GET` |	`/appointments/{appointment_id}/events`	| Owner, provider, or admin |	Get appointment audit events
| `POST` |	`/appointments` |	Authenticated	| Create an appointment
| `PATCH` |	`/appointments/{appointment_id}/reschedule`	| Owner, provider, or admin |	Reschedule an appointment
| `PATCH` |	`/appointments/{appointment_id}/status` |	Client, provider, or admin as allowed |	Change appointment status

Create an appointment:

```JSON
{
  "provider_id": 1,
  "service_id": 1,
  "start_at": "2026-12-30T10:00:00+05:30",
  "notes": "First appointment"
}
```
Appointment timestamps must include an offset or Z. They are normalized to UTC before storage.

Every appointment snapshots:

- Service price
- Currency code
- Service duration-derived end time
- Pending expiration time

Changing a service price or currency does not change existing appointments.

#### Cursor Pagination
```HTTP
GET /appointments?status=pending&order=desc&limit=20
```

Supported filters:

- status
- provider_id
- from_at
- to_at
- order=asc|desc
- limit
- cursor

The response contains items and an optional `next_cursor`.

#### Idempotent Booking
Reuse the same `Idempotency-Key` for retries:

```bash
curl -X POST http://localhost:8000/appointments \
  -H "Authorization: Bearer <token>" \
  -H "Idempotency-Key: booking-2026-12-30-001" \
  -H "Content-Type: application/json" \
  -d '{
    "provider_id": 1,
    "service_id": 1,
    "start_at": "2026-12-30T10:00:00+05:30"
  }'
```

The same key and payload replay the original response. Reusing a key with a different payload returns 409 Conflict.

## Role and Permission Rules
- `client` users can create appointments and manage appointments they own.
- `provider` users can manage their own provider profile and confirm or complete their appointments.
- `admin` users can manage services, providers, availability, and appointment statuses.
- Appointment access is restricted to the client, provider owner, or an administrator.
- Confirming or completing appointments is limited to the provider owner or an administrator.

## Appointment Lifecycle
```Text
pending -> confirmed -> completed
pending -> cancelled
confirmed -> cancelled
```

- Pending appointments expire after the configured TTL.
- Expired pending appointments are cancelled automatically.
- Cancelled and completed appointments cannot change status.
- Confirmed and completed appointments cannot expire.
- Status changes are recorded in appointment event history.

## Scheduling Rules
Appointment creation validates:

- Future start time
- Minimum lead time
- Maximum booking horizon
- Provider activity
- Service activity
- Provider-service association
- Local provider availability
- Overnight availability
- DST-safe timezone boundaries
- Availability overrides
- Maximum pending holds per client
- Configured appointment buffer
- PostgreSQL overlap constraints
- Concurrent provider locks

## Concurrency and Conflict Protection
PostgreSQL uses a GiST exclusion constraint over:

- Provider ID
- UTC time range

The constraint prevents overlapping pending and confirmed appointments, even during concurrent requests.

The application also:

- Locks provider rows during bookings and reschedules
- Uses `SKIP LOCKED` when expiring pending holds
- Rechecks idempotency keys under provider locks
- Prevents rescheduling conflicts
- Prevents buffer violations
- Stores audit events for state and rescheduling changes

## Administrative CLI
Create or promote an administrator:

```bash
python -m app.cli create-admin \
  --email admin@example.com \
  --name "System Admin"
```

Create or reset a password interactively:

```bash
python -m app.cli create-admin \
  --email admin@example.com \
  --reset-password
```

The CLI normalizes email addresses, creates users if absent, promotes existing users to admin, and invalidates existing tokens after password resets.

## Database Migrations
Create a migration:

```bash
alembic revision --autogenerate -m "describe the change"
alembic upgrade head
```

Inspect migration state:

```bash
alembic current
alembic history
```

Rollback the latest migration:

```bash
alembic downgrade -1
```

Docker Compose runs `alembic upgrade head` automatically before starting the API workers.

## Testing
Run the complete test suite:

```bash
python -m pytest -v
```

Run an individual test file:

```bash
python -m pytest tests/test_api.py -v
python -m pytest tests/test_security.py -v
python -m pytest tests/test_domain.py -v
python -m pytest tests/test_concurrency.py -v
```

The suite includes:

- Authentication and cookie behavior
- Login lockout and recovery
- Rate limiting
- Security headers
- Service, provider, and role permissions
- Currency snapshots
- Weekly and overnight availability
- DST behavior
- Availability overrides
- Slot generation
- Appointment lifecycle
- Rescheduling
- Idempotency
- Concurrent double-booking prevention
- Concurrency idempotency
- Audit event creation
- Database cleanup and savepoints
- Code Quality

Run the same checks used by CI:

```bash
ruff check .
mypy app
pip-audit -r requirements.txt
python -m pytest -v
docker build -t booking-management-api .
```

GitHub Actions runs:

- Ruff linting
- mypy type checks
- pip-audit dependency audits
- PostgreSQL migrations
- pytest
- Docker image builds
