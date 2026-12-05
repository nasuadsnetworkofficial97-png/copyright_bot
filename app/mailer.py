import email
import email.policy
import email.utils
import re
import uuid
from datetime import datetime, timezone
from urllib.parse import unquote

import bleach
from sqlalchemy import select

from .db import Session
from .models import Mailbox, Message
from . import storage

ALLOWED_TAGS = ["a", "b", "i", "em", "strong", "u", "p", "br", "div", "span",
                "ul", "ol", "li", "table", "thead", "tbody", "tr", "td", "th",
                "h1", "h2", "h3", "h4", "img", "pre", "blockquote"]
ALLOWED_ATTRS = {"a": ["href", "title"], "img": ["src", "alt", "width", "height"],
                 "*": ["align", "bgcolor"]}
# NB: 'style' is deliberately not allowed — bleach would need a CssSanitizer for it.
_REPORT_RE = re.compile(r"\b(?:report|case|request)[\s#:-]*(\d{6,12})\b", re.I)
_VERIFY_RE = re.compile(r"verif|confirm|validat", re.I)
_COUNTER_RE = re.compile(r"counter[\s-]?notice|restor", re.I)
_FOLLOWUP_RE = re.compile(r"follow[\s-]?up|additional information|still waiting", re.I)


def _aware(dt: datetime | None) -> datetime:
    if dt is None:
        return datetime.now(timezone.utc)
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _category(msg, subject: str, text: str) -> str:
    blob = f"{subject} {text}"
    if _VERIFY_RE.search(blob):
        return "verify"
    if _COUNTER_RE.search(blob):
        return "counternotice"
    if _REPORT_RE.search(blob):
        return "report_no"
    if _FOLLOWUP_RE.search(blob):
        return "followup"
    return "other"


def parse(raw: bytes) -> dict:
    msg = email.message_from_bytes(raw, policy=email.policy.default)
    subject = str(msg.get("Subject") or "")[:500]
    try:  # a malformed From: header must not break ingestion of the whole mail
        addr, name = email.utils.parseaddr(str(msg.get("From") or ""))
    except Exception:
        addr, name = "", ""
    try:
        received = email.utils.parsedate_to_datetime(msg.get("Date"))
    except (ValueError, TypeError):
        received = None
    text_body, html_body = None, None
    try:
        body = msg.get_body(preferencelist=("plain", "html"))
        if body is not None:
            if body.get_content_type() == "text/plain":
                text_body = body.get_content()
            else:
                html_body = body.get_content()
        for part in msg.walk():
            if part.get_content_maintype() == "multipart":
                continue
            ctype = part.get_content_type()
            if ctype == "text/plain" and text_body is None:
                text_body = part.get_content()
            elif ctype == "text/html" and html_body is None:
                html_body = part.get_content()
    except Exception:
        pass  # malformed MIME: keep headers only, raw .eml is still archived
    links: list[str] = []
    src = html_body or text_body or ""
    for m in re.finditer(r'href=["\']([^"\']+)', src):
        links.append(m.group(1))
    links += re.findall(r"https?://[^\s\"'<>()]+", text_body or "")
    seen, deduped = set(), []
    for l in links:
        l = unquote(l).rstrip("&.,;)") if l.startswith("https://www.google.com/url?") else l.rstrip("&.,;)")
        m = re.search(r"[?&]q=([^&]+)", l)
        if l.startswith("https://www.google.com/url") and m:
            l = unquote(m.group(1))
        if l not in seen:
            seen.add(l); deduped.append(l)
    rn = _REPORT_RE.search(f"{subject} {text_body or ''}")
    clean_html = (bleach.clean(html_body, tags=ALLOWED_TAGS, attributes=ALLOWED_ATTRS,
                               strip=True) if html_body else None)
    return {"subject": subject, "from_addr": addr.lower() or None, "from_name": name or None,
            "received_at": _aware(received), "text_body": text_body, "html_body": clean_html,
            "links": deduped[:100], "report_no": rn.group(1) if rn else None,
            "_msg": msg}


async def ingest(mailbox_id: str, raw: bytes, received_at: datetime | None = None) -> int | None:
    """Store one RFC822 message for a mailbox; returns the new Message id
    (None when it's a duplicate we already archived)."""
    parsed = parse(raw)
    async with Session() as s:
        mb = (await s.execute(select(Mailbox).where(Mailbox.id == mailbox_id))).scalar_one_or_none()
        if mb is None:
            return None
        mid = uuid.uuid4().hex
        key = f"mail/{mailbox_id}/{mid}.eml"
        await storage.put(key, raw, "message/rfc822")
        dup = (await s.execute(select(Message.id).where(
            Message.mailbox_id == mb.id, Message.s3_key == key))).first()
        if dup:
            return dup[0]
        cat = _category(parsed["_msg"], parsed["subject"] or "", parsed["text_body"] or "")
        row = Message(mailbox_id=mb.id, s3_key=key, subject=parsed["subject"],
                      from_addr=parsed["from_addr"], from_name=parsed["from_name"],
                      received_at=_aware(received_at or parsed["received_at"]),
                      category=cat, text_body=parsed["text_body"], html_body=parsed["html_body"],
                      links=parsed["links"], report_no=parsed["report_no"])
        s.add(row)
        if cat == "verify" and mb.status == "fresh":
            mb.status = "used"  # trigger stamps used_at
        await s.commit()
        return row.id
