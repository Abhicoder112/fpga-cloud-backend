from app.core import ids


def test_valid_project_ids():
    for value in ["PRJ-000001", "PRJ-123456", "PRJ-1234567", "PRJ-999999999999"]:
        assert ids.parse_project_id(value) == value


def test_invalid_project_ids():
    bad = [
        None, "", "PRJ-1", "PRJ-12345", "PRJ-0000000000000", "prj-000001", "DEV-000001",
        "PRJ-00000a", " PRJ-000001", "PRJ-000001 ", "PRJ-000001\n", "PRJ-\u0661\u0662\u0663\u0664\u0665\u0666",
        "../PRJ-000001", "PRJ-000001/devices",
    ]
    assert all(ids.parse_project_id(v) is None for v in bad)


def test_valid_and_invalid_device_ids():
    assert ids.parse_device_id("DEV-000001") == "DEV-000001"
    assert ids.parse_device_id("DEV-0000001") == "DEV-0000001"
    for bad in [None, "", "DEV-1", "dev-000001", "PRJ-000001", "DEV-000001\n", "DEV-00000 1", "heartbeat"]:
        assert ids.parse_device_id(bad) is None


def test_parse_uuid():
    good = "a8f2e0d4-5b9a-4f0b-8f64-3c1d2e7a9b10"
    assert ids.parse_uuid(good) == good
    assert ids.parse_uuid(good.upper()) == good
    for bad in [None, "", "not-a-uuid", good.replace("-", ""), good + "0", "{" + good + "}", "urn:uuid:" + good]:
        assert ids.parse_uuid(bad) is None
