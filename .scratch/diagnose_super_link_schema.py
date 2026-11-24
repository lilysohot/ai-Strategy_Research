import asyncio
from pathlib import Path
from sqlalchemy import text
from server import store
from server.config import get_config
from alembic.config import Config
from alembic.script import ScriptDirectory

async def main():
    config = get_config()
    environ = dict(item.split('=', 1) for item in Path('/proc/2564724/environ').read_text().split('\0') if '=' in item)
    runtime_url = environ.get('DATABASE_URL')
    print('runtime DATABASE_URL override:', 'absent (uses repo .env)' if runtime_url is None else ('matches repo config' if runtime_url == config.database_url else 'DIFFERS from repo config'))
    scripts = ScriptDirectory.from_config(Config('server/super_link/alembic.ini'))
    print('code migration head:', scripts.get_current_head())
    async with store.get_engine().connect() as conn:
        await conn.execute(text('SET TRANSACTION READ ONLY'))
        print('database migration version:', (await conn.execute(text('SELECT version_num FROM super_link_alembic_version'))).scalars().all())
        for table, column in [('super_link_messages', 'evidence_declaration'), ('super_link_finalizations', 'evidence_version')]:
            exists = await conn.scalar(text('SELECT count(*) FROM information_schema.columns WHERE table_schema=current_schema() AND table_name=:table AND column_name=:column'), {'table': table, 'column': column})
            print(f'{table}.{column}:', 'present' if exists else 'MISSING')
        for table in ['super_link_evidence_packages', 'super_link_evidence_prepare_budget', 'super_link_evidence_prepare_attempts']:
            exists = await conn.scalar(text('SELECT to_regclass(:table)'), {'table': table})
            print(f'{table}:', 'present' if exists else 'MISSING')
    await store.get_engine().dispose()

asyncio.run(main())
