"""How one English term is translated in different ways inside a file and inside a channel.

Read-only over <root>/<id>/translation.json and source.info.json; writes nothing. The terms and
their translation variants come from the map beside this script (term_drift_map.json): per term,
a `src` pattern matched in `src_en` (a hyphen counts as part of the word, so pre-training is not
training) and per variant a list of patterns matched at a word start in `text_ru`, case-insensitive.
The Latin spelling left in `text_ru` is a variant of its own (`latin`, the src pattern). `text_ru`
is read on its written side: a `[[written|spoken]]` span counts as what it shows.

Pairing is per sentence: a variant counts only in the `text_ru` of a sentence whose `src_en` holds
the term, so the same Russian word used for something else elsewhere in the file is not counted,
and a variant counts at most as many times in a sentence as the term occurs in its `src_en`.
A sentence with the term and no mapped variant goes to `unmatched`, which is printed and never
counts as a variant (an omission, a pronoun, or a gap in the map: `--unmatched TERM` lists them).

A file DRIFTS on a term when the term occurs 3+ times in its `src_en` and its `text_ru` holds 2+
variants. A channel is the same rule over all its files pooled. Drift is FOUND at a grain when
some term drifts in 20%+ of the files (channels) where it occurs 3+ times. Beside it, as a reading
aid that decides nothing, `minor` counts only the drift whose variants other than the most frequent
one take 10%+ of the matches: a single stray rendering (a proper name, a code identifier, the
original in brackets) already makes a file drift under the rule. A pooled channel drifts whenever
one of its files does, so `ch2+ between` counts, over the channels with 2+ files, those that drift
while none of their files does: the drift that lies between the files of a channel alone.

Path classes, read off the workdir because translation.json carries no route stamp: chunked = a
`translate/<from>-<to>.json` exists; one agent = `translate.done` exists; anything else is
excluded and counted. Every figure is printed per class and for both together. The channel is
`channel` of source.info.json, else `uploader`; a video without source.info.json stays at the file
grain and is left out of the channel grain.

Run with the .venv-asr python from the repo root:

    .venv-asr\\Scripts\\python.exe -X utf8 scripts\\term_drift.py [--root work]
    ... --unmatched alignment       sentences of one term whose text_ru has no mapped variant
    ... --candidates                word forms of 6+ letters in src_en by count, in 3+ videos
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from overdub.normalize import written_form  # noqa: E402

MIN_OCC = 3
MIN_VARIANTS = 2
FOUND_SHARE = 0.20
MINOR_SHARE = 0.10
LATIN = "latin"
UNMATCHED = "unmatched"
CLASSES = ("chunked", "one-agent")
_CHUNK_FILE = re.compile(r"\d+-\d+\.json")


@dataclass
class Term:
    name: str
    src: re.Pattern
    variants: dict[str, re.Pattern]


@dataclass
class Tally:
    """One term in one file, or pooled over a channel: src occurrences, and per variant (and
    `unmatched`) the count and the first sentence id it was seen in."""
    occ: int = 0
    seen: dict[str, list] = field(default_factory=dict)

    def add(self, label: str, n: int, sid) -> None:
        if label in self.seen:
            self.seen[label][0] += n
        else:
            self.seen[label] = [n, sid]

    def variants(self) -> list[str]:
        return [k for k in self.seen if k != UNMATCHED]

    def eligible(self) -> bool:
        return self.occ >= MIN_OCC

    def drifts(self) -> bool:
        return self.eligible() and len(self.variants()) >= MIN_VARIANTS

    def drifts_minor(self) -> bool:
        counts = sorted((self.seen[k][0] for k in self.variants()), reverse=True)
        return self.drifts() and (sum(counts) - counts[0]) / sum(counts) >= MINOR_SHARE

    def merge(self, other: "Tally") -> None:
        self.occ += other.occ
        for label, (n, sid) in other.seen.items():
            self.add(label, n, sid)


def load_terms(path: Path) -> list[Term]:
    raw = json.loads(path.read_text(encoding="utf-8"))["terms"]
    terms = []
    for name, spec in raw.items():
        src = re.compile(rf"(?<![\w-])(?:{spec['src']})(?![\w-])", re.IGNORECASE)
        variants = {label: re.compile(r"(?<!\w)(?:" + "|".join(pats) + ")", re.IGNORECASE)
                    for label, pats in spec["variants"].items()}
        # in text_ru a hyphen joins the Latin word to Russian ("alignment-исследования")
        variants[LATIN] = re.compile(rf"(?<!\w)(?:{spec['src']})(?!\w)", re.IGNORECASE)
        terms.append(Term(name, src, variants))
    return terms


def tally(translation: list, term: Term) -> Tally:
    t = Tally()
    for s in translation:
        occ = len(term.src.findall(s.get("src_en") or ""))
        if not occ:
            continue
        t.occ += occ
        ru = written_form(s.get("text_ru") or "")
        hit = False
        for label, rx in term.variants.items():
            n = min(len(rx.findall(ru)), occ)
            if n:
                t.add(label, n, s.get("id"))
                hit = True
        if not hit:
            t.add(UNMATCHED, 1, s.get("id"))
    return t


def path_class(workdir: Path) -> str | None:
    chunks = workdir / "translate"
    if chunks.is_dir() and any(_CHUNK_FILE.fullmatch(p.name) for p in chunks.iterdir()):
        return "chunked"
    if (workdir / "translate.done").is_file():
        return "one-agent"
    return None


def channel_of(workdir: Path) -> str | None:
    info = workdir / "source.info.json"
    if not info.is_file():
        return None
    meta = json.loads(info.read_text(encoding="utf-8"))
    return meta.get("channel") or meta.get("uploader") or None


@dataclass
class Video:
    vid: str
    cls: str
    channel: str | None
    translation: list


def scan(root: Path) -> tuple[list[Video], int, Counter]:
    """Included videos, the number of translation.json files, and the excluded ones by reason."""
    videos, n_files, excluded = [], 0, Counter()
    for tr_path in sorted(root.glob("*/translation.json")):
        n_files += 1
        workdir = tr_path.parent
        cls = path_class(workdir)
        if cls is None:
            excluded["no marker (no translate/<from>-<to>.json, no translate.done)"] += 1
            continue
        try:
            translation = json.loads(tr_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            excluded["unreadable translation.json"] += 1
            continue
        if not isinstance(translation, list) or not translation:
            excluded["empty or not a list"] += 1
            continue
        videos.append(Video(workdir.name, cls, channel_of(workdir), translation))
    return videos, n_files, excluded


def _cells(t: Tally) -> str:
    parts = [f"src {t.occ}"]
    for label, (n, sid) in t.seen.items():
        parts.append(f"{label} {n} (#{sid})")
    return " · ".join(parts)


def _share(units: list[Tally], drifts=None) -> tuple[int, int]:
    drifts = drifts or Tally.drifts
    eligible = [u for u in units if u.eligible()]
    return sum(drifts(u) for u in eligible), len(eligible)


def _fmt_share(d: int, n: int) -> str:
    return f"{d}/{n} {100 * d / n:5.1f}%" if n else f"{d}/{n}    —"


def channel_tallies(videos: list[Video],
                    per_file: dict[str, Tally]) -> dict[str, tuple[list[Tally], Tally]]:
    """Per channel: the tallies of its files and their pool."""
    pooled: dict[str, tuple[list[Tally], Tally]] = {}
    for v in videos:
        if v.channel is None:
            continue
        files, t = pooled.setdefault(v.channel, ([], Tally()))
        files.append(per_file[v.vid])
        t.merge(per_file[v.vid])
    return pooled


def _between(files_and_pool: tuple[list[Tally], Tally]) -> bool:
    """The pool drifts while no file of the channel does: drift between files only."""
    files, pool = files_and_pool
    return pool.drifts() and not any(f.drifts() for f in files)


def report(videos: list[Video], terms: list[Term]) -> None:
    tallies = {term.name: {v.vid: tally(v.translation, term) for v in videos} for term in terms}
    by_vid = {v.vid: v for v in videos}

    print("\n== per term and file (* = drifts) ==")
    for term in terms:
        print(f"\n{term.name}")
        for vid, t in tallies[term.name].items():
            if t.occ:
                mark = "*" if t.drifts() else " "
                print(f" {mark} {vid:<13} {by_vid[vid].cls:<9} {_cells(t)}")

    print("\n== per channel (files pooled; * = drifts; n = files, d = files that drift) ==")
    channels = sorted({v.channel for v in videos if v.channel is not None})
    for ch in channels:
        files = [v for v in videos if v.channel == ch]
        print(f"\n{ch} · files {len(files)} "
              f"({', '.join(f'{c} {sum(v.cls == c for v in files)}' for c in CLASSES)})")
        for term in terms:
            per = [tallies[term.name][v.vid] for v in files]
            pooled = Tally()
            for t in per:
                pooled.merge(t)
            if not pooled.occ:
                continue
            mark = "*" if pooled.drifts() else " "
            d, n = _share(per)
            print(f" {mark} {term.name:<12} files with term {sum(t.occ > 0 for t in per)} · "
                  f"d/n {d}/{n} · {_cells(pooled)}")

    groups = [(c, [v for v in videos if v.cls == c]) for c in CLASSES] + [("both", videos)]
    cols = ("file", "file minor", "channel", "channel minor", "ch2+", "ch2+ between")
    found: dict[str, dict[str, bool]] = {}
    for g, vs in groups:
        n_ch = len({v.channel for v in vs if v.channel is not None})
        n_multi = sum(len(files) >= 2 for files, _ in channel_tallies(vs, tallies[terms[0].name])
                      .values())
        print(f"\n== {g}: units that drift / units where the term occurs {MIN_OCC}+ times ==")
        print(f"   files {len(vs)} ({sum(v.channel is not None for v in vs)} with a channel) · "
              f"channels {n_ch} ({n_multi} with 2+ files)")
        print(f"   minor = drift whose variants other than the most frequent take "
              f"{MINOR_SHARE:.0%}+ of the matches (a reading aid, not the verdict); "
              f"ch2+ = channels with 2+ files; between = of those, the channels that drift while "
              f"none of their files does")
        print(f"{'term':<12} " + " ".join(f"{c:>15}" for c in cols))
        found[g] = dict.fromkeys(cols, False)
        at_bar = dict.fromkeys(cols, 0)
        for term in terms:
            per_file = [tallies[term.name][v.vid] for v in vs]
            pooled = channel_tallies(vs, tallies[term.name])
            per_ch = [t for _, t in pooled.values()]
            multi = [fp for fp in pooled.values() if len(fp[0]) >= 2]
            eligible_multi = [fp for fp in multi if fp[1].eligible()]
            shares = {"file": _share(per_file, Tally.drifts),
                      "file minor": _share(per_file, Tally.drifts_minor),
                      "channel": _share(per_ch, Tally.drifts),
                      "channel minor": _share(per_ch, Tally.drifts_minor),
                      "ch2+": _share([t for _, t in multi], Tally.drifts),
                      "ch2+ between": (sum(map(_between, eligible_multi)), len(eligible_multi))}
            for c, (d, n) in shares.items():
                if n and d / n >= FOUND_SHARE:
                    found[g][c] = True
                    at_bar[c] += 1
            print(f"{term.name:<12} " + " ".join(f"{_fmt_share(*shares[c]):>15}" for c in cols))
        print(f"{f'terms {FOUND_SHARE:.0%}+':<12} "
              + " ".join(f"{f'{at_bar[c]}/{len(terms)}':>15}" for c in cols))

    print(f"\n== verdict (some term drifts in {FOUND_SHARE:.0%}+ of the units) ==")
    for g, vs in groups:
        n_ch = len({v.channel for v in vs if v.channel is not None})
        f = {c: "needed" if found[g][c] else "not needed" for c in cols}
        print(f"{g:<10} files {len(vs)}, channels {n_ch}: per-file glossary {f['file']} · "
              f"per-channel glossary {f['channel']} (channels with 2+ files: {f['ch2+']}) · "
              f"on minor drift: per-file {f['file minor']}, per-channel {f['channel minor']} · "
              f"on drift between files only: {f['ch2+ between']}")


def unmatched(videos: list[Video], term: Term) -> None:
    for v in videos:
        for s in v.translation:
            if not term.src.search(s.get("src_en") or ""):
                continue
            ru = written_form(s.get("text_ru") or "")
            if not any(rx.search(ru) for rx in term.variants.values()):
                print(f"{v.vid} #{s.get('id')}\n  EN {s.get('src_en')}\n  RU {ru}")


def candidates(videos: list[Video]) -> None:
    count, spread = Counter(), Counter()
    for v in videos:
        seen = set()
        for s in v.translation:
            for w in re.findall(r"[A-Za-z]+", s.get("src_en") or ""):
                if len(w) >= 6:
                    count[w.lower()] += 1
                    seen.add(w.lower())
        spread.update(seen)
    for w, n in count.most_common():
        if spread[w] >= 3:
            print(f"{w:<20} {n:>7} {spread[w]:>4}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", type=Path, default=Path("work"), help="work root to scan")
    ap.add_argument("--map", type=Path, default=Path(__file__).with_name("term_drift_map.json"),
                    help="terms and their variants")
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--unmatched", metavar="TERM",
                      help="list the sentences of TERM whose text_ru has no mapped variant")
    mode.add_argument("--candidates", action="store_true",
                      help="word forms of 6+ letters in src_en by count (word, count, videos)")
    args = ap.parse_args(argv)

    terms = load_terms(args.map)
    videos, n_files, excluded = scan(args.root)
    if not videos:
        sys.exit(f"no chunked or one-agent translation.json under {args.root}")
    if args.candidates:
        candidates(videos)
        return 0
    if args.unmatched:
        by_name = {t.name: t for t in terms}
        if args.unmatched not in by_name:
            sys.exit(f"no term {args.unmatched!r} in {args.map}")
        unmatched(videos, by_name[args.unmatched])
        return 0

    print(f"translation.json files {n_files} · included {len(videos)} ("
          + ", ".join(f"{c} {sum(v.cls == c for v in videos)}" for c in CLASSES) + ")")
    print("excluded: " + (", ".join(f"{k} {n}" for k, n in sorted(excluded.items())) or "none"))
    no_channel = [v.vid for v in videos if v.channel is None]
    print(f"no source.info.json (file grain only): {len(no_channel)}"
          + (f" — {', '.join(no_channel)}" if no_channel else ""))
    report(videos, terms)
    return 0


if __name__ == "__main__":
    sys.exit(main())
