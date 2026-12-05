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
