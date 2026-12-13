"""How much does a Parakeet transcribe vary, in time and in words, on the same input?

RUNS IN `.venv-parakeet` (it starts the worker with its own interpreter, as the pipeline does with
`parakeet_python`). One command runs every series, each gated by `host_guard.require_idle()`:

    .venv-parakeet\\Scripts\\python.exe -X utf8 scripts\\transcribe_variance.py
    .venv-parakeet\\Scripts\\python.exe -X utf8 scripts\\transcribe_variance.py --pass

Series, all on one wav (default work/XAREKtxKFW4/source.wav, its SHA256 checked before and
after every series):
  warm  one `parakeet_worker.py --serve` process, --warm-n decodes; the first is reported apart
        as the warm-up
  cold  --cold-n fresh processes, one decode each; the model load is timed here, from the
        process start to its `ready` line
  load  the warm series while a second process keeps the card busy (a torch matmul loop holding
        about --load-mb of VRAM for the whole series); nvidia-smi clocks and memory are read
        before, during and after, and the series ends by waiting for the guard to read idle

`--pass` is the pipeline instead of the worker: --pass-n videos that have a source.wav under
--source-work are copied into <out>/work/, and `.venv-asr` runs `-m overdub --only transcribe`
over them twice (the second with --force) under a config whose work_root points there; the
transcribe split of every timings.json is collected after each pass.

Words are compared as the worker returns them, the raw text sequence, with difflib and no
normalisation: a run whose sequence differs from the reference run (the first decode of the
first series of the invocation) counts as a different word stream. Timestamp-only differences
are counted apart.

Every decode is appended to <out>/<stamp>/series.jsonl the moment it returns; summary.json and
the printed report are folded from it at the end.
"""

from __future__ import annotations

import argparse
import datetime
import difflib
import hashlib
import json
import os
import shutil
import statistics
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import host_guard  # noqa: E402

WORKER = ROOT / "scripts" / "parakeet_worker.py"
DEFAULT_WAV = ROOT / "work" / "XAREKtxKFW4" / "source.wav"
DEFAULT_OUT = ROOT / "work-exp" / "transcribe-variance"
SERIES = ("warm", "cold", "load")
IDLE_WAIT_SEC = 600.0           # how long the load series waits for the card to read idle again
SETTLE_SEC = 60.0               # how long any series waits for the previous one's clock to drop
_SMI_QUERY = "clocks.sm,clocks.mem,memory.used,power.draw,temperature.gpu,utilization.gpu"


# ---------------------------------------------------------------- pure folding (tested)

def spread(values: list[float]) -> dict | None:
    """{min, median, max, n} of the non-null values, or None when there are none."""
    xs = [float(v) for v in values if v is not None]
    if not xs:
        return None
    return {"min": round(min(xs), 3), "median": round(statistics.median(xs), 3),
            "max": round(max(xs), 3), "n": len(xs)}


def word_diff(ref: list[dict], got: list[dict]) -> dict:
    """How `got` differs from `ref`: the text sequence first, timestamps only where it agrees.

    `replaced`/`inserted`/`deleted` count words on the `got` side (deleted: on the `ref` side) of
    difflib's opcodes over the raw texts; `timing_only` is True when the texts are identical and
    some start or end is not."""
    a = [w["text"] for w in ref]
    b = [w["text"] for w in got]
    counts = {"replaced": 0, "inserted": 0, "deleted": 0}
    if a != b:
        sm = difflib.SequenceMatcher(a=a, b=b, autojunk=False)
        for tag, i1, i2, j1, j2 in sm.get_opcodes():
            if tag == "replace":
                counts["replaced"] += max(i2 - i1, j2 - j1)
            elif tag == "insert":
                counts["inserted"] += j2 - j1
            elif tag == "delete":
                counts["deleted"] += i2 - i1
        ratio = round(sm.ratio(), 5)
    else:
        ratio = 1.0
    timing_only = a == b and any((x["start"], x["end"]) != (y["start"], y["end"])
                                 for x, y in zip(ref, got))
    return {"same_text": a == b, "timing_only": timing_only, "ratio": ratio,
            "n_ref": len(a), "n_got": len(b), **counts}


def fold_series(rows: list[dict], ref_words: list[dict]) -> dict:
    """One series' rows → its spread and its word-stream verdict against `ref_words`.

    The first row of a warm or load series is its warm-up: it is folded on its own and left out
    of the timing spread, but its words count like every other run's."""
    if not rows:
        return {"runs": 0}
    warm_kind = rows[0]["series"] in ("warm", "load")
    timed = rows[1:] if warm_kind and len(rows) > 1 else rows
    diffs = [word_diff(ref_words, r["words"]) for r in rows]
    streams = {tuple(w["text"] for w in r["words"]) for r in rows}
    out = {
        "runs": len(rows),
        "client_sec": spread([r["client_sec"] for r in timed]),
        "wall_sec": spread([r["meta"].get("wall_sec") for r in timed]),
        "vad_sec": spread([r["meta"].get("vad_sec") for r in timed]),
        "decode_sec": spread([r["meta"].get("decode_sec") for r in timed]),
        "hole_reread_sec": spread([r["meta"].get("hole_reread_sec") for r in timed]),
        # Time between asking and the answer that the worker's own clocks do not account for:
        # pipe, JSON, wav read before the VAD clock starts. A slow decode that shows up here and
        # nowhere else happened outside transcribe_one.
        "residual_sec": spread([r["client_sec"] - (r["meta"].get("vad_sec") or 0.0)
                                - (r["meta"].get("wall_sec") or 0.0) for r in timed]),
        "n_words": spread([len(r["words"]) for r in rows]),
        "holes": spread([len(r["meta"].get("holes") or []) for r in rows]),
        "differs_text": sum(not d["same_text"] for d in diffs),
        "differs_timing_only": sum(d["timing_only"] for d in diffs),
        "distinct_streams": len(streams),
        "diffs": [{k: d[k] for k in ("ratio", "n_got", "replaced", "inserted", "deleted")}
                  for d in diffs if not d["same_text"]],
    }
    if warm_kind and len(rows) > 1:
        out["warmup"] = {"client_sec": round(rows[0]["client_sec"], 3),
                         "wall_sec": rows[0]["meta"].get("wall_sec")}
    if rows[0]["series"] == "cold":
        out["model_load_sec"] = spread([r.get("load_sec") for r in rows])
    return out


def fold_processes(rows: list[dict]) -> dict:
    """Word streams per worker PROCESS across every series: a warm or load series is one process,
    each cold decode is its own. Says whether a stream is fixed inside a process and varies
    between processes, which a per-series count against one reference cannot tell apart."""
    procs: dict[str, list[tuple]] = {}
    for r in rows:
        key = f"cold-{r['i']}" if r["series"] == "cold" else r["series"]
        procs.setdefault(key, []).append(tuple(w["text"] for w in r["words"]))
    streams: dict[tuple, list[str]] = {}
    for key, texts in procs.items():
        for t in set(texts):
            streams.setdefault(t, []).append(key)
    return {"processes": len(procs),
            "varies_inside_a_process": sorted(k for k, t in procs.items() if len(set(t)) > 1),
            "distinct_streams": len(streams),
            "streams": sorted(([len(t), keys] for t, keys in streams.items()),
                              key=lambda s: -len(s[1]))}


def pick_pass_ids(source_work: Path, n: int, first: str | None = None) -> list[str]:
    """Up to `n` workdirs under `source_work` worth a transcribe pass, sorted by id with `first`
    leading when it qualifies: a source.wav of 2 to 20 minutes and a sentences.json holding at
    least one sentence (so the VAD gate does not turn the video into a zero-second decode)."""
    picked = []
    for d in sorted(p for p in source_work.iterdir() if p.is_dir()):
        wav, sents = d / "source.wav", d / "sentences.json"
        if not wav.exists() or not sents.exists():
            continue
        if not 120 <= wav.stat().st_size / 32000.0 <= 1200:     # 16 kHz mono s16 = 32000 B/s
            continue
        try:
            if not json.loads(sents.read_text(encoding="utf-8")):
                continue
        except (OSError, ValueError):
            continue
        picked.append(d.name)
    if first in picked:
        picked.remove(first)
        picked.insert(0, first)
    return picked[:n]


# ---------------------------------------------------------------- host side

def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def smi() -> dict | None:
    """One nvidia-smi reading of the first GPU, raw strings; None when it cannot be read."""
    try:
        out = subprocess.run(["nvidia-smi", f"--query-gpu={_SMI_QUERY}",
                              "--format=csv,noheader,nounits"],
                             capture_output=True, text=True, timeout=10, check=True).stdout
    except Exception:                                          # noqa: BLE001
        return None
    first = next((ln for ln in out.splitlines() if ln.strip()), "")
    return dict(zip(_SMI_QUERY.split(","), (p.strip() for p in first.split(","))))


class Worker:
    """A `parakeet_worker.py --serve` process started the way overdub/parakeet.py starts it,
    with the time from the start to its `ready` line kept as `load_sec`."""

    def __init__(self) -> None:
        argv = [sys.executable, "-X", "utf8", str(WORKER), "--serve", "--model", "asr",
                "--attn", "local"]
        t0 = time.perf_counter()
        self.p = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL, text=True, encoding="utf-8",
                                  env=dict(os.environ, PYTHONUTF8="1"))
        hello = self._read()
        self.load_sec = time.perf_counter() - t0
        if not hello.get("ready"):
            raise RuntimeError(f"worker did not come up: {hello}")

    def _read(self) -> dict:
        line = self.p.stdout.readline()
        if not line:
            raise RuntimeError(f"worker died (exit {self.p.poll()})")
        return json.loads(line)

    def decode(self, wav: Path) -> tuple[dict, float]:
        t0 = time.perf_counter()
        self.p.stdin.write(json.dumps({"wav": str(wav)}) + "\n")
        self.p.stdin.flush()
        reply = self._read()
        client = time.perf_counter() - t0
        if "error" in reply:
            raise RuntimeError(f"worker: {reply['error']}")
        return reply, client

    def close(self) -> None:
        try:
            self.p.stdin.close()
            self.p.wait(timeout=60)
        except Exception:                                      # noqa: BLE001
            self.p.kill()


def _row(series: str, i: int, reply: dict, client: float, load_sec: float | None) -> dict:
    return {"series": series, "i": i, "at": datetime.datetime.now().isoformat(timespec="seconds"),
            "client_sec": round(client, 3), "load_sec": None if load_sec is None else round(load_sec, 3),
            "meta": reply["meta"],
            "words": [{"text": w["text"], "start": w["start"], "end": w["end"]}
                      for w in reply["words"]]}


def run_warm(series: str, wav: Path, n: int, log) -> list[dict]:
    w = Worker()
    rows = []
    try:
        for i in range(n):
            reply, client = w.decode(wav)
            rows.append(log(_row(series, i, reply, client, w.load_sec if i == 0 else None)))
    finally:
        w.close()
    return rows


def run_cold(wav: Path, n: int, log) -> list[dict]:
    rows = []
    for i in range(n):
        w = Worker()
        try:
            reply, client = w.decode(wav)
        finally:
            w.close()
        rows.append(log(_row("cold", i, reply, client, w.load_sec)))
    return rows


def run_load(wav: Path, n: int, load_mb: int, log, *,
             allow_busy: bool = False) -> tuple[list[dict], dict]:
    """The warm series beside a load process; returns (rows, the nvidia-smi readings and the wait
    for the card to read idle again)."""
    info: dict = {"smi_before": smi()}
    gen = subprocess.Popen([sys.executable, "-X", "utf8", str(Path(__file__).resolve()),
                            "--load-child", str(load_mb)],
                           stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                           stderr=subprocess.DEVNULL, text=True)
    try:
        if gen.stdout.readline().strip() != "ready":
            raise RuntimeError(f"load process did not come up (exit {gen.poll()})")
        info["smi_load"] = smi()
        host_guard.require_idle(allow_busy=True)
        rows = run_warm("load", wav, n, log)
        info["smi_end"] = smi()
    finally:
        gen.kill()
        gen.wait(timeout=30)
    v, waited = settle(IDLE_WAIT_SEC, clock_only=allow_busy)
    info["idle_after_sec"] = waited
    info["idle_after"] = not v["busy"]
    info["smi_after"] = smi()
    print(host_guard.describe(v), file=sys.stderr)
    return rows, info


def settle(limit: float, *, clock_only: bool = False) -> tuple[dict, float]:
    """Poll the guard until it reads idle or `limit` seconds pass → (last verdict, seconds waited).
    The card holds its boost clock for a while after a decode, so a series that follows another
    would otherwise be refused by the clock the previous one left behind — or, on a card measured
    busy anyway, start on that clock. `clock_only` waits for the clock alone: a memory baseline
    held by other programs never drops, and waiting for it would only burn the limit."""
    t0 = time.perf_counter()
    while True:
        v = host_guard.verdict(host_guard.sample())
        quiet = (not v["known"] or v["sm_clock"] < host_guard.BUSY_SM_MHZ) if clock_only \
            else not v["busy"]
        if quiet or time.perf_counter() - t0 > limit:
            return v, round(time.perf_counter() - t0, 1)
        time.sleep(5)


def load_child(mb: int) -> int:
    """Keep the card busy until killed: about `mb` of VRAM held, square matmuls in a loop."""
    import torch

    n = 4096                                                   # 64 MiB per float32 matrix
    held = [torch.randn(n, n, device="cuda") for _ in range(max(3, mb // 64))]
    a, b = held[0], held[1]
    (a @ b).sum().item()
    print("ready", flush=True)
    while True:
        held[2] = a @ b
        torch.cuda.synchronize()


# ---------------------------------------------------------------- the pass

_PASS_FIELDS = ("work_sec", "model_load_sec", "vad_sec", "decode_sec", "hole_reread_sec",
                "worker_n_words", "vad_speech_sec")


def clear_pass_records(root: Path, ids: list[str]) -> None:
    """Delete each scratch workdir's timings.json before a pass, so that what is read after it can
    only have been written by that pass: a video the pass did not finish has none."""
    for vid in ids:
        (root / vid / "timings.json").unlink(missing_ok=True)


def collect_pass(root: Path, ids: list[str]) -> dict:
    """{id: the transcribe split} after a pass, or {id: {"failed": why}} for a video the pass left
    without a transcribe entry in its timings.json."""
    per = {}
    for vid in ids:
        audio = round((root / vid / "source.wav").stat().st_size / 32000.0, 1)
        try:
            doc = json.loads((root / vid / "timings.json").read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            per[vid] = {"failed": f"no timings.json ({type(e).__name__})", "audio_sec": audio}
            continue
        stage = (doc.get("stages") or {}).get("transcribe")
        d = (doc.get("detail") or {}).get("transcribe")
        if stage is None or not isinstance(d, dict):
            per[vid] = {"failed": "no transcribe entry in timings.json", "audio_sec": audio}
            continue
        per[vid] = {"stage_sec": stage, **{f: d.get(f) for f in _PASS_FIELDS},
                    "audio_sec": audio}
    return per

def run_pass(args, out: Path) -> dict:
    ids = ([s.strip() for s in args.pass_ids.split(",") if s.strip()] if args.pass_ids
           else pick_pass_ids(args.source_work, args.pass_n, first=args.wav.parent.name))
    root = out / "work"
    for vid in ids:
        dest = root / vid
        if dest.exists():
            shutil.rmtree(dest)
        dest.mkdir(parents=True)
        shutil.copy2(args.source_work / vid / "source.wav", dest / "source.wav")
    cfg = out / "pass.toml"
    cfg.write_text(f"work_root = {json.dumps(root.resolve().as_posix())}\n"
                   f"parakeet_python = {json.dumps(Path(sys.executable).as_posix())}\n",
                   encoding="utf-8")
    queue = out / "pass-queue.txt"
    queue.write_text("".join(f"https://www.youtube.com/watch?v={v}\n" for v in ids),
                     encoding="utf-8")
    passes = []
    for k in range(2):
        settle(SETTLE_SEC, clock_only=args.allow_busy_gpu)
        guard = host_guard.require_idle(allow_busy=args.allow_busy_gpu)
        argv = [str(args.asr_python), "-X", "utf8", "-m", "overdub", "--batch", str(queue),
                "--only", "transcribe", "--config", str(cfg)] + (["--force"] if k else [])
        clear_pass_records(root, ids)
        t0 = time.perf_counter()
        code = subprocess.run(argv, cwd=ROOT).returncode
        wall = time.perf_counter() - t0
        per = collect_pass(root, ids)
        passes.append({"exit": code, "wall_sec": round(wall, 1), "guard": guard, "videos": per})
        print(f"[pass {k + 1}] exit {code}, {wall:.1f}s", file=sys.stderr)
    return {"ids": ids, "passes": passes}


# ---------------------------------------------------------------- report

def report(summary: dict) -> str:
    def s(x):
        return "-" if not x else f"{x['min']:.2f} / {x['median']:.2f} / {x['max']:.2f}"

    lines = [f"wav {summary.get('wav')}  sha256 {summary.get('sha256')}"]
    for name, f in summary.get("series", {}).items():
        lines.append(f"[{name}] {f['runs']} runs  client {s(f.get('client_sec'))}  "
                     f"decode {s(f.get('decode_sec'))}  vad {s(f.get('vad_sec'))}  "
                     f"holes-reread {s(f.get('hole_reread_sec'))}  residual {s(f.get('residual_sec'))}")
        if "warmup" in f:
            lines.append(f"        warm-up client {f['warmup']['client_sec']:.2f}s")
        if "model_load_sec" in f:
            lines.append(f"        model load {s(f['model_load_sec'])}")
        lines.append(f"        words {s(f.get('n_words'))}  differ in text {f['differs_text']}/"
                     f"{f['runs']}  timing only {f['differs_timing_only']}  "
                     f"distinct streams {f['distinct_streams']}")
    procs = summary.get("processes")
    if procs:
        lines.append(f"[processes] {procs['processes']}  distinct streams "
                     f"{procs['distinct_streams']}  varying inside a process "
                     f"{procs['varies_inside_a_process'] or 'none'}")
        for n_words, keys in procs["streams"]:
            lines.append(f"        {n_words} words  {', '.join(keys)}")
    for k, p in enumerate((summary.get("pass") or {}).get("passes", []), 1):
        lines.append(f"[pass {k}] exit {p['exit']}  wall {p['wall_sec']}s")
        for vid, v in p["videos"].items():
            if "failed" in v:
                lines.append(f"        {vid}  {v['audio_sec']:7.1f}s audio  FAILED: {v['failed']}")
                continue
            lines.append(f"        {vid}  {v['audio_sec']:7.1f}s audio  stage {v['stage_sec']}  "
                         f"load {v['model_load_sec']}  vad {v['vad_sec']}  "
                         f"decode {v['decode_sec']}  holes {v['hole_reread_sec']}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--wav", type=Path, default=DEFAULT_WAV)
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT)
    ap.add_argument("--series", default=",".join(SERIES),
                    help=f"comma-separated subset of {', '.join(SERIES)}")
    ap.add_argument("--warm-n", type=int, default=11)
    ap.add_argument("--cold-n", type=int, default=10)
    ap.add_argument("--load-mb", type=int, default=2048)
    ap.add_argument("--pass", dest="do_pass", action="store_true",
                    help="run the pipeline pass instead of the series")
    ap.add_argument("--pass-n", type=int, default=10)
    ap.add_argument("--pass-ids", help="comma-separated ids instead of the selection rule")
    ap.add_argument("--source-work", type=Path, default=ROOT / "work")
    ap.add_argument("--asr-python", type=Path, default=ROOT / ".venv-asr" / "Scripts" / "python.exe")
    ap.add_argument("--allow-busy-gpu", action="store_true",
                    help="measure on a busy card anyway (the load series always does)")
    ap.add_argument("--load-child", type=int, help=argparse.SUPPRESS)
    args = ap.parse_args(argv)

    if args.load_child:
        return load_child(args.load_child)

    names = [s.strip() for s in args.series.split(",") if s.strip()]
    unknown = sorted(set(names) - set(SERIES))
    if unknown:
        ap.error(f"unknown series: {', '.join(unknown)}")
    if not args.wav.exists():
        ap.error(f"no wav at {args.wav}")
    out = args.out / datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    out.mkdir(parents=True, exist_ok=True)
    summary: dict = {"wav": str(args.wav), "sha256": sha256(args.wav), "series": {}}

    if args.do_pass:
        summary["pass"] = run_pass(args, out)
    else:
        log_path = out / "series.jsonl"

        def log(row: dict) -> dict:
            with open(log_path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(row, ensure_ascii=False) + "\n")
            print(f"  [{row['series']} {row['i']}] {row['client_sec']:.2f}s  "
                  f"{len(row['words'])} words", file=sys.stderr)
            return row

        ref = None
        every: list[dict] = []
        for name in names:
            settle(SETTLE_SEC, clock_only=args.allow_busy_gpu)
            summary.setdefault("guard", {})[name] = host_guard.require_idle(
                allow_busy=args.allow_busy_gpu)
            if name == "warm":
                rows = run_warm("warm", args.wav, args.warm_n, log)
            elif name == "cold":
                rows = run_cold(args.wav, args.cold_n, log)
            else:
                rows, info = run_load(args.wav, args.warm_n, args.load_mb, log,
                                      allow_busy=args.allow_busy_gpu)
                summary["load"] = info
            if sha256(args.wav) != summary["sha256"]:
                raise SystemExit(f"{args.wav} changed during the {name} series")
            ref = ref if ref is not None else rows[0]["words"]
            summary["series"][name] = fold_series(rows, ref)
            every += rows
        summary["processes"] = fold_processes(every)

    (out / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2),
                                      encoding="utf-8")
    print(report(summary))
    print(f"[out] {out}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
