"""Record one route-B batch's capacity (hours of audio per hour of machine time) into
docs/batches.jsonl, and print the capacity line for the chat.

The overdub-sonnet-batch skill calls it as its last step; the pipeline does not know it exists.
work/runs.jsonl cannot hold this figure: it writes a row per INVOCATION, never sees the translate
wave (a Workflow of Sonnet sub-agents, outside every process), and lives under the gitignored
work/. So the skill hands over what it measured itself: the STEP_ELAPSED_S stamps of steps 1, 1b
and 3 and step 2's Workflow duration_ms. The audio is the sum of `timings.video_sec` over the
batch's run.json files.

Only a video that reached mux counts toward the audio: one that failed or was held part-way spent
only part of its machine time, and its whole length beside that part would overstate the
capacity. Such ids are named in the row (`not_done`) and their audio is left out, so the figure
errs low, never high. "Reached mux" is read off run.json's `mux.tracks`, which only a mux writes;
a video muxed by an EARLIER batch and failing in this one still reads as reached.

Nothing is written unless every id has a run.json with that number, at least one video reached
mux, and every step time is a finite number not below zero with a sum above zero: a row missing a
video's audio, or carrying a NaN, would still read as a measurement.

Run with the .venv-asr python from the repo root:

    .venv-asr\\Scripts\\python.exe -X utf8 scripts\\record_batch.py --step1 S [--step1b S] \\
        --step2-ms MS --step3 S <id> [<id> ...]
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from datetime import datetime, timezone
from pathlib import Path

# scripts/ is sys.path[0] when run as a file -- put the repo root first so `import overdub` resolves
_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT))

from overdub.cli import _config_key                         # noqa: E402
from overdub.config import Config                           # noqa: E402

DEFAULT_OUT = _ROOT / "docs" / "batches.jsonl"


def _read_run(work_root: Path, vid: str) -> tuple[float, bool] | None:
    """(audio length, reached mux) from the video's run.json, or None when the file is absent,
    unreadable, or carries no numeric `timings.video_sec`."""
    try:
        run = json.loads((work_root / vid / "run.json").read_text(encoding="utf-8"))
        sec = run["timings"]["video_sec"]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if isinstance(sec, bool) or not isinstance(sec, (int, float)) or not math.isfinite(sec):
        return None
    mux = run.get("mux")
    return float(sec), isinstance(mux, dict) and isinstance(mux.get("tracks"), dict)


def _refuse(reason: str) -> int:
    print(f"[record_batch] nothing recorded: {reason}", file=sys.stderr)
    return 1


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(
        prog="record_batch",
        description="Append one route-B batch's capacity to docs/batches.jsonl.")
    p.add_argument("ids", nargs="*", metavar="ID", help="the batch's video ids")
    p.add_argument("--step1", type=float, required=True, metavar="S",
                   help="step 1 STEP_ELAPSED_S")
    p.add_argument("--step1b", type=float, default=None, metavar="S",
                   help="step 1b STEP_ELAPSED_S; omit when the step did not run")
    p.add_argument("--step2-ms", type=float, required=True, metavar="MS",
                   help="step 2 Workflow duration_ms")
    p.add_argument("--step3", type=float, required=True, metavar="S",
                   help="step 3 STEP_ELAPSED_S")
    p.add_argument("--config", type=Path, default=Path("overdub.toml"),
                   help="TOML config (work_root, config fingerprint); built-in defaults if absent")
    p.add_argument("--out", type=Path, default=DEFAULT_OUT,
                   help="the JSONL file to append to (default: docs/batches.jsonl)")
    args = p.parse_args(argv)

    steps = {"--step1": args.step1, "--step1b": args.step1b, "--step2-ms": args.step2_ms,
             "--step3": args.step3}
    bad = [f"{k} {v:g}" for k, v in steps.items()
           if v is not None and not (math.isfinite(v) and v >= 0)]
    if bad:
        return _refuse("a step time must be a finite number not below zero: " + ", ".join(bad))

    if not args.ids:
        return _refuse("the id list is empty")

    cfg = Config.load(args.config)
    # keyed by id, so a repeated id counts once in n, ids and audio_s alike
    runs = {vid: _read_run(cfg.work_root, vid) for vid in args.ids}
    missing = [vid for vid, r in runs.items() if r is None]
    if missing:
        return _refuse("no run.json or no timings.video_sec for " + " ".join(missing))
    not_done = [vid for vid, (_, done) in runs.items() if not done]
    if len(not_done) == len(runs):
        return _refuse("no video reached mux: " + " ".join(not_done))

    step2 = args.step2_ms / 1000.0
    machine = args.step1 + (args.step1b or 0.0) + step2 + args.step3
    if machine <= 0:
        return _refuse(f"machine time is {machine:g} s")

    audio_s = sum(sec for sec, done in runs.values() if done)
    capacity = round(audio_s / machine, 2)
    row = {
        "recorded": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "n": len(runs),
        "ids": list(runs),
        "not_done": not_done,
        "audio_s": round(audio_s, 1),
        "step1_s": round(args.step1, 1),
        "step1b_s": None if args.step1b is None else round(args.step1b, 1),
        "step2_s": round(step2, 1),
        "step3_s": round(args.step3, 1),
        "machine_s": round(machine, 1),
        "capacity": capacity,
        "config_key": _config_key(cfg),
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with args.out.open("a", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps(row, ensure_ascii=False, allow_nan=False) + "\n")

    step1b = "-" if args.step1b is None else f"{args.step1b:.0f}"
    print(f"аудио {audio_s / 3600:.2f} ч / машина {machine / 3600:.2f} ч = ×{capacity:.2f}")
    print(f"machine_s {machine:.0f} = step1 {args.step1:.0f} + step1b {step1b} "
          f"+ step2 {step2:.0f} + step3 {args.step3:.0f}")
    if not_done:
        print(f"not reached mux, audio left out ({len(not_done)}/{len(runs)}): "
              + " ".join(not_done))
    print(f"recorded → {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
