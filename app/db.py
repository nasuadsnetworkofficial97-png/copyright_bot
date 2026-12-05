from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker
from .config import settings
engine = create_async_engine(settings.db_url, pool_pre_ping=True, pool_size=5,
    connect_args={"statement_cache_size": 0, "prepared_statement_cache_size": 0})
Session = async_sessionmaker(engine, expire_on_commit=False)
