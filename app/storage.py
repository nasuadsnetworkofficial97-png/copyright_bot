import httpx
from .config import settings
BASE = settings.supabase_url.rstrip("/") + "/storage/v1/object"
HEAD = {"Authorization": "Bearer " + settings.supabase_service_key}
def _url(key: str) -> str: return BASE + "/" + settings.storage_bucket + "/" + key.lstrip("/")
async def put(key: str, data: bytes, content_type: str = "application/octet-stream") -> str:
    async with httpx.AsyncClient(timeout=60) as c:
        r = await c.post(_url(key), content=data,
            headers={**HEAD, "content-type": content_type, "x-upsert": "true"})
        r.raise_for_status()
    return key
async def get(key: str) -> bytes:
    async with httpx.AsyncClient(timeout=60) as c:
        r = await c.get(_url(key), headers=HEAD)
        r.raise_for_status()
        return r.content
