import asyncio, re, random
from datetime import datetime, timezone
from playwright.async_api import async_playwright
from sqlalchemy import select, update
from .db import Session
from .models import Job, Target, Mailbox, Submission, CaptchaAttempt
from .config import settings
from . import proxy as px, captcha, storage
STEALTH = """
Object.defineProperty(navigator,'webdriver',{get:()=>undefined});
window.chrome={runtime:{}};
Object.defineProperty(navigator,'plugins',{get:()=>[1,2,3,4,5]});
const gp=WebGLRenderingContext.prototype.getParameter;
WebGLRenderingContext.prototype.getParameter=function(p){
 if(p===37445)return 'Intel Inc.'; if(p===37446)return 'Intel Iris OpenGL Engine';
 return gp.call(this,p);};
"""
async def human_scroll(page):
    for _ in range(3):
        await page.mouse.wheel(0, 400); await asyncio.sleep(0.4)
async def _next(page):
    await page.get_by_role("button", name=re.compile("^next$", re.I)).click()
    await page.wait_for_timeout(700)
async def _step_contact(page, job, email):
    await page.get_by_label(re.compile("full name", re.I)).fill(job.name)
    await page.get_by_label(re.compile("mailing address", re.I)).fill(job.addr_line1)
    if job.addr_line2:
        try: await page.get_by_label(re.compile("address line 2|second line", re.I)).fill(job.addr_line2)
        except Exception: pass
    await page.get_by_label(re.compile("^city", re.I)).fill(job.city)
    await page.get_by_label(re.compile("state|province|region", re.I)).fill(job.state_region)
    await page.get_by_label(re.compile("postal|zip", re.I)).fill(job.postal)
    await page.get_by_label(re.compile("phone", re.I)).fill(job.phone)
    await page.get_by_label(re.compile("^email", re.I)).fill(email)
    await page.get_by_label(re.compile("confirm.*email|re-?enter.*email", re.I)).fill(email)
    await _next(page)
async def _step_content(page, job, urls):
    await page.get_by_label(re.compile("description", re.I)).fill(job.work_desc)
    first = True
    for u in urls:
        if not first:
            await page.get_by_role("button", name=re.compile("add another", re.I)).click()
            await page.wait_for_timeout(400)
        inputs = page.get_by_label(re.compile("url|link", re.I))
        await inputs.nth(inputs.count() - 1).fill(u); first = False
    await _next(page)
async def _step_declare(page, job):
    for b in await page.get_by_role("checkbox").all():
        try: await b.check()
        except Exception: pass
    await page.get_by_label(re.compile("signature", re.I)).fill(job.signature)
    await _next(page)
async def _solve(page, job_id, proxy):
    key = await page.evaluate("""() => {
      const el=document.querySelector('[data-pkey],#FunCaptcha,iframe[src*="arkose"]');
      if(!el) return null; const s=el.getAttribute('data-pkey')||(el.src||'');
      const m=s.match(/public_key=([^&]+)/); return m?m[1]:(el.getAttribute('data-pkey')||null);}""")
    if not key: return True
    try:
        tok = await captcha.solve(page.url, key, proxy)
        await page.evaluate("""(t)=>{const i=document.getElementById('FunCaptcha-Token');
          if(i){i.value=t;i.dispatchEvent(new Event('change',{bubbles:true}));}
          window.postMessage(JSON.stringify({eventId:'challenge-complete',
          payload:{sessionToken:t}}),'*');}""", tok)
        async with Session() as s:
            s.add(CaptchaAttempt(job_id=job_id, provider="capsolver", status="ok"))
            await s.commit()
        return True
    except Exception as e:
        async with Session() as s:
            s.add(CaptchaAttempt(job_id=job_id, provider="capsolver", status="fail", err=str(e)[:300]))
            await s.commit()
        return False
async def run_job(job_id: str):
    async with Session() as s:
        job = (await s.execute(select(Job).where(Job.id == job_id))).scalar_one()
        mb = (await s.execute(select(Mailbox).where(Mailbox.job_id == job_id))).scalar_one()
        targets = (await s.execute(select(Target).where(Target.job_id == job_id))).scalars().all()
        urls = [t.url for t in targets]
        await s.execute(update(Job).where(Job.id == job_id).values(status="running"))
        await s.execute(update(Mailbox).where(Mailbox.id == mb.id).values(status="used"))
        await s.commit()
    p = await px.assign(job_id, job.country)
    proxy = px.build(settings.proxy_template, job_id) if settings.proxy_template else None
    ok = False
    async with async_playwright() as pw:
        br = await pw.chromium.launch(channel="chrome", headless=False,
            args=["--disable-blink-features=AutomationControlled"],
            proxy={"server": proxy["server"], "username": proxy["username"],
                   "password": proxy["password"]} if proxy else None)
        try:
            ctx = await br.new_context(locale="en-US", timezone_id="UTC",
                viewport={"width": 1366, "height": 768})
            await ctx.add_init_script(STEALTH)
            page = await ctx.new_page()
            await page.goto("https://www.instagram.com/", wait_until="domcontentloaded")
            await human_scroll(page)
            await page.goto(settings.form_url, wait_until="domcontentloaded")
            await page.get_by_role("radio", name="Copyright").check(); await _next(page)
            await page.get_by_role("radio", name="Instagram").check(); await _next(page)
            cb = page.get_by_role("combobox").first
            await cb.click(); await cb.fill(job.country); await page.wait_for_timeout(600)
            await page.keyboard.press("Enter"); await _next(page)
            await page.get_by_role("radio", name=re.compile(job.claimant, re.I)).check(); await _next(page)
            await _step_contact(page, job, mb.address)
            await _step_content(page, job, urls)
            await _step_declare(page, job)
            if not await _solve(page, job_id, proxy):
                await page.screenshot(path="/tmp/manual.png", full_page=True)
                await storage.put("manual/" + job_id + ".png",
                    open("/tmp/manual.png", "rb").read(), "image/png")
                async with Session() as s:
                    await s.execute(update(Job).where(Job.id == job_id).values(status="captcha"))
                    await s.commit()
                await asyncio.sleep(240)
            await page.get_by_role("button", name=re.compile("submit", re.I)).click()
            await page.wait_for_selector("text=/thank|received|submitted|report/i", timeout=90000)
            await page.screenshot(path="/tmp/proof.png", full_page=True)
            await storage.put("proof/" + job_id + ".png",
                open("/tmp/proof.png", "rb").read(), "image/png")
            ok = True
            async with Session() as s:
                for t in targets:
                    s.add(Submission(job_id=job_id, target_id=t.id, attempt=job.attempts,
                        proxy_id=p.id if p else None, http_status=200, result="submitted",
                        screenshot_key="proof/" + job_id + ".png",
                        finished_at=datetime.now(timezone.utc)))
                await s.commit()
        except Exception as e:
            async with Session() as s:
                t = targets[0] if targets else None
                if t is not None:
                    s.add(Submission(job_id=job_id, target_id=t.id, attempt=job.attempts,
                        proxy_id=p.id if p else None,
                        result="error: " + str(e)[:300], finished_at=datetime.now(timezone.utc)))
                await s.commit()
        finally:
            await br.close()
    await px.release(p.id if p else None, ok)
    async with Session() as s:
        if ok:
            await s.execute(update(Job).where(Job.id == job_id)
                .values(status="submitted", finished_at=datetime.now(timezone.utc)))
            await s.execute(update(Target).where(Target.job_id == job_id).values(status="submitted"))
        else:
            await s.execute(update(Job).where(Job.id == job_id).values(attempts=Job.attempts + 1))
            await s.execute(update(Job).where(Job.id == job_id, Job.attempts < 5).values(status="queued"))
            await s.execute(update(Job).where(Job.id == job_id, Job.attempts >= 5).values(status="dead"))
        await s.commit()
    return ok
async def click_verify(mailbox_id, links):
    t = next((l for l in links if re.search(r"meta|facebook|instagram", l, re.I)), links[0])
    async with async_playwright() as pw:
        br = await pw.chromium.launch(channel="chrome", headless=False)
        try:
            pg = await (await br.new_context()).new_page()
            await pg.goto(t, wait_until="domcontentloaded", timeout=60000)
            await pg.wait_for_timeout(3000)
        finally: await br.close()
