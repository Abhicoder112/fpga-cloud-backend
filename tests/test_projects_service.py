"""Service-level tests with in-memory fakes (no database, no HTTP)."""

from app.errors import BadRequestError, ProjectNotFoundError
from app.services.projects import ProjectService
from tests.fakes import ALICE, BOB, FakeDb, InMemoryProjectRepository


async def expect_not_found(coro):
    try:
        await coro
    except ProjectNotFoundError as exc:
        assert exc.code == "project_not_found" and exc.status_code == 404
        return
    raise AssertionError("expected ProjectNotFoundError")


def make():
    db, repo = FakeDb(), InMemoryProjectRepository()
    return ProjectService(db, repo), db, repo


async def test_create_and_get():
    service, db, _ = make()
    created = await service.create(owner_id=ALICE, name="Lab", description=None)
    assert created.public_id == "PRJ-000001" and created.device_count == 0
    fetched = await service.get(owner_id=ALICE, public_id="PRJ-000001")
    assert fetched == created
    assert db.committed == 2 and db.open_transactions == 0


async def test_every_operation_runs_in_its_own_transaction():
    service, db, _ = make()
    await service.create(owner_id=ALICE, name="a", description=None)
    await service.list(owner_id=ALICE, limit=10, offset=0)
    await service.update(owner_id=ALICE, public_id="PRJ-000001", changes={"name": "b"})
    await service.delete(owner_id=ALICE, public_id="PRJ-000001")
    assert db.committed == 4 and db.rolled_back == 0


async def test_not_found_rolls_back_cleanly_and_missing_is_404():
    service, db, _ = make()
    await expect_not_found(service.get(owner_id=ALICE, public_id="PRJ-000099"))
    await expect_not_found(service.update(owner_id=ALICE, public_id="PRJ-000099", changes={"name": "x"}))
    await expect_not_found(service.delete(owner_id=ALICE, public_id="PRJ-000099"))
    assert db.open_transactions == 0


async def test_other_users_projects_look_like_missing_ones():
    service, _, _ = make()
    await service.create(owner_id=ALICE, name="alice's", description=None)
    await expect_not_found(service.get(owner_id=BOB, public_id="PRJ-000001"))
    await expect_not_found(service.update(owner_id=BOB, public_id="PRJ-000001", changes={"name": "stolen"}))
    await expect_not_found(service.delete(owner_id=BOB, public_id="PRJ-000001"))
    rows, total = await service.list(owner_id=BOB, limit=25, offset=0)
    assert rows == [] and total == 0
    assert (await service.get(owner_id=ALICE, public_id="PRJ-000001")).name == "alice's"


async def test_soft_delete_hides_the_project_and_cannot_repeat():
    service, _, repo = make()
    await service.create(owner_id=ALICE, name="gone", description=None)
    await service.delete(owner_id=ALICE, public_id="PRJ-000001")
    await expect_not_found(service.get(owner_id=ALICE, public_id="PRJ-000001"))
    await expect_not_found(service.update(owner_id=ALICE, public_id="PRJ-000001", changes={"name": "x"}))
    await expect_not_found(service.delete(owner_id=ALICE, public_id="PRJ-000001"))
    assert (await service.list(owner_id=ALICE, limit=25, offset=0))[1] == 0
    assert "PRJ-000001" in repo._rows  # retained, only flagged


async def test_project_ids_are_never_reused_after_delete():
    service, _, _ = make()
    first = await service.create(owner_id=ALICE, name="one", description=None)
    await service.delete(owner_id=ALICE, public_id=first.public_id)
    second = await service.create(owner_id=ALICE, name="two", description=None)
    assert second.public_id != first.public_id


async def test_update_changes_only_supplied_fields_and_can_clear_description():
    service, _, _ = make()
    await service.create(owner_id=ALICE, name="n", description="d")
    row = await service.update(owner_id=ALICE, public_id="PRJ-000001", changes={"name": "n2"})
    assert (row.name, row.description) == ("n2", "d")
    row = await service.update(owner_id=ALICE, public_id="PRJ-000001", changes={"description": None})
    assert (row.name, row.description) == ("n2", None)


async def test_update_without_changes_is_a_bad_request():
    service, _, _ = make()
    await service.create(owner_id=ALICE, name="n", description=None)
    try:
        await service.update(owner_id=ALICE, public_id="PRJ-000001", changes={})
    except BadRequestError:
        return
    raise AssertionError("expected BadRequestError")


async def test_list_is_newest_first_and_paginated():
    service, _, _ = make()
    for i in range(5):
        await service.create(owner_id=ALICE, name=f"p{i}", description=None)
    rows, total = await service.list(owner_id=ALICE, limit=2, offset=0)
    assert [r.name for r in rows] == ["p4", "p3"] and total == 5
    rows, _ = await service.list(owner_id=ALICE, limit=2, offset=4)
    assert [r.name for r in rows] == ["p0"]
    rows, total = await service.list(owner_id=ALICE, limit=2, offset=50)
    assert rows == [] and total == 5
