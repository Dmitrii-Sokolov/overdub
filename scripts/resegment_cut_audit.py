"""How often the sentence rebuild cuts a phrase for length, and how often the translator then
marks the left half `truncated`, over the Parakeet workdirs on disk.

The cut `_split_overlong` makes is not marked in sentences.json, so it is read from the text: a
LENGTH CUT is a boundary whose left sentence, the quotes and brackets the rebuild strips
(`_WRAP`) taken off its end, does not end in one of its TERMINATORS and whose two sentences have the same `speaker` (both absent counts as the same).
The cut belongs to the unit on its LEFT. Two misses are known and not corrected: an abbreviation
or an initial ("Dr.", "J.") ends in a period and is not counted, and a speaker who really broke
off mid-phrase reads exactly like a cut.

Population: every <root>/<id>/ whose timings.json has detail.transcribe.asr_key from Parakeet
and that holds translation.json. A unit is one record of translation.json. Left out and named:

- a workdir of the transcript route that kept its dub (transcript_view.json, no diar.json):
  several speakers are known there, but sentences.json carries none of them;
- a workdir whose translation.json does not match sentences.json record for record (count,
  then id, start and end);
- a workdir whose diar.json names two or more speakers while no sentence carries `speaker`.

Three groups, counted apart, because "no speaker" does not mean "one voice":

- single: diar.json names one speaker (or none);
- multi: diar.json names two or more; the two units of every speaker change and one unit on
  either side of them (i-2 .. i+1 for a change between i-1 and i) are left out of every count,
  seconds included;
- undiarized: no diar.json, the speaker is unknown.

Minutes of speech are the summed durations (end - start) of the counted units. The verdict is
taken once over the whole corpus, never per video: the class opens when the truncated units on
length cuts reach OPEN_SHARE of the units, or OPEN_PER_10_MIN per ten minutes of speech. The
rate is printed a second time over every sentence, the units left out of `multi` included in
its truncated cuts and in its minutes alike, as a cross-check: the two part only in `multi`.

Run with the .venv-asr python from the repo root:

    .venv-asr\\Scripts\\python.exe -X utf8 scripts\\resegment_cut_audit.py [--root work]
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

# the rebuild's own sets: a sentence it ends on a terminator inside quotes must not read as a cut
from overdub.stages.transcribe import TERMINATORS, _WRAP  # noqa: E402

GROUPS = ("single", "multi", "undiarized")
OPEN_SHARE = 0.02
OPEN_PER_10_MIN = 1.0


def unfinished(text: str) -> bool:
    core = text.rstrip().rstrip(_WRAP)
    return not (core and core[-1] in TERMINATORS)


@dataclass
class Tally:
    vid: str
    group: str
    units: int = 0
    seconds: float = 0.0
    truncated: int = 0
    cuts: int = 0
    cut_truncated: int = 0
    # the same two over every sentence, the units left out of `multi` included
    all_seconds: float = 0.0
    all_cut_truncated: int = 0

    def add(self, other: "Tally") -> None:
        self.units += other.units
        self.seconds += other.seconds
        self.all_seconds += other.all_seconds
        self.all_cut_truncated += other.all_cut_truncated
        self.truncated += other.truncated
        self.cuts += other.cuts
        self.cut_truncated += other.cut_truncated


def excluded_at_changes(sentences: list[dict]) -> set[int]:
    """Indices of the units on a speaker change and of one unit on either side of them."""
    out: set[int] = set()
    for i in range(1, len(sentences)):
        if sentences[i - 1].get("speaker") != sentences[i].get("speaker"):
            out.update(k for k in range(i - 2, i + 2) if 0 <= k < len(sentences))
    return out


def count(vid: str, group: str, sentences: list[dict], translation: list[dict]) -> Tally:
    """Tally of one workdir; `translation` matches `sentences` record for record."""
    t = Tally(vid=vid, group=group)
    skip = excluded_at_changes(sentences) if group == "multi" else set()
    n = len(sentences)
    for i, (s, tr) in enumerate(zip(sentences, translation)):
        dur = float(s["end"]) - float(s["start"])
        truncated = tr.get("src") == "truncated"
        cut = i + 1 < n and unfinished(s["text"]) \
            and s.get("speaker") == sentences[i + 1].get("speaker")
        t.all_seconds += dur
        t.all_cut_truncated += cut and truncated
        if i in skip:
            continue
        t.units += 1
        t.seconds += dur
        t.truncated += truncated
        t.cuts += cut
        t.cut_truncated += cut and truncated
    return t


def mismatch(sentences: list[dict], translation: list[dict]) -> "str | None":
    """Why the translation does not pair with the cut, or None when it does."""
    if len(sentences) != len(translation):
        return f"{len(sentences)} sentences, {len(translation)} translation records"
    for s, tr in zip(sentences, translation):
        if tr.get("id") != s["id"] or abs(float(tr.get("start", -1)) - float(s["start"])) > 1e-3 \
                or abs(float(tr.get("end", -1)) - float(s["end"])) > 1e-3:
            return f"record {s['id']} differs in id, start or end"
    return None


def _load(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def _asr_key(wd: Path) -> "str | None":
    try:
        detail = _load(wd / "timings.json").get("detail") or {}
    except (OSError, ValueError):
        return None
    return (detail.get("transcribe") or {}).get("asr_key")


def scan(root: Path) -> tuple[list[Tally], list[tuple[str, str]]]:
    """(tallies sorted by id, [(id, why skipped)]) over the Parakeet workdirs with a translation."""
    tallies, skipped = [], []
    for tr_path in sorted(root.glob("*/translation.json")):
        wd = tr_path.parent
        if not str(_asr_key(wd) or "").startswith("parakeet"):
            continue
        diar = wd / "diar.json"
        if not diar.exists() and (wd / "transcript_view.json").exists():
            skipped.append((wd.name, "transcript route, dub kept (transcript_view.json)"))
            continue
        sentences, translation = _load(wd / "sentences.json"), _load(tr_path)
        why = mismatch(sentences, translation)
        if why:
            skipped.append((wd.name, why))
            continue
        if not diar.exists():
            group = "undiarized"
        elif (_load(diar).get("speakers") or 0) >= 2:
            group = "multi"
            if sentences and not any("speaker" in s for s in sentences):
                skipped.append((wd.name, "diar.json names 2+ speakers, no sentence carries one"))
                continue
        else:
            group = "single"
        tallies.append(count(wd.name, group, sentences, translation))
    return tallies, skipped


def total(tallies: list[Tally], name: str) -> Tally:
    out = Tally(vid=name, group="")
    for t in tallies:
        out.add(t)
    return out


def per_10_min(n: int, seconds: float) -> float:
    return n / (seconds / 600) if seconds else 0.0


def verdict(t: Tally) -> tuple[bool, float, float]:
    """(opens, share of units, per ten minutes) for the truncated units on length cuts."""
    share = t.cut_truncated / t.units if t.units else 0.0
    rate = per_10_min(t.cut_truncated, t.seconds)
    return share >= OPEN_SHARE or rate >= OPEN_PER_10_MIN, share, rate


def _pct(n: int, d: int) -> str:
    return f"{n} ({100 * n / d:.1f}%)" if d else str(n)


HEAD = ("| video | group | units | min | truncated | length cuts | truncated on cuts |\n"
        "|---|---|---|---|---|---|---|")


def _row(t: Tally) -> str:
    return (f"| `{t.vid}` | {t.group} | {t.units} | {t.seconds / 60:.1f} | "
            f"{_pct(t.truncated, t.units)} | {_pct(t.cuts, t.units)} | "
            f"{_pct(t.cut_truncated, t.cuts)} |")


def video_table(tallies: list[Tally]) -> str:
    return "\n".join([HEAD] + [_row(t) for t in tallies])


def group_table(tallies: list[Tally]) -> str:
    lines = ["| group | videos | units | min | truncated | length cuts | truncated on cuts "
             "| per unit | per 10 min | all min | truncated on cuts, all | per 10 min of all |",
             "|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for name in GROUPS + ("corpus",):
        ts = tallies if name == "corpus" else [t for t in tallies if t.group == name]
        t = total(ts, name)
        _, share, rate = verdict(t)
        lines.append(f"| {name} | {len(ts)} | {t.units} | {t.seconds / 60:.1f} | "
                     f"{_pct(t.truncated, t.units)} | {_pct(t.cuts, t.units)} | "
                     f"{_pct(t.cut_truncated, t.cuts)} | {100 * share:.2f}% | {rate:.2f} | "
                     f"{t.all_seconds / 60:.1f} | {t.all_cut_truncated} | "
                     f"{per_10_min(t.all_cut_truncated, t.all_seconds):.2f} |")
    return "\n".join(lines)


def top(tallies: list[Tally], n: int = 10) -> list[Tally]:
    return sorted(tallies, key=lambda t: (-t.cut_truncated, t.vid))[:n]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", type=Path, default=Path("work"), help="work root to scan")
    args = ap.parse_args(argv)

    tallies, skipped = scan(args.root)
    if not tallies:
        sys.exit(f"no Parakeet workdir with translation.json under {args.root}")
    corpus = total(tallies, "corpus")
    opens, share, rate = verdict(corpus)
    print(f"workdirs {len(tallies)} · skipped {len(skipped)}")
    print(group_table(tallies))
    # every text-read cut is taken for a rebuild cut here; a real break-off or an unlabelled turn
    # change reads the same, so a result near the bar needs that share taken out by hand
    print(f"\nas counted: {'OVER' if opens else 'UNDER'} the bar — truncated on length cuts "
          f"{corpus.cut_truncated} of {corpus.units} units ({100 * share:.2f}%, bar "
          f"{100 * OPEN_SHARE:.0f}%), {rate:.2f} per 10 min over {corpus.seconds / 60:.1f} min "
          f"(bar {OPEN_PER_10_MIN:g}); over every sentence {corpus.all_cut_truncated} truncated "
          f"on length cuts, {per_10_min(corpus.all_cut_truncated, corpus.all_seconds):.2f} "
          f"per 10 min over {corpus.all_seconds / 60:.1f} min")
    print("\ntop by truncated on length cuts:")
    print(video_table(top(tallies)))
    print("\nskipped:")
    for vid, why in skipped:
        print(f"- `{vid}` — {why}")
    print("\nper video:")
    print(video_table(tallies))
    return 0


if __name__ == "__main__":
    sys.exit(main())
