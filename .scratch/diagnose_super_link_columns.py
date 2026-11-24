import asyncio
from sqlalchemy import inspect, text
from server import store
from server.super_link.models import Base

def check(conn):
    inspector = inspect(conn)
    tables = set(inspector.get_table_names())
    for table in Base.metadata.tables.values():
        if table.name not in tables:
            print('MISSING TABLE', table.name)
            continue
        columns = {column['name'] for column in inspector.get_columns(table.name)}
        missing = [column.name for column in table.columns if column.name not in columns]
        if missing:
            print('MISSING COLUMNS', table.name, ', '.join(missing))
    print('sl_0007 handoffs table:', 'present' if 'super_link_handoffs' in tables else 'missing')

async def main():
    async with store.get_engine().connect() as conn:
        await conn.execute(text('SET TRANSACTION READ ONLY'))
        await conn.run_sync(check)
    await store.get_engine().dispose()
asyncio.run(main())
