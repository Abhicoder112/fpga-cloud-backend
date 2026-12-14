from app.schemas.text_rules import has_forbidden_characters as bad


def test_plain_text_is_allowed():
    for value in ["Teaching lab", "Labor für Digitaltechnik", "实验室 №1", "a-b_c.d", "emoji 👨\u200d👩\u200d👧 ok"]:
        assert not bad(value), value


def test_control_characters_are_rejected():
    for value in ["a\x00b", "a\nb", "a\tb", "a\rb", "\x1b[31mred", "a\x7fb", "a\u0085b"]:
        assert bad(value), repr(value)


def test_whitespace_controls_can_be_allowed_for_descriptions():
    assert not bad("line one\nline two\tindented\r\n", allow_whitespace_controls=True)
    assert bad("nul\x00byte", allow_whitespace_controls=True)
    assert bad("escape\x1b", allow_whitespace_controls=True)


def test_lone_surrogates_are_rejected():
    assert bad("bad\ud800surrogate")
