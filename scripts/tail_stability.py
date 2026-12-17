"""Does the post-translate tail give the same artifacts twice on the same input?

The tail is `separate synthesize assemble mux`. The transcription is frozen: every run starts from
a fresh copy of the same `source.mkv`, `sentences.json`, `translation.json`, `diar.json` and
`timings.json` (mux reads the unrecovered speech spans from it), and transcribe never runs. So
whatever moves between runs moved inside the tail.

Run from the repo root, the folder the pipeline runs from (`overdub.toml`, `work/` and
`.venv-demucs` are read relative to it):

    .venv-asr\\Scripts\\python.exe -X utf8 scripts\\tail_stability.py

What one invocation does:
  1. refuses a busy GPU (`host_guard.require_idle`), unless --allow-busy-gpu
  2. for each of --runs runs: deletes `<out>/run<k>/`, copies the frozen inputs of every --ids
     video from --source-work into it, writes `<out>/run<k>.toml` (the --config file with
     work_root = that folder, clean_after_mux = false, dub_mix = "bed"), deletes each copy's
     `segments/` and its manifest, and runs the tail with --force in a child process of its own
  3. prints, per video, artifact and run, the sha256 and the PCM max-abs against run 1, then a
     verdict per artifact, and writes `<out>/summary.json`

Each run is a separate process because that is what an acceptance run compares: Silero is known
to differ between processes by rounding while it repeats itself inside one.

`clean_after_mux = false` is required, not a preference: the cleanup deletes source.mkv, which mux
and separate read. mux deletes `_mix_ru.wav` in its finally; the child keeps that one file by
patching `Path.unlink` for it, so the PCM mix is compared and the encoded output.mkv never is.

Verdicts, over runs 2.. against run 1:
  побитово    every sha256 equal (text: of the compared form, see below)
  в допуске   audio only: same sample rate, channels and length, max-abs <= 1e-3 on the decoded PCM
  нестабилен  anything else, including a different length or sample rate

The manifest is compared with the fields of the render attempt removed (MANIFEST_VOLATILE): it
has no wall-clock field. The srt files are compared as they are.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import host_guard  # noqa: E402

TAIL = ("separate", "synthesize", "assemble", "mux")
# Two single-speaker videos and one with four speakers, all with a source.mkv and a bed mix.
DEFAULT_IDS = ("XAREKtxKFW4", "kEJYLAhejfs", "AxMzEQwPP5M")
FROZEN = ("source.mkv", "source.info.json", "source.mkv.info.json", "sentences.json",
          "translation.json", "diar.json", "timings.json")
REQUIRED = ("source.mkv", "sentences.json", "translation.json")
OVERRIDES = {"clean_after_mux": False, "dub_mix": "bed"}
TOLERANCE = 1e-3
MANIFEST_VOLATILE = frozenset({"attempts", "seed", "synth_sim", "n_retried"})
AUDIO = ("source_bed.wav", "dub_ru.wav", "_mix_ru.wav")
TEXT = ("en.srt", "ru.srt", "segments/manifest.json")
SEGMENTS = "segments/*.wav"
ARTIFACTS = ("source_bed.wav", SEGMENTS, "dub_ru.wav", "_mix_ru.wav", *TEXT)
_BLOCK = 1 << 20


# ---------------------------------------------------------------- pure parts (tested)

def toml_text(base: dict, overrides: dict) -> str:
    """A flat TOML document: `base` with `overrides` on top. Only the flat scalar keys the
    pipeline's config has are written; a table raises, since Config.load has none."""
    lines = []
    for key, value in {**base, **overrides}.items():
        if isinstance(value, bool):
            lines.append(f"{key} = {'true' if value else 'false'}")
        elif isinstance(value, (int, float, str, list)):
            lines.append(f"{key} = {json.dumps(value, ensure_ascii=False)}")
        else:
            raise ValueError(f"{key}: a {type(value).__name__} cannot be written to the run toml")
    return "\n".join(lines) + "\n"


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(_BLOCK), b""):
            h.update(block)
    return h.hexdigest()


def strip_volatile(doc):
    """The manifest without the fields that describe a render attempt rather than its result."""
    if isinstance(doc, dict):
        return {k: strip_volatile(v) for k, v in doc.items() if k not in MANIFEST_VOLATILE}
    if isinstance(doc, list):
        return [strip_volatile(v) for v in doc]
    return doc


def compared_bytes(path: Path) -> bytes:
    """What a text artifact is compared on: the manifest re-dumped without its volatile fields,
    any other file as it is."""
    if path.name == "manifest.json":
        doc = strip_volatile(json.loads(path.read_text(encoding="utf-8")))
        return json.dumps(doc, ensure_ascii=False, sort_keys=True).encode("utf-8")
    return path.read_bytes()


def pcm_diff(a: Path, b: Path) -> tuple[float | None, str | None]:
    """(max-abs of b - a on the decoded PCM, None) or (None, why they cannot be compared)."""
    import numpy as np
    import soundfile as sf

    with sf.SoundFile(str(a)) as fa, sf.SoundFile(str(b)) as fb:
        if fa.samplerate != fb.samplerate:
            return None, f"sample rate {fa.samplerate} vs {fb.samplerate}"
        if fa.channels != fb.channels:
            return None, f"channels {fa.channels} vs {fb.channels}"
        if fa.frames != fb.frames:
            return None, f"length {fa.frames} vs {fb.frames} frames"
        worst = 0.0
        while True:
            xa = fa.read(_BLOCK, dtype="float32", always_2d=True)
            xb = fb.read(_BLOCK, dtype="float32", always_2d=True)
            if not len(xa):
                return worst, None
            worst = max(worst, float(np.abs(xb - xa).max()))


def _missing(ref: Path, got: Path) -> dict | None:
    """The row of a file that run 1 or this run did not write; None when both are there."""
    if ref.exists() and got.exists():
        return None
    return {"sha256": sha256(got) if got.exists() else None, "same": False,
            "max_abs": None, "why": "missing in " + ("run 1" if not ref.exists() else "this run")}


def compare_audio(ref: Path, got: Path) -> dict:
    """One audio file of a run against run 1's."""
    if (row := _missing(ref, got)) is not None:
        return row
    digest = sha256(got)
    if digest == sha256(ref):
        return {"sha256": digest, "same": True, "max_abs": 0.0, "why": None}
    diff, why = pcm_diff(ref, got)
    return {"sha256": digest, "same": False, "max_abs": diff, "why": why}


def compare_segments(ref_dir: Path, got_dir: Path) -> dict:
    """Every unit wav of a run against run 1's, folded into one row: a sha256 over the sorted
    (name, sha256) list, the worst max-abs, and how many units differ in bytes."""
    names = sorted(p.name for p in ref_dir.glob("*.wav"))
    got_names = sorted(p.name for p in got_dir.glob("*.wav"))
    folded = hashlib.sha256()
    for name in got_names:
        folded.update(f"{name}:{sha256(got_dir / name)}\n".encode())
    if not names or not got_names:
        return {"sha256": folded.hexdigest(), "same": False, "max_abs": None,
                "why": "no unit wavs in " + ("run 1" if not names else "this run"),
                "units": len(got_names), "units_differ": None}
    if names != got_names:
        return {"sha256": folded.hexdigest(), "same": False, "max_abs": None,
                "why": f"unit set differs ({len(names)} vs {len(got_names)} wavs)",
                "units": len(got_names), "units_differ": None}
    worst, why, differ = 0.0, None, 0
    for name in names:
        row = compare_audio(ref_dir / name, got_dir / name)
        if row["same"]:
            continue
        differ += 1
        if row["why"]:
            why = why or f"{name}: {row['why']}"
        elif row["max_abs"] is not None:
            worst = max(worst, row["max_abs"])
    return {"sha256": folded.hexdigest(), "same": differ == 0,
            "max_abs": None if why else worst, "why": why,
            "units": len(names), "units_differ": differ}


def compare_text(ref: Path, got: Path) -> dict:
    if (row := _missing(ref, got)) is not None:
        return row
    form = compared_bytes(got)
    return {"sha256": hashlib.sha256(form).hexdigest(), "same": compared_bytes(ref) == form,
            "max_abs": None, "why": None}


def compare(artifact: str, ref_root: Path, got_root: Path) -> dict:
    if artifact == SEGMENTS:
        return compare_segments(ref_root / "segments", got_root / "segments")
    if artifact in AUDIO:
        return compare_audio(ref_root / artifact, got_root / artifact)
    return compare_text(ref_root / artifact, got_root / artifact)


def verdict(artifact: str, rows: list[dict], tolerance: float = TOLERANCE) -> str:
    """The artifact's verdict over the rows of runs 2.. against run 1."""
    if all(r["same"] for r in rows):
        return "побитово"
    if artifact in TEXT:
        return "нестабилен"
    if any(r["why"] or r["max_abs"] is None for r in rows if not r["same"]):
        return "нестабилен"
    return "в допуске" if max(r["max_abs"] for r in rows) <= tolerance else "нестабилен"


# ---------------------------------------------------------------- the runs

def prepare_run(k: int, args, base: dict) -> Path:
    """Fresh copies of the frozen inputs under <out>/run<k>/ and the toml that points there."""
    root = (args.out / f"run{k}").resolve()
    if root.exists():
        shutil.rmtree(root)
    for vid in args.ids:
        src, dest = args.source_work / vid, root / vid
        dest.mkdir(parents=True)
        for name in FROZEN:
            if (src / name).exists():
                shutil.copy2(src / name, dest / name)
        shutil.rmtree(dest / "segments", ignore_errors=True)   # with the manifest inside it
    toml = args.out / f"run{k}.toml"
    toml.write_text(toml_text(base, {**OVERRIDES, "work_root": root.as_posix()}),
                    encoding="utf-8")
    return toml


def run_child(toml: Path, ids: list[str]) -> int:
    """One run of the tail over every video, in this process. `_mix_ru.wav` survives mux."""
    import pathlib
    from unittest import mock

    import overdub
    from overdub.config import Config
    from overdub.pipeline import Context, run_pipeline
    from overdub.stages import all_stages
    from overdub.workdir import WorkDir

    print(f"[code] {Path(overdub.__file__).parent}", flush=True)
    cfg = Config.load(toml)
    unlink = pathlib.Path.unlink

    def keep_mix(self, *a, **kw):
        if self.name == "_mix_ru.wav":
            return None
        return unlink(self, *a, **kw)

    with mock.patch.object(pathlib.Path, "unlink", keep_mix):
        for vid in ids:
            url = f"https://www.youtube.com/watch?v={vid}"
            print(f"[tail] {vid}", flush=True)
            ctx = Context(url=url, cfg=cfg, work=WorkDir.for_url(url, cfg.work_root))
            run_pipeline(ctx, all_stages(cfg), force=True, only=set(TAIL))
    return 0


def check_sources(args) -> None:
    missing = [f"{vid}/{name}" for vid in args.ids for name in REQUIRED
               if not (args.source_work / vid / name).exists()]
    if missing:
        raise SystemExit(f"frozen inputs missing under {args.source_work}: {', '.join(missing)}")


def report(ids: list[str], runs: int, out: Path) -> dict:
    summary: dict = {}
    for vid in ids:
        ref = out / "run1" / vid
        print(f"\n{vid}")
        summary[vid] = {}
        for artifact in ARTIFACTS:
            rows = [compare(artifact, ref, out / f"run{k}" / vid) for k in range(2, runs + 1)]
            first = compare(artifact, ref, ref)
            for k, row in enumerate([first, *rows], start=1):
                diff = ("reference" if k == 1 else "—" if artifact in TEXT
                        else row["why"] or f"{row['max_abs']:.3g}")
                units = (f"  {row['units_differ']}/{row['units']} units differ"
                         if artifact == SEGMENTS and row.get("units_differ") is not None else "")
                print(f"  {artifact:<24} run{k}  sha256 {(row['sha256'] or '-')[:16]}  "
                      f"max-abs {diff}{units}")
            v = verdict(artifact, rows)
            print(f"  {artifact:<24} → {v}")
            summary[vid][artifact] = {"verdict": v, "runs": [first, *rows]}
    return summary


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--ids", type=lambda s: [v.strip() for v in s.split(",") if v.strip()],
                    default=list(DEFAULT_IDS), help="comma-separated video ids "
                    f"(default: {','.join(DEFAULT_IDS)})")
    ap.add_argument("--runs", type=int, default=3, help="runs of the tail (default: 3)")
    ap.add_argument("--config", type=Path, default=Path("overdub.toml"),
                    help="the config the run tomls are copied from (default: overdub.toml)")
    ap.add_argument("--source-work", type=Path, default=Path("work"),
                    help="where the frozen inputs are copied from (default: work)")
    ap.add_argument("--out", type=Path, default=Path("work-exp") / "tail-stability",
                    help="where the runs go (default: work-exp/tail-stability)")
    ap.add_argument("--allow-busy-gpu", action="store_true",
                    help="run even when host_guard reads the GPU busy")
    ap.add_argument("--child", type=Path, help=argparse.SUPPRESS)
    args = ap.parse_args(argv)

    if args.child is not None:
        return run_child(args.child, args.ids)
    if args.runs < 2:
        raise SystemExit("--runs must be at least 2: run 1 is what the others are compared with")
    check_sources(args)
    base = tomllib.loads(args.config.read_text(encoding="utf-8")) if args.config.exists() else {}
    host_guard.require_idle(allow_busy=args.allow_busy_gpu)
    args.out.mkdir(parents=True, exist_ok=True)
    for k in range(1, args.runs + 1):
        toml = prepare_run(k, args, base)
        print(f"[run {k}] {toml}", flush=True)
        code = subprocess.run([sys.executable, "-X", "utf8", str(Path(__file__).resolve()),
                               "--child", str(toml.resolve()), "--ids", ",".join(args.ids)]
                              ).returncode
        if code != 0:
            raise SystemExit(f"run {k} failed (exit {code}) — nothing compared")
    summary = report(args.ids, args.runs, args.out)
    (args.out / "summary.json").write_text(
        json.dumps({"ids": args.ids, "runs": args.runs, "tolerance": TOLERANCE,
                    "videos": summary}, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
