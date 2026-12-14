"""Supported hardware. Declared selections are validated against this catalogue.

A part number alone does not identify a development board (master brief, section 1), so
the board is always an explicit entry here and the family/part are checked against it.
Only hardware named in the master brief is listed; nothing is assumed beyond that.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class FpgaBoard:
    board: str
    family: str
    part: str


ESP32_MODELS: tuple[str, ...] = ("ESP32",)

FPGA_BOARDS: tuple[FpgaBoard, ...] = (
    FpgaBoard(board="RealDigital Boolean", family="Spartan-7", part="XC7S50"),
)


def is_supported_esp32(model: str) -> bool:
    return model in ESP32_MODELS


def find_board(name: str) -> FpgaBoard | None:
    for entry in FPGA_BOARDS:
        if entry.board == name:
            return entry
    return None


class HardwareSelectionError(ValueError):
    """The declared hardware is not in the catalogue or is internally inconsistent."""

    def __init__(self, errors: list[tuple[str, str]]) -> None:
        self.errors = errors
        super().__init__("; ".join(f"{field}: {message}" for field, message in errors))


def resolve_declared_hardware(
    *,
    esp32_model: str,
    fpga_board: str,
    fpga_family: str | None = None,
    fpga_part: str | None = None,
) -> FpgaBoard:
    """Validate a registration's hardware selection and return the catalogue entry.

    The board is authoritative. Family and part are optional; when supplied they must match
    the board's entry (a part number alone never identifies a board). Messages never echo
    the submitted values.
    """
    errors: list[tuple[str, str]] = []

    if not is_supported_esp32(esp32_model):
        errors.append(("esp32_model", "Unsupported ESP32 model. Supported: " + ", ".join(ESP32_MODELS) + "."))

    entry = find_board(fpga_board)
    if entry is None:
        errors.append(
            ("fpga_board", "Unsupported FPGA board. Supported: " + ", ".join(b.board for b in FPGA_BOARDS) + ".")
        )
    else:
        if fpga_family is not None and fpga_family != entry.family:
            errors.append(("fpga_family", f"Does not match the selected board (expected {entry.family})."))
        if fpga_part is not None and fpga_part != entry.part:
            errors.append(("fpga_part", f"Does not match the selected board (expected {entry.part})."))

    if errors:
        raise HardwareSelectionError(errors)
    assert entry is not None
    return entry
