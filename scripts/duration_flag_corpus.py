"""Distribution of actual/expected unit duration over the manifests on disk, and the units the
shipped bounds flag (overdub.tts.duration_flag).

Reads every <root>/<id>/segments/manifest.json whose synth_key names v5_5_ru with SSML breaks
off, skips units with no audio (empty_tts, synth_error) and units whose voice has no measured
rate, and prints the unit and video counts, the quantiles and the extremes. The flagged units'
wavs are copied to --out, named <video>_<id>_<flag>_<ratio>.wav, with index.tsv beside them, for
listening.

Run with the .venv-asr python from the repo root:

    .venv-asr\\Scripts\\python.exe -X utf8 scripts\\duration_flag_corpus.py [--root work] [--out work-exp\\duration-flag]
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from overdub.tts import duration_flag, duration_ratio      # noqa: E402

_QUANTILES = (0.001, 0.01, 0.5, 0.99, 0.999)


def _in_corpus(doc: dict) -> bool:
    parts = (doc.get("synth_key") or "").split("|")
    return parts[:2] == ["silero", "v5_5_ru"] and "breaks=0" in parts


def _quantile(asc: list[float], q: float) -> float:
    rank = q * (len(asc) - 1)
    lo = int(rank)
    hi = min(lo + 1, len(asc) - 1)
    return asc[lo] + (asc[hi] - asc[lo]) * (rank - lo)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", type=Path, default=Path("work"), help="work root to scan")
    ap.add_argument("--out", type=Path, default=Path("work-exp/duration-flag"),
                    help="where the flagged units' wavs are copied")
    args = ap.parse_args(argv)

    rows = []                                  # (ratio, video, lead id, chars, sec, voice, text, flag, wav)
    n_skipped = 0
    for man in sorted(args.root.glob("*/segments/manifest.json")):
        doc = json.loads(man.read_text(encoding="utf-8"))
        if not _in_corpus(doc):
            continue
        video = man.parent.parent.name
        for u in doc.get("units") or []:
            if u.get("flag") in ("empty_tts", "synth_error"):
                n_skipped += 1
                continue
            voice = u.get("voice") or doc.get("voice")
            got = duration_ratio(u.get("text_tts") or "", u["duration"], voice)
            if got is None:
                n_skipped += 1
                continue
            ratio, chars = got
            rows.append((ratio, video, u["ids"][0], chars, u["duration"], voice, u["text_tts"],
                         duration_flag(u["text_tts"], u["duration"], voice),
                         man.parent.parent / u["path"]))
    if not rows:
        sys.exit(f"no unit in the corpus under {args.root}")

    asc = sorted(r[0] for r in rows)
    print(f"units {len(rows)} · videos {len({r[1] for r in rows})} · skipped {n_skipped}")
    print(" · ".join(f"p{q * 100:g} {_quantile(asc, q):.3f}" for q in _QUANTILES)
          + f" · min {asc[0]:.3f} · max {asc[-1]:.3f}")

    flagged = sorted((r for r in rows if r[7]), key=lambda r: r[0])
    print(f"flagged {len(flagged)} ({1000 * len(flagged) / len(rows):.2f} per 1000): "
          f"short {sum(r[7] == 'short' for r in flagged)}, long {sum(r[7] == 'long' for r in flagged)}")
    args.out.mkdir(parents=True, exist_ok=True)
    index = ["video\tid\tflag\tratio\tchars\tsec\tvoice\twav\ttext"]
    for ratio, video, lead, chars, sec, voice, text, flag, wav in flagged:
        name = f"{video}_{lead:05d}_{flag}_{ratio:.2f}.wav"
        if wav.exists():
            shutil.copyfile(wav, args.out / name)
        else:
            name = "-"
        index.append(f"{video}\t{lead}\t{flag}\t{ratio:.3f}\t{chars}\t{sec}\t{voice}\t{name}\t{text}")
        print(f"  {flag:5s} {ratio:.3f}  {video} u{lead}  {chars} ch {sec} s  {name}  {text[:80]}")
    (args.out / "index.tsv").write_text("\n".join(index) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
