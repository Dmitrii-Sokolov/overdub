"""Speaker accuracy of a cut against the ear-approved label tracks in fixtures/diar-probe.

For every fixtures/diar-probe/<id>/labels.txt (Audacity labels: start, end, speaker; the
segments may overlap) whose <root>/<id>/ holds words.json, sentences.json and diar.json, three
cuts are scored: sentences.json as it is on disk, and the stage's cut rebuilt from words.json +
diar.json without and with snap_turns (`diarize_snap_effect.recut`).

- A sentence's reference speaker is the label speaker covering most of its [start, end]; a
  sentence no label touches is left out and counted apart.
- Pipeline speakers are mapped one-to-one onto label speakers, the mapping that puts the most
  words on the right speaker; a speaker left unmapped is wrong wherever it speaks.
- `words` is the share of the scored sentences' words whose sentence carries the right speaker.
- `turns`: a reference turn is the start of a label segment of at least TURN_MIN_SEC whose
  speaker differs from that of the previous such segment; it is found when a sentence whose
  speaker differs from the one before it starts within TURN_TOL_SEC.

The rebuilt cuts move with the string hash seed, as `diarize_snap_effect.py` explains; set
PYTHONHASHSEED for numbers that repeat.

Run with the .venv-asr python from the repo root:

    $env:PYTHONHASHSEED = "0"
    .venv-asr\\Scripts\\python.exe -X utf8 scripts\\diarize_ear_accuracy.py [--root work] [--fixtures fixtures\\diar-probe]
"""

from __future__ import annotations

import argparse
import itertools
import json
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_ROOT / "scripts"))

from diarize_snap_effect import recut                                 # noqa: E402

TURN_MIN_SEC = 1.0
TURN_TOL_SEC = 0.5


def read_labels(path: Path) -> list[tuple[float, float, str]]:
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        parts = line.split("\t")
        if len(parts) >= 3:
            out.append((float(parts[0]), float(parts[1]), parts[2].strip()))
    return out


def _reference(sentence: dict, labels: list[tuple[float, float, str]]) -> "str | None":
    s, e = float(sentence["start"]), float(sentence["end"])
    cover: dict[str, float] = {}
    for a, b, spk in labels:
        ov = min(e, b) - max(s, a)
        if ov > 0:
            cover[spk] = cover.get(spk, 0.0) + ov
    return max(sorted(cover), key=lambda k: cover[k]) if cover else None


def score(sentences: list[dict], labels: list[tuple[float, float, str]]) -> dict:
    refs = [_reference(s, labels) for s in sentences]
    scored = [(s, r, len(s["text"].split())) for s, r in zip(sentences, refs) if r is not None]
    pipe = sorted({s.get("speaker") for s, _, _ in scored}, key=str)
    ref = sorted({r for _, r, _ in scored})
    agree: dict[tuple, int] = {}
    for s, r, n in scored:
        agree[(s.get("speaker"), r)] = agree.get((s.get("speaker"), r), 0) + n
    best, best_map = -1, {}
    k = min(len(pipe), len(ref))
    for ps in itertools.permutations(pipe, k):
        for rs in itertools.permutations(ref, k):
            total = sum(agree.get(pr, 0) for pr in zip(ps, rs))
            if total > best:
                best, best_map = total, dict(zip(ps, rs))
            if len(pipe) >= len(ref):
                break                       # every ref order is covered by the pipe permutations
    words = sum(n for _, _, n in scored)
    right = [best_map.get(s.get("speaker")) == r for s, r, _ in scored]

    long = sorted((a, b, spk) for a, b, spk in labels if b - a >= TURN_MIN_SEC)
    turns = [a for (a, _, spk), (_, _, prev) in zip(long[1:], long) if spk != prev]
    changes = [float(sentences[i]["start"]) for i in range(1, len(sentences))
               if sentences[i].get("speaker") != sentences[i - 1].get("speaker")]
    found = sum(any(abs(c - t) <= TURN_TOL_SEC for c in changes) for t in turns)
    return {"sentences": len(scored), "unscored": len(sentences) - len(scored),
            "right_sentences": sum(right), "words": words,
            "right_words": sum(n for (_, _, n), ok in zip(scored, right) if ok),
            "turns": len(turns), "turns_found": found}


def _line(name: str, r: dict) -> str:
    pct = 100 * r["right_words"] / r["words"] if r["words"] else 0.0
    return (f"  {name:<14} words {pct:.1f}% ({r['right_words']}/{r['words']}) · sentences "
            f"{r['right_sentences']}/{r['sentences']} (+{r['unscored']} unscored) · turns "
            f"{r['turns_found']}/{r['turns']}")


def _load(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", type=Path, default=Path("work"), help="work root")
    ap.add_argument("--fixtures", type=Path, default=Path("fixtures") / "diar-probe")
    args = ap.parse_args(argv)
    found = 0
    for lab_path in sorted(args.fixtures.glob("*/labels.txt")):
        vid = lab_path.parent.name
        wd = args.root / vid
        if not all((wd / f).exists() for f in ("words.json", "sentences.json", "diar.json")):
            print(f"{vid}: no words.json / sentences.json / diar.json under {wd}, skipped")
            continue
        found += 1
        labels = read_labels(lab_path)
        words, segments = _load(wd / "words.json"), _load(wd / "diar.json")["segments"]
        disk = _load(wd / "sentences.json")
        before, _ = recut(words, segments, snap=False)
        after, moved = recut(words, segments, snap=True)
        print(f"{vid}: {moved} changes moved by snap_turns · rebuilt cut "
              f"{'equals' if before == disk else 'differs from'} sentences.json")
        print(_line("on disk", score(disk, labels)))
        print(_line("before", score(before, labels)))
        print(_line("after", score(after, labels)))
    return 0 if found else 1


if __name__ == "__main__":
    sys.exit(main())
