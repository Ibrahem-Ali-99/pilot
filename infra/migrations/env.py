import asyncio, os
from alembic import context
from sqlalchemy.ext.asyncio import create_async_engine

config = context.config
url = os.environ.get("MIGRATION_DATABASE_URL") or os.environ["DATABASE_URL"]

def run(connection):
    context.configure(connection=connection, target_metadata=None)
    with context.begin_transaction():
        context.run_migrations()

async def main():
    eng = create_async_engine(url)
    async with eng.connect() as c:
        await c.run_sync(run)
    await eng.dispose()

asyncio.run(main())
