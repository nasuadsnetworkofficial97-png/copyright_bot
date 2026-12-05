from .base import MailMessage, MailProvider  # noqa: F401
from .catchall import CatchallProvider

_REGISTRY = {"catchall": CatchallProvider}

def get_provider(name: str | None = None) -> CatchallProvider | MailProvider:
    from .config import settings
    key = (name or settings.mail_provider or "catchall").lower()
    try:
        return _REGISTRY[key]()
    except KeyError:
        raise ValueError(f"unknown mail provider: {key!r}") from None
