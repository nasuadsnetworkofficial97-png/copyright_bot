import asyncio, httpx
from .config import settings
def _task(url, key, proxy):
    t = {"type": "FunCaptchaTaskProxyLess" if not proxy else "FunCaptchaTask",
         "websiteURL": url, "websitePublicKey": key}
    if proxy:
        t.update({"proxyType": "http", "proxyAddress": proxy["server"],
                  "proxyPort": int(proxy["server"].rsplit(":", 1)[1]),
                  "proxyLogin": proxy["username"], "proxyPassword": proxy["password"]})
    return t
async def solve(url, key, proxy, tries=20):
    async with httpx.AsyncClient(timeout=30) as c:
        r = await c.post("https://api.capsolver.com/createTask",
            json={"clientKey": settings.capsolver_key, "task": _task(url, key, proxy)})
        tid = r.json().get("taskId")
        if not tid: raise RuntimeError("create failed: " + r.text)
        for _ in range(tries):
            await asyncio.sleep(3)
            j = (await c.post("https://api.capsolver.com/getTaskResult",
                json={"clientKey": settings.capsolver_key, "taskId": tid})).json()
            if j.get("status") == "ready": return j["solution"]["token"]
            if j.get("status") == "failed": raise RuntimeError("failed: " + str(j))
    raise TimeoutError("captcha timeout")
