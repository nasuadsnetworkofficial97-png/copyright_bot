import asyncio
from argon2 import PasswordHasher
from sqlalchemy import text
from .db import Session
from .config import settings

async def main():
    async with Session() as s:
        if not (await s.execute(text("select count(*) from admin_users"))).scalar():
            await s.execute(text("insert into admin_users (email,pw_hash) values (:e,:p)"),
                {"e": "admin@local", "p": PasswordHasher().hash(settings.admin_password)})
        await s.commit()
    print("ok - login admin@local")

if __name__ == "__main__":
    asyncio.run(main())
