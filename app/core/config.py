from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import URL


class Settings(BaseSettings):
    # App settings
    app_name: str = "FastAPI App"
    app_version: str = "1.0.0"
    debug: bool = False

    # Database settings
    database_url: str | None = None
    postgres_user: str = "postgres"
    postgres_password: str = ""
    postgres_db: str = "fastapi"
    postgres_host: str = "localhost"
    postgres_port: int = 5432

    # Auth / JWT settings
    secret_key: str
    jwt_algorithm: str = "HS256"
    access_token_expire_minutes: int = 30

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


settings = Settings()