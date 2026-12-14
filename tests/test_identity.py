from app.core.identity import evaluate_identity

DECLARED = dict(declared_board="RealDigital Boolean", declared_family="Spartan-7", declared_part="XC7S50")


def check(board, family="Spartan-7", part="XC7S50"):
    return evaluate_identity(**DECLARED, reported_board=board, reported_family=family, reported_part=part)


def test_full_match():
    assert check("RealDigital Boolean") == "matched"


def test_board_only_known_by_id_is_partial():
    assert check(None) == "partial"


def test_any_difference_is_a_mismatch():
    assert check("RealDigital Boolean", part="XC7A35T") == "mismatch"
    assert check("RealDigital Boolean", family="Artix-7") == "mismatch"
    assert check("Some Other Board") == "mismatch"
    assert check(None, part="XC7A35T") == "mismatch"


def test_comparison_is_exact_and_case_sensitive():
    assert check("realdigital boolean") == "mismatch"
    assert check("RealDigital Boolean ") == "mismatch"
    assert check("RealDigital Boolean", part="xc7s50") == "mismatch"


def test_part_number_alone_never_proves_the_board():
    assert check("Basys 3") == "mismatch"  # same Spartan-7 part is not enough
