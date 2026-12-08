"""Every section citation of the queue contract names a section that exists.

Run: .venv-asr/Scripts/python.exe -X utf8 tests/test_queue_contract_citations.py   (or via pytest)
Skills, workflows, scripts, tests and docs cite the contract's rules by section number alone, so
a removed section leaves a citation that still reads as valid and points at nothing. This catches
the number with no heading behind it, and names the file and line. It cannot tell that a section
still says what the citation claims: two sections swapped stay green. A range written as two
numbers around a hyphen is checked at every number in it.
This file is scanned as well, so it never spells the sign next to a digit — the samples are
built from SIGN.
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CONTRACT = "docs/queue-contract.md"
SCANNED = (
    ".claude/skills/**/*",
    ".claude/workflows/**/*",
    "README.md",
    CONTRACT,
    "docs/measurements.md",
    "overdub/**/*.py",
    "scripts/**/*",
    "tests/**/*",
)

SIGN = "§"
HEADING = re.compile(r"^## (\d+)\. ")
CITATION = re.compile(SIGN + r"(\d+)(?:[-–](\d+))?")


def _sections() -> set[int]:
    lines = (ROOT / CONTRACT).read_text(encoding="utf-8").splitlines()
    return {int(m.group(1)) for m in map(HEADING.match, lines) if m}


def _files(pattern: str) -> list[Path]:
    return sorted(p for p in ROOT.glob(pattern)
                  if p.is_file() and "__pycache__" not in p.parts)


def _cited(line: str) -> list[int]:
    numbers: list[int] = []
    for m in CITATION.finditer(line):
        first, last = int(m.group(1)), int(m.group(2) or m.group(1))
        numbers += sorted({first, last, *range(first, last + 1)})
    return numbers


def _dangling(label: str, lines: list[str], sections: set[int]) -> list[str]:
    return [f"{label}:{number}: {SIGN}{cited}"
            for number, line in enumerate(lines, start=1)
            for cited in _cited(line) if cited not in sections]


def test_every_citation_names_an_existing_section() -> None:
    sections = _sections()
    assert sections, f"no '## N.' heading found in {CONTRACT}"
    dangling: list[str] = []
    citations = 0
    for pattern in SCANNED:
        files = _files(pattern)
        # A folder that moved would otherwise leave its citations unchecked and the test green.
        assert files, f"nothing matches {pattern}"
        for path in files:
            try:
                lines = path.read_text(encoding="utf-8").splitlines()
            except UnicodeDecodeError:
                continue   # not text, so it carries no citation a reader could follow
            citations += sum(len(_cited(line)) for line in lines)
            dangling += _dangling(path.relative_to(ROOT).as_posix(), lines, sections)
    assert citations, "no citation found at all: the pattern no longer matches how they are written"
    assert not dangling, (
        f"citations of a section {CONTRACT} does not have (sections: {sorted(sections)}):\n  "
        + "\n  ".join(dangling)
    )


def test_a_missing_section_is_reported_with_file_line_and_number() -> None:
    lines = [
        f"the queue is the human's (contract {SIGN}3)",
        "no citation here",
        f"see {SIGN}2 and {SIGN}9, then {SIGN}5/{SIGN}8",
    ]
    assert _dangling("skill.md", lines, {1, 2, 3, 4, 5}) == [
        f"skill.md:3: {SIGN}9",
        f"skill.md:3: {SIGN}8",
    ]


def test_a_range_is_checked_at_every_number_in_it() -> None:
    assert _dangling("skill.md", [f"a MANDATORY READ: {SIGN}1-3"], {1, 3}) == [
        f"skill.md:1: {SIGN}2",
    ]
    assert _dangling("skill.md", [f"{SIGN}4-5 are an instrument"], {4}) == [
        f"skill.md:1: {SIGN}5",
    ]


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print(f"ok  {name}")
    print("all queue contract citation tests passed")
