from app.services.hardware_catalog import HardwareSelectionError, resolve_declared_hardware


def resolve(**kwargs):
    base = dict(esp32_model="ESP32", fpga_board="RealDigital Boolean")
    base.update(kwargs)
    return resolve_declared_hardware(**base)


def errors_of(**kwargs):
    try:
        resolve(**kwargs)
    except HardwareSelectionError as exc:
        return dict(exc.errors)
    raise AssertionError("expected HardwareSelectionError")


def test_family_and_part_default_from_the_board():
    entry = resolve()
    assert (entry.board, entry.family, entry.part) == ("RealDigital Boolean", "Spartan-7", "XC7S50")


def test_matching_family_and_part_are_accepted():
    assert resolve(fpga_family="Spartan-7", fpga_part="XC7S50").part == "XC7S50"


def test_mismatched_part_is_rejected_per_field():
    errors = errors_of(fpga_part="XC7A35T")
    assert set(errors) == {"fpga_part"} and "XC7S50" in errors["fpga_part"]
    assert set(errors_of(fpga_family="Artix-7")) == {"fpga_family"}


def test_part_number_alone_does_not_select_a_board():
    assert set(errors_of(fpga_board="XC7S50")) == {"fpga_board"}


def test_all_problems_are_reported_together():
    assert set(errors_of(esp32_model="ESP8266", fpga_board="Basys 3")) == {"esp32_model", "fpga_board"}


def test_messages_never_echo_submitted_values():
    errors = errors_of(esp32_model="EVIL-MODEL", fpga_board="EVIL-BOARD")
    assert not any("EVIL" in message for message in errors.values())
