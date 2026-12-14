"""FPGA identity matching. Standard library only.

A reported identity is compared with the hardware the user DECLARED at registration; it is
never trusted over it (the part number alone does not identify a board). Comparison is exact
and case-sensitive: the ESP32 must send the catalogue strings.

  mismatch: reported family or part differs from declared, or a reported board name differs.
  matched:  family, part and board name all equal the declared values.
  partial:  family and part match but no board name was reported (board known only by its
            raw board_id, which the backend cannot verify).
"""

from __future__ import annotations


def evaluate_identity(
    *,
    declared_board: str,
    declared_family: str,
    declared_part: str,
    reported_board: str | None,
    reported_family: str,
    reported_part: str,
) -> str:
    if reported_family != declared_family or reported_part != declared_part:
        return "mismatch"
    if reported_board is not None and reported_board != declared_board:
        return "mismatch"
    return "matched" if reported_board is not None else "partial"
