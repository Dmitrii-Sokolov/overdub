"""How often a speaker change cuts a phrase, over the multi-speaker workdirs on disk, and a
random listening sheet of the two classes the ear has to judge.

Population: every <root>/<id>/ whose diar.json names two or more speakers and whose
sentences.json carries `speaker`. The cut is read as it is on disk — it is what goes to the
dub — and nothing is re-cut or re-diarized.

Classes (one change may fall into several):

- change: two neighbouring sentences with different `speaker`;
- unfinished: the sentence before a change, closers » " ' ) ] stripped from its end, does not
  end in . ! ? …;
- long_reply: unfinished, and the new speaker's run (the consecutive sentences of that speaker
  from the change on) holds more than ISLAND_MAX_WORDS words;
- late: unfinished, one of its last 3 words ends in a terminator, and the next sentence starts
  with a lower-case letter;
- early: the next sentence starts with a lower-case letter, one of its first 2 words ends in a
  terminator, and the sentence before is unfinished;
- shard: a SENTENCE of at most SHARD_MAX_SEC whose two neighbours share one speaker, another
  than its own;
- one_word: a SENTENCE of one word lasting under ONE_WORD_MAX_SEC, wherever it stands;
- one_word_turn: a one_word sentence on either side of a change;
- truncated: both sentences of the change have src == "truncated" in translation.json; n/a
  where translation.json is absent or does not match sentences.json id for id.

Every share is taken over the changes, sentence-level classes included. The denominator of
the totals leaves out the videos named with --apart; each of them gets its own row.

The sheet draws up to --per-class long replies and shards with a seeded random generator,
shards first, at most --per-video rows from one video across the sheet, from workdirs that
still hold source.wav. Each row's `classes` lists every class on that change and on the
sentence after it; a shard row adds the classes of the change out of the shard, prefixed
`out:`. Its `ss` is three seconds before the change, the clip start.

Run with the .venv-asr python from the repo root:

    .venv-asr\\Scripts\\python.exe -X utf8 scripts\\diarize_turn_audit.py [--root work] [--sample fixtures\\diarize-turn-cuts\\ear-sample.tsv]
"""

from __future__ import annotations

import argparse
import json
import random
import sys
from dataclasses import dataclass, field
from pathlib import Path

ISLAND_MAX_WORDS = 3          # the diarize stage's island limit; a longer reply is a real turn
TERMINATORS = ".!?…"
CLOSERS = "»\"')]"
OPENERS = "«\"'(["
SHARD_MAX_SEC = 0.32          # four steps of Parakeet's 80 ms timestamp grid
ONE_WORD_MAX_SEC = 1.0
LATE_TAIL_WORDS = 3
EARLY_HEAD_WORDS = 2
_EPS = 1e-6

CHANGE_CLASSES = ("unfinished", "long_reply", "late", "early", "late_or_early", "truncated")
SENTENCE_CLASSES = ("shard", "one_word", "one_word_turn")
CLASSES = CHANGE_CLASSES + SENTENCE_CLASSES


def _ends_in_terminator(token: str) -> bool:
    core = token.rstrip().rstrip(CLOSERS)
    return bool(core) and core[-1] in TERMINATORS


def unfinished(text: str) -> bool:
    return not _ends_in_terminator(text)


def starts_lower(text: str) -> bool:
    core = text.lstrip().lstrip(OPENERS)
    return bool(core) and core[0].islower()


def _words(text: str) -> list[str]:
    return text.split()


@dataclass
class Tally:
    vid: str
    sentences: int = 0
    changes: int = 0
    counts: dict = field(default_factory=lambda: {c: 0 for c in CLASSES})
    truncated_known: bool = True            # False: no usable translation.json, the class is n/a
    long_replies: list = field(default_factory=list)   # sentence index where the reply starts
    shards: list = field(default_factory=list)         # sentence index of the shard
    # sentence index → every class on the change into that sentence and on the sentence itself
    classes_at: dict = field(default_factory=dict)

    def mark(self, i: int, cls: str) -> None:
        self.counts[cls] += 1
        self.classes_at.setdefault(i, []).append(cls)


def _translation_src(sentences: list[dict], translation: "list[dict] | None") -> "dict | None":
    """id → src, or None when the translation is absent or does not match the cut id for id."""
    if translation is None:
        return None
    by_id = {t.get("id"): t for t in translation}
    for s in sentences:
        t = by_id.get(s["id"])
        if t is None or abs(float(t.get("start", -1)) - float(s["start"])) > 1e-3 \
                or abs(float(t.get("end", -1)) - float(s["end"])) > 1e-3:
            return None
    return {s["id"]: by_id[s["id"]].get("src") for s in sentences}


def classify(vid: str, sentences: list[dict], translation: "list[dict] | None") -> Tally:
    t = Tally(vid=vid, sentences=len(sentences))
    src = _translation_src(sentences, translation)
    t.truncated_known = src is not None
    n = len(sentences)
    at_change: set[int] = set()
    for i in range(1, n):
        prev, cur = sentences[i - 1], sentences[i]
        if prev.get("speaker") is None or cur.get("speaker") is None \
                or prev["speaker"] == cur["speaker"]:
            continue
        t.changes += 1
        at_change.update((i - 1, i))
        unfin = unfinished(prev["text"])
        lower = starts_lower(cur["text"])
        late = early = False
        if unfin:
            t.mark(i, "unfinished")
            run_words, j = 0, i
            while j < n and sentences[j].get("speaker") == cur["speaker"]:
                run_words += len(_words(sentences[j]["text"]))
                j += 1
            if run_words > ISLAND_MAX_WORDS:
                t.mark(i, "long_reply")
                t.long_replies.append(i)
            if lower:
                late = any(_ends_in_terminator(w) for w in _words(prev["text"])[-LATE_TAIL_WORDS:])
                early = any(_ends_in_terminator(w) for w in _words(cur["text"])[:EARLY_HEAD_WORDS])
        if late:
            t.mark(i, "late")
        if early:
            t.mark(i, "early")
        if late or early:
            t.mark(i, "late_or_early")
        if src is not None and src[prev["id"]] == "truncated" and src[cur["id"]] == "truncated":
            t.mark(i, "truncated")
    for k, s in enumerate(sentences):
        dur = float(s["end"]) - float(s["start"])
        if 0 < k < n - 1:
            a, b = sentences[k - 1].get("speaker"), sentences[k + 1].get("speaker")
            if a is not None and a == b and s.get("speaker") not in (None, a) \
                    and dur <= SHARD_MAX_SEC + _EPS:
                t.mark(k, "shard")
                t.shards.append(k)
        if len(_words(s["text"])) == 1 and dur < ONE_WORD_MAX_SEC:
            t.mark(k, "one_word")
            if k in at_change:
                t.mark(k, "one_word_turn")
    return t


def _load(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def scan(root: Path) -> list[tuple[Tally, list[dict], bool]]:
    """(tally, sentences, has source.wav) per workdir of the population, sorted by id."""
    out = []
    for diar_path in sorted(root.glob("*/diar.json")):
        wd = diar_path.parent
        sent_path = wd / "sentences.json"
        if not sent_path.exists():
            continue
        if (_load(diar_path).get("speakers") or 0) < 2:
            continue
        sentences = _load(sent_path)
        if not any("speaker" in s for s in sentences):
            continue
        tr_path = wd / "translation.json"
        translation = _load(tr_path) if tr_path.exists() else None
        out.append((classify(wd.name, sentences, translation), sentences,
                    (wd / "source.wav").exists()))
    return out


def _cell(n: int, changes: int) -> str:
    return f"{n} ({100 * n / changes:.1f}%)" if changes else str(n)


def table(tallies: list[Tally], apart: set[str]) -> str:
    head = "| video | sentences | changes | " + " | ".join(CLASSES) + " |"
    lines = [head, "|" + "---|" * (3 + len(CLASSES))]

    def row(name: str, ts: list[Tally]) -> str:
        changes = sum(t.changes for t in ts)
        cells = []
        for c in CLASSES:
            if c == "truncated":
                known = [t for t in ts if t.truncated_known]
                if not known:
                    cells.append("n/a")
                    continue
                k_changes = sum(t.changes for t in known)
                cell = _cell(sum(t.counts[c] for t in known), k_changes)
                if len(known) < len(ts):
                    cell += f" of {k_changes}"
                cells.append(cell)
            else:
                cells.append(_cell(sum(t.counts[c] for t in ts), changes))
        return f"| {name} | {sum(t.sentences for t in ts)} | {changes} | " + " | ".join(cells) + " |"

    inside = [t for t in tallies if t.vid not in apart]
    for t in inside:
        lines.append(row(f"`{t.vid}`", [t]))
    lines.append(row(f"**total, {len(inside)} videos**", inside))
    for t in tallies:
        if t.vid in apart:
            lines.append(row(f"`{t.vid}` (apart)", [t]))
    return "\n".join(lines)


def _clean(text: str) -> str:
    return " ".join(text.split())


def sample(population: list[tuple[Tally, list[dict], bool]], apart: set[str], seed: int,
           per_class: int, per_video: int) -> tuple[list[dict], dict]:
    """Sheet rows and, per class, how many were drawn against how many were asked."""
    rng = random.Random(seed)
    by_vid = {t.vid: s for t, s, wav in population if wav and t.vid not in apart}
    classes_at = {t.vid: t.classes_at for t, _, _ in population}
    pools = {"shard": [], "long_reply": []}
    for t, _, wav in population:
        if t.vid in by_vid:
            pools["shard"] += [(t.vid, k) for k in t.shards]
            pools["long_reply"] += [(t.vid, i) for i in t.long_replies]
    per_vid: dict[str, int] = {}
    taken: set = set()
    rows: list[dict] = []
    drawn = {}
    for cls in ("shard", "long_reply"):
        pool = sorted(pools[cls])
        rng.shuffle(pool)
        got = 0
        for vid, k in pool:
            if got == per_class:
                break
            if per_vid.get(vid, 0) >= per_video or (vid, k) in taken:
                continue
            sents = by_vid[vid]
            start = float(sents[k]["start"])
            classes = list(classes_at[vid].get(k, []))
            if cls == "shard":
                classes += ["out:" + c for c in classes_at[vid].get(k + 1, [])
                            if c in CHANGE_CLASSES]
            rows.append({"class": cls, "classes": ",".join(classes),
                         "video": vid, "time": f"{start:.2f}",
                         "ss": f"{max(0.0, start - 3):.2f}",
                         "before": _clean(sents[k - 1]["text"]),
                         "after": _clean(sents[k]["text"]),
                         "next": _clean(sents[k + 1]["text"]) if k + 1 < len(sents) else "",
                         "verdict": ""})
            per_vid[vid] = per_vid.get(vid, 0) + 1
            taken.add((vid, k))
            got += 1
        drawn[cls] = (got, per_class)
    return rows, drawn


SHEET_COLUMNS = ("class", "classes", "video", "time", "ss", "before", "after", "next", "verdict")


def write_sheet(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = ["\t".join(SHEET_COLUMNS)] + ["\t".join(r[c] for c in SHEET_COLUMNS) for r in rows]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", type=Path, default=Path("work"), help="work root to scan")
    ap.add_argument("--apart", nargs="*", default=["P03bQlczlK0"],
                    help="videos reported on their own row, outside the totals and the sheet")
    ap.add_argument("--sample", type=Path, default=None, help="write the listening sheet here")
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--per-class", type=int, default=30)
    ap.add_argument("--per-video", type=int, default=3)
    args = ap.parse_args(argv)

    population = scan(args.root)
    if not population:
        sys.exit(f"no multi-speaker workdir with speaker-labelled sentences under {args.root}")
    apart = set(args.apart)
    tallies = [t for t, _, _ in population]
    print(f"workdirs {len(tallies)} · with source.wav {sum(w for _, _, w in population)} · "
          f"truncated n/a {sum(not t.truncated_known for t in tallies)}")
    print(table(tallies, apart))
    if args.sample:
        rows, drawn = sample(population, apart, args.seed, args.per_class, args.per_video)
        write_sheet(args.sample, rows)
        print(f"sheet {args.sample}: {len(rows)} rows from {len({r['video'] for r in rows})} videos · "
              + " · ".join(f"{c} {g}/{w}" for c, (g, w) in drawn.items()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
