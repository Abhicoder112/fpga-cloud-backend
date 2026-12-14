from app.schemas.text_rules import json_object_problem as problem


def test_normal_objects_are_fine():
    for value in [{}, {"a": 1}, {"nested": {"list": [1, 2, {"x": None}]}, "text": "héllo 实验"}]:
        assert problem(value) is None, value


def test_must_be_an_object():
    for value in [[], "x", 5, None, [{"a": 1}]]:
        assert problem(value) is not None


def test_nul_and_lone_surrogates_are_rejected():
    assert "NUL" in problem({"a": "x\x00y"})
    assert problem({"a\x00": 1}) is not None
    assert problem({"a": "bad\ud800"}) is not None


def test_size_limit_counts_serialised_utf8_bytes():
    assert problem({"a": "x" * 4000}) is None
    assert "4096" in problem({"a": "x" * 5000})
    assert problem({"a": "实" * 1400}) is not None  # 3 bytes each -> over the limit
    assert problem({"a": "x" * 50}, max_bytes=20) is not None


def test_non_json_types_are_rejected():
    assert problem({"a": {1, 2}}) is not None
    assert problem({"a": object()}) is not None
