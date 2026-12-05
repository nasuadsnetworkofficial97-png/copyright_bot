import uuid as _uuid
from pydantic_settings import BaseSettings, SettingsConfigDict

class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")
    instance_id: str = ""          # stable celery client id (restart-safe dedupe key)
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
    # orch / rate control
    submit_concurrency: int = 2     # per submitter worker (matches celery -c)
    min_seconds_between_submits: int = 900   # global rate limit between form submits
    dedupe_days: int = 7            # same target URL rejected for N days
    mail_poll_active: int = 5       # seconds between polls while a job is live
    mail_poll_idle: int = 60        # seconds between polls once submitted/expiring
    admin_chat_ids: str = ""        # comma-separated telegram ids for captcha fallback
    internal_token: str = ""        # shared secret for bot -> api internal calls
    log_json: bool = True

settings = Settings()
if not settings.instance_id:
    # stable across container restarts when INSTANCE_ID is set in .env; otherwise
    # per-process (celery uses it only as an idempotency hint, DB state is truth)
    settings.instance_id = _uuid.uuid4().hex[:12]
