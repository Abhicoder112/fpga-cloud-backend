"""SQL-level tests for SqlProjectRepository against a real database."""

import re
import uuid

import pytest
from sqlalchemy import text

from app.repositories.projects import SqlProjectRepository

repo = SqlProjectRepository()


async def test_create_get_roundtrip_and_id_format(db, make_user):
    owner = await make_user()
    async with db.transaction() as conn:
        first = await repo.create(conn, owner_id=owner, name="One", description="d")
        second = await repo.create(conn, owner_id=owner, name="Two", description=None)
        fetched = await repo.get(conn, owner_id=owner, public_id=first.public_id)
    assert re.fullmatch(r"PRJ-\d{6,12}", first.public_id)
    assert int(second.public_id[4:]) > int(first.public_id[4:])
    assert fetched is not None and (fetched.name, fetched.description, fetched.device_count) == ("One", "d", 0)
    assert second.description is None


async def test_ownership_isolation(db, make_user):
    alice, bob = await make_user(), await make_user()
    async with db.transaction() as conn:
        project = await repo.create(conn, owner_id=alice, name="alice's", description=None)
    async with db.transaction() as conn:
        assert await repo.get(conn, owner_id=bob, public_id=project.public_id) is None
        assert await repo.update(conn, owner_id=bob, public_id=project.public_id, changes={"name": "stolen"}) is None
        assert await repo.soft_delete(conn, owner_id=bob, public_id=project.public_id) is False
        assert await repo.list_for_owner(conn, owner_id=bob, limit=25, offset=0) == ([], 0)
        still = await repo.get(conn, owner_id=alice, public_id=project.public_id)
    assert still is not None and still.name == "alice's"


async def test_list_is_newest_first_with_total_and_paging(db, make_user):
    owner = await make_user()
    async with db.transaction() as conn:
        for i in range(5):
            await repo.create(conn, owner_id=owner, name=f"p{i}", description=None)
        rows, total = await repo.list_for_owner(conn, owner_id=owner, limit=2, offset=0)
        tail, _ = await repo.list_for_owner(conn, owner_id=owner, limit=2, offset=4)
        empty, total_beyond = await repo.list_for_owner(conn, owner_id=owner, limit=2, offset=40)
    assert [r.name for r in rows] == ["p4", "p3"] and total == 5
    assert [r.name for r in tail] == ["p0"]
    assert empty == [] and total_beyond == 5


async def test_update_partial_and_clear_description(db, make_user):
    owner = await make_user()
    async with db.transaction() as conn:
        project = await repo.create(conn, owner_id=owner, name="n", description="d")
        renamed = await repo.update(conn, owner_id=owner, public_id=project.public_id, changes={"name": "n2"})
        cleared = await repo.update(conn, owner_id=owner, public_id=project.public_id, changes={"description": None})
    assert (renamed.name, renamed.description) == ("n2", "d")
    assert (cleared.name, cleared.description) == ("n2", None)
    assert cleared.updated_at >= project.updated_at


async def test_soft_delete_hides_but_retains_the_row(db, admin, make_user):
    owner = await make_user()
    async with db.transaction() as conn:
        project = await repo.create(conn, owner_id=owner, name="gone", description=None)
        assert await repo.soft_delete(conn, owner_id=owner, public_id=project.public_id) is True
    async with db.transaction() as conn:
        assert await repo.get(conn, owner_id=owner, public_id=project.public_id) is None
        assert await repo.list_for_owner(conn, owner_id=owner, limit=25, offset=0) == ([], 0)
        assert await repo.soft_delete(conn, owner_id=owner, public_id=project.public_id) is False
        assert await repo.update(conn, owner_id=owner, public_id=project.public_id, changes={"name": "x"}) is None
    async with admin.begin() as conn:
        deleted_at = (await conn.execute(
            text("SELECT deleted_at FROM fpga_cloud.projects WHERE public_id = :p"), {"p": project.public_id}
        )).scalar_one()
    assert deleted_at is not None


async def test_constraints_reject_bad_data(db, make_user):
    owner = await make_user()
    from sqlalchemy.exc import IntegrityError

    for name in ["", "x" * 101]:
        with pytest.raises(IntegrityError):
            async with db.transaction() as conn:
                await repo.create(conn, owner_id=owner, name=name, description=None)
    with pytest.raises(IntegrityError):  # unknown owner violates the auth.users foreign key
        async with db.transaction() as conn:
            await repo.create(conn, owner_id=str(uuid.uuid4()), name="orphan", description=None)
