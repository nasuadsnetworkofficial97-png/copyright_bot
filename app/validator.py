"""Payload validation + normalisation (the `validator` service logic).

Pure functions — no DB access here. The API layer performs the duplicate check
(7-day target dedupe) because that needs queries; everything field-level lives
in this module so bot and API validate identically.

Rejects raise ValidationError(field, message) so the bot can echo back the
*exact* field that failed, per spec.
"""
import re
from dataclasses import dataclass, field
from urllib.parse import urlparse, urlunparse

# ISO-3166 alpha-2 (official list). Kept as a set for O(1) checks.
ISO_ALPHA2 = set("""
AD AE AF AG AI AL AM AO AQ AR AS AT AU AW AX AZ BA BB BD BE BF BG BH BI BJ BL BM
BN BO BQ BR BS BT BV BW BY BZ CA CC CD CF CG CH CI CK CL CM CN CO CR CU CV CW CX
CY CZ DE DJ DK DM DO DZ EC EE EG EH ER ES ET FI FJ FK FM FO FR GA GB GD GE GF GG
GH GI GL GM GN GP GQ GR GS GT GU GW GY HK HM HN HR HT HU ID IE IL IM IN IO IQ IR
IS IT JE JM JO JP KE KG KH KI KM KN KP KR KW KY KZ LA LB LC LI LK LR LS LT LU LV
LY MA MC MD ME MF MG MH MK ML MM MN MO MP MQ MR MS MT MU MV MW MX MY MZ NA NC NE
NF NG NI NL NO NP NR NU NZ OM PA PE PF PG PH PK PL PM PN PR PS PT PW PY QA RE RO
RS RU RW SA SB SC SD SE SG SH SI SJ SK SL SM SN SO SR SS ST SV SX SY SZ TC TD TF
TG TH TJ TK TL TM TN TO TR TT TV TW TZ UA UG UM US UY UZ VA VC VE VG VI VN VU WF
WS YE YT ZA ZM ZW
""".split())

TRACKING_PARAMS = re.compile(
    r"^(utm_|igshid$|igsh$|share_id$|fbclid$|gclid$|ref$|referrer$|source$|"
    r"feature$|can_app_link$|app$|hl$|locale$)", re.I)

EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$")
PHONE_RE = re.compile(r"^\+?[0-9][0-9 ()\-.]{5,18}$")
NAME_RE = re.compile(r"^[^0-9<>{};$#@\t]{2,120}$")

# Instagram post URL types accepted by the copyright form
_IG_PATH = re.compile(
    r"^/?(?:p|reel|reels|tv|stories)/[^/?#\s]+(?:/[^/?#\s]*)*/?$", re.I)


class ValidationError(ValueError):
    def __init__(self, f: str, msg: str):
        self.field, self.msg = f, msg
        super().__init__(f"{f}: {msg}")

    def as_dict(self) -> dict:
        return {"field": self.field, "error": self.msg}


def norm_url(raw: str) -> str:
    """Normalise an instagram.com target URL: https scheme, lowercase host,
    strip query tracking params + fragment + trailing junk."""
    u = (raw or "").strip().strip("<>").strip('"').strip("'")
    if not u:
        raise ValidationError("url", "empty url")
    if not u.lower().startswith(("http://", "https://")):
        u = "https://" + u.lstrip("/")
    try:
        p = urlparse(u)
    except ValueError as e:
        raise ValidationError("url", f"unparseable: {e}") from None
    host = (p.hostname or "").lower()
    if host in ("www.instagram.com", "instagram.com", "m.instagram.com"):
        host = "www.instagram.com"
    elif host.endswith(".instagram.com"):
        host = "www.instagram.com"
    if host != "www.instagram.com":
        raise ValidationError("url", f"host must be instagram.com, got {host or '?'}")
    if not _IG_PATH.match(p.path or "/"):
        raise ValidationError("url",
            "path must be /p/<code>, /reel/<code>, /tv/<code> or /stories/<user>/<n>")
    keep = [(k, v) for k, v in _parse_qs(p.query) if not TRACKING_PARAMS.match(k)]
    # /stories/<user>/<id>/ must keep both segments; others collapse to the code
    bits = [b for b in (p.path or "").split("/") if b]
    kind = bits[0].lower() if bits else ""
    if kind == "stories" and len(bits) >= 3:
        path = f"/stories/{bits[1]}/{bits[2]}/"
    elif kind in ("p", "reel", "reels", "tv") and len(bits) >= 2:
        path = f"/{bits[0]}/{bits[1]}/"
    else:
        path = (p.path or "/").rstrip("/") + "/"
    return urlunparse(("https", host, path, "", "&".join(f"{k}={v}" for k, v in keep), ""))


def _parse_qs(q: str) -> list[tuple[str, str]]:
    out = []
    for part in q.split("&"):
        if not part:
            continue
        k, _, v = part.partition("=")
        out.append((k, v))
    return out


def clean_urls(lines: list[str] | str, max_urls: int = 25) -> tuple[list[str], list[str]]:
    """Split newline/space separated input, normalise each, dedupe preserving
    order. Returns (accepted, rejected_reasons). Never raises on individual bad
    urls so the bot can show 'kept N, dropped M'."""
    if isinstance(lines, str):
        lines = re.split(r"[\n,\s]+", lines)
    ok: list[str] = []
    errs: list[str] = []
    seen: set[str] = set()
    for raw in lines:
        raw = raw.strip()
        if not raw:
            continue
        try:
            n = norm_url(raw)
        except ValidationError as e:
            errs.append(f"{raw[:60]} -> {e.msg}")
            continue
        if n not in seen:
            seen.add(n); ok.append(n)
    if not ok:
        errs.insert(0, "no valid instagram.com target urls found")
    return ok[:max_urls], errs


def norm_country(raw: str) -> str:
    c = (raw or "").strip().upper().replace(" ", "")
    if len(c) == 2 and c.isalpha():
        c2 = c
    else:
        # tiny name map for the common verbal answers the bot receives
        names = {"INDIA": "IN", "USA": "US", "UNITED STATES": "US", "UK": "GB",
                 "UNITED KINGDOM": "GB", "CANADA": "CA", "BRAZIL": "BR",
                 "GERMANY": "DE", "FRANCE": "FR", "SPAIN": "ES", "ITALY": "IT",
                 "TURKEY": "TR", "PAKISTAN": "PK", "BANGLADESH": "BD",
                 "INDONESIA": "ID", "AUSTRALIA": "AU", "MEXICO": "MX"}
        c2 = names.get(c.title().upper(), c)
    if len(c2) != 2 or not c2.isalpha() or c2 not in ISO_ALPHA2:
        raise ValidationError("country", "must be ISO-3166 alpha-2 (e.g. IN, US)")
    return c2


def norm_email(raw: str, f: str = "email") -> str:
    e = (raw or "").strip().lower()
    if not EMAIL_RE.match(e) or len(e) > 254:
        raise ValidationError(f, "invalid email address")
    return e


def norm_phone(raw: str) -> str:
    p = re.sub(r"[^\d+]", "", raw or "")
    if not PHONE_RE.match(p.replace(" ", "")):
        raise ValidationError("phone", "digits only, optional leading +, 6-19 chars")
    return p


def norm_name(raw: str, f: str = "name") -> str:
    n = re.sub(r"\s+", " ", (raw or "").strip())
    if not NAME_RE.match(n):
        raise ValidationError(f, "letters/spaces only, 2-120 chars")
    return n


def norm_addr_lines(text: str) -> tuple[str, str | None, str]:
    """Address must have at least 3 lines: line1, line2(optional-but-counted),
    city. Returns (line1, line2, city) with remainder folded into line2."""
    lines = [l.strip() for l in re.split(r"\r?\n", text or "") if l.strip()]
    if len(lines) < 3:
        raise ValidationError("address", "need at least 3 lines (street, area, city)")
    return lines[0], ", ".join(lines[1:-1]) or None, lines[-1]


def norm_postal(raw: str, country: str) -> str:
    z = re.sub(r"[^0-9A-Za-z \-]", "", (raw or "").strip()).upper()
    if not z:
        raise ValidationError("postal", "required")
    # generic sanity: 3-10 alnum chars w/ optional spaces/dashes
    if not re.match(r"^[0-9A-Z][0-9A-Z \-]{2,9}[0-9A-Z]$", z):
        raise ValidationError("postal", "looks malformed (3-10 chars)")
    us = country == "US"
    if us and not re.match(r"^\d{5}(-\d{4})?$", z):
        raise ValidationError("postal", "US ZIP must be 12345 or 12345-6789")
    if not us and len(z.replace(" ", "")) < 3:
        raise ValidationError("postal", "too short")
    return z


@dataclass
class Payload:
    tg_user: int | None = None
    claimant: str = "owner"
    country: str = ""
    name: str = ""
    owner_name: str = ""
    addr_line1: str = ""
    addr_line2: str | None = None
    city: str = ""
    state_region: str = ""
    postal: str = ""
    phone: str = ""
    contact_email: str = ""      # user's real email — display only, never submitted
    submit_email: str = ""        # temp mailbox actually used (filled by orch)
    work_desc: str = ""
    work_url: str | None = None
    signature: str = ""
    target_urls: list[str] = field(default_factory=list)
    proof_key: str | None = None

    def to_job_kwargs(self) -> dict:
        d = {k: v for k, v in self.__dict__.items()
             if k not in ("target_urls", "submit_email")}
        return d


def validate(p: Payload, max_urls: int = 25) -> Payload:
    """Full-field validation + normalisation, raising ValidationError(field)."""
    p.claimant = (p.claimant or "").strip().lower()
    if p.claimant not in ("owner", "agent"):
        raise ValidationError("claimant", "must be owner or agent")
    p.country = norm_country(p.country)
    p.name = norm_name(p.name, "name")
    p.owner_name = norm_name(p.owner_name, "owner_name")
    if p.claimant == "owner" and p.owner_name.lower() != p.name.lower():
        # when filing as the owner, rights-holder name should match the filer
        p.owner_name = p.name
    p.addr_line1, p.addr_line2, p.city = norm_addr_lines(
        "\n".join(x for x in (p.addr_line1, p.addr_line2, p.city) if x))
    p.state_region = re.sub(r"\s+", " ", (p.state_region or "").strip())
    if not p.state_region:
        raise ValidationError("state_region", "state/province is required")
    p.postal = norm_postal(p.postal, p.country)
    p.phone = norm_phone(p.phone)
    p.contact_email = norm_email(p.contact_email, "contact_email")
    if len((p.work_desc or "").strip()) < 10:
        raise ValidationError("work_desc", "describe the copyrighted work (min 10 chars)")
    p.work_desc = p.work_desc.strip()[:2000]
    if p.work_url:
        p.work_url = norm_url(p.work_url)
    # signature must exactly equal full name (schema also enforces via CHECK)
    sig = re.sub(r"\s+", " ", (p.signature or "").strip())
    if sig.lower() != p.name.lower():
        raise ValidationError("signature",
            f"signature must exactly match full name ({p.name!r})")
    p.signature = sig
    urls: list[str] = []
    errs: list[str] = []
    for u in p.target_urls:
        try:
            urls.append(norm_url(u))
        except ValidationError as e:
            errs.append(f"{u[:60]} -> {e.msg}")
    if errs:
        raise ValidationError("target_urls", "; ".join(errs[:5]))
    urls = list(dict.fromkeys(urls))
    if not urls:
        raise ValidationError("target_urls", "at least one instagram.com URL required")
    if len(urls) > max_urls:
        raise ValidationError("target_urls", f"max {max_urls} URLs per job")
    p.target_urls = urls
    return p


def chunk_urls(urls: list[str], size: int = 25) -> list[list[str]]:
    """Split >max_urls batches into multiple jobs (bot auto-chunks)."""
    return [urls[i:i + size] for i in range(0, len(urls), size)]
