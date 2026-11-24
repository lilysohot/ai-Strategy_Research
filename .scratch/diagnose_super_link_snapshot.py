import asyncio
import uuid
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from server import store
from server.routes.super_link import space_snapshot
from server.super_link.models import SuperLinkSpace

async def main():
    space_id = uuid.UUID('304506ac-5a8a-409f-8b89-6810dd40de8d')
    async with store.get_sessionmaker()() as session:
        owner = await session.scalar(select(SuperLinkSpace.user_id).where(SuperLinkSpace.id == space_id))
        user = await session.get(store.User, owner)
    for limit in (50, 1):
        try:
            await space_snapshot(space_id=space_id, limit=limit, user=user)
            print(f'limit={limit}: PASS HTTP 200')
        except HTTPException as exc:
            print(f'limit={limit}: FAIL HTTP {exc.status_code} {exc.detail}')
    await store.get_engine().dispose()

asyncio.run(main())
