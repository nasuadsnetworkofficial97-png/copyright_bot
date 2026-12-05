"""structlog configuration shared by every service (bot/api/orch/submitter).

JSON logs in production, key-value console logs for local dev. The root logger
level comes from LOG_LEVEL; stdlib logging used by celery/uvicorn is bridged so
everything ends up in one stream.
"""
import logging
import os

import structlog


def setup(name: str | None = None) -> structlog.stdlib.BoundLogger:
    level = os.environ.get("LOG_LEVEL", "INFO").upper()
    logging.basicConfig(level=level, format="%(message)s")

    timestamper = structlog.processors.TimeStamper(fmt="iso", utc=True)
    pre_chain = [
        structlog.contextvars.merge_contextvars,
        structlog.stdlib.add_logger_name,
        structlog.stdlib.add_log_level,
        timestamper,
    ]
    if os.environ.get("LOG_JSON", "").lower() in ("0", "false", "no"):
        renderer = structlog.dev.ConsoleRenderer()
    else:
        renderer = structlog.processors.JSONRenderer()

    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.stdlib.filter_by_level,
            structlog.stdlib.add_logger_name,
            structlog.stdlib.add_log_level,
            structlog.stdlib.PositionalArgumentsFormatter(),
            timestamper,
            structlog.processors.StackInfoRenderer(),
            structlog.processors.format_exc_info,
            renderer,
        ],
        wrapper_class=structlog.stdlib.BoundLogger,
        logger_factory=structlog.stdlib.LoggerFactory(),
        cache_logger_on_first_use=True,
    )
    # route stdlib logs (celery, sqlalchemy.engine, uvicorn) through the same renderer
    structlog.stdlib.reconfigure_logging = getattr(structlog.stdlib, "reconfigure_logging", None)
    log = structlog.get_logger(name or "igip")
    return log


log = setup()
