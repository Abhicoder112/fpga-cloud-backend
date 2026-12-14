from app.repositories.projects import build_update_sql


def test_update_sql_uses_only_bound_parameters_and_filters_owner_and_deleted():
    sql = build_update_sql({"name": "x"})
    assert sql == (
        "UPDATE fpga_cloud.projects SET name = :name "
        "WHERE public_id = :public_id AND owner_id = :owner_id AND deleted_at IS NULL RETURNING id"
    )


def test_update_sql_columns_are_sorted_and_whitelisted():
    sql = build_update_sql({"name": "x", "description": None})
    assert "SET description = :description, name = :name WHERE" in sql


def test_update_sql_rejects_unknown_or_empty_changes():
    for bad in [{}, {"deleted_at": "now()"}, {"owner_id": "x"}, {"name": "x", "public_id": "PRJ-1"}, {"name; DROP": 1}]:
        try:
            build_update_sql(bad)
        except ValueError:
            continue
        raise AssertionError(f"accepted {bad}")
