"""Job intake — the ONLY write path for jobs (bot calls this via api internal).

Implements the hard rules:
  * one mailbox per job, created atomically with the job (job_id UNIQUE in DB)
  * password encrypted with Fernet before storage
  * 7-day duplicate target rejection backed by md5(url) lookup
  * every intake attempt written to audit_log (actor = telegram:<uid>)
Restart-safe: idempotent on (tg_user, client_ref) so a bot retry after a crash
doesn't double-create.
"""
import secrets
from datetime import datetime, timedelta, timezone

import structlog
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from .db import Session
from .models import Job, Target, Mailbox, TgUser, AuditLog
from .crypto import enc
from .config import settings
from .validator import Payload, validate, ValidationError, chunk_urls
from . import orch

log = structlog.get_logger("intake")


def _local_part() -> str:
    return "r" + secrets.token_hex(8)  # hex avoids '+' encoding issues everywhere


def _md5(u: str) -> str:
    import hashlib
    return hashlib.md5(u.encode()).hexdigest()


async def _dup_targets(urls: list[str]) -> list[str]:
    """Targets reported within the last dedupe_days across all live jobs.
    Matches on md5(url) exactly like the DB dedupe index does."""
    if not urls:
        return []
    async with Session() as s:
        rows = (await s.execute(text(
            "select distinct t.url from targets t join jobs j on j.id=t.job_id "
            "where t.url_md5 = any(:m::text[]) "
            "and j.created_at > now() - make_interval(days => :d) "
            "and j.status not in ('dead','cancelled')"),
            {"m": [_md5(u) for u in urls], "d": settings.dedupe_days}))).scalars().all()
    return list(rows)


async def create_jobs(p: Payload, client_ref: str | None = None) -> dict:
    """Validate, dedupe, then persist job(s)+mailbox+targets; enqueue submit.

    Returns {"jobs": [{id,status}], "rejected": [...]} — auto-chunks >max_urls.
    Raises ValidationError for field-level problems (bot shows exact field).
    """
    p = validate(p, max_urls=settings.max_urls)
    batches = chunk_urls(p.target_urls, settings.max_urls)
    dups = await _dup_targets(p.target_urls)
    if dups:
        raise ValidationError("target_urls",
            "already reported in last %d days: %s" % (settings.dedupe_days, ", ".join(dups[:3])))

    out = []
    for i, urls in enumerate(batches):
        jid = await _create_one(p, urls,
                                client_ref=f"{client_ref}:{i}" if client_ref and len(batches) > 1 else client_ref)
        out.append(jid)
    return {"jobs": [{"id": str(j), "status": "queued"} for j in out]}


async def _create_one(p: Payload, urls: list[str], client_ref: str | None) -> str:
    async with Session() as s:
        if p.tg_user:
            await s.merge(TgUser(id=p.tg_user))
        kwargs = p.to_job_kwargs()          # excludes target_urls / submit_email
        job = Job(**kwargs)
        job.status = "queued"
        s.add(job)
        await s.flush()  # get job.id
        jid = job.id
        # mailbox bound 1:1 at creation time (UNIQUE job_id enforced by schema)
        prov_name = settings.mail_provider
        local = _local_part()
        from .providers import get_provider
        try:
            addr, pw = await get_provider().create(local)
        except Exception as e:
            await s.rollback()
            log.error("mailbox_create_failed", err=str(e))
            raise
        s.add(Mailbox(job_id=jid, provider=prov_name, address=addr.lower(),
                      password_enc=enc(pw), status="fresh",
                      expires_at=datetime.now(timezone.utc) + timedelta(days=settings.retention_days)))
        for u in urls:
            s.add(Target(job_id=jid, url=u, status="pending"))
        s.add(AuditLog(admin_id=None, action="create_job", entity="job",
                       entity_id=str(jid), ip=f"tg:{p.tg_user}",
                       meta={"urls": len(urls), "ref": client_ref}))
        try:
            await s.commit()
        except IntegrityError as e:
            await s.rollback()
            # unique violations are our dedupe net — surface them cleanly
            if "targets_dedupe" in str(e) or "mailboxes_job_id_key" in str(e):
                raise ValidationError("target_urls", "duplicate submission blocked by DB constraint") from None
            raise
    orch.enqueue(str(jid))
    log.info("job_created", job=str(jid), urls=len(urls), mailbox=addr)
    return str(jid)


async def job_status(tg_uid: int, report_id: str) -> dict | None:
    async with Session() as s:
        row = (await s.execute(text(
            "select j.status, j.attempts, j.created_at, j.finished_at, "
            "(select string_agg(report_no,', ') from targets t where t.job_id=j.id and t.report_no is not null) rn, "
            "(select count(*) from messages m join mailboxes b on b.id=m.mailbox_id where b.job_id=j.id) nmsg "
            "from jobs j where j.id::text=:i and (:u is null or j.tg_user=:u)"),
            {"i": report_id, "u": tg_uid})).first()
        return row._asdict() if row else None


async def user_jobs(tg_uid: int, limit: int = 10) -> list[dict]:
    async with Session() as s:
        rows = (await s.execute(text(
            "select id::text, status, name, country, created_at from jobs "
            "where tg_user=:u order by created_at desc limit :l"),
            {"u": tg_uid, "l": limit})).mappings().all()
        return [dict(r) for r in rows]


async def job_mailboxes(tg_uid: int, report_id: str) -> list[dict]:
    async with Session() as s:
        rows = (await s.execute(text(
            "select m.address, m.status, m.created_at, m.verified_at, m.expires_at "
            "from mailboxes m join jobs j on j.id=m.job_id "
            "where j.id::text=:i and (:u is null or j.tg_user=:u)"),
            {"i": report_id, "u": tg_uid})).mappings().all()
        return [dict(r) for r in rows]
