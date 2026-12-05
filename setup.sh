#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "$0")" && pwd)"
mk(){ mkdir -p "$ROOT/$(dirname "$1")"; }

mk app/providers/x; mk app/templates/x; mk app/static/x; mk db/x; mk supabase/functions/ingest-mail/x; mk worker/x

cat > "$ROOT/README.md" <<'EOF_000'
# igip — Instagram Copyright Auto-Submit (Supabase)

Har report ke liye naya temp mailbox, usi email se Meta IP form submit,
verification auto-confirm, admin panel me poora inbox archive.

## Setup
1. Supabase project, SQL editor me db/schema.sql
2. Private bucket `igip`
3. cp .env.example .env bharo
4. docker compose up -d --build
5. docker compose exec api python -m app.bootstrap
EOF_000

cat > "$ROOT/.env.example" <<'EOF_001'
SUPABASE_URL=https://xxxx.supabase.co
SUPABASE_SERVICE_KEY=
DB_URL=postgresql+asyncpg://postgres.REF:PASS@aws-0-REGION.pooler.supabase.com:6543/postgres
STORAGE_BACKEND=supabase
STORAGE_BUCKET=igip
REDIS_URL=redis://redis:6379/0
BOT_TOKEN=
ADMIN_PASSWORD=changeme
SECRET_KEY=change-me-long-random
FERNET_KEY=
MAIL_PROVIDER=catchall
MAIL_DOMAIN=yourdomain.com
INGEST_KEY=
CAPSOLVER_KEY=
PROXY_TEMPLATE=http://{user}-session-{job}:{pass}@proxy.example.com:8080
MAX_URLS=25
EOF_001

cat > "$ROOT/requirements.txt" <<'EOF_002'
aiogram==3.13.1
fastapi==0.115.0
uvicorn[standard]==0.30.6
sqlalchemy[asyncio]==2.0.35
asyncpg==0.29.0
celery[redis]==5.4.0
redis==5.0.8
httpx==0.27.2
playwright==1.47.0
bleach==6.1.0
cryptography==43.0.1
argon2-cffi==23.1.0
pydantic-settings==2.5.2
jinja2==3.1.4
itsdangerous==2.2.0
structlog==24.4.0
python-multipart==0.0.9
EOF_002

cat > "$ROOT/Dockerfile" <<'EOF_003'
FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1
RUN apt-get update && apt-get install -y --no-install-recommends \
    xvfb libnss3 libatk1.0-0 libatk-bridge2.0-0 libcups2 libdrm2 libxkbcommon0 \
    libxcomposite1 libxdamage1 libxfixes3 libxrandr2 libgbm1 libpango-1.0-0 \
    libcairo2 libasound2 fonts-liberation ca-certificates && rm -rf /var/lib/apt/lists/*
WORKDIR /srv
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt && python -m playwright install --with-deps chromium
COPY . .
EXPOSE 8000
EOF_003

cat > "$ROOT/docker-compose.yml" <<'EOF_004'
services:
  redis: { image: redis:7-alpine }
  api:
    build: .
    command: uvicorn app.api:app --host 0.0.0.0 --port 8000
    env_file: .env
    ports: ["8000:8000"]
  bot:
    build: .
    command: python -m app.bot
    env_file: .env
  submitter:
    build: .
    command: xvfb-run -a celery -A app.orch worker -Q submit -c 2
    env_file: .env
  mailer:
    build: .
    command: celery -A app.orch worker -Q mail -c 4
    env_file: .env
  house:
    build: .
    command: celery -A app.orch worker -Q house -c 1
    env_file: .env
  beat:
    build: .
    command: celery -A app.orch beat
    env_file: .env
EOF_004

cat > "$ROOT/db/schema.sql" <<'EOF_005'
create extension if not exists pgcrypto with schema extensions;
create extension if not exists citext with schema extensions;
create extension if not exists pg_trgm with schema extensions;

create table if not exists admin_users (
  id uuid primary key default gen_random_uuid(),
  email citext unique not null, pw_hash text not null,
  is_active bool default true, created_at timestamptz default now());

create table if not exists tg_users (
  id bigint primary key, username text, first_name text,
  is_blocked bool default false, created_at timestamptz default now());

create table if not exists proxies (
  id serial primary key, url text unique not null, country char(2) not null,
  state text default 'ready', fails int default 0, last_used timestamptz);

create table if not exists jobs (
  id uuid primary key default gen_random_uuid(),
  tg_user bigint references tg_users(id),
  status text not null default 'draft' check (status in
    ('draft','queued','running','captcha','verifying','submitted','failed','dead','cancelled')),
  claimant text not null check (claimant in ('owner','agent')),
  country char(2) not null, name text not null, owner_name text not null,
  addr_line1 text not null, addr_line2 text, city text not null,
  state_region text not null, postal text not null, phone text not null,
  contact_email text, work_desc text not null, work_url text,
  signature text not null, proof_key text, proxy_id int references proxies(id),
  attempts int default 0, created_at timestamptz default now(), finished_at timestamptz,
  constraint sig_matches_name check (signature = name));

create table if not exists targets (
  id bigserial primary key, job_id uuid references jobs(id) on delete cascade,
  url text not null, url_md5 text generated always as (md5(url)) stored,
  status text default 'pending', report_no text, screenshot_key text);
create unique index if not exists targets_dedupe on targets (url_md5, job_id);

create table if not exists mailboxes (
  id uuid primary key default gen_random_uuid(),
  job_id uuid unique not null references jobs(id) on delete cascade,
  provider text not null, address citext unique not null, password_enc text not null,
  status text not null default 'fresh' check (status in ('fresh','used','verified','expired','burned')),
  created_at timestamptz default now(), used_at timestamptz, verified_at timestamptz,
  expires_at timestamptz not null default now() + interval '14 days',
  last_polled_at timestamptz, last_uid text);
create index if not exists mbx_poll on mailboxes (status, last_polled_at)
  where status in ('fresh','used','verified');
create index if not exists mbx_expiry on mailboxes (expires_at) where status <> 'burned';

create table if not exists messages (
  id bigserial primary key, mailbox_id uuid not null references mailboxes(id) on delete cascade,
  s3_key text not null, subject text, from_addr text, from_name text,
  received_at timestamptz not null,
  category text not null default 'other' check (category in ('verify','report_no','followup','counternotice','other')),
  text_body text, html_body text, links jsonb default '[]'::jsonb, report_no text,
  is_read bool default false, created_at timestamptz default now());
alter table messages add column if not exists tsv tsvector generated always as
  (to_tsvector('simple', coalesce(subject,'') || ' ' || coalesce(text_body,''))) stored;
create index if not exists msg_fts on messages using gin (tsv);
create index if not exists msg_mbx on messages (mailbox_id, received_at desc);

create table if not exists captcha_attempts (
  id bigserial primary key, job_id uuid references jobs(id) on delete cascade,
  provider text, status text, err text, at timestamptz default now());

create table if not exists submissions (
  id bigserial primary key, job_id uuid references jobs(id) on delete cascade,
  target_id bigint references targets(id) on delete cascade, attempt int, proxy_id int,
  http_status int, result text, screenshot_key text,
  started_at timestamptz default now(), finished_at timestamptz);

create table if not exists audit_log (
  id bigserial primary key, admin_id uuid references admin_users(id),
  action text not null, entity text, entity_id text, meta jsonb, ip inet,
  at timestamptz default now());
create index if not exists audit_recent on audit_log (at desc);

create or replace function touch_mailbox() returns trigger as $$
begin
  if new.status <> old.status and new.status = 'used' and new.used_at is null then new.used_at := now(); end if;
  return new;
end $$ language plpgsql;
drop trigger if exists mbx_touch on mailboxes;
create trigger mbx_touch before update on mailboxes for each row execute function touch_mailbox();
EOF_005

cat > "$ROOT/app/__init__.py" <<'EOF_006'
EOF_006

cat > "$ROOT/app/config.py" <<'EOF_007'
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
    proxy_template: str = ""
    form_url: str = "https://help.meta.com/requests/1523801815366035/"
    max_urls: int = 25
    retention_days: int = 14

settings = Settings()
EOF_007

cat > "$ROOT/app/crypto.py" <<'EOF_008'
from cryptography.fernet import Fernet
from .config import settings
_f = Fernet(settings.fernet_key.encode())
def enc(v: str) -> str: return _f.encrypt(v.encode()).decode()
def dec(v: str) -> str: return _f.decrypt(v.encode()).decode()
EOF_008

cat > "$ROOT/app/db.py" <<'EOF_009'
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker
from .config import settings
engine = create_async_engine(settings.db_url, pool_pre_ping=True, pool_size=5,
    connect_args={"statement_cache_size": 0, "prepared_statement_cache_size": 0})
Session = async_sessionmaker(engine, expire_on_commit=False)
EOF_009

cat > "$ROOT/app/storage.py" <<'EOF_010'
import httpx
from .config import settings
BASE = settings.supabase_url.rstrip("/") + "/storage/v1/object"
HEAD = {"Authorization": "Bearer " + settings.supabase_service_key}
def _url(key: str) -> str: return BASE + "/" + settings.storage_bucket + "/" + key.lstrip("/")
async def put(key: str, data: bytes, content_type: str = "application/octet-stream") -> str:
    async with httpx.AsyncClient(timeout=60) as c:
        r = await c.post(_url(key), content=data,
            headers={**HEAD, "content-type": content_type, "x-upsert": "true"})
        r.raise_for_status()
    return key
async def get(key: str) -> bytes:
    async with httpx.AsyncClient(timeout=60) as c:
        r = await c.get(_url(key), headers=HEAD)
        r.raise_for_status()
        return r.content
EOF_010

cat > "$ROOT/app/models.py" <<'EOF_011'
import uuid
from datetime import datetime
from sqlalchemy import String, Integer, Boolean, Text, ForeignKey, DateTime, func
from sqlalchemy.dialects.postgresql import UUID, JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

class Base(DeclarativeBase): pass

class TgUser(Base):
    __tablename__ = "tg_users"
    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str | None] = mapped_column(String)
    first_name: Mapped[str | None] = mapped_column(String)
    is_blocked: Mapped[bool] = mapped_column(Boolean, default=False)

class Proxy(Base):
    __tablename__ = "proxies"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    url: Mapped[str] = mapped_column(Text, unique=True)
    country: Mapped[str] = mapped_column(String(2))
    state: Mapped[str] = mapped_column(Text, default="ready")
    fails: Mapped[int] = mapped_column(Integer, default=0)

class Job(Base):
    __tablename__ = "jobs"
    id: Mapped[uuid.UUID] = mapped_column(UUID, primary_key=True, default=uuid.uuid4)
    tg_user: Mapped[int | None] = mapped_column(ForeignKey("tg_users.id"))
    status: Mapped[str] = mapped_column(Text, default="draft")
    claimant: Mapped[str] = mapped_column(Text)
    country: Mapped[str] = mapped_column(String(2))
    name: Mapped[str] = mapped_column(Text)
    owner_name: Mapped[str] = mapped_column(Text)
    addr_line1: Mapped[str] = mapped_column(Text)
    addr_line2: Mapped[str | None] = mapped_column(Text)
    city: Mapped[str] = mapped_column(Text)
    state_region: Mapped[str] = mapped_column(Text)
    postal: Mapped[str] = mapped_column(Text)
    phone: Mapped[str] = mapped_column(Text)
    contact_email: Mapped[str | None] = mapped_column(Text)
    work_desc: Mapped[str] = mapped_column(Text)
    work_url: Mapped[str | None] = mapped_column(Text)
    signature: Mapped[str] = mapped_column(Text)
    proof_key: Mapped[str | None] = mapped_column(Text)
    proxy_id: Mapped[int | None] = mapped_column(ForeignKey("proxies.id"))
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

class Target(Base):
    __tablename__ = "targets"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    job_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("jobs.id", ondelete="CASCADE"))
    url: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text, default="pending")
    report_no: Mapped[str | None] = mapped_column(Text)
    screenshot_key: Mapped[str | None] = mapped_column(Text)

class Mailbox(Base):
    __tablename__ = "mailboxes"
    id: Mapped[uuid.UUID] = mapped_column(UUID, primary_key=True, default=uuid.uuid4)
    job_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("jobs.id", ondelete="CASCADE"), unique=True)
    provider: Mapped[str] = mapped_column(Text)
    address: Mapped[str] = mapped_column(Text, unique=True)
    password_enc: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text, default="fresh")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    last_polled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_uid: Mapped[str | None] = mapped_column(Text)

class Message(Base):
    __tablename__ = "messages"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    mailbox_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("mailboxes.id", ondelete="CASCADE"))
    s3_key: Mapped[str] = mapped_column(Text)
    subject: Mapped[str | None] = mapped_column(Text)
    from_addr: Mapped[str | None] = mapped_column(Text)
    from_name: Mapped[str | None] = mapped_column(Text)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    category: Mapped[str] = mapped_column(Text, default="other")
    text_body: Mapped[str | None] = mapped_column(Text)
    html_body: Mapped[str | None] = mapped_column(Text)
    links: Mapped[list] = mapped_column(JSONB, default=list)
    report_no: Mapped[str | None] = mapped_column(Text)
    is_read: Mapped[bool] = mapped_column(Boolean, default=False)

class Submission(Base):
    __tablename__ = "submissions"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    job_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("jobs.id", ondelete="CASCADE"))
    target_id: Mapped[int] = mapped_column(ForeignKey("targets.id", ondelete="CASCADE"))
    attempt: Mapped[int] = mapped_column(Integer)
    proxy_id: Mapped[int | None] = mapped_column(Integer)
    http_status: Mapped[int | None] = mapped_column(Integer)
    result: Mapped[str | None] = mapped_column(Text)
    screenshot_key: Mapped[str | None] = mapped_column(Text)

class AuditLog(Base):
    __tablename__ = "audit_log"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    admin_id: Mapped[uuid.UUID | None] = mapped_column(UUID)
    action: Mapped[str] = mapped_column(Text)
    entity: Mapped[str | None] = mapped_column(Text)
    entity_id: Mapped[str | None] = mapped_column(Text)
    meta: Mapped[dict | None] = mapped_column(JSONB)
    ip: Mapped[str | None] = mapped_column(Text)
EOF_011
