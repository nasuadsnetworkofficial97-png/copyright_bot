import io, base64, email, email.utils
from datetime import datetime, timezone
from fastapi import FastAPI, Request, Form, Depends, HTTPException
from fastapi.responses import HTMLResponse, RedirectResponse, StreamingResponse
from fastapi.templating import Jinja2Templates
from fastapi.staticfiles import StaticFiles
from itsdangerous import URLSafeTimedSerializer
from argon2 import PasswordHasher
from sqlalchemy import select, func, desc, update, text
from .db import Session
from .models import Job, Mailbox, Message, AuditLog
from .config import settings
from . import orch, storage, mailer
app = FastAPI(title="igip admin")
app.mount("/static", StaticFiles(directory="app/static"), name="static")
tpl = Jinja2Templates(directory="app/templates")
signer = URLSafeTimedSerializer(settings.secret_key)
ph = PasswordHasher()
def current(r: Request):
    c = r.cookies.get("s")
    if not c: return None
    try: return signer.loads(c, max_age=86400)
    except Exception: return None
def guard(r: Request):
    if not current(r): raise HTTPException(303, headers={"Location": "/login"})
async def audit(s, a, act, ent=None, eid=None, ip=None):
    s.add(AuditLog(admin_id=a, action=act, entity=ent, entity_id=eid, ip=ip))
@app.get("/login", response_class=HTMLResponse)
async def login_page(r: Request): return tpl.TemplateResponse("login.html", {"request": r})
@app.post("/login")
async def login(r: Request, email: str = Form(...), password: str = Form(...)):
    async with Session() as s:
        row = (await s.execute(text("select id,pw_hash from admin_users where email=:e and is_active"),
            {"e": email})).first()
        if not row or not ph.verify(row.pw_hash, password):
            return RedirectResponse("/login?e=1", 303)
        s.add(AuditLog(admin_id=row.id, action="login", ip=r.client.host)); await s.commit()
    resp = RedirectResponse("/", 303)
    resp.set_cookie("s", signer.dumps(str(row.id)), httponly=True, samesite="lax")
    return resp
@app.get("/", response_class=HTMLResponse)
async def dash(r: Request, a=Depends(guard)):
    async with Session() as s:
        c = {x: (await s.execute(select(func.count()).select_from(Job).where(Job.status == x))).scalar()
             for x in ("queued","running","captcha","submitted","failed","dead")}
        m = {x: (await s.execute(select(func.count()).select_from(Mailbox).where(Mailbox.status == x))).scalar()
             for x in ("fresh","used","verified","expired")}
    return tpl.TemplateResponse("dashboard.html", {"request": r, "counts": c, "mbx": m})
@app.get("/jobs", response_class=HTMLResponse)
async def jobs(r: Request, a=Depends(guard), status: str | None = None):
    async with Session() as s:
        st = select(Job).order_by(desc(Job.created_at)).limit(200)
        if status: st = st.where(Job.status == status)
        rows = (await s.execute(st)).scalars().all()
        await audit(s, a, "view_jobs", "jobs", status, r.client.host); await s.commit()
    return tpl.TemplateResponse("jobs.html", {"request": r, "jobs": rows, "status": status})
@app.get("/mailboxes", response_class=HTMLResponse)
async def mailboxes(r: Request, a=Depends(guard), status: str | None = None):
    async with Session() as s:
        st = (select(Mailbox, func.count(Message.id).label("n"))
              .outerjoin(Message, Message.mailbox_id == Mailbox.id)
              .group_by(Mailbox.id).order_by(desc(Mailbox.created_at)).limit(300))
        if status: st = st.where(Mailbox.status == status)
        rows = (await s.execute(st)).all()
        await audit(s, a, "view_mailboxes", "mailboxes", status, r.client.host); await s.commit()
    return tpl.TemplateResponse("mailboxes.html", {"request": r, "rows": rows, "status": status})
@app.get("/mailboxes/{mid}", response_class=HTMLResponse)
async def inbox(r: Request, mid: str, a=Depends(guard)):
    async with Session() as s:
        mb = (await s.execute(select(Mailbox).where(Mailbox.id == mid))).scalar_one_or_none()
        if not mb: raise HTTPException(404)
        msgs = (await s.execute(select(Message).where(Message.mailbox_id == mid)
                .order_by(desc(Message.received_at)))).scalars().all()
        await s.execute(update(Message).where(Message.mailbox_id == mid).values(is_read=True))
        await audit(s, a, "view_inbox", "mailbox", mid, r.client.host); await s.commit()
    return tpl.TemplateResponse("inbox.html", {"request": r, "mb": mb, "msgs": msgs})
@app.get("/mailboxes/{mid}/raw/{msgid}")
async def raw(r: Request, mid: str, msgid: int, a=Depends(guard)):
    async with Session() as s:
        m = (await s.execute(select(Message).where(Message.id == msgid,
                Message.mailbox_id == mid))).scalar_one_or_none()
        if not m: raise HTTPException(404)  # don't leak other mailboxes' .eml files
        await audit(s, a, "download_raw", "message", str(msgid), r.client.host)
        await s.commit()
    return StreamingResponse(io.BytesIO(await storage.get(m.s3_key)),
        media_type="message/rfc822", headers={"Content-Disposition": "attachment"})
@app.post("/jobs/{jid}/retry")
async def retry(jid: str, r: Request, a=Depends(guard)):
    async with Session() as s:
        res = await s.execute(update(Job).where(Job.id == jid).values(status="queued", attempts=0))
        if not res.rowcount: raise HTTPException(404)  # unknown id -> no orphaned celery task
        await audit(s, a, "retry_job", "job", jid, r.client.host); await s.commit()
    orch.enqueue(jid); return RedirectResponse("/jobs", 303)
@app.get("/audit", response_class=HTMLResponse)
async def audit_page(r: Request, a=Depends(guard)):
    async with Session() as s:
        rows = (await s.execute(select(AuditLog).order_by(desc(AuditLog.at)).limit(300))).scalars().all()
    return tpl.TemplateResponse("audit.html", {"request": r, "rows": rows})
@app.post("/hooks/mail")
async def hook(r: Request):
    j = await r.json()
    if settings.ingest_key and j.get("key") != settings.ingest_key: raise HTTPException(401)
    raw = base64.b64decode(j["raw_b64"])
    async with Session() as s:
        mb = (await s.execute(select(Mailbox).where(Mailbox.address == j["to"].lower()))).scalar_one_or_none()
        # citext lookup matches case-insensitively, but the RFC5322 To: header is
        # usually mixed-case, so also match the local part case-insensitively.
        if not mb:
            want = j["to"].lower().split("@")[0]
            for cand in (await s.execute(select(Mailbox))).scalars():
                if cand.address.lower().split("@")[0] == want:
                    mb = cand; break
        if not mb: return {"ok": False}
        # Prefer the envelope/worker timestamp; fall back to the Date header, then now.
        when = None
        if j.get("received_at"):
            try: when = datetime.fromisoformat(j["received_at"])
            except ValueError: pass
        if when is None:
            hdr = email.message_from_bytes(raw).get("Date")
            if hdr:
                try: when = email.utils.parsedate_to_datetime(hdr)
                except (ValueError, TypeError): when = None
        if when is None: when = datetime.now(timezone.utc)
        await mailer.ingest(str(mb.id), raw, when)
    return {"ok": True}
