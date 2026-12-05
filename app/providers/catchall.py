import asyncio
from datetime import datetime, timezone
from imap_tools import MailBox, A

from ..config import settings
from .base import MailMessage, MailProvider, _reap_children


def _to_naive_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is None:  # assume UTC when the server omits an offset
        return dt
    return dt.astimezone(timezone.utc).replace(tzinfo=None)


class CatchallProvider(MailProvider):
    """One shared IMAP mailbox on a catch-all domain; each job gets its own
    local part (user+jobhash@domain), so 'create' is a no-op and polling uses
    per-address SEARCH criteria instead of per-mailbox logins."""

    def __init__(self):
        self.host = getattr(settings, "mail_host", "") or ""
        self.user = getattr(settings, "mail_user", "") or ""
        self.password = getattr(settings, "mail_password", "") or ""
        self.port = int(getattr(settings, "mail_port", 0) or 993)
        self.ssl = bool(getattr(settings, "mail_ssl", True))

    async def create(self, local_part: str) -> tuple[str, str]:
        # No provisioning needed: MX + catch-all means any local part receives.
        addr = f"{local_part}@{settings.mail_domain}"
        return addr.lower(), self.password

    async def poll(self, address: str, password: str,
                   last_uid: str | None) -> list[MailMessage]:
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(None, self._poll_sync, address, last_uid)

    def _poll_sync(self, address: str, last_uid: str | None) -> list[MailMessage]:
        local = address.split("@", 1)[0].lower()
        out: list[MailMessage] = []
        with MailBox(self.host, self.port, self.ssl).login(
                self.user, self.password, initial_folder="INBOX") as mb:
            criteria = A(to=local, sub_j=local)
            for msg in mb.fetch(criteria, mark_seen=False):
                uid = str(msg.uid)
                if last_uid and uid <= str(last_uid):
                    continue
                out.append(MailMessage(uid=uid, raw_eml=msg.raw,
                                       received_at=_to_naive_utc(msg.date)
                                       or datetime.now(timezone.utc)))
        return out

    async def run(self, address: str, password: str,
                  last_uid: str | None) -> list[MailMessage]:
        """Self-contained entrypoint (spawns its own loop); used by ad-hoc scripts."""
        try:
            return await self.poll(address, password, last_uid)
        finally:
            await _reap_children()
