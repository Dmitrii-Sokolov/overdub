"""Drain a route-B queue video by video WHILE the Sonnet wave is still running.

THE PROBLEM. The wave is a full barrier today: the orchestrator fans out every translator at
once, waits for all of them, builds every translation.json, and only then resumes the pipeline.
So the whole post-translate tail — synthesize, assemble, separate, mux — starts after the LAST
agent finishes, even though the FIRST video's translation was ready minutes earlier. Measured on
the 2026-08-06 baseline: a 787.9 s wave followed by a 1145.6 s tail, with the machine idle for
most of the wave.

WHAT THIS DOES. Watches for each video's `translation.draft.json` to be FINISHED — covering every
sentence, with the agent's `translate.done` marker not older than it — and the moment one is,
builds that video's translation.json and runs its pipeline to MKV — while the other agents
are still writing. Videos are drained ONE AT A TIME on purpose: the tail contains `separate`
(htdemucs, the one GPU stage left in it), and serializing here is what keeps this from needing a
GPU queue of its own. The exception is mux, the last stage: it uses no GPU, so each video's mux
is started in the background (config `mux_concurrency` at once, bounded by RAM) and the next
video's tail starts beside it.

WHY A WATCHER AND NOT A PIPELINE CHANGE. Nothing in the pipeline can do this. The drafts are
written by sub-agents the orchestrator dispatches, so the only thing that knows a video is ready
is the filesystem. And nothing NEW is needed downstream: `TranslateStage.done()` is
"translation.json exists", so a plain per-video `-m overdub <url>` fast-skips download, transcribe
and translate and runs exactly the tail. This script is therefore a scheduler and not a stage — it
owns no artifact, enforces no contract, and every file it produces is produced by the same code
the ordinary resume would have run.

A VIDEO WHOSE DUB ALREADY SHIPPED gets no tail and no mux while its translation is unchanged.
That is not the fast-skip above: the mux that shipped it deleted its sources and its synthesis,
so the tail's stage gates would fetch the video again and rebuild the dub. The drain asks
`mux.shipped_unchanged` instead — after the build, which rewrites translation.json whether or not
the text moved — and a video whose text is still the one its dub was built from is counted
drained and prints exactly one line, `[skip] <id>`. The drain puts no export back into the output
folder, so it prints no `[out ]` line either; that is the planned run's (`-m overdub`), which
prints `[skip] <id>` and then its `[out ]` lines when it puts the export back into `out/`. A
video whose tail does run prints `[drain] <id> built — running its tail`, after the build and
the STOP check: a failed build or a STOP before the tail prints no such line.

WHAT IT DELIBERATELY DOES NOT DO. It never decides that a video is finished with, never writes a
completion artifact, and never shortens the queue (queue-contract §3). A video whose agent failed
simply never gets a usable draft, is reported as `pending` at the deadline, and is left to the
orchestrator: its `translate.pending` still stands, so the step-3 resume holds it until a build
goes through. That is also what happens to a video on the CHUNKED path, whose draft is derived
rather than written by one agent (§5) and whose build the orchestrator still owns.

WHEN IT EXITS. When every video is drained or failed, or on one of two deadlines. `--idle-timeout`
is the ordinary one: that long with no video becoming ready and nothing running — a tail or a
background mux in progress is not idle time. `--timeout` is the upper bound on the whole run,
counted from the start. Neither ends the loop by itself: a deadline that fires gets one more sweep
over the queue, and the loop ends only on a sweep that started nothing — so a video that became
ready while the drain was inside another video's tail is drained, and `pending` in the summary
means "not ready when the drain stopped watching", never "ready, but looked at too early". A
pending video whose `translate.pending` still stands is listed with that mark as the reason: the
resume holds such a video too, so it is not one the resume will pick up.

Run it in the background right after the Workflow call, from the repo root:

    .venv-asr\\Scripts\\python.exe -X utf8 scripts\\drain.py --queue queue.txt
    .venv-asr\\Scripts\\python.exe -X utf8 scripts\\drain.py --url <URL>

`--url` drains that one video and reads no queue file.

`--subs-only` drains every video into a container with the original audio and both subtitle
tracks and no dub: the build as above, then the video's whole `-m overdub <url> --subs-only` run
in the background in place of the mux, and no tail. Without it the children would build the dub.
The shipped skip is not asked in this mode: `--subs-only` is not a planned run, and its child
refuses an export that carries a dub.

It REPLACES the separate sweep and the per-video build loop in the route-B runbook: draining a
video runs both, in the right order, so the two cannot race on that video's timings.json.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import subprocess
import sys
import tempfile
import time
from pathlib import Path

# scripts/ is sys.path[0] when run as a file -- put the repo root first so `import overdub` resolves
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from overdub import host                                 # noqa: E402
from overdub.cli import _read_queue                      # noqa: E402
from overdub.config import Config                        # noqa: E402
from overdub.pipeline import STOP_NAME, Context          # noqa: E402
from overdub.stages import all_stages                    # noqa: E402
from overdub.stages import mux as mux_stage             # noqa: E402
from overdub.stages import separate as separate_stage   # noqa: E402
from overdub.workdir import WorkDir, unsettled, video_id  # noqa: E402

_POLL_S = 5.0
_IDLE_TIMEOUT_S = 3 * 3600.0       # longer than a whole chunked wave: its chains ran 7296 s (2026-10-31)
_TIMEOUT_S = 8 * 3600.0            # the bound that wave's drain was given by hand
_ROOT = Path(__file__).resolve().parent.parent
_STOP_EXIT = 3                     # `-m overdub`'s exit code when it honored a STOP: halted, not failed


def draft_ready(work: WorkDir) -> bool:
    """Has the agent FINISHED the draft, and does it cover every sentence in the transcript?

    The agent's `translate.done` marker comes first: a draft that covers every id can still be
    rewritten (the agent reads it back and fixes it), and building from it then ships text the
    agent has already replaced. No marker, or one older than the draft, is "not yet".

    COVERAGE, not parseability, is the other half, and the difference is not academic — it
    cost two videos on the first real run (2026-08-07). A sub-agent builds the draft in batches
    and REWRITES the whole file each time, so every intermediate state is perfectly valid JSON
    holding a prefix of the records. A parse-only check waves those through, the build then exits
    on the missing ids, and the video is reported failed while its agent was still working.

    Reading it as "not yet" costs one more poll. Reading it as ready costs the video: nothing
    re-queues it, because from the drain's side a build failure is a real failure.

    A draft that never completes (the INCOMPLETE case the route-B skill documents) simply stays
    unready until the deadline and is reported `pending`, which is the honest answer — nothing
    was built from it, and its translator has to be run again.
    """
    path = work.root / "translation.draft.json"
    if unsettled(path, work.translate_done) is not None:
        return False
    try:
        draft = json.loads(path.read_text(encoding="utf-8"))
        sents = json.loads(work.sentences.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    if not isinstance(draft, list) or not isinstance(sents, list) or not sents:
        return False
    want = {s.get("id") for s in sents if isinstance(s, dict)}
    got = {r.get("id") for r in draft if isinstance(r, dict)}
    return want <= got


def already_built(work: WorkDir) -> bool:
    """translation.json exists and is not older than the transcript it must describe."""
    t = work.translation
    if not t.exists():
        return False
    if not work.sentences.exists():
        return True
    return t.stat().st_mtime >= work.sentences.stat().st_mtime


def translation_stands(work: WorkDir) -> bool:
    """Is there a current translation.json the tail may run on, even if it cannot be rebuilt?

    A FINISHED VIDEO: the translation is not older than its draft and nobody has announced a
    re-translate. Which markers the run that made it left behind does not matter — a workdir
    translated before the markers existed has none and is just as finished.

    What holds a finished-looking video back is the orchestrator's `translate.pending`. It is
    created before a translator is spawned over an existing translation, because from that moment
    until the new agent's first write nothing else on disk has changed: the old draft and the old
    translation are still a finished pair. The build removes the mark when it writes the new text.

    NO SPEECH: the transcript is empty and there is no draft. TranslateStage wrote the `[]`
    itself; no agent ran, none is coming, and waiting for one would hold the drain to its timeout.

    Everything else waits: a transcript WITH speech whose translation has no draft, and a draft
    newer than the translation — that one is draft_ready's to judge and the build's to take."""
    if not already_built(work) or work.translate_pending.exists():
        return False
    try:
        built = work.translation.stat().st_mtime
        return (work.root / "translation.draft.json").stat().st_mtime <= built
    except OSError:                                       # no draft at all
        try:
            return json.loads(work.sentences.read_text(encoding="utf-8")) == []
        except (OSError, ValueError):
            return False                                  # absent is not "no speech"


def tail_ram_need(url: str, work: WorkDir, cfg: Config) -> int:
    """RAM this video's tail must find free beside the running muxes: its separate's peak, or 0
    when the separate stage will skip the video (no bed wanted, or the bed already on disk). The
    stage's own done() decides, so the drain never waits for RAM a skipped separate won't use."""
    if separate_stage.SeparateStage().done(Context(url=url, cfg=cfg, work=work)):
        return 0
    return separate_stage.ram_need(work, cfg)


def _run(argv: list[str]) -> tuple[int, str]:
    """Run a child from the repo root, capturing everything. Never raises."""
    try:
        r = subprocess.run(argv, cwd=str(_ROOT), capture_output=True, text=True,
                           encoding="utf-8", errors="replace")
        return r.returncode, (r.stdout or "") + (r.stderr or "")
    except Exception as e:                                # noqa: BLE001 — a scheduler never dies
        return 1, f"{type(e).__name__}: {e}"


def _last_line(out: str) -> str:
    return (out.strip().splitlines()[-1:] or ["(no output)"])[0]


def drain_one(url: str, work: WorkDir, tail_stages: list[str],
              config: Path, *, subs_only: bool = False) -> tuple[bool | None, str]:
    """Build this video's translation, then run its pipeline up to (not including) mux.

    The build runs whenever it can: it re-derives `text_tts` with the normalizer and dictionary as
    they are NOW, so a finished video drained again after either changed is synthesized from the
    current reading, not from the one frozen into its old translation.json. It is skipped only
    where it would be refused although the translation stands (translation_stands): a draft with
    no fresh `translate.done` — joined from chunks, or written before the markers existed — and
    the `[]` of a video with no speech, which has no draft at all. In every other state the build
    is asked, and it either builds the draft or refuses loudly — the tail never runs on a
    translation its draft outranks.

    mux is split off because it is the one tail stage that needs nothing the NEXT video wants: no
    GPU, no model, only cores and RAM. Run inline it held the next video's synthesize and separate
    back for its whole encode; started in the background (MuxPool) it overlaps them.

    Both children get the drain's own `config` (absolute: they run from the repo root), or they
    would read the root overdub.toml and work in its work_root instead of the one being watched.

    `ok` is None when a STOP halted the video: neither drained nor failed, the resume owes it.

    `subs_only`: the build and nothing after it. The video's whole --subs-only run is the one
    background child (MuxPool with subs_only), because the flag cannot ride on an --only list
    and that run has no GPU stage to serialize. Nor is the shipped skip asked: --subs-only is
    not a planned run, and over a shipped dub its child refuses loudly instead."""
    py = sys.executable
    buildable = unsettled(work.root / "translation.draft.json", work.translate_done) is None
    if buildable or not translation_stands(work):
        code, out = _run([py, "-X", "utf8", str(_ROOT / "scripts" / "build_translation.py"),
                          str(work.root), "--config", str(config)])
        if code != 0:
            return False, f"build failed: {_last_line(out)}"
    if subs_only:
        return True, "built"
    # AFTER the build, which rewrites translation.json every time: what decides is whether the
    # text it wrote is still the text the shipped dub speaks. The tail child cannot decide it —
    # it runs with --only, and --only keeps the stage gates, which on a workdir cleaned after mux
    # fetch the source again and rebuild the dub.
    shipped = mux_stage.shipped_unchanged(work)
    if shipped:
        return True, shipped
    # the tail child removes a STOP it finds at startup as stale, so one written during the build
    # has to be seen here (work.root is <work_root>/<id>)
    if (work.root.parent / STOP_NAME).exists():
        return None, "STOP present — tail not started"
    # printed here and not before the build: only now is it known that the tail runs at all
    print(f"[drain] {video_id(url)} built — running its tail")
    code, out = _run([py, "-X", "utf8", "-m", "overdub", url, "--config", str(config),
                      "--only", *tail_stages])
    if code == _STOP_EXIT:
        return None, f"tail halted by STOP: {_last_line(out)}"
    if code != 0:
        return False, f"pipeline exit {code}: {_last_line(out)}"
    return True, "tail done"


class MuxPool:
    """Background `-m overdub <url> --only mux` children, at most `width` at once, admitted by
    `admits` — host.ram_admission's rule, the one the stage-major mux sweep uses too. Each child
    reads `config` when one is given, as the drain's tail children do. With `subs_only` each
    child is `-m overdub <url> --subs-only` instead: the video's whole subtitle-only run."""

    def __init__(self, width: int, admits, config: Path | None = None, *,
                 subs_only: bool = False):
        self.width, self.admits, self.config = max(1, width), admits, config
        self.subs_only = subs_only
        self.running: dict[str, tuple[subprocess.Popen, object, int]] = {}

    def fits(self, need: int) -> bool:
        """May one more mux needing `need` bytes start now?"""
        if not self.running:
            return True
        if len(self.running) >= self.width:
            return False
        return self.fits_beside(need)

    def fits_beside(self, need: int) -> bool:
        """Do `need` bytes of other work fit beside the running muxes? Always true with none."""
        return self.admits([n for _p, _f, n in self.running.values()], need)

    def start(self, url: str, need: int) -> None:
        log = tempfile.TemporaryFile(mode="w+", encoding="utf-8", errors="replace")
        # unbuffered, so the child's stdout and stderr land in the log in the order they were
        # written and the last line of a failure is its exception, not a flushed progress line
        config = ["--config", str(self.config)] if self.config is not None else []
        mode = ["--subs-only"] if self.subs_only else ["--only", "mux"]
        proc = subprocess.Popen([sys.executable, "-X", "utf8", "-u", "-m", "overdub", url,
                                 *config, *mode],
                                cwd=str(_ROOT), stdout=log, stderr=subprocess.STDOUT)
        self.running[url] = (proc, log, need)

    def reap(self, block: bool = False) -> list[tuple[str, bool | None, str]]:
        """(url, ok, detail) for every child that has exited; with block, waits for at least one.
        `ok` is None for a child that honored a STOP instead of muxing."""
        while True:
            out = []
            for url, (proc, log, _n) in list(self.running.items()):
                if proc.poll() is None:
                    continue
                del self.running[url]
                log.seek(0)
                text = log.read()
                log.close()
                code = proc.returncode
                out.append((url, None if code == _STOP_EXIT else code == 0,
                            "drained" if code == 0 else f"mux exit {code}: {_last_line(text)}"))
            if out or not block or not self.running:
                return out
            time.sleep(1.0)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="drain", description=__doc__.split("\n", 1)[0])
    source = p.add_mutually_exclusive_group(required=True)
    source.add_argument("--queue", type=Path, help="queue file, one URL per line")
    source.add_argument("--url", help="drain this one video; no queue file is read")
    p.add_argument("--config", type=Path, default=Path("overdub.toml"))
    p.add_argument("--idle-timeout", type=float, default=_IDLE_TIMEOUT_S,
                   help="exit after this many seconds in which no video became ready and nothing "
                        "ran (default: %(default).0f)")
    p.add_argument("--timeout", type=float, default=_TIMEOUT_S,
                   help="upper bound on the whole run, in seconds from the start: past it the "
                        "drain stops waiting, drains what is ready and exits "
                        "(default: %(default).0f)")
    p.add_argument("--poll", type=float, default=_POLL_S)
    p.add_argument("--subs-only", action="store_true",
                   help="drain every video as `-m overdub <url> --subs-only`: the build, then a "
                        "background run that ships the original audio with both subtitle tracks "
                        "and no dub — no synthesize, separate or verify")
    return p.parse_args(argv)


def watched_urls(args: argparse.Namespace) -> list[str]:
    """The videos this run watches: the one `--url` names, or the queue file's.

    The queue goes through the batch's own reader, so the drain sees the queue the CLI does: a BOM
    stripped, and two spellings of one video read as ONE — they share a workdir, where two
    background muxes would overwrite each other's intermediate files."""
    if args.url is not None:
        return [args.url]
    return _read_queue(args.queue)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)

    # Line-buffer stdout. This runs in the BACKGROUND beside a wave, so its output is always
    # redirected, and Python block-buffers a redirected stream: on the first real run the log
    # stayed empty for 20 minutes while the drain was working normally. For a scheduler nobody
    # watches interactively, the log is the only evidence it is alive.
    with contextlib.suppress(Exception):                  # not worth failing a run over
        sys.stdout.reconfigure(line_buffering=True)

    cfg = Config.load(args.config) if args.config.exists() else Config()
    config = args.config.resolve()                        # what every child is told to read
    urls = watched_urls(args)
    if not urls:
        print("[FAIL] queue is empty", file=sys.stderr)
        return 2
    works = {u: WorkDir.for_url(u, cfg.work_root) for u in urls}
    done: dict[str, str] = {}
    failed: dict[str, str] = {}
    tail_stages = [st.name for st in all_stages(cfg) if st.name != "mux"]
    muxes = MuxPool(int(getattr(cfg, "mux_concurrency", 1) or 1), host.ram_admission(), config,
                    subs_only=args.subs_only)

    halted: list[str] = []                                # a child that honored a STOP, if any

    def settle_muxes(block: bool = False) -> None:
        for u, ok, detail in muxes.reap(block):
            if ok is None:
                halted.append(u)
                print(f"[stop] {video_id(u)}  {detail}")
                continue
            (done if ok else failed)[u] = detail
            print(f"[{'ok  ' if ok else 'FAIL'}] {video_id(u)}  {detail}")

    def stopping() -> bool:
        """Has a STOP been made? The file is observed, NOT consumed: the pipeline's own checkpoint
        is what reports a halt per video. Every child this loop starts removes a STOP it finds at
        startup as stale, so this is asked after each wait and right before each launch — asked
        only at the top of the loop, a STOP written during a wait was deleted by the next child."""
        return bool(halted) or (cfg.work_root / STOP_NAME).exists()

    print(f"[drain] watching {len(urls)} video(s), poll {args.poll:.0f}s, "
          f"up to {muxes.width} mux(es) in the background")
    print(f"[drain] idle timeout {args.idle_timeout:.0f}s: the drain exits once that long has "
          "passed with no video becoming ready and nothing running")
    print(f"[drain] timeout {args.timeout:.0f}s: upper bound on the whole run, counted from the "
          "start — past it the drain stops waiting, drains what is ready and exits")
    start = last_active = time.monotonic()
    fired = ""                                            # the deadline now on its last pass
    while len(done) + len(failed) < len(urls):
        settle_muxes()
        if stopping():
            break
        progressed = False
        for u in urls:
            if u in done or u in failed or u in muxes.running:
                continue
            w = works[u]
            # a current translation is NOT ready while a re-translate is announced or its draft is
            # missing or newer: draining now would dub the text that is being replaced
            if not (translation_stands(w) or draft_ready(w)):
                continue
            vid = video_id(u)
            # the tail runs BESIDE the background muxes, and its separate is the biggest single
            # allocation in the pipeline: a long previous mux plus this separate can exceed RAM,
            # which on Windows pages instead of failing — a slow night with no error in it
            # a --subs-only drain runs no tail: no separate, nothing to wait for
            tail_need = 0 if args.subs_only else tail_ram_need(u, w, cfg)
            while not muxes.fits_beside(tail_need):
                settle_muxes(block=True)
            if stopping():
                break
            ok, detail = drain_one(u, w, tail_stages, config, subs_only=args.subs_only)
            if ok is None:
                halted.append(u)
                print(f"[stop] {vid}  {detail}")
                break
            if not ok:
                failed[u] = detail
                print(f"[FAIL] {vid}  {detail}")
            elif not args.subs_only and mux_stage.shipped_unchanged(w):
                # drain_one ran no tail for it, and there is no mux to start either: the dub in
                # output.mkv is the dub of this translation. Counted as drained.
                done[u] = detail
                print(f"[skip] {vid}  {detail}")
            else:
                # a dub-less mux holds none of the audio arrays ram_need counts
                need = 0 if args.subs_only else mux_stage.ram_need(w)
                while not muxes.fits(need):
                    settle_muxes(block=True)
                if stopping():
                    break
                muxes.start(u, need)
                what = "subs-only run" if args.subs_only else "tail done — mux"
                print(f"[drain] {vid} {what} started in the background "
                      f"({len(muxes.running)} running)")
            progressed = True
        if stopping():
            break
        if len(done) + len(failed) + len(muxes.running) >= len(urls):
            if not muxes.running:
                break
            settle_muxes(block=True)
            continue
        # A tail blocks for minutes, and a video early in the queue becomes ready while the sweep is
        # inside a later one. So a sweep that started something is never the last: a deadline is
        # acted on only after one that found nothing ready.
        now = time.monotonic()
        if progressed or muxes.running:
            last_active = now
        if progressed:
            if fired == "idle":
                fired = ""                                # no longer idle: that clock restarts
            continue
        if fired:
            break                                         # the last pass found nothing ready
        if now - start > args.timeout:
            fired = "total"
            print(f"[drain] timeout — {args.timeout:.0f}s since the start, the upper bound on "
                  "the whole run; sweeping the queue until a sweep finds nothing ready")
            continue
        if now - last_active > args.idle_timeout:
            fired = "idle"
            print(f"[drain] idle timeout — nothing became ready for {args.idle_timeout:.0f}s; "
                  "sweeping the queue until a sweep finds nothing ready")
            continue
        time.sleep(args.poll)

    stopped = stopping()
    if (cfg.work_root / STOP_NAME).exists():
        print("[drain] STOP present — leaving it for the pipeline, starting nothing new; "
              "running muxes finish")
    elif halted:
        print("[drain] a child honored the STOP — starting nothing new; running muxes finish")
    while muxes.running:                                  # a mux already started is finished, never
        settle_muxes(block=True)                          # abandoned: its tail is paid for
    pending = [u for u in urls if u not in done and u not in failed]
    print(f"\n[drain] {len(done)} drained, {len(failed)} failed, {len(pending)} pending")
    for u in pending:
        mark = works[u].translate_pending
        if mark.exists():
            # Named ahead of the other two reasons because it outlives them: the resume holds this
            # video as well, so "the resume still owes it" would send the operator to a command
            # that will not move it. The three causes look the same from here, hence all three.
            print(f"[    ] {video_id(u)}  {mark.name} stands — no finished draft replaced it "
                  "while the drain was watching (its translator is still writing, died, or the "
                  "re-translate was called off); the step-3 resume holds this video until a "
                  "build removes the mark or the operator deletes it")
            continue
        why = "not drained before the STOP" if stopped or halted else "no usable draft"
        print(f"[    ] {video_id(u)}  {why} — the step-3 resume still owes it")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
