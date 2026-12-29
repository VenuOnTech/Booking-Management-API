from pydantic_settings import BaseSettings, SettingsConfigDict

class Settings(BaseSettings):
    # app settings
    app_name: str = "FastAPI App"
    app_version: str = "1.0.0"
    debug: bool = False

    # database settings
    database_url: str
    secret_key: str
    jwt_algorithm: str = "HS256"
    access_token_expire_minutes: int = 30

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")
    
settings = Settings()