from pydantic_settings import BaseSettings, SettingsConfigDict

class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")
    db_url: str
    redis_url: str = "redis://redis:6379/0"
    supabase_url: str = ""
    supabase_service_key: str = ""
    storage_backend: str = "supabase"
    storage_bucket: str = "igip"
    bot_token: str = ""
    admin_password: str = "changeme"
    secret_key: str = "dev"
    fernet_key: str
    ingest_key: str = ""
    capsolver_key: str = ""
    mail_provider: str = "catchall"
    mail_domain: str = "example.com"
    mail_host: str = ""
    mail_port: int = 993
    mail_ssl: bool = True
    mail_user: str = ""
    mail_password: str = ""
    proxy_template: str = ""
    form_url: str = "https://help.meta.com/requests/1523801815366035/"
    max_urls: int = 25
    retention_days: int = 14

settings = Settings()
