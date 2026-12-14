from app.services import hardware_catalog as catalog


def test_catalog_contains_only_brief_hardware():
    assert catalog.ESP32_MODELS == ("ESP32",)
    board = catalog.find_board("RealDigital Boolean")
    assert board is not None and (board.family, board.part) == ("Spartan-7", "XC7S50")
    assert len(catalog.FPGA_BOARDS) == 1


def test_lookup_is_exact():
    for name in ["", "realdigital boolean", "RealDigital Boolean ", "XC7S50", "Basys 3"]:
        assert catalog.find_board(name) is None
    assert catalog.is_supported_esp32("ESP32")
    assert not catalog.is_supported_esp32("ESP32-S3")
