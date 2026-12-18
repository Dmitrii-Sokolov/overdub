"""CLI entry point:  overdub <url> | --batch FILE  [--config overdub.toml] [--force] [--only STAGE ...]"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import shutil
import subprocess
import sys
import traceback
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path

from . import queueview, repair, runreport, timings
from .config import Config
from .pipeline import (Context, RetranslatePending, STOP_NAME, Session, StopRequested, check_stop,
                       run_pipeline)
from .stages import all_stages, subs_only_stages, transcribe_only_stages
from .stages.download import _SINGLE_VIDEO_ARGV, _tool_exe
from .stages.mux import REBUILD_STAGES, shipped_unchanged
from .transcript_md import write_transcript
from .workdir import WorkDir, replace_retry, safe_filename, video_id


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="overdub", description="Local YouTube→Russian dubbing")
    p.add_argument("url", nargs="?", help="YouTube video URL")
    p.add_argument("--batch", type=Path, metavar="FILE",
                   help="queue file: one URL per line, '#' comments and blank lines skipped")
    p.add_argument("--transcribe-file", type=Path, metavar="PATH",
                   help="transcribe a LOCAL media file to a readable markdown transcript and "
                        "stop: no download, no translate, no dub, no workdir. The one route "
                        "that is not EN→RU — the source language is auto-detected. Writes "
                        "<file>.transcript.md unless --out says otherwise")
    p.add_argument("--out", type=Path, metavar="PATH",
                   help="--transcribe-file only: where to write the transcript")
    p.add_argument("--config", type=Path, default=Path("overdub.toml"), help="TOML config path")
    p.add_argument("--force", action="store_true",
                   help="re-run stages even if artifacts exist. Without --only, a video that has "
                        f"its translation.json reruns the dub alone ({' '.join(REBUILD_STAGES)}) "
                        "and keeps its transcript and translation; delete translation.json first "
                        "for a full redo")
    p.add_argument("--only", nargs="+", metavar="STAGE", help="run only these stages")
    p.add_argument("--video-major", action="store_true",
                   help="batch only: run each video through every stage before the next "
                        "(pre-2026-07-19 order; escape hatch if stage-major misbehaves)")
    p.add_argument("--repair-asr", metavar="IDS|auto",
                   help="isolated-window ASR repair: 'auto' (windows derived from the "
                        "rate_implausible/dup_adjacent detectors) or explicit comma-separated "
                        "sentence ids '23,24,25' (single video only)")
    p.add_argument("--repair-dry-run", action="store_true",
                   help="--repair-asr only: decide and report, write nothing (the re-ASR still "
                        "runs — that IS the decision, and it costs the same GPU time)")
    p.add_argument("--transcribe-only", action="store_true",
                   help="download (AUDIO ONLY) → transcribe, then stop. No source.mkv, no "
                        "translate, no TTS — the transcript pass route E starts from. Not "
                        "composable with --only. With --force this also re-runs the "
                        "transcribe, not just the fetch — except on a video that already has a "
                        "translation.json, which fails instead: a re-decode would cost its dub.")
    p.add_argument("--subs-only", action="store_true",
                   help="the run after the translate seam that ships the original audio with "
                        "EN and RU subtitles and NO dub: translate only checks translation.json, "
                        "assemble writes the two srt tracks, mux ships the container; separate, "
                        "synthesize and verify are skipped. For this one call only — the next run "
                        "without it builds the dub. Refuses to replace an export that carries a "
                        "dub. Not composable with --only")
    args = p.parse_args(argv)
    if sum(x is not None for x in (args.url, args.batch, args.transcribe_file)) != 1:
        p.error("give exactly one of: URL, --batch FILE or --transcribe-file PATH")
    if args.transcribe_file is None:
        if args.out is not None:
            p.error("--out applies to --transcribe-file only")
    else:
        # Same shape as the --repair-asr exclusions below, and for the same reason: this mode runs
        # no stages and owns no workdir, so every stage-selecting flag is a request it cannot
        # honor. --video-major needs no entry here — its own "--batch only" check fires first.
        for flag, name in ((args.force, "--force"), (args.only, "--only"),
                           (args.transcribe_only, "--transcribe-only"),
                           (args.repair_asr, "--repair-asr"), (args.subs_only, "--subs-only")):
            if flag:
                p.error(f"{name} does not apply to --transcribe-file (it runs no stages)")
        if not args.transcribe_file.is_file():   # before any side effect, like the queue check
            p.error(f"file not found: {args.transcribe_file}")
    if args.video_major and args.batch is None:
        p.error("--video-major applies to --batch only (a single video has nothing to amortise)")
    if args.transcribe_only and args.only:
        p.error("--only does not apply to --transcribe-only (it IS a stage list: download, "
                "transcribe, diarize — and its download is audio-only, which --only cannot "
                "express)")
    if args.subs_only:
        # A stage list of its own, like --transcribe-only, and one whose assemble and mux run in
        # a mode no --only list can ask for. --repair-asr and --transcribe-file have their own
        # checks, which fire first.
        if args.only:
            p.error("--only does not apply to --subs-only (it IS a stage list: translate, "
                    "assemble, mux — with assemble and mux in a mode --only cannot express)")
        if args.transcribe_only:
            p.error("--transcribe-only and --subs-only are two different runs: the transcript "
                    "pass before the translate seam, the subtitle-only export after it")

    # usage errors before any side effects. Erroring rather than ignoring matches the --only
    # typo validation below: a silent no-op at 2am is the failure mode this repo prevents.
    repair_ids: list[int] | None = None
    if args.repair_asr is None:
        if args.repair_dry_run:
            p.error("--repair-dry-run applies to --repair-asr only")
    else:
        for flag, name in ((args.force, "--force"), (args.only, "--only"),
                           (args.video_major, "--video-major"),
                           (args.transcribe_only, "--transcribe-only"),
                           (args.subs_only, "--subs-only")):
            if flag:
                p.error(f"{name} does not apply to --repair-asr (repair runs no stages)")
        if args.repair_asr != "auto":
            if args.batch is not None:
                p.error("--repair-asr with explicit ids is single-video only; "
                        "use --repair-asr auto with --batch")
            repair_ids = _parse_repair_ids(args.repair_asr, p)

    urls: list[str] | None = None
    if args.batch is not None:                      # usage errors before any side effects
        if not args.batch.is_file():
            p.error(f"queue file not found: {args.batch}")
        try:
            urls = _read_queue(args.batch)
        except UnicodeDecodeError:
            p.error(f"queue file is not UTF-8: {args.batch}")
        if not urls:
            p.error(f"queue file has no URLs: {args.batch}")

    cfg = Config.load(args.config)
    if args.transcribe_file is not None:
        # BEFORE the stale-STOP sweep, deliberately: check_stop CONSUMES the file, and this mode
        # touches no workdir, so letting it eat the STOP an operator just wrote for a running
        # batch would silently un-halt that batch.
        sys.exit(_run_transcribe_file(args.transcribe_file, cfg, out=args.out))
    try:                                            # a stale STOP must never no-op this run
        check_stop(cfg.work_root, "startup")
    except StopRequested:
        stop = cfg.work_root / STOP_NAME
        if stop.exists():                           # unlink failed (AV hold / open handle) —
            # starting anyway would just re-halt at the first stage boundary
            sys.exit(f"[FAIL] stale {stop} could not be removed — remove it manually, re-run")
        print("[stop] stale STOP file removed — starting normally")

    only = set(args.only) if args.only else None
    if only:
        # stage-major turns a typo into 8 sweeps of no-ops and then reports "12 ok" — a
        # silent failure this change amplifies, so the name is validated up front instead
        known = {st.name for st in all_stages(cfg)}
        bad = only - known
        if bad:
            p.error(f"unknown stage(s): {', '.join(sorted(bad))}; "
                    f"known: {', '.join(sorted(known))}")
    if args.repair_asr is not None:
        sys.exit(_run_repair(urls if urls is not None else [args.url], cfg,
                             ids=repair_ids, dry_run=args.repair_dry_run))
    if urls is not None:
        run = _run_batch_video_major if args.video_major else _run_batch_stage_major
        order = "video-major" if args.video_major else "stage-major"
        with _run_window(cfg, [video_id(u) for u in urls], order) as skipped:
            code = run(urls, cfg, force=args.force, only=only,
                       transcribe_only=args.transcribe_only, skipped=skipped,
                       subs_only=args.subs_only)
        sys.exit(code)
    with _run_window(cfg, [video_id(args.url)], "single") as skipped:
        try:
            _run_one(args.url, cfg, force=args.force, only=only,
                     transcribe_only=args.transcribe_only, skipped=skipped,
                     subs_only=args.subs_only)
        except StopRequested as e:
            print(f"[stop] STOP file honored — halted {e}; re-run the same command to resume")
            sys.exit(3)
        except RetranslatePending as e:
            # one line: a caller that shows only the last line of a failed child still sees
            # which mark held the video
            print(f"[hold] {video_id(args.url)}  {e} — {_HOLD_HINT}")
            sys.exit(1)                             # never 3: that code means a STOP was honored


_HOLD_HINT = ("the mark goes when scripts/build_translation.py builds the new translation.json "
              "for that video, and stays through every build it refuses (15% of lines "
              "length_short among them: translate the video again, or build with "
              "--allow-incomplete; a run of lines whose 'en' is not their own English: "
              "translate the video again, or build with --allow-echo-mismatch); a re-translate that was called off ends when the operator "
              "deletes the mark. Then re-run the same command.")


def _config_key(cfg) -> str:
    """The config fingerprint stamped into runs.jsonl: the two canonical keys the project already
    maintains, joined. asr_key covers the engine and everything that changes source text;
    synth_key covers everything that changes rendered audio and carries an INVARIANT that any new
    audio-affecting knob must enter it, so this string cannot silently fall behind the pipeline.

    It is the config's INTENT. asr_key also has a per-run OUTCOME form (transcribe._guard can
    re-decode with a flag off and stamps what actually ran) — that one is per video and has no
    meaning at the grain of a whole invocation, so it is deliberately not used here.

    Cannot raise, because its ONE caller evaluates it inside a finally: an exception there would
    replace whatever was already unwinding and turn a lost timing into a lost run. "unknown" is
    the honest degradation — a row whose fingerprint is missing must be visibly unusable for
    cross-night comparison rather than quietly absent from the series.
    """
    try:
        from .asr import asr_key
        from .tts import synth_key

        return f"{asr_key(cfg)}||{synth_key(cfg)}"
    except Exception as e:                                  # noqa: BLE001 — see the docstring
        print(f"[warn] config fingerprint unavailable ({e}) — runs.jsonl row is not comparable",
              file=sys.stderr)
        return "unknown"


@contextlib.contextmanager
def _run_window(cfg, ids, order):
    """Bracket one pipeline invocation and append its elapsed window to work/runs.jsonl.

    Wraps the drivers instead of living inside them so the single-video path is measured by the
    same instrument as a batch: a run of one is still a run, and a series with holes where those
    runs were is a series that cannot be summed.

    The row is written on the way out whatever happened — a STOP, a crash, an --only sweep that
    did almost nothing. A halted run still consumed the wall clock it consumed, and writing only
    the clean ones would bias the series toward them while looking complete.

    One kind of video is left out of it: the one skipped as already shipped. Yields the set the
    drivers put those ids into. Nothing ran for them, so their audio in the row would be minutes
    of video against the seconds the skip took — a point of throughput that never happened, in
    the one series kept for audio ÷ elapsed. An invocation that skipped EVERY video writes no
    row at all, like any other mode that produced no video.
    """
    started = timings.now_iso()
    skipped: set[str] = set()
    try:
        yield skipped
    finally:
        ran = [vid for vid in ids if vid not in skipped]
        if ran or not skipped:
            timings.record_run(cfg.work_root, ran, started=started, finished=timings.now_iso(),
                               order=order, config_key=_config_key(cfg))


def _shipped_skip(work: WorkDir, *, force: bool, only: set[str] | None,
                  transcribe_only: bool, subs_only: bool = False) -> str | None:
    """Why a PLANNED run leaves this video alone, or None when it runs. Planned is the whole
    pipeline with nothing forced: --only, --force, the transcript pass and the subtitle-only run
    each ask for specific work and get the stage gates as they are."""
    if force or only is not None or transcribe_only or subs_only:
        return None
    return shipped_unchanged(work)


def _bare_force_only(work: WorkDir, *, force: bool, only: set[str] | None,
                     transcribe_only: bool, subs_only: bool) -> set[str] | None:
    """The --only this video runs with. A bare --force (no --only, no --transcribe-only, no
    --subs-only) over a video that has its translation.json narrows to REBUILD_STAGES and says
    so in one line; every other run keeps the `only` it was given.

    The translation is made at the seam, so a forced run can rebuild the dub from it but cannot
    make it again: run whole, it would re-decode sentences.json, delete diar.json, and then
    stop at translate, leaving a new transcript beside the old translation. A full redo from a
    new decode starts by deleting translation.json, which this rule then no longer sees."""
    if not force or only is not None or transcribe_only or subs_only:
        return only
    if not work.translation.exists():
        return only
    print(f"[force] {work.root.name}  {work.translation.name} is on disk: transcript and "
          f"translation kept, the dub rebuilt (--only {' '.join(REBUILD_STAGES)}); for a full "
          f"redo from a new decode, delete {work.translation.name} and run with --force again")
    return set(REBUILD_STAGES)


def _stages_for(cfg: Config, *, transcribe_only: bool, subs_only: bool, force: bool):
    """(stages, force to run them with) for one invocation's mode. --subs-only hands its force
    to its own mux and runs the list with force off (subs_only_stages)."""
    if subs_only:
        return subs_only_stages(cfg, force=force), False
    return (transcribe_only_stages(cfg) if transcribe_only else all_stages(cfg)), force


def _finish_shipped(ctx: Context, export) -> str:
    """The batch-summary detail of a video skipped as already shipped.

    Its export is put back when it is gone from the output folder — a hardlink, silent when the
    export is current — but only under a title the sidecar already holds: without one the
    export would ask yt-dlp, and that would be the skipped video's only network call."""
    name = export(ctx) if (ctx.work.info() or {}).get("title") else None
    return f"{name or ctx.work.output.name}  (already shipped — nothing run)"


def _run_one(url: str, cfg: Config, *, force: bool, only: set[str] | None,
             transcribe_only: bool = False, skipped: set[str] | None = None,
             subs_only: bool = False) -> str | None:
    """Run one video. `skipped` receives its id when it is skipped as already shipped: the
    return value alone does not tell a skip from a run, and the run window and the batch sweep
    both leave such a video out."""
    work = WorkDir.for_url(url, cfg.work_root)
    ctx = Context(url=url, cfg=cfg, work=work)
    skip = _shipped_skip(work, force=force, only=only, transcribe_only=transcribe_only,
                         subs_only=subs_only)
    if skip:
        # the one line this run prints for the video: no stage is asked, no rollup is rebuilt
        print(f"[skip] {work.root.name}  {skip}")
        if skipped is not None:
            skipped.add(work.root.name)
        return _finish_shipped(ctx, _export_output)
    print(f"overdub: {url}")
    print(f"work dir: {work.root}")
    refusal = _forced_transcript_refusal(work) if transcribe_only and force else None
    if refusal:
        raise ForcedTranscriptRefused(refusal)
    only = _bare_force_only(work, force=force, only=only, transcribe_only=transcribe_only,
                            subs_only=subs_only)
    stages, run_force = _stages_for(cfg, transcribe_only=transcribe_only, subs_only=subs_only,
                                    force=force)
    run_pipeline(ctx, stages, force=run_force, only=only)
    _rollup_and_print(work, cfg)
    return _finalize_transcript(ctx) if transcribe_only else _export_output(ctx)


def _parse_repair_ids(spec: str, p) -> list[int]:
    """'23,24,25' → [23,24,25], sorted and deduped. Any non-digit or negative token is a usage
    error before any side effect — a typo'd id list means the operator was reading a different
    file, and guessing which ids they meant is the silent-failure class this repo forbids."""
    ids: list[int] = []
    for tok in spec.split(","):
        tok = tok.strip()
        try:
            ids.append(int(tok))
        except ValueError:
            p.error(f"--repair-asr: expected 'auto' or comma-separated ids, got {spec!r}")
    if not ids:
        p.error(f"--repair-asr: expected 'auto' or comma-separated ids, got {spec!r}")
    if any(i < 0 for i in ids):
        p.error("--repair-asr: sentence ids are non-negative")
    return sorted(set(ids))


def _run_repair(urls: list[str], cfg: Config, *, ids: list[int] | None,
                dry_run: bool, window_asr=None) -> int:
    """Isolated-window ASR repair over one or more videos (DECISIONS 2026-07-19).

    ONE Session for the whole sweep so large-v3 loads once for the batch, cleared in a
    finally — an orphaned model would otherwise hold ~3.1 GB. `window_asr` is injectable so
    the mode is testable without a GPU, ffmpeg or media.

    Exit codes: 0 normal, INCLUDING a run where every window was rejected — a rejection is a
    decided, reported outcome that re-running reproduces identically, and conflating it with
    FAIL would poison the "re-run the same command to retry failed videos" contract the batch
    summary prints. 1 if any video raised OR was asked to repair explicit ids it has no
    sentences.json for. 3 on an honored STOP — but a FAIL outranks a stop, exactly as
    _summarize resolves the same collision. Repair does NOT run any downstream stage (D1).
    """
    mode = "auto" if ids is None else ",".join(str(i) for i in ids)
    if dry_run:
        print("[info] --repair-dry-run: the re-ASR still runs (that IS the decision); "
              "nothing is written")
    rows: list[tuple[str, str, str]] = []            # (vid, tag, detail)
    rejected: list[str] = []
    n_repaired = n_rejected_only = n_clean = n_collateral = 0
    any_window = False
    halted: str | None = None
    session = Session()
    try:
        for i, url in enumerate(urls, 1):
            vid = video_id(url)
            work = WorkDir.for_url(url, cfg.work_root)
            ctx = Context(url=url, cfg=cfg, work=work, session=session)
            print(f"\n=== [{i}/{len(urls)}] {vid}  repair ({mode})")
            try:
                check_stop(cfg.work_root, f"before repair of '{vid}'")
            except StopRequested as e:
                halted = str(e)
                for rest in urls[i - 1:]:
                    rows.append((video_id(rest), "    ", "not run"))
                break
            if not work.sentences.exists():
                # auto: a legitimate skip — a sweep over a queue passes over videos that are not
                # transcribed yet. Explicit ids: a FAIL — the operator named specific ids in a
                # file that does not exist, so the repair they asked for cannot have happened,
                # and exiting 0 lets a `repair && resume` wrapper ship the UNREPAIRED transcript.
                # Same contract as the out-of-range id above, which already exits 1.
                tag = "skip" if ids is None else "FAIL"
                print(f"       [{tag}] no sentences.json (run transcribe first)")
                rows.append((vid, tag, "no sentences.json (run transcribe first)"))
                continue
            try:
                results, n_before, n_after = repair.repair_video(
                    ctx, ids=ids, dry_run=dry_run, window_asr=window_asr)
            except Exception as e:                   # KeyboardInterrupt passes through
                traceback.print_exc()
                rows.append((vid, "FAIL", f"{type(e).__name__}: {e}"))
                continue
            any_window = any_window or bool(results)
            n_ok = sum(1 for r in results if r.accepted)
            n_bad = len(results) - n_ok
            rejected += [f"{vid} {r.window.lo}-{r.window.hi}" for r in results if not r.accepted]
            if not results:
                rows.append((vid, "    ", "no defect windows"))
                n_clean += 1
                continue
            n_coll = sum(1 for r in results if r.collateral)
            counts = (f"{n_ok} accepted ({n_coll} with collateral edits), {n_bad} rejected"
                      if n_coll else f"{n_ok} accepted, {n_bad} rejected")
            if n_coll:
                n_collateral += 1
            if n_before != n_after:
                rows.append((vid, "ok  ", f"{counts}  {n_before} → {n_after} sentences"))
                n_repaired += 1
            elif n_ok:
                # Two different facts used to share one "(unchanged)" label. They are told
                # apart now: every accept reproducing its own text is not the same event as
                # accepts that rewrote text without changing the sentence count.
                note = ("(text unchanged)" if all(r.unchanged for r in results if r.accepted)
                        else "(no count change)")
                rows.append((vid, "ok  ", f"{counts}  {note}"))
                n_repaired += 1
            else:
                rows.append((vid, "ok  ", f"{counts}  (unchanged)"))
                n_rejected_only += 1
    finally:
        session.clear()

    print(f"\n── repair summary ({mode}) " + "─" * 30)
    for vid, tag, detail in rows:
        print(f"[{tag}] {vid}  {detail}")
    print(f"{n_repaired} repaired, {n_rejected_only} rejected-only, {n_clean} clean, "
          f"{n_collateral} with collateral edits")
    if n_collateral:
        # A clipped window has LESS context than the full file and can be worse on proper
        # nouns ("Claude" → "Cloud", 2YCaBqP8muw) — with both readings agreeing, so the gate
        # cannot catch it. Flagged, never blocked.
        print("collateral edits touched sentences no detector flagged — read the [warn] lines")
    if rejected:
        print(f"rejected windows need eyes: {', '.join(rejected)}")
    if ids is None and not any_window:
        # keeps a clean sweep from being over-read
        print("note: both detectors are blind to a hallucinated word that SPLITS one sentence")
        print("      into two plausible halves (W4Ua6XFfX9w 19/20) — 'no windows' is not 'the")
        print("      transcript is clean'.")
    if dry_run:
        print("dry run — nothing written; re-run without --repair-dry-run to apply")
    elif n_repaired:
        print(f"next: re-run the pipeline for the {n_repaired} repaired video(s) "
              f"(completed stages fast-skip)")
    fails = any(t == "FAIL" for _, t, _ in rows)
    if halted:
        print(f"[stop] STOP file honored — halted {halted}; re-run the same command to resume")
    if fails:
        print("re-run the same command to retry failed videos (completed stages fast-skip)")
    # A FAIL OUTRANKS a stop, matching _summarize's `1 if fails else (3 if halted else 0)`. The
    # two batch drivers live in one module and a supervising script branches on the code: 3 must
    # keep meaning "nothing broken, resume later", so a stop must never mask a video that needs
    # eyes.
    return 1 if fails else (3 if halted else 0)


def _run_transcribe_file(src: Path, cfg: Config, *, out: Path | None) -> int:
    """Drive `--transcribe-file`: one file in, one markdown transcript out (transcribefile.py).

    ONE Session, cleared in a finally, for the reason _run_repair has one: the Parakeet worker is
    an OS process, and dropping the reference without closing it leaks it. No _run_window row —
    runs.jsonl is the pipeline's per-video series, and a mode that produces no video would put a
    row in it that no report can read.
    """
    from . import transcribefile

    session = Session()
    try:
        dst = transcribefile.transcribe_file(src, cfg, out=out, session=session)
    finally:
        session.clear()
    print(f"[out ] → {dst}")
    return 0


def _rollup_and_print(work: WorkDir, cfg: Config) -> None:
    """Refresh the per-run rollup and print the one-line digest (best-effort — never
    raises; build_run_report returns None on an --only download run that has no
    report/translation yet). Shared by _run_one and the stage-major finish sweep so the
    two batch orders cannot print different things."""
    run = runreport.build_run_report(work, cfg)
    if run:
        t = run["timings"]
        rtf = t["rtf"] if t["rtf"] is not None else "n/a"
        print(f"[report] RTF {rtf} ({t['video_sec_source']}) · flags {run['flags_total']}"
              f" · triage {'yes' if run['needs_triage'] else 'no'}")


def _read_queue(path: Path) -> list[str]:
    """One URL per line; blank lines and full-line '#' comments skipped (no inline
    '#' stripping — '#' is legal in URLs). utf-8-sig strips a Notepad/PowerShell BOM
    that would otherwise glue to line 1. Dedupe by video_id: two spellings of one
    video share a workdir — running both would double-count and double-export."""
    urls: list[str] = []
    seen: dict[str, int] = {}
    for n, line in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        vid = video_id(line)
        if vid in seen:
            print(f"[dup ] {vid}  line {n} skipped (same video as line {seen[vid]})")
            continue
        seen[vid] = n
        urls.append(line)
    return urls


def _title_of(ctx: Context) -> str | None:
    """Title from the persisted yt-dlp sidecar (WorkDir.info); pre-change workdirs get one
    metadata-only yt-dlp call, persisted on success (self-heals: offline resumes stay
    offline-safe). None → caller names by video id. Never triggers a download."""
    title = (ctx.work.info() or {}).get("title")
    if title:
        return title
    try:                                            # --print implies --simulate: no download.
        # PYTHONUTF8=1: yt-dlp encodes piped stdout in the locale codepage — Cyrillic titles
        # get dropped/mangled on stock (non-UTF-8-ACP) Windows without it
        argv = [_tool_exe("yt-dlp"), *_SINGLE_VIDEO_ARGV, "--print", "title", ctx.url]
        r = subprocess.run(argv, capture_output=True,
                           text=True, encoding="utf-8", errors="replace", timeout=30,
                           env={**os.environ, "PYTHONUTF8": "1"})
        title = r.stdout.strip() if r.returncode == 0 else ""
    except (OSError, subprocess.TimeoutExpired, RuntimeError):
        # RuntimeError = _tool_exe found no yt-dlp anywhere. The download stage rightly dies
        # on that; a TITLE backfill must not — this helper's contract is "never fails, None
        # → caller names by video id", and a missing tool here is the same degradation as
        # being offline.
        title = ""
    if title:
        # plain write: the read path treats a torn file as missing and re-backfills
        ctx.work.info_json.write_text(json.dumps({"title": title}, ensure_ascii=False),
                                      encoding="utf-8")
        return title
    print(f"[warn] title unavailable for {video_id(ctx.url)} (offline?) — naming by video id")
    return None


def _export_output(ctx: Context) -> str | None:
    """Hardlink (copy fallback) work/<id>/output.mkv → output_dir/"<title> [<id>].mkv".
    output.mkv never moves — mux done() and resume depend on it. Returns the export
    name for the batch summary, or None when output.mkv doesn't exist (--only run)."""
    src = ctx.work.output
    if not src.exists():
        print("[info] no output.mkv yet — export skipped")
        return None
    vid = video_id(ctx.url)
    stem = safe_filename(_title_of(ctx) or "")
    name = f"{stem} [{vid}].mkv" if stem else f"[{vid}].mkv"
    out_dir = ctx.cfg.output_dir
    out_dir.mkdir(parents=True, exist_ok=True)
    for old in out_dir.glob(f"*[[]{vid}[]].mkv"):   # stale exports of THIS video (late title
        if old.name != name:                        # backfill / changed sanitization)
            old.unlink(missing_ok=True)
            print(f"[out ] removed stale export: {old.name}")
    dst = out_dir / name
    # hardlink shares the inode (equal mtimes → up to date); a re-mux flips output.mkv
    # via .tmp + os.replace = NEW inode with newer mtime, so the stale link reads older.
    if dst.exists() and dst.stat().st_mtime >= src.stat().st_mtime:
        return name
    tmp = out_dir / (name + ".tmp")
    tmp.unlink(missing_ok=True)                     # orphan from a prior crash
    # hardlink coupling: dst and output.mkv become one NTFS file — an export left open in
    # a player without FILE_SHARE_DELETE blocks a later re-mux's replace of output.mkv
    # (loud FAIL, batch continues; close the player and re-run)
    try:
        os.link(src, tmp)                           # free on the common same-volume case
    except OSError:
        shutil.copy2(src, tmp)                      # cross-volume / FS without hardlinks
    replace_retry(tmp, dst)                         # atomic: never a torn visible export
    print(f"[out ] → {dst}")
    return name


def _transcript_status(ctx: Context) -> str:
    """The batch-summary detail for a --transcribe-only video — what is ON DISK, not what ran.

    Deliberately not _export_output: "(no output.mkv)" is the same string a broken full run
    prints, so a clean transcript batch would read as a wall of defects for a mode whose entire
    contract is that there is no output.mkv. It also never fires _title_of's networked fallback
    (30 s x N videos on a queue that exists to be cheap).

    Never raises — this runs as the stage-major driver's `finalize`, where an exception turns a
    perfectly transcribed video into a FAIL row. An unreadable transcript is REPORTED, not
    thrown.
    """
    def clock(sec) -> str:
        if sec is None:
            return "?:??"
        t = int(round(sec))
        h, m, s = t // 3600, (t // 60) % 60, t % 60
        return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"

    w = ctx.work
    sents = _load_json(w.sentences)
    if not isinstance(sents, list):
        # Loud, and specifically NOT "0 sentences": transcribe claimed to be done (its done() is
        # a bare existence check), so a file that will not parse is a defect the operator must
        # see, not an empty video.
        return "transcribed · no readable sentences.json"
    dur = _transcript_duration(sents, w.info())
    return f"transcribed · {clock(dur)} · {len(sents)} sentences"


def _transcript_duration(sents: list, info) -> float | None:
    """Video length: yt-dlp's figure, else the end of the last sentence."""
    dur = info.get("duration") if isinstance(info, dict) else None
    if not isinstance(dur, (int, float)) or isinstance(dur, bool) or dur <= 0:
        ends = [s.get("end") for s in sents
                if isinstance(s, dict) and isinstance(s.get("end"), (int, float))]
        dur = max(ends) if ends else None
    return dur


class ForcedTranscriptRefused(RuntimeError):
    """`--transcribe-only --force` was refused for one video. Unlike a stage failure, running the
    same command again is refused the same way."""


def _forced_transcript_refusal(work: WorkDir) -> str | None:
    """Why `--transcribe-only --force` must not run on this video; None when it may.

    A forced pass re-decodes sentences.json from scratch, with no speaker cut, and deletes
    diar.json. Under a translation that breaks the one promise a transcript pass makes, that it
    never costs a finished dub: the next full run finds no diar.json, re-cuts the new sentences
    and discards the translation with everything built on it. Both drivers check it per video
    before any of that video's stages, so the forced audio re-fetch never starts either and the
    rest of a batch goes through.
    """
    if not work.translation.exists():
        return None
    return (f"{work.root.name} already has a translation (translation.json), and "
            f"--transcribe-only --force would re-decode the transcript under it: the next full "
            f"run would then discard the translation and the dub. Drop --force to re-render "
            f"transcript.md from the transcript on disk; if a fresh decode is worth the dub, "
            f"delete translation.json for this video first.")


def _finalize_transcript(ctx: Context) -> str:
    """`--transcribe-only` finalize: render work/<id>/transcript.md, then report the status.

    Same never-raises contract as _transcript_status: a failed render is REPORTED and the video
    stays a successful transcription.
    """
    w = ctx.work
    sents = _load_json(w.transcript_view if w.transcript_view.exists() else w.sentences)
    note = ""
    if isinstance(sents, list):
        info = w.info()
        title = info.get("title") if info else None
        try:
            write_transcript(w, sents, title=title if isinstance(title, str) else None,
                             duration=_transcript_duration(sents, info), info=info)
        except Exception as e:                      # noqa: BLE001 — see docstring
            note = f" · transcript.md FAILED ({type(e).__name__}: {e})"
    return _transcript_status(ctx) + note


def _run_batch_video_major(urls: list[str], cfg: Config, *, force: bool,
                           only: set[str] | None, transcribe_only: bool = False,
                           skipped: set[str] | None = None, subs_only: bool = False) -> int:
    """Videos outer, stages inner — the pre-2026-07-19 order, kept behind --video-major.

    Every video reloads every model, which is why it is no longer the default. (The ~72 s/video
    that justified the switch came off pre-2026-07-22 stage walls and is retired — DECISIONS
    2026-08-24, retired figures. The ORDERING decision stands; only the figure is gone.)
    It stays reachable as the escape hatch that shares
    run_pipeline, _export_output and _summarize with the stage-major driver, so a bug in
    the stage contract shows up in BOTH orders and only an ordering bug shows up in one.

    `skipped` is the run window's set of videos skipped as already shipped; this driver fills it.
    """
    results: list[tuple[str, str, str]] = []        # (vid, status, detail)
    halted: str | None = None
    not_run: list[str] = []
    refused: set[str] = set()
    skipped = set() if skipped is None else skipped
    for i, url in enumerate(urls, 1):
        vid = video_id(url)
        # no pre-video checkpoint: run_pipeline's "before stage 'download'" check fires
        # first thing for every video and already covers the mux→next-download gap. True
        # for THIS order only — stage-major has no mux→download gap to cover.
        print(f"\n=== [{i}/{len(urls)}] {vid}  {url}")
        try:
            name = _run_one(url, cfg, force=force, only=only, transcribe_only=transcribe_only,
                            skipped=skipped, subs_only=subs_only)
            results.append((vid, "ok  ", name or "(no output.mkv)"))
        except StopRequested as e:                  # from run_pipeline, between stages —
            results.append((vid, "stop", str(e)))   # MUST precede `except Exception`
            halted = f"{e}, video {i}/{len(urls)} ({vid})"
            not_run = urls[i:]
            break
        except RetranslatePending as e:             # held, not failed; the batch goes on
            print(f"[hold] {vid}  {e}")
            results.append((vid, "hold", str(e)))
        except ForcedTranscriptRefused as e:        # a decision, not a crash: no traceback
            print(f"[FAIL] {e}", file=sys.stderr)
            results.append((vid, "FAIL", str(e)))
            refused.add(vid)
        except Exception as e:                      # KeyboardInterrupt passes through
            traceback.print_exc()
            results.append((vid, "FAIL", f"{type(e).__name__}: {e}"))
    return _summarize(results, not_run, halted, cfg, order="video-major", refused=refused,
                      skipped=skipped)


def _prefetch_downloads(jobs, stage, cfg, *, force: bool, only: set[str] | None) -> None:
    """Fetch the batch's videos CONCURRENTLY before the stage sweep. Best-effort, never raises.

    download holds no GPU and is bound by the network, so a thread pool helps it: on the
    2026-08-06 baseline it was 323.8 s of strictly serial fetching (13.3% of machine time) whose
    longest single video was 82 s — most of it queue, not transfer.

    WHY A PRE-PASS, WHEN MUX RUNS CONCURRENTLY INSIDE ITS OWN SWEEP. mux (_sweep_concurrent) runs
    up to `mux_concurrency` videos at once, admitted while their RAM fits, and every outcome still
    goes through the sweep's settle(): a failure drops that video, and a STOP lets the running
    muxes finish and admits no new one. A download failure has to cost less than that — a retry,
    never a video — so download stays a best-effort pass before the sweep, and the sweep stays the
    AUTHORITY: this pass runs the same stage through the same `run_pipeline`, so timings, spans and
    the artifact contract come from one code path, and anything it fails to fetch simply has
    `done() == False` when the sweep reaches it — refetched sequentially, reported as an ordinary
    FAIL row. That is why every exception here is swallowed.

    Per-video timings.json files are distinct, so the concurrent writes do not race each other.

    Output interleaves. `contextlib.redirect_stdout` swaps a PROCESS-global, so it cannot separate
    thread output, and run_pipeline's own `[run ]/[ok ]` lines carry no video id — the completion
    lines printed from this thread are what attributes the work.
    """
    if only is not None and stage.name not in only:
        return
    if force:
        # --force makes run_pipeline skip done() entirely, so the sweep would fetch every video a
        # SECOND time and the pre-pass would be pure waste. Everything this pass buys rests on the
        # sweep skipping what is already on disk, which is exactly what --force switches off.
        return
    pending = [j for j in jobs if not stage.done(j.ctx)]
    width = min(int(getattr(cfg, "download_concurrency", 1) or 1), len(pending))
    if width <= 1:
        return
    print(f"\n--- prefetch: {len(pending)} download(s), {width} at a time")
    stopped = False
    with ThreadPoolExecutor(max_workers=width) as pool:
        futures = {pool.submit(run_pipeline, j.ctx, [stage], force=force, only=only,
                               owns_session=False): j for j in pending}
        for fut in as_completed(futures):
            j = futures[fut]
            try:
                fut.result()
                print(f"[ok  ] prefetched {j.vid}")
            except StopRequested:
                stopped = True
            except Exception as e:                   # noqa: BLE001 — see the docstring
                print(f"[warn] prefetch {j.vid}: {type(e).__name__}: {e} — the sweep will retry it",
                      file=sys.stderr)
    if stopped:
        # check_stop CONSUMED the file, and this pass has no business owning the halt: it reports
        # nothing per video and would leave the sweep running against a stop the operator already
        # made. Put it back and let the sweep honor it at its own checkpoint, with its own row.
        (cfg.work_root / STOP_NAME).write_text("", encoding="utf-8")
        print("[stop] STOP seen during prefetch — handing it to the sweep")


@dataclass
class _Job:
    """One video's slot in a stage-major batch. `status` is the cross-stage gate: only
    "run" jobs enter the next stage, so a failure at synthesize drops that video out of
    verify/assemble/mux without touching the others — the isolation that
    _run_batch_video_major's per-video try/except gives for free."""
    url: str
    vid: str
    ctx: Context
    status: str = "run"          # run | ok   | FAIL | stop | hold  (4-char tags: summary alignment)
                                 # | skip: already shipped, no stage runs; "ok  " after the finish sweep
    detail: str = ""
    only: set[str] | None = None  # the --only this video runs with (_bare_force_only)
    n_done: int = 0              # (stage, video) pairs of THIS run that returned cleanly. Only
                                 # used to tell "already through every stage" from "genuinely
                                 # not reached" when a STOP lands mid-sweep — a stop cannot
                                 # un-finish a video that is already done.


def _run_stage(j: _Job, st, *, force: bool, only: set[str] | None
               ) -> tuple[str | None, str | None, str | None]:
    """Run ONE (stage, video) pair; returns (failed, stopped, held), at most one of them set.

    One stage at a time: check_stop, the only/done filters, the re-translate hold and
    record_stage_timing all stay inside run_pipeline, so the per-(stage, video) checkpoint
    granularity and the STOP and hold message texts come for free and cannot drift between the two
    orders."""
    try:
        run_pipeline(j.ctx, [st], force=force, only=only, owns_session=False)
    except StopRequested as e:                       # MUST precede `except Exception`
        return None, str(e), None
    except RetranslatePending as e:                  # so must this: a hold is not a failure
        print(f"[hold] {j.vid}  {e}")
        return None, None, str(e)
    except Exception as e:                           # KeyboardInterrupt passes through
        traceback.print_exc()
        return f"{st.name}: {type(e).__name__}: {e}", None, None
    return None, None, None


def _sweep_concurrent(st, jobs: list[_Job], width: int, *, force: bool
                      ) -> list[tuple[_Job, str | None, str | None, str | None]]:
    """Run one stage over the batch `width` videos at a time; (job, failed, stopped, held) per
    video run.

    Only mux takes this path. It holds no model and no GPU, its time is one single-threaded encode
    per video, and each video writes only its own workdir, so videos do not contend for anything
    but cores and RAM. RAM is the bound that bites: a mux holds stages.mux.ram_need bytes at its
    peak, and host.ram_admission decides whether the next video fits beside the running ones — the
    same rule the drain's background muxes are admitted by.

    Queue order is kept: a video that does not fit waits for a slot instead of being overtaken.
    After a STOP no new video starts; the ones already running finish and are reported, because a
    mux that completed beside the stop is a finished video.
    """
    import threading
    from concurrent.futures import FIRST_COMPLETED, wait

    from . import host
    from .stages.mux import ram_need

    admits = host.ram_admission()
    pending = [(i, j) for i, j in enumerate(jobs, 1) if j.status == "run"]
    need = {j.vid: ram_need(j.ctx.work) for _i, j in pending}
    running: dict = {}
    out: list[tuple[_Job, str | None, str | None, str | None]] = []
    # Set by whichever thread honors the STOP, the moment it does. Learning it from a collected
    # future instead let a sibling that completed first open a slot, and one more video started
    # after the stop.
    stop_seen = threading.Event()

    def run(j: _Job) -> tuple[str | None, str | None, str | None]:
        outcome = _run_stage(j, st, force=force, only=j.only)
        if outcome[1] is not None:
            stop_seen.set()
        return outcome

    print(f"\n--- {st.name}: {len(pending)} video(s), up to {width} at a time")
    with ThreadPoolExecutor(max_workers=width) as pool:
        while pending or running:
            while pending and not stop_seen.is_set() and len(running) < width:
                i, j = pending[0]
                if not admits([need[k.vid] for k in running.values()], need[j.vid]):
                    break
                pending.pop(0)
                print(f"\n--- {st.name}  [{i}/{len(jobs)}] {j.vid}")
                # The admitting thread honors a STOP itself, with run_pipeline's own checkpoint
                # text, before a worker gets the video: left to the workers, the first video of an
                # admission round would consume it while the rest of the round started anyway.
                try:
                    check_stop(j.ctx.cfg.work_root, f"before stage '{st.name}'")
                except StopRequested as e:
                    out.append((j, None, str(e), None))
                    stop_seen.set()
                    break
                running[pool.submit(run, j)] = j
            if not running:
                break                                # a stop with nothing left in flight
            finished, _ = wait(running, return_when=FIRST_COMPLETED)
            for fut in finished:
                j = running.pop(fut)
                out.append((j, *fut.result()))
    return out


def _run_batch_stage_major(urls: list[str], cfg: Config, *, force: bool,
                           only: set[str] | None, transcribe_only: bool = False,
                           stages=None, finalize=None, skipped: set[str] | None = None,
                           subs_only: bool = False) -> int:
    """Stages outer, videos inner — the default. Each model loads ONCE PER BATCH instead
    of once per video, because a model's lifetime is one stage sweep (pipeline.Session).

    `stages`/`finalize` are injectable so the traversal order, the status machine and the
    finish sweep are testable without a GPU, ffmpeg or yt-dlp. `stages` is also how
    --transcribe-only truncates the pipeline (cli.main); an explicit injection outranks it, so
    the tests keep driving both modes through the same seam.

    `skipped` is the run window's set of videos skipped as already shipped; this driver fills it.
    """
    skipped = set() if skipped is None else skipped
    # --subs-only moves its force into its own mux (_stages_for); every use of `force` below is
    # then the force the stages run with
    mode_stages, force = _stages_for(cfg, transcribe_only=transcribe_only, subs_only=subs_only,
                                     force=force)
    stages = mode_stages if stages is None else stages
    finalize = ((_finalize_transcript if transcribe_only else _export_output)
                if finalize is None else finalize)
    session = Session()                              # one cache for the whole batch; cleared
                                                     # after EVERY stage sweep (see below)
    jobs = [_Job(url=u, vid=video_id(u),
                 ctx=Context(url=u, cfg=cfg, work=WorkDir.for_url(u, cfg.work_root),
                             session=session), only=only)
            for u in urls]
    refused: set[str] = set()
    for j in jobs:
        skip = _shipped_skip(j.ctx.work, force=force, only=only, transcribe_only=transcribe_only,
                             subs_only=subs_only)
        if skip:                                     # out of every sweep, the prefetch included:
            print(f"[skip] {j.vid}  {skip}")         # its download gate reads as not done
            j.status = "skip"
            skipped.add(j.vid)
            continue
        print(f"overdub: {j.url}")
        print(f"work dir: {j.ctx.work.root}")
        refusal = _forced_transcript_refusal(j.ctx.work) if transcribe_only and force else None
        if refusal:                                  # leaves the batch before its first stage
            print(f"[FAIL] {refusal}", file=sys.stderr)
            j.status, j.detail = "FAIL", refusal
            refused.add(j.vid)
            continue
        j.only = _bare_force_only(j.ctx.work, force=force, only=only,
                                  transcribe_only=transcribe_only, subs_only=subs_only)
        j.ctx.only = j.only                          # the prefetch asks download's done() before
                                                     # run_pipeline records it
    halted: str | None = None

    # Concurrent fetch BEFORE the sweep, so the sweep's own download pass finds the artifacts and
    # fast-skips. Outside the loop below, unlike mux, which runs concurrently inside it with its
    # outcomes settled like any other stage's: a failed prefetch must cost only a retry, so this
    # pass is best-effort by contract and reports nothing per video.
    dl = next((s for s in stages if s.name == "download"), None)
    to_fetch = [j for j in jobs if j.status == "run"]
    if dl is not None and len(to_fetch) > 1:
        _prefetch_downloads(to_fetch, dl, cfg, force=force, only=only)

    def settle(j: _Job, st, failed: str | None, stopped: str | None,
               held: str | None) -> str | None:
        """Apply one (stage, video) outcome to the status machine; the halt text on a stop."""
        if failed is None and stopped is None and held is None:
            j.n_done += 1
        if held is not None:
            # out of the batch like a failed video, and for the same later stages — but nothing
            # raised and no engine is suspect, so the session stays
            j.status, j.detail = "hold", held
        if failed is not None:
            j.status, j.detail = "FAIL", failed
            session.clear()                          # a stage that raised may have left a
                                                     # poisoned engine — never reuse it
        if stopped is None:
            return None
        # check_stop CONSUMED the STOP file, so exactly ONE (stage, video) pair can ever
        # observe it. Continuing to the next video would leave the rest of the batch running
        # against an already-deleted STOP — the stop silently un-honored for 11 of 12 videos.
        # The caller breaks BOTH loops.
        j.status, j.detail = "stop", stopped
        for k in jobs:
            if k.status != "run":
                continue
            if k.n_done == len(stages):
                # already through EVERY stage in this run — a stop arriving while a LATER video
                # is still in the last sweep cannot un-finish it. Leaving it "run" keeps its
                # export in the finish sweep; marking it "stop" would report six finished videos
                # as "not reached" and ship none of them, which is a false diagnosis, not just a
                # cosmetic one.
                continue
            k.status = "stop"
            k.detail = (f"stopped after '{stages[k.n_done - 1].name}'" if k.n_done
                        else f"not reached (stopped at '{st.name}')")
        return f"{stopped}, video {j.vid}"

    for st in stages:
        try:
            width = min(int(getattr(cfg, "mux_concurrency", 1) or 1),
                        sum(1 for j in jobs if j.status == "run"))
            if st.name == "mux" and width > 1 and (only is None or "mux" in only):
                outcomes = _sweep_concurrent(st, jobs, width, force=force)
                # the stop goes LAST: a video whose mux finished beside it is through every
                # stage, and settling it first is what keeps the stop from un-finishing it
                for j, failed, stopped, held in sorted(outcomes, key=lambda o: o[2] is not None):
                    halted = settle(j, st, failed, stopped, held) or halted
            else:
                for i, j in enumerate(jobs, 1):
                    if j.status != "run":            # excluded by an earlier stage — a
                        continue                     # dropped video is never revisited
                    # header only for stages that can actually run — run_pipeline still gets
                    # EVERY pair below, so the STOP checkpoint grid stays identical to
                    # video-major's; this just keeps an --only run from logging 8 sweeps of
                    # headers with nothing under them
                    if j.only is None or st.name in j.only:
                        print(f"\n--- {st.name}  [{i}/{len(jobs)}] {j.vid}")
                    failed, stopped, held = _run_stage(j, st, force=force, only=j.only)
                    # settled OUTSIDE _run_stage's handlers: while one is active the traceback
                    # pins st.run's frame and every model local to it, so a session.clear() in
                    # there would free nothing
                    halted = settle(j, st, failed, stopped, held)
                    if halted:
                        break
        finally:
            session.clear()                          # a model's lifetime is ONE stage sweep
        if halted:
            break

    # --- finish sweep: runs after a normal end AND after a stop (CPU-only; STOP is already
    # consumed and cannot re-fire). NOT hooked to the mux stage: `--only download transcribe`
    # filters mux out entirely, and that route still owes every video its run.json.
    for j in jobs:
        shipped = j.status == "skip"
        if not shipped:                              # a shipped video ran nothing: its run.json
            _rollup_and_print(j.ctx.work, cfg)       # is still the record of its last real run.
        if j.status not in ("run", "skip"):          # EVERY other job is rolled up, failed ones
            continue                                 # included: without it the batch sweep reads
                                                     # YESTERDAY's run.json
        try:
            j.detail = (_finish_shipped(j.ctx, finalize) if shipped
                        else finalize(j.ctx) or "(no output.mkv)")
            j.status = "ok  "
        except Exception as e:                       # video-major catches an _export_output
            traceback.print_exc()                    # raise in its own except Exception —
            j.status, j.detail = "FAIL", f"export: {type(e).__name__}: {e}"

    return _summarize([(j.vid, j.status, j.detail) for j in jobs], [], halted, cfg,
                      order="stage-major", refused=refused, skipped=skipped)


def _summarize(results: list[tuple[str, str, str]], not_run: list[str], halted: str | None,
               cfg: Config, *, order: str,
               refused: frozenset[str] | set[str] = frozenset(),
               skipped: frozenset[str] | set[str] = frozenset()) -> int:
    """Batch summary + run.json sweep + exit code. Shared by both orders.

    `refused` names the videos whose FAIL is a refused forced transcript pass. They count as
    failed and keep the exit code at 1, but the retry advice is printed only when some other
    video failed: the same command would refuse them again.

    `skipped` names the videos skipped as already shipped. They are ok in the summary and absent
    from the sweep below: the run.json of such a video is the record of the run that built it,
    and its stage walls, its audio and its needs_triage are not this run's work."""
    print("\n── batch summary " + "─" * 30)
    for vid, status, detail in results:
        print(f"[{status}] {vid}  {detail}")
    for url in not_run:
        print(f"[    ] {video_id(url)}  not run")
    fails = sum(1 for _, s, _ in results if s == "FAIL")
    oks = sum(1 for _, s, _ in results if s == "ok  ")
    held = sum(1 for _, s, _ in results if s == "hold")
    # "unfinished", not "not run": under stage-major a video that never finished was still
    # partly processed — it is "stopped at stage N", not "untouched". A held video counts here
    # too: nothing failed, and nothing was dubbed.
    print(f"{oks} ok, {fails} failed, {len(results) - oks - fails + len(not_run)} unfinished")
    if halted:
        print(f"[stop] STOP file honored — halted {halted}; re-run the same command to resume")
    if any(s == "FAIL" and vid not in refused for vid, s, _ in results):
        print("re-run the same command to retry failed videos (completed stages fast-skip)")
    if held:
        print(f"{held} held by translate.pending: {_HOLD_HINT}")

    # batch sweep: roll up each video's run.json (the driver wrote it). A missing/None
    # run.json (a video that failed before the rollup, or an --only download batch) is
    # skipped, never a crash — the summary above is the authoritative status; this is
    # triage sugar on top. The order is stamped because per-video RTF is NOT comparable
    # across orders: under stage-major each model's load time lands on whichever video went
    # first in that stage.
    runs = []
    for vid, _status, _detail in results:
        if vid in skipped:
            continue
        r = _load_json(cfg.work_root / vid / "run.json")
        if r is not None:
            runs.append(r)
    if runs:
        # The shared layer owns this math (it used to be duplicated here, verbatim); the sweep and
        # the text digest print ONE set of numbers by construction. "pipeline work" and
        # the H/M form for the same reason they changed there: raw seconds are unreadable, and the
        # figure is per-video stage walls without translate and with mux as clock time, never
        # the batch's elapsed time.
        tot = queueview.batch_totals(runs)
        triage = [r.get("video_id") for r in runs if r.get("needs_triage")]
        print(f"\n── batch sweep ({order}) " + "─" * 20)
        print(f"{len(runs)} run(s) · pipeline work {tot['wall_dur']} ({tot['total_wall']}s "
              f"of stage walls, translate excluded, mux as clock time) · "
              f"throughput {tot['throughput']}")
        if tot["stages"]:
            print("stages: " + " · ".join(
                f"{name} {queueview.format_dur(sec)} {pct}%" for name, sec, pct in tot["stages"]))
        print(f"needs triage ({len(triage)}): {', '.join(triage) if triage else 'none'}")
        no_speech = queueview.no_speech_line(runs)
        if no_speech:
            print(no_speech)
        subs_only = queueview.subs_only_line(runs)
        if subs_only:
            print(subs_only)
    # A held video outranks a stop for the reason a FAIL does: 3 means "nothing needs eyes, resume
    # later", and a re-run alone does not move a held video.
    return 1 if fails or held else (3 if halted else 0)


def _load_json(path: Path):
    """Tolerant JSON read: None on missing/torn. Shared by the batch sweep (run.json) and
    _transcript_status (sentences.json) — same "an unreadable optional
    artifact degrades, never crashes" contract runreport and both scripts/ reporters use."""
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


if __name__ == "__main__":
    main()
