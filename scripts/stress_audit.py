r"""Stress listening list: the most frequent English words the dub reads through CMUdict with a
stress mark, rendered for an ear verdict on that mark.

    .venv-asr\Scripts\python.exe -X utf8 scripts\stress_audit.py
    .venv-asr\Scripts\python.exe -X utf8 scripts\stress_audit.py --top 200

Writes stress.mp3 and stress.tsv under --out (default work-exp/stress-audit). It renders, it
does not judge: the verdict comes from the ear, and a bad item is pinned in WORDS by hand.

What it selects. Every work/<id>/pronounce_audit.json names the English tokens of that video's
translation, lowercased, with the ids of the sentences they occur in. The stored reading is not
used: most audits predate the CMUdict step, so each token is resolved again by the current
`overdub.pronounce`. The lowercase hides what the resolver tells apart (AAA is spelled out, aaa
is a CMUdict word), so the token's real spelling is read back from `text_ru` of those sentences
in the same folder's translation.json, tokenized exactly as `audit_events` tokenizes. A spelling
that resolves through CMUdict to a reading with "+" is kept. Spellings that differ only in case
and give the same reading are one row, shown in their most frequent spelling. Frequency is the
number of occurrences found in the text over every video; rows are ordered by frequency, then by
video count, then by word, so a re-run over the same corpus numbers them the same.

What it renders, per row, in one engine process with the configured voice: the row number in
words, a pause, our reading with its "+", a pause, the same reading without "+" (where Silero
puts the stress itself), and a second of silence. A row whose render fails is printed and left
silent, so the numbers in the mp3 still match the table.

Read-only towards the pipeline: it reads work/ and writes only under --out.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from overdub.config import Config                                          # noqa: E402
from overdub.normalize import _n2w                                         # noqa: E402
from overdub.pronounce import (ALNUM_BOUNDARY, TOKEN_RE, _resolve,          # noqa: E402
                               replace_phrases, speak_dots)

ROOT = Path(__file__).resolve().parent.parent
GAP_PART, GAP_ITEM = 0.5, 1.0          # seconds of silence after a part / after a row


def _tokens(text: str) -> list[str]:
    """The tokens audit_events sees in `text`, in their written case."""
    t = ALNUM_BOUNDARY.sub(" ", speak_dots(replace_phrases(text)))
    return [m.group(0) for m in TOKEN_RE.finditer(t)]


def collect(work: Path) -> tuple[list[dict], Counter]:
    """(rows, problems): every stressed CMUdict reading in the audits of `work`, ordered for
    listening; problems counts what a stale audit pointed at and the text no longer holds."""
    forms: dict[tuple[str, str], Counter] = {}          # (low, reading) -> spelling -> hits
    videos: dict[tuple[str, str], set[str]] = {}
    problems: Counter = Counter()
    for audit in sorted(work.glob("*/pronounce_audit.json")):
        d = audit.parent
        try:
            tokens = json.loads(audit.read_text(encoding="utf-8")).get("tokens") or {}
        except (OSError, ValueError):
            problems["unreadable audit"] += 1
            continue
        if not tokens:
            continue
        try:
            recs = {r["id"]: r.get("text_ru") or ""
                    for r in json.loads((d / "translation.json").read_text(encoding="utf-8"))}
        except (OSError, ValueError, KeyError, TypeError):
            problems["no readable translation.json"] += 1
            continue
        cache: dict[int, list[str]] = {}
        for low, entry in tokens.items():
            found = 0
            for sid in entry.get("ids") or []:
                if sid not in recs:
                    problems["id not in translation"] += 1
                    continue
                if sid not in cache:
                    cache[sid] = _tokens(recs[sid])
                for tok in cache[sid]:
                    if tok.lower() != low:
                        continue
                    found += 1
                    via, spoken = _resolve(tok)
                    if via == "cmudict" and "+" in spoken:
                        key = (low, spoken)
                        forms.setdefault(key, Counter())[tok] += 1
                        videos.setdefault(key, set()).add(d.name)
            if not found:
                problems["token not in its sentences"] += 1
    rows = []
    for key, spellings in forms.items():
        word = min(spellings, key=lambda s: (-spellings[s], s))
        rows.append({"word": word, "reading": key[1], "freq": sum(spellings.values()),
                     "videos": len(videos[key])})
    rows.sort(key=lambda r: (-r["freq"], -r["videos"], r["word"]))
    for n, r in enumerate(rows, 1):
        r["n"] = n
    return rows, problems


def write_tsv(rows: list[dict], path: Path) -> None:
    lines = ["n\tword\treading\tfreq\tvideos"]
    lines += [f"{r['n']}\t{r['word']}\t{r['reading']}\t{r['freq']}\t{r['videos']}" for r in rows]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def render(rows: list[dict], cfg: Config, mp3: Path) -> int:
    """Synthesize the list into `mp3`; returns the number of rows that failed to render."""
    import numpy as np
    import soundfile as sf

    from overdub.stages.download import _tool_exe
    from overdub.tts import build_engine

    engine = build_engine(cfg)
    sr = engine.sample_rate
    pieces: list[np.ndarray] = []
    failed = 0
    with tempfile.TemporaryDirectory(prefix="stress-audit-") as tmp:
        wav = Path(tmp) / "part.wav"
        for r in rows:
            parts = [(_n2w(r["n"]), GAP_PART), (r["reading"], GAP_PART),
                     (r["reading"].replace("+", ""), GAP_ITEM)]
            item: list[np.ndarray] = []
            try:
                for text, gap in parts:
                    engine.synthesize(text, wav)
                    audio, _ = sf.read(str(wav), dtype="float32")
                    item += [audio, np.zeros(int(gap * sr), dtype="float32")]
            except Exception as e:                      # a failed render is a finding, not a skip
                failed += 1
                print(f"[error] {r['n']} {r['word']}: {e}", file=sys.stderr)
                item = [np.zeros(int(GAP_ITEM * sr), dtype="float32")]
            pieces += item
        engine.close()
        joined = Path(tmp) / "joined.wav"
        full = np.concatenate(pieces)
        sf.write(str(joined), full, sr, format="WAV", subtype="PCM_16")
        subprocess.run([_tool_exe("ffmpeg"), "-v", "error", "-y", "-i", str(joined),
                        "-c:a", "libmp3lame", "-q:a", "3", str(mp3)], check=True)
    m, s = divmod(round(len(full) / sr), 60)
    print(f"{mp3} · {m}:{s:02d}")
    return failed


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--work", type=Path, default=ROOT / "work")
    ap.add_argument("--out", type=Path, default=ROOT / "work-exp" / "stress-audit")
    ap.add_argument("--config", type=Path, default=ROOT / "overdub.toml")
    ap.add_argument("--top", type=int, default=100, help="rows to list and render (default 100)")
    args = ap.parse_args()

    rows, problems = collect(args.work)
    print(f"{len(rows)} stressed CMUdict readings, {sum(r['freq'] for r in rows)} occurrences")
    for what, n in sorted(problems.items()):
        print(f"[stale] {what}: {n}")
    top = rows[:args.top]
    if not top:
        sys.exit(f"{args.work}: no stressed CMUdict reading in any pronounce_audit.json")
    args.out.mkdir(parents=True, exist_ok=True)
    write_tsv(top, args.out / "stress.tsv")
    cfg = Config.load(args.config if args.config.exists() else None)
    print(f"{cfg.tts_engine} · {cfg.tts_voice} · {len(top)} rows -> {args.out / 'stress.tsv'}")
    failed = render(top, cfg, args.out / "stress.mp3")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
