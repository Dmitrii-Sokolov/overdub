"""What snap_turns changes on the multi-speaker workdirs on disk: how many speaker changes it
moves, and the late and early phrase cuts of `diarize_turn_audit.py` before and after.

Population: every <root>/<id>/ with words.json, sentences.json and a diar.json naming two or
more speakers. Each is re-cut twice from words.json and the segments in diar.json, through the
stage's own passes — assign_speakers, [snap_turns], smooth_islands, renumber, resegment — once
without snap_turns and once with it. Only a workdir whose cut without snap_turns equals its
sentences.json is counted: elsewhere the transcript or the diarization on disk is not what the
current code would build from these files, and a difference would not be snap_turns' alone.
Nothing is written to the workdirs and nothing is re-diarized.

`moved` counts the speaker changes snap_turns put on another junction, read on the word labels
before smooth_islands. The classes are the audit's, over the sentences of each cut; `truncated`
is left out, since a new cut has no translation.

assign_speakers breaks an equal overlap between two speakers in the order of a set of labels,
which follows the string hash seed, so the rebuilt cut, and with it which workdirs count, moves
between processes. Set PYTHONHASHSEED for numbers that repeat.

Run with the .venv-asr python from the repo root:

    $env:PYTHONHASHSEED = "0"
    .venv-asr\\Scripts\\python.exe -X utf8 scripts\\diarize_snap_effect.py [--root work]
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_ROOT))
sys.path.insert(0, str(_ROOT / "scripts"))

from diarize_turn_audit import classify                              # noqa: E402
from overdub.stages.diarize import (_renumber, assign_speakers,      # noqa: E402
                                    smooth_islands, snap_turns)
from overdub.stages.transcribe import W, resegment                   # noqa: E402

CLASSES = ("unfinished", "late", "early", "late_or_early", "shard", "one_word_turn")


def recut(words: list[dict], segments: list[dict], *, snap: bool) -> tuple[list[dict], int]:
    """The stage's cut of `words` under `segments`, and how many changes snap_turns moved."""
    flat = [W(w["text"], float(w["start"]), float(w["end"]), bool(w.get("seg_end")), lab)
            for w, lab in zip(words, assign_speakers(words, segments))]
    moved = 0
    if snap:
        before = _changes(flat)
        snap_turns(flat)
        moved = len(before - _changes(flat))
    smooth_islands(flat)
    if flat and flat[0].speaker is not None:
        for w, lab in zip(flat, _renumber([w.speaker for w in flat])):
            w.speaker = lab
    return resegment(flat), moved


def _changes(flat: list[W]) -> set[int]:
    return {i for i in range(1, len(flat)) if flat[i].speaker != flat[i - 1].speaker}


def _load(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def scan(root: Path) -> tuple[list[dict], int]:
    """A row per reproducible workdir, and how many multi-speaker workdirs were read."""
    rows, seen = [], 0
    for diar_path in sorted(root.glob("*/diar.json")):
        wd = diar_path.parent
        if not (wd / "words.json").exists() or not (wd / "sentences.json").exists():
            continue
        diar = _load(diar_path)
        if (diar.get("speakers") or 0) < 2:
            continue
        seen += 1
        words = _load(wd / "words.json")
        old, _ = recut(words, diar["segments"], snap=False)
        if old != _load(wd / "sentences.json"):
            continue
        new, moved = recut(words, diar["segments"], snap=True)
        rows.append({"vid": wd.name, "moved": moved,
                     "before": classify(wd.name, old, None), "after": classify(wd.name, new, None)})
    return rows, seen


def _cell(n: int, changes: int) -> str:
    return f"{n} ({100 * n / changes:.1f}%)" if changes else str(n)


def table(rows: list[dict], apart: set[str]) -> str:
    head = ("| video | changes | moved | "
            + " | ".join(f"{c} before | {c} after" for c in CLASSES) + " |")
    lines = [head, "|" + "---|" * (3 + 2 * len(CLASSES))]

    def line(name: str, rs: list[dict]) -> str:
        cb = sum(r["before"].changes for r in rs)
        ca = sum(r["after"].changes for r in rs)
        cells = []
        for c in CLASSES:
            cells.append(_cell(sum(r["before"].counts[c] for r in rs), cb))
            cells.append(_cell(sum(r["after"].counts[c] for r in rs), ca))
        changes = str(cb) if cb == ca else f"{cb} → {ca}"
        return (f"| {name} | {changes} | {_cell(sum(r['moved'] for r in rs), cb)} | "
                + " | ".join(cells) + " |")

    inside = [r for r in rows if r["vid"] not in apart]
    lines += [line(f"`{r['vid']}`", [r]) for r in inside]
    lines.append(line(f"**total, {len(inside)} videos**", inside))
    lines += [line(f"`{r['vid']}` (apart)", [r]) for r in rows if r["vid"] in apart]
    return "\n".join(lines)


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", type=Path, default=Path("work"), help="work root to scan")
    ap.add_argument("--apart", nargs="*", default=["P03bQlczlK0"],
                    help="videos reported on their own row, outside the totals")
    args = ap.parse_args(argv)
    rows, seen = scan(args.root)
    print(f"multi-speaker workdirs {seen} · cut reproduced from words.json + diar.json {len(rows)}")
    if rows:
        print(table(rows, set(args.apart)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
