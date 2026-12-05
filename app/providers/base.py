import asyncio
from dataclasses import dataclass, field
from datetime import datetime, timezone


@dataclass
class MailMessage:
    uid: str
    raw_eml: bytes
    received_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))


class MailProvider:
    """Interface shared by all mailbox backends.

    create()  -> (address, password) for a fresh mailbox
    poll()    -> new messages since ``last_uid`` (empty list if none)
    """

    async def create(self, local_part: str) -> tuple[str, str]:
        raise NotImplementedError

    async def poll(self, address: str, password: str,
                   last_uid: str | None) -> list[MailMessage]:
        raise NotImplementedError

    async def verify(self, address: str, password: str) -> bool:
        """Best-effort liveness check; providers may not support it."""
        return True


async def _reap_children():
    """Cancel/await any child tasks before asyncio.run() tears the loop down,
    so 'Task was destroyed but it is pending!' warnings don't appear on exit."""
    tasks = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
    for t in tasks:
        t.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)
