import asyncio
from datetime import datetime, timezone, timedelta
from celery import Celery
from celery.schedules import crontab
from sqlalchemy import select, update, text
from .config import settings
from .db import Session
from .models import Mailbox
from .crypto import dec
from .providers import get_provider
from . import mailer, submitter
celery = Celery("igip", broker=settings.redis_url, backend=settings.redis_url)
celery.conf.task_routes = {"app.orch.submit_job": {"queue": "submit"},
    "app.orch.mail_tick": {"queue": "mail"}, "app.orch.housekeep": {"queue": "house"}}
celery.conf.beat_schedule = {"mail-tick": {"task": "app.orch.mail_tick", "schedule": 15.0},
    "house": {"task": "app.orch.housekeep", "schedule": crontab(minute="*/10")}}
@celery.task(name="app.orch.submit_job", bind=True, max_retries=3)
def submit_job(self, job_id):
    try: asyncio.run(submitter.run_job(job_id))
    except Exception as e: raise self.retry(exc=e, countdown=600)
@celery.task(name="app.orch.mail_tick")
def mail_tick(): asyncio.run(_mail_tick())
async def _mail_tick():
    prov = get_provider()
    now = datetime.now(timezone.utc)
    async with Session() as s:
        rows = (await s.execute(select(Mailbox)
            .where(Mailbox.status.in_(("fresh","used","verified")),
                   Mailbox.expires_at > now)
            .where((Mailbox.last_polled_at.is_(None)) |
                   (Mailbox.last_polled_at < now - timedelta(seconds=15)))
            .limit(50))).scalars().all()
    for mb in rows:
        try:
            msgs = await prov.poll(mb.address, dec(mb.password_enc), mb.last_uid)
            for m in msgs: await mailer.ingest(str(mb.id), m.raw_eml, m.received_at)
            async with Session() as s:
                await s.execute(update(Mailbox).where(Mailbox.id == mb.id).values(
                    last_polled_at=datetime.now(timezone.utc),
                    last_uid=max(map(str, [mb.last_uid or "", *(str(m.uid) for m in msgs)])) if msgs else mb.last_uid))
                await s.commit()
        except Exception:
            async with Session() as s:
                await s.execute(update(Mailbox).where(Mailbox.id == mb.id)
                    .values(last_polled_at=datetime.now(timezone.utc)))
                await s.commit()
@celery.task(name="app.orch.housekeep")
def housekeep(): asyncio.run(_house())
async def _house():
    now = datetime.now(timezone.utc)
    async with Session() as s:
        await s.execute(update(Mailbox)
            .where(Mailbox.status.in_(("fresh","used","verified")),
                   Mailbox.expires_at < now).values(status="expired"))
        # only reclaim proxies stuck busy from crashed workers; a live submit can
        # hold one for ~10 min (captcha wait + submit timeout), so leave fresh rows alone
        await s.execute(text("update proxies set state='ready' where state='busy' "
                             "and last_used < now() - interval '30 minutes'"))
        await s.commit()
def enqueue(job_id): submit_job.delay(job_id)
