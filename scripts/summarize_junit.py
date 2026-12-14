"""Summarise pytest JUnit XML reports into EXECUTED vs NOT EXECUTED counts.

    python scripts/summarize_junit.py reports/unit.xml reports/integration.xml [--out reports/summary.md]

Counting rules (so a green-looking run cannot hide tests that never ran):
  PASSED         the test ran and passed
  FAILED/ERROR   the test ran (or its setup ran) and did not pass
  NOT EXECUTED   the test was skipped (for example integration tests when TEST_DATABASE_URL is unset)
                 or the report file does not exist
Skipped tests are NEVER counted as passed. Exit status: 1 if anything failed/errored, else 0.
This script only reads reports; it does not run tests. Works on Windows PowerShell 5.1, Linux and macOS.
"""

from __future__ import annotations

import argparse
import sys
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class Summary:
    label: str
    found: bool = True
    passed: list[str] = field(default_factory=list)
    failed: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    skipped: list[tuple[str, str]] = field(default_factory=list)

    @property
    def total(self) -> int:
        return len(self.passed) + len(self.failed) + len(self.errors) + len(self.skipped)


def load(path: Path) -> Summary:
    summary = Summary(label=path.stem)
    if not path.exists():
        summary.found = False
        return summary
    root = ET.parse(path).getroot()
    for case in root.iter("testcase"):
        name = f"{case.get('classname', '')}::{case.get('name', '')}".strip(":")
        if case.find("failure") is not None:
            summary.failed.append(name)
        elif case.find("error") is not None:
            summary.errors.append(name)
        elif case.find("skipped") is not None:
            reason = (case.find("skipped").get("message") or "").strip()
            summary.skipped.append((name, reason))
        else:
            summary.passed.append(name)
    return summary


def render(summaries: list[Summary]) -> str:
    lines = [
        "| Report | Collected | PASSED | FAILED | ERROR | NOT EXECUTED |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for s in summaries:
        if not s.found:
            lines.append(f"| {s.label} | - | - | - | - | **report file missing: NOT EXECUTED** |")
        else:
            lines.append(
                f"| {s.label} | {s.total} | {len(s.passed)} | {len(s.failed)} | {len(s.errors)} | {len(s.skipped)} |"
            )
    for s in summaries:
        if s.failed or s.errors:
            lines += ["", f"### {s.label}: failing tests"] + [f"- FAILED `{n}`" for n in s.failed] + [f"- ERROR `{n}`" for n in s.errors]
        if s.skipped:
            lines += ["", f"### {s.label}: NOT EXECUTED (skipped)"]
            shown = s.skipped[:50]
            lines += [f"- `{n}`" + (f" - {r}" if r else "") for n, r in shown]
            if len(s.skipped) > len(shown):
                lines.append(f"- ... and {len(s.skipped) - len(shown)} more")
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("reports", nargs="+", type=Path)
    parser.add_argument("--out", type=Path, help="also write the Markdown summary to this file (UTF-8)")
    args = parser.parse_args()

    summaries = [load(p) for p in args.reports]
    text = render(summaries)
    sys.stdout.reconfigure(encoding="utf-8")  # PowerShell 5.1 consoles default to a legacy code page
    print(text)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(text, encoding="utf-8", newline="\n")

    not_run = sum(len(s.skipped) for s in summaries) + sum(1 for s in summaries if not s.found)
    if not_run:
        print(f"WARNING: {not_run} test(s) or report(s) NOT EXECUTED. Do not report them as passed.")
    bad = sum(len(s.failed) + len(s.errors) for s in summaries)
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
