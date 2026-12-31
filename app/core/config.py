from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import URL


class Settings(BaseSettings):
    # App settings
    app_name: str = "FastAPI App"
    app_version: str = "1.0.0"
    env: str = "development"  # set to "production" in live HTTPS deployments
    debug: bool = False

    # Database settings
    database_url: str | None = None
    postgres_user: str = "postgres"
    postgres_password: str = ""
    postgres_db: str = "fastapi"
    postgres_host: str = "localhost"
    postgres_port: int = 5432

    # Auth / JWT / Cookie settings
    secret_key: str
    jwt_algorithm: str = "HS256"
    access_token_expire_minutes: int = 30
    auth_cookie_name: str = "access_token"
    cookie_secure: bool = False  # set True behind HTTPS in production

    # Lockout & Rate limiting
    max_failed_login_attempts: int = 5
    account_lockout_minutes: int = 15
    rate_limit_enabled: bool = True
    rate_limit_storage_uri: str = "memory://"
    rate_limit_login: str = "5/minute"
    rate_limit_register: str = "5/hour"
    rate_limit_appointments: str = "20/minute"

    # Optional comma-separated origins (leave empty when UI is served from FastAPI)
    cors_origins: str = ""

    # Scheduling policy
    pending_ttl_minutes: int = 15
    max_pending_per_client: int = 3
    min_lead_time_minutes: int = 60
    max_booking_horizon_days: int = 90
    buffer_minutes: int = 0
    default_slot_step_minutes: int = 30

    @property
    def cors_origin_list(self) -> list[str]:
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]

    @property
    def sqlalchemy_database_url(self) -> str:
        if self.database_url:
            return self.database_url
        return URL.create(
            drivername="postgresql+psycopg",
            username=self.postgres_user,
            password=self.postgres_password,
            host=self.postgres_host,
            port=self.postgres_port,
            database=self.postgres_db,
        ).render_as_string(hide_password=False)

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

settings = Settings()  # type: ignore[call-arg]