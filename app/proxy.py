import re
from datetime import datetime, timezone
from sqlalchemy import select, update
from .db import Session
from .models import Proxy, Job
def build(template: str, job_id: str):
    if not template: return None
    url = template.replace("{job}", job_id[:12])
    m = re.match(r"https?://([^:]+):([^@]+)@([^:]+):(\d+)", url)
    if not m: return None
    return {"server": "http://" + m.group(3) + ":" + m.group(4),
            "username": m.group(1), "password": m.group(2)}
async def assign(job_id, country):
    async with Session() as s:
        p = (await s.execute(select(Proxy).where(Proxy.state == "ready", Proxy.country == country)
            .order_by(Proxy.fails, Proxy.last_used.nullsfirst()).limit(1))).scalar_one_or_none()
        if p:
            p.state = "busy"
            p.last_used = datetime.now(timezone.utc)
            await s.execute(update(Job).where(Job.id == job_id).values(proxy_id=p.id))
            await s.commit(); return p
    return None
async def release(proxy_id, ok: bool):
    if not proxy_id: return
    async with Session() as s:
        await s.execute(update(Proxy).where(Proxy.id == proxy_id)
            .values(state="ready" if ok else "burned", fails=Proxy.fails + (0 if ok else 1)))
        await s.commit()
