"""MIN_SENT_CHARS listening probe — does an ultra-short sentence render cleanly on Silero alone?

`MIN_SENT_CHARS` (stages/transcribe.py) merges a sentence shorter than 15 EN chars into a
neighbour. The value was calibrated on the retired F5 engine, whose tiny texts echoed the
reference tail. This probe builds the listening material that decides whether the threshold is
still needed on Silero; it renders, it does not judge. The verdict comes from the ear.

    .venv-asr\\Scripts\\python.exe -X utf8 scripts\\min_sent_chars_probe.py
    .venv-asr\\Scripts\\python.exe -X utf8 scripts\\min_sent_chars_probe.py --select-only
    .venv-asr\\Scripts\\python.exe -X utf8 scripts\\min_sent_chars_probe.py --weigh <id>_<sid> ...

What it selects: a render unit (synthesize.build_units, with the config's grouping knobs) made of
ONE sentence whose `src_en` is shorter than MIN_SENT_CHARS and whose `text_tts` is not empty —
the short sentences that really do reach the engine on their own — from every translated workdir
whose translation.json was written on or after 2026-07-26 (the Silero era). Shorts with the same
`text_tts` are kept once, the EN lengths are taken round-robin so every length 1..14 is heard,
and no video gives more than --per-video units. The order inside a length is a hash of
(video id, sentence id), so a re-run over the same corpus picks the same sample.

What it renders, per selected unit, in one engine process with voice `eugene` and plain text:
  <id>_<sid>_alone.wav   the short sentence's text_tts on its own
  <id>_<sid>_merged.wav  the short and its neighbour joined by a space, in timeline order
The neighbour is picked the way _merge_short picks one — the smaller gap wins, a tie goes to the
previous sentence — among the adjacent sentences of the same speaker with a non-empty text_tts.
_merge_short's gap and length caps are not applied: the merged version answers "what would the
merge have sounded like", not "would the merge have happened". A short with no such neighbour is
skipped. sample.json beside the wavs lists every pair with both texts and both durations.

--weigh takes the pairs the ear found broken and carries that verdict from sample.json over to
the current candidates (see weigh()); it renders nothing.

Read-only towards the pipeline: it reads work/<id>/translation.json and writes only under --out.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
from collections import Counter
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from overdub.config import Config                                       # noqa: E402
from overdub.stages.synthesize import build_units                       # noqa: E402
from overdub.stages.transcribe import MIN_SENT_CHARS                    # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
SILERO_EPOCH = datetime(2026, 7, 26)
VOICE = "eugene"


def _neighbour(segs: list[dict], k: int) -> tuple[str, dict, float] | None:
    """('prev'|'next', sentence, gap) for segs[k], chosen as _merge_short chooses, or None."""
    s = segs[k]
    found = []
    if k > 0:
        found.append(("prev", segs[k - 1], s["start"] - segs[k - 1]["end"]))
    if k + 1 < len(segs):
        found.append(("next", segs[k + 1], segs[k + 1]["start"] - s["end"]))
    found = [f for f in found
             if f[1].get("speaker") == s.get("speaker") and (f[1].get("text_tts") or "").strip()]
    if not found:
        return None
    if len(found) == 2:
        return found[1] if found[1][2] < found[0][2] else found[0]
    return found[0]


def candidates(work: Path, cfg: Config) -> list[dict]:
    out = []
    for d in sorted(p for p in work.iterdir() if p.is_dir()):
        tr = d / "translation.json"
        if not tr.exists() or datetime.fromtimestamp(tr.stat().st_mtime) < SILERO_EPOCH:
            continue
        try:
            segs = json.loads(tr.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            print(f"[skip] {d.name}: unreadable translation.json", file=sys.stderr)
            continue
        if not segs or [s.get("id") for s in segs] != list(range(len(segs))):
            continue
        units = build_units(segs, cfg.group_gap_max, cfg.group_span_max, cfg.group_chars_max)
        for u in units:
            if len(u["ids"]) != 1:
                continue
            k = u["ids"][0]
            s = segs[k]
            text = (s.get("text_tts") or "").strip()
            en = (s.get("src_en") or "").strip()
            if not text or not en or len(en) >= MIN_SENT_CHARS:
                continue
            nb = _neighbour(segs, k)
            if nb is None:
                continue
            side, other, gap = nb
            other_text = other["text_tts"].strip()
            merged = f"{other_text} {text}" if side == "prev" else f"{text} {other_text}"
            out.append({"id": d.name, "sid": k, "en_len": len(en), "src_en": en,
                        "alone_text": text, "neighbour_sid": other["id"], "side": side,
                        "gap": round(gap, 3), "merged_text": merged})
    return out


def select(cands: list[dict], n: int, per_video: int) -> list[dict]:
    def order(c: dict) -> str:
        return hashlib.sha1(f"{c['id']}:{c['sid']}".encode()).hexdigest()

    seen: set[str] = set()
    by_len: dict[int, list[dict]] = {}
    for c in sorted(cands, key=order):
        key = c["alone_text"].lower()
        if key in seen:
            continue
        seen.add(key)
        by_len.setdefault(c["en_len"], []).append(c)

    picked: list[dict] = []
    per: dict[str, int] = {}
    while len(picked) < n and any(by_len.values()):
        for length in sorted(by_len):
            pool = by_len[length]
            while pool and per.get(pool[0]["id"], 0) >= per_video:
                pool.pop(0)
            if pool and len(picked) < n:
                c = pool.pop(0)
                per[c["id"]] = per.get(c["id"], 0) + 1
                picked.append(c)
    return sorted(picked, key=lambda c: (c["en_len"], c["id"], c["sid"]))


def weigh(cands: list[dict], pairs: list[dict], broken: set[str]) -> None:
    """Carry the ear verdict on the sample over to the whole candidate population.

    The sample is flat over EN length and hears each text once, the population is neither, so the
    sample's own break rate says nothing about the corpus. Two estimates, both offline:
    by length — each length's break rate in the sample, weighted by that length's share of the
    candidates; by text — a candidate whose text_tts was heard takes that verdict (Silero renders
    one text the same way every time), the others take their length's rate."""
    n_len = Counter(c["en_len"] for c in pairs)
    b_len = Counter(c["en_len"] for c in pairs if f"{c['id']}_{c['sid']}" in broken)
    rate = {k: b_len[k] / n_len[k] for k in n_len}
    pop = Counter(c["en_len"] for c in cands)
    if set(pop) - set(rate):
        raise SystemExit(f"no heard pair of EN length {sorted(set(pop) - set(rate))}")
    total = len(cands)
    print("len  candidates  share  heard  broken")
    for k in sorted(pop):
        print(f"{k:3d}  {pop[k]:10d}  {pop[k] / total:5.3f}  {n_len[k]:5d}  {b_len[k]:6d}")
    by_len = sum(pop[k] * rate[k] for k in pop) / total
    verdict = {c["alone_text"].lower(): f"{c['id']}_{c['sid']}" in broken for c in pairs}
    by_text = sum(verdict.get(c["alone_text"].lower(), rate[c["en_len"]]) for c in cands) / total
    heard = sum(c["alone_text"].lower() in verdict for c in cands)
    print(f"{total} candidates, {heard} of them with a heard text")
    print(f"break rate weighted by length: {by_len:.3f}; by text, then length: {by_text:.3f}")


def render(sample: list[dict], cfg: Config, out: Path) -> None:
    import soundfile as sf

    from overdub.tts import build_engine

    out.mkdir(parents=True, exist_ok=True)
    engine = build_engine(cfg)
    for c in sample:
        for kind in ("alone", "merged"):
            wav = out / f"{c['id']}_{c['sid']}_{kind}.wav"
            try:
                engine.synthesize(c[f"{kind}_text"], wav, voice=VOICE)
                c[f"{kind}_sec"] = round(sf.info(str(wav)).duration, 3)
            except Exception as e:                       # a failed render is a finding, not a skip
                c[f"{kind}_sec"] = None
                c[f"{kind}_error"] = str(e)
                print(f"[error] {wav.name}: {e}", file=sys.stderr)
        print(f"{c['id']}_{c['sid']}  en={c['en_len']:2d}  alone={c.get('alone_sec')}s  "
              f"merged={c.get('merged_sec')}s")
    engine.close()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--work", type=Path, default=ROOT / "work")
    ap.add_argument("--out", type=Path, default=ROOT / "work-exp" / "min-sent-chars")
    ap.add_argument("--config", type=Path, default=ROOT / "overdub.toml")
    ap.add_argument("--n", type=int, default=42, help="units to select (default 42)")
    ap.add_argument("--per-video", type=int, default=3, help="cap per video (default 3)")
    ap.add_argument("--select-only", action="store_true", help="print the sample, render nothing")
    ap.add_argument("--weigh", nargs="+", metavar="ID_SID",
                    help="the pairs the ear found broken (<id>_<sid>); weighs the verdict on "
                         "--out/sample.json by the current candidates, renders nothing")
    args = ap.parse_args()

    cfg = Config.load(args.config if args.config.exists() else None)
    cands = candidates(args.work, cfg)
    if args.weigh:
        pairs = json.loads((args.out / "sample.json").read_text(encoding="utf-8"))["pairs"]
        unknown = set(args.weigh) - {f"{c['id']}_{c['sid']}" for c in pairs}
        if unknown:
            raise SystemExit(f"not in sample.json: {sorted(unknown)}")
        weigh(cands, pairs, set(args.weigh))
        return 0
    sample = select(cands, args.n, args.per_video)
    videos = sorted({c["id"] for c in sample})
    print(f"{len(cands)} candidates, {len(sample)} selected from {len(videos)} videos")
    if args.select_only:
        for c in sample:
            print(f"{c['en_len']:2d}  {c['id']}  {c['sid']:4d}  {c['side']:4s}  "
                  f"{c['src_en']!r} -> {c['alone_text']!r}")
        return 0
    t0 = time.perf_counter()
    render(sample, cfg, args.out)
    doc = {"date": datetime.now().strftime("%Y-%m-%d"), "voice": VOICE,
           "engine": cfg.tts_engine, "model": cfg.silero_model,
           "min_sent_chars": MIN_SENT_CHARS, "n_candidates": len(cands),
           "videos": videos, "pairs": sample}
    (args.out / "sample.json").write_text(json.dumps(doc, ensure_ascii=False, indent=2),
                                          encoding="utf-8")
    print(f"{len(sample)} pairs -> {args.out} ({time.perf_counter() - t0:.1f}s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
