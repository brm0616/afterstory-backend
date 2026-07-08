import pytest
from sqlalchemy import inspect
import app.db.base as db_base


@pytest.mark.asyncio
async def test_all_tables_exist(test_db):
    async with db_base.engine.connect() as conn:
        names = await conn.run_sync(lambda c: inspect(c).get_table_names())
    for t in [
        "users",
        "events",
        "event_invites",
        "guests",
        "media",
        "generation_jobs",
        "recaps",
        "purchases",
        "refresh_tokens",
    ]:
        assert t in names, f"Table '{t}' not found in database"
