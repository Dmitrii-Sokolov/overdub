"""Unit tests for the batch traversal orders — stage-major (default) and --video-major.

Run: .venv-asr/Scripts/python.exe tests/test_batch_order.py   (or via pytest)
Filesystem only — no GPU, no engine, no worker, no network. The stages are fakes injected
into the driver, so what is under test is the RUNNER: traversal order, the cross-stage
status machine, STOP's consume-on-honor semantics, the finish sweep, session lifetime and
the engine cache key — never a real stage.

Guards the hazards the stage-major restructure introduces (DECISIONS 2026-07-19): a failure
at one stage must drop exactly one video and not cascade; a consumed STOP must halt the
WHOLE batch (continuing would leave the stop un-honored for the other 11 videos); the
finish sweep must roll up failed videos too, or the batch sweep serves yesterday's run.json
as if it were tonight's.
"""

from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from overdub import cli, runreport  # noqa: E402
from overdub.config import Config  # noqa: E402
from overdub.pipeline import STOP_NAME, StopRequested, check_stop  # noqa: E402

VIDS = [f"vid0000000{i}" for i in (1, 2, 3)]     # exactly 11 chars, or video_id() falls
URLS = [f"https://youtu.be/{v}" for v in VIDS]   # through to its url-hash branch


class FakeStage:
    """Full Stage protocol: name / done(ctx) / run(ctx). Appends (stage, video) to a shared
    trace — the traversal order IS the thing under test, so it is observable, not inferred.
    `stop_after` drops a STOP file after that video's run, the only way to land a stop on a
    chosen (stage, video) pair without racing a real operator."""

    def __init__(self, name, trace, *, fail_on=(), done_on=(), stop_after=(), probe=None):
        self.name, self._trace = name, trace
        self._fail, self._done, self._stop = set(fail_on), set(done_on), set(stop_after)
        self._probe = probe

    def done(self, ctx) -> bool:
        self._trace.append(("done?", self.name, ctx.work.root.name))
        return ctx.work.root.name in self._done

    def run(self, ctx) -> None:
        self._trace.append((self.name, ctx.work.root.name))
        if self._probe is not None:                    # session lifetime observation point
            ctx.session.get(("probe", self.name), self._probe)
        if ctx.work.root.name in self._stop:
            (ctx.cfg.work_root / STOP_NAME).write_text("", encoding="utf-8")
        if ctx.work.root.name in self._fail:
            raise RuntimeError(f"boom in {self.name}")


class _Closable:
    """Session entry that records its own release — session.clear() must call close()."""

    def __init__(self, closed: list) -> None:
        self._closed = closed

    def close(self) -> None:
        self._closed.append(True)


def _cfg(tmp: Path) -> Config:
    cfg = Config()
    cfg.work_root = tmp / "work"
    cfg.output_dir = tmp / "out"
    cfg.work_root.mkdir(parents=True, exist_ok=True)
    return cfg


def _runs(trace) -> list:
    """Only the run() entries — done() probes are asserted separately."""
    return [t for t in trace if len(t) == 2]


def _drive(tmp, stages, *, urls=None, force=False, only=None, finalize=None):
    """Run the stage-major driver with stdout/stderr captured (the fakes raise on purpose,
    so a real traceback would otherwise spray the test log). Returns (exit_code, output)."""
    cfg = _cfg(tmp)
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
        code = cli._run_batch_stage_major(
            urls if urls is not None else URLS, cfg, force=force, only=only,
            stages=stages, finalize=finalize if finalize is not None else (lambda ctx: "out.mkv"))
    return code, buf.getvalue()


# --- traversal order ---------------------------------------------------------------

def test_stage_major_is_stage_outer_video_inner() -> None:
    trace: list = []
    stages = [FakeStage(n, trace) for n in ("s1", "s2", "s3")]
    with tempfile.TemporaryDirectory() as d:
        code, _ = _drive(Path(d), stages)
    assert code == 0
    assert _runs(trace) == [(s, v) for s in ("s1", "s2", "s3") for v in VIDS]


def test_video_major_flag_restores_old_order() -> None:
    trace: list = []
    stages = [FakeStage(n, trace) for n in ("s1", "s2", "s3")]
    real_all, real_export = cli.all_stages, cli._export_output
    cli.all_stages = lambda cfg: stages          # _run_one builds the stage list itself, so
    cli._export_output = lambda ctx: "out.mkv"   # the seam here is the module global
    try:
        with tempfile.TemporaryDirectory() as d:
            cfg = _cfg(Path(d))
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
                code = cli._run_batch_video_major(URLS, cfg, force=False, only=None)
    finally:
        cli.all_stages, cli._export_output = real_all, real_export
    assert code == 0
    assert _runs(trace) == [(s, v) for v in VIDS for s in ("s1", "s2", "s3")]


def test_single_video_run_is_unchanged() -> None:
    """No --batch: one video through every stage, i.e. what stage-major degenerates to."""
    trace: list = []
    stages = [FakeStage(n, trace) for n in ("s1", "s2", "s3")]
    real_all, real_export = cli.all_stages, cli._export_output
    cli.all_stages = lambda cfg: stages
    cli._export_output = lambda ctx: "out.mkv"
    try:
        with tempfile.TemporaryDirectory() as d:
            cfg = _cfg(Path(d))
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
                name = cli._run_one(URLS[0], cfg, force=False, only=None)
    finally:
        cli.all_stages, cli._export_output = real_all, real_export
    assert name == "out.mkv"
    assert _runs(trace) == [("s1", VIDS[0]), ("s2", VIDS[0]), ("s3", VIDS[0])]


# --- cross-stage status machine ----------------------------------------------------

def test_failure_excludes_only_that_video() -> None:
    trace: list = []
    stages = [FakeStage("s1", trace), FakeStage("s2", trace, fail_on={VIDS[1]}),
              FakeStage("s3", trace)]
    with tempfile.TemporaryDirectory() as d:
        code, out = _drive(Path(d), stages)
    assert code == 1
    # v2 entered s2 (and raised there); it must never appear in s3, and v1/v3 are untouched
    assert ("s3", VIDS[1]) not in trace
    assert ("s3", VIDS[0]) in trace and ("s3", VIDS[2]) in trace
    assert f"[FAIL] {VIDS[1]}" in out


def test_first_failure_wins_and_survives_to_summary() -> None:
    trace: list = []
    stages = [FakeStage("s1", trace, fail_on={VIDS[1]}),
              FakeStage("s2", trace, fail_on={VIDS[1]}), FakeStage("s3", trace)]
    with tempfile.TemporaryDirectory() as d:
        code, out = _drive(Path(d), stages)
    assert code == 1
    line = next(ln for ln in out.splitlines() if ln.startswith(f"[FAIL] {VIDS[1]}"))
    assert "s1: RuntimeError: boom in s1" in line   # the FIRST error, not a cascade
    assert "s2" not in line


def test_all_videos_failing_does_not_abort_the_batch() -> None:
    trace: list = []
    stages = [FakeStage("s1", trace, fail_on=set(VIDS)), FakeStage("s2", trace)]
    with tempfile.TemporaryDirectory() as d:
        code, out = _drive(Path(d), stages)
    assert code == 1
    assert _runs(trace) == [("s1", v) for v in VIDS]      # nobody reaches s2
    assert "0 ok, 3 failed" in out                        # the summary still prints


def test_only_filters_stages_not_videos() -> None:
    trace: list = []
    stages = [FakeStage(n, trace) for n in ("s1", "s2", "s3")]
    with tempfile.TemporaryDirectory() as d:
        code, out = _drive(Path(d), stages, only={"s2"})
    assert code == 0
    assert _runs(trace) == [("s2", v) for v in VIDS]
    for v in VIDS:                                       # every video still reported
        assert f"[ok  ] {v}" in out


def test_force_bypasses_done_for_every_pair() -> None:
    trace: list = []
    stages = [FakeStage(n, trace, done_on=set(VIDS)) for n in ("s1", "s2")]
    with tempfile.TemporaryDirectory() as d:
        code, _ = _drive(Path(d), stages, force=True)
    assert code == 0
    assert _runs(trace) == [(s, v) for s in ("s1", "s2") for v in VIDS]
    assert not [t for t in trace if len(t) == 3]         # done() never consulted under --force


# --- download prefetch ---------------------------------------------------------------

class _FetchStage:
    """A download-shaped fake: done() flips to True once it has run for that video.

    FakeStage's done() never flips, which is exactly what makes it the wrong tool here — the
    prefetch's whole premise is that the sweep then finds the artifact and skips, so a fake that
    cannot express "the artifact now exists" would show the pre-pass as pure double work.
    `fail_once` fails the first attempt only, which is how a transient fetch error looks.
    """

    name = "download"

    def __init__(self, trace, *, fail_once=(), stop_on=()):
        self._trace, self._done = trace, set()
        self._fail_once, self._stop = set(fail_once), set(stop_on)

    def done(self, ctx) -> bool:
        return ctx.work.root.name in self._done

    def run(self, ctx) -> None:
        vid = ctx.work.root.name
        self._trace.append((self.name, vid))
        if vid in self._stop:
            (ctx.cfg.work_root / STOP_NAME).write_text("", encoding="utf-8")
        if vid in self._fail_once:
            self._fail_once.discard(vid)
            raise RuntimeError(f"transient fetch failure on {vid}")
        self._done.add(vid)


def test_prefetch_fetches_every_video_before_the_sweep_reaches_transcribe() -> None:
    trace: list = []
    stages = [_FetchStage(trace), FakeStage("transcribe", trace)]
    with tempfile.TemporaryDirectory() as d:
        code, out = _drive(Path(d), stages)
    assert code == 0
    runs = _runs(trace)
    # the three fetches land first (pool order is not deterministic, so compare as a set), and
    # the sweep's own download pass adds nothing — done() is True by then
    assert {v for s, v in runs[:3]} == set(VIDS)
    assert all(s == "download" for s, _ in runs[:3])
    assert runs[3:] == [("transcribe", v) for v in VIDS]
    assert "prefetch:" in out


def test_force_turns_the_prefetch_off_so_nothing_is_fetched_twice() -> None:
    # --force makes run_pipeline skip done() entirely, so a pre-pass would fetch every video and
    # the sweep would fetch it again. The guard is the whole reason --force opts out.
    trace: list = []
    stages = [_FetchStage(trace), FakeStage("transcribe", trace)]
    with tempfile.TemporaryDirectory() as d:
        code, out = _drive(Path(d), stages, force=True)
    assert code == 0
    assert _runs(trace) == [("download", v) for v in VIDS] + [("transcribe", v) for v in VIDS]
    assert "prefetch:" not in out


def test_a_prefetch_failure_costs_a_retry_and_never_the_video() -> None:
    # The pre-pass is best-effort and the sweep is the authority: a video it drops still has
    # done() == False, so the sweep fetches it sequentially and reports it normally.
    trace: list = []
    stages = [_FetchStage(trace, fail_once=VIDS[1:2]), FakeStage("transcribe", trace)]
    with tempfile.TemporaryDirectory() as d:
        code, out = _drive(Path(d), stages)
    assert code == 0                                     # the video survived
    assert ("download", VIDS[1]) in _runs(trace)[3:]     # ...refetched inside the sweep
    assert _runs(trace).count(("download", VIDS[1])) == 2
    assert ("transcribe", VIDS[1]) in _runs(trace)


def test_a_stop_during_prefetch_is_handed_back_to_the_sweep() -> None:
    # check_stop CONSUMES the file. The pre-pass reports nothing per video, so owning the halt
    # there would leave the sweep running against a stop the operator already made.
    trace: list = []
    stages = [_FetchStage(trace, stop_on=VIDS[0:1]), FakeStage("transcribe", trace)]
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        code, out = _drive(tmp, stages)
        stop_left = (tmp / "work" / STOP_NAME).exists()
    assert code == 3                                     # the sweep honored it
    assert not stop_left                                 # ...and consumed it there
    assert not [t for t in _runs(trace) if t[0] == "transcribe"]


# --- STOP --------------------------------------------------------------------------

def test_stop_halts_both_loops_and_is_consumed() -> None:
    trace: list = []
    stages = [FakeStage("s1", trace), FakeStage("s2", trace, stop_after={VIDS[0]}),
              FakeStage("s3", trace)]
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        code, out = _drive(tmp, stages)
        stop_left = (tmp / "work" / STOP_NAME).exists()
    assert code == 3
    assert ("s2", VIDS[0]) in trace                      # the writer itself completed
    assert ("s2", VIDS[1]) not in trace and ("s2", VIDS[2]) not in trace
    assert not [t for t in _runs(trace) if t[0] == "s3"]  # the OUTER loop broke too
    assert not stop_left                                 # consume-on-honor
    # the two untouched videos are through s1 and no further — the summary says how far each
    # one actually got, because that is what tells the operator what a resume still owes
    assert "stopped after 's1'" in out


def test_stop_on_the_last_stage_still_exports_the_finished_videos() -> None:
    """A stop cannot un-finish a video that is already through every stage.

    The naive "mark every still-running job as stopped" loses them: they are through mux, their
    output.mkv is on disk, and gating export on status=="run" would report six ready videos as
    "not reached" and ship none of them. False diagnosis, not cosmetics.
    """
    trace: list = []
    exported: list[str] = []
    # stop_after drops the file AFTER that video's run, so it is observed at the NEXT pair:
    # written after VIDS[0] finishes the last stage, honored on VIDS[1]. That leaves VIDS[0]
    # through every stage at the moment of the stop — the case that used to be lost.
    stages = [FakeStage("s1", trace), FakeStage("s2", trace, stop_after={VIDS[0]})]
    with tempfile.TemporaryDirectory() as d:
        code, out = _drive(Path(d), stages,
                           finalize=lambda ctx: exported.append(ctx.work.root.name) or "out.mkv")
    assert code == 3                                     # the run still halted
    assert exported == [VIDS[0]]                         # ...and still shipped what was ready
    assert "stopped after 's1'" in out                   # VIDS[2] never entered the last stage


def test_stale_stop_does_not_noop_the_run() -> None:
    """check_stop consumes the file at honor time, so a second checkpoint passes cleanly —
    the property cli.main's startup sweep relies on."""
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        (root / STOP_NAME).write_text("", encoding="utf-8")
        try:
            check_stop(root, "first")
            raise AssertionError("first check_stop must raise")
        except StopRequested:
            pass
        check_stop(root, "second")                       # must NOT raise


# --- concurrent mux sweep -----------------------------------------------------------

def test_the_mux_sweep_runs_every_video_concurrently_and_isolates_a_failure() -> None:
    trace: list = []
    stages = [FakeStage("s1", trace), FakeStage("mux", trace, fail_on={VIDS[1]})]
    with tempfile.TemporaryDirectory() as d:
        code, out = _drive(Path(d), stages)
    assert code == 1
    assert {v for s, v in _runs(trace) if s == "mux"} == set(VIDS)
    assert "up to 3 at a time" in out                    # min(mux_concurrency 4, 3 videos)
    assert f"[FAIL] {VIDS[1]}" in out and f"[ok  ] {VIDS[0]}" in out and f"[ok  ] {VIDS[2]}" in out


def test_mux_concurrency_one_keeps_the_serial_sweep() -> None:
    trace: list = []
    stages = [FakeStage("mux", trace)]
    with tempfile.TemporaryDirectory() as d:
        cfg = _cfg(Path(d))
        cfg.mux_concurrency = 1
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            cli._run_batch_stage_major(URLS, cfg, force=False, only=None, stages=stages,
                                       finalize=lambda ctx: "out.mkv")
    assert _runs(trace) == [("mux", v) for v in VIDS]   # queue order, one at a time
    assert "at a time" not in buf.getvalue()


def test_the_concurrent_sweep_admits_by_ram_in_queue_order() -> None:
    # budget fits one video at a time: the sweep must still run all three, never two at once
    import threading
    live, peak, lock = [0], [0], threading.Lock()

    class Probe(FakeStage):
        def run(self, ctx) -> None:
            with lock:
                live[0] += 1
                peak[0] = max(peak[0], live[0])
            import time
            time.sleep(0.05)
            with lock:
                live[0] -= 1
            super().run(ctx)

    from overdub import host
    from overdub.stages import mux
    real_ram, real_need = host.available_ram, mux.ram_need
    host.available_ram = lambda: host._RAM_HEADROOM + 10
    mux.ram_need = lambda work: 8
    trace: list = []
    try:
        with tempfile.TemporaryDirectory() as d:
            code, _ = _drive(Path(d), [Probe("mux", trace)])
    finally:
        host.available_ram, mux.ram_need = real_ram, real_need
    assert code == 0 and peak[0] == 1
    assert [v for _s, v in _runs(trace)] == VIDS


def test_unreadable_ram_runs_the_mux_sweep_one_at_a_time() -> None:
    # a host whose free RAM cannot be read runs as it did before the sweep was concurrent: serially
    import threading
    import time
    live, peak, lock = [0], [0], threading.Lock()

    class Probe(FakeStage):
        def run(self, ctx) -> None:
            with lock:
                live[0] += 1
                peak[0] = max(peak[0], live[0])
            time.sleep(0.05)
            with lock:
                live[0] -= 1
            super().run(ctx)

    from overdub import host
    real_ram = host.available_ram
    host.available_ram = lambda: None
    trace: list = []
    try:
        with tempfile.TemporaryDirectory() as d:
            code, out = _drive(Path(d), [Probe("mux", trace)])
    finally:
        host.available_ram = real_ram
    assert code == 0 and peak[0] == 1
    assert [v for _s, v in _runs(trace)] == VIDS
    assert "one at a time" in out


def _mux_sweep_of_two(stages) -> tuple[int, list[str]]:
    """Stage-major over VIDS with two mux slots. Returns (exit code, exported video ids)."""
    exported: list[str] = []
    with tempfile.TemporaryDirectory() as d:
        cfg = _cfg(Path(d))
        cfg.mux_concurrency = 2
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            code = cli._run_batch_stage_major(
                URLS, cfg, force=False, only=None, stages=stages,
                finalize=lambda ctx: exported.append(ctx.work.root.name) or "out.mkv")
    return code, exported


def test_a_stop_before_the_mux_sweep_starts_no_mux() -> None:
    # The STOP written after s1 is honored before the first mux starts, as in the serial sweep.
    # Left to the workers, the first of the two admitted together consumed it and the second ran.
    trace: list = []
    code, exported = _mux_sweep_of_two(
        [FakeStage("s1", trace, stop_after={VIDS[2]}), FakeStage("mux", trace)])
    assert code == 3
    assert [v for s, v in _runs(trace) if s == "mux"] == []
    assert exported == []


def test_a_stop_a_worker_honored_admits_nothing_even_when_a_sibling_finishes_first() -> None:
    # VIDS[0]'s mux writes STOP mid-run and finishes once someone consumed it. The admission
    # thread is shown VIDS[0]'s completion BEFORE the stopped one's, the order that opened a slot
    # for VIDS[2] when the stop was learned only from a collected future. Events, not polling the
    # file: on Windows a stat racing the unlink makes the unlink fail.
    import concurrent.futures as cf
    import threading

    from overdub import pipeline
    written, consumed = threading.Event(), threading.Event()

    class Mux(FakeStage):
        def run(self, ctx) -> None:
            super().run(ctx)
            if ctx.work.root.name == VIDS[0]:
                (ctx.cfg.work_root / STOP_NAME).write_text("", encoding="utf-8")
                written.set()
                assert consumed.wait(5)

    def finished_before_stopped(fs, return_when=None):
        fs = list(fs)
        real_wait(fs)
        first = {f for f in fs if f.result()[1] is None} or set(fs)
        return first, set(fs) - first

    def run_stage(j, st, **kw):
        if j.vid == VIDS[1]:                             # its checkpoint lands after the STOP
            assert written.wait(5)
        return real_run_stage(j, st, **kw)

    def observed_check_stop(root, where):
        try:
            real_check(root, where)
        except StopRequested:
            consumed.set()
            raise

    trace: list = []
    real_wait, real_run_stage, real_check = cf.wait, cli._run_stage, pipeline.check_stop
    cf.wait, cli._run_stage = finished_before_stopped, run_stage
    cli.check_stop = pipeline.check_stop = observed_check_stop
    try:
        code, exported = _mux_sweep_of_two([Mux("mux", trace)])
    finally:
        cf.wait, cli._run_stage = real_wait, real_run_stage
        cli.check_stop = pipeline.check_stop = real_check
    assert code == 3
    assert [v for s, v in _runs(trace) if s == "mux"] == [VIDS[0]]
    assert exported == [VIDS[0]]                         # finished beside the stop: it ships


# --- finish sweep -------------------------------------------------------------------

def test_finish_sweep_rolls_up_every_job_including_failed() -> None:
    """The regression this guards: a failed video that skips build_run_report leaves its
    PREVIOUS run.json on disk, and the batch sweep counts it as if it ran tonight."""
    seen: list = []
    real = runreport.build_run_report
    runreport.build_run_report = lambda work, cfg: seen.append(work.root.name)
    try:
        trace: list = []
        stages = [FakeStage("s1", trace, fail_on={VIDS[1]})]
        with tempfile.TemporaryDirectory() as d:
            _drive(Path(d), stages)
    finally:
        runreport.build_run_report = real
    assert seen == VIDS                                  # failed video included, in order


def test_export_runs_only_for_surviving_jobs() -> None:
    exported: list = []
    trace: list = []
    stages = [FakeStage("s1", trace, fail_on={VIDS[1]})]
    with tempfile.TemporaryDirectory() as d:
        code, _ = _drive(Path(d), stages,
                         finalize=lambda ctx: exported.append(ctx.work.root.name) or "out.mkv")
    assert code == 1
    assert exported == [VIDS[0], VIDS[2]]


# --- session lifetime + cache key ---------------------------------------------------

def test_session_is_cleared_between_stages() -> None:
    closed: list = []
    trace: list = []
    stages = [FakeStage(n, trace, probe=lambda: _Closable(closed)) for n in ("s1", "s2")]
    with tempfile.TemporaryDirectory() as d:
        _drive(Path(d), stages)
    # one object per stage SWEEP (get-or-create dedupes the three videos), released at the
    # end of that sweep — the invariant that keeps peak VRAM the MAX over models, not the sum
    assert len(closed) == len(stages)


def test_tts_cache_key_is_synth_key() -> None:
    from overdub import pipeline, tts

    silero = Config()
    silero.tts_engine = "silero"
    assert pipeline._tts_key(silero) == ("tts", tts.synth_key(silero))

    # the key must MOVE with any audio-affecting knob — that is synth_key's own INVARIANT,
    # and _tts_key inherits it by delegating rather than re-deriving.
    other = Config()
    other.tts_voice = "kseniya"
    assert pipeline._tts_key(silero) != pipeline._tts_key(other)


def test_synthesize_calls_begin_video_on_the_engine_it_got() -> None:
    """The test above proves begin_video() WORKS; this one proves synthesize CALLS it.

    Without this, deleting the call site leaves every test green while a reused engine hands
    the next video an inherited crash budget — the exact hazard the session introduced, and one
    that only shows up on a real batch whose previous video ended on 2 consecutive synth_errors.
    """
    import json
    import numpy as np
    import soundfile as sf
    from overdub.pipeline import Context
    from overdub.stages.synthesize import SynthesizeStage
    from overdub.workdir import WorkDir

    calls: list[str] = []

    class FakeEngine:
        sample_rate = 48000
        supports_seed = False                            # keeps whisper out of this test
        supports_target = False

        def begin_video(self) -> None:
            calls.append("begin_video")

        def synthesize(self, text, out_path, *, seed=None, **kw):
            sf.write(str(out_path), np.zeros(4800, dtype="float32"), self.sample_rate,
                     format="WAV", subtype="PCM_16")
            return 1.0

    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        (tmp / "segments").mkdir(parents=True)
        cfg = Config()
        cfg.tts_engine = "silero"                        # synth_key needs no assets on disk
        cfg.tts_sample_rate = FakeEngine.sample_rate
        work = WorkDir(root=tmp)
        work.translation.write_text(json.dumps(
            [{"id": 0, "start": 0.0, "end": 1.5, "src_en": "en", "text_ru": "привет",
              "text_tts": "привет", "status": "ok", "attempts": 1}],
            ensure_ascii=False), encoding="utf-8")
        ctx = Context(url="u", cfg=cfg, work=work)
        ctx.session.tts_engine = lambda _cfg: FakeEngine()   # the call site under test
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            SynthesizeStage().run(ctx)

    assert calls == ["begin_video"], f"synthesize did not call begin_video (got {calls})"


# --- a re-translate in flight holds the video ---------------------------------------
# translate.pending is set before a translator is spawned over a workdir that may already hold a
# complete translation.json and a complete dub. Every artifact check passes on those, so the mark
# is the only thing between a resume and a dub of the text that is being replaced.

_STAGES = ("download", "transcribe", "diarize", "translate", "synthesize", "verify", "assemble",
           "separate", "mux")
_UP_TO_THE_SEAM = ["download", "transcribe", "diarize"]


def _mark(tmp: Path, *vids: str) -> None:
    from overdub.workdir import WorkDir
    for vid in vids:
        WorkDir.for_url(f"https://youtu.be/{vid}", tmp / "work").translate_pending.touch()


def _stages_run_for(trace, vid: str) -> list[str]:
    """The stages that ran for `vid`, in order, each once: a fake download is never done, so the
    concurrent prefetch and the sweep both run it."""
    return list(dict.fromkeys(s for s, v in _runs(trace) if v == vid))


def _held_checks(trace, vid: str) -> list:
    """done() probes of the held stages for `vid` — a held video is not even asked."""
    from overdub.pipeline import HELD_BY_RETRANSLATE
    return [t for t in trace if t[0] == "done?" and t[1] in HELD_BY_RETRANSLATE and t[2] == vid]


def test_the_held_stages_are_the_seam_and_everything_after_it_but_separate() -> None:
    # A stage added after translate has to be placed on one side or the other; left out of the
    # set it would run on the old translation while its neighbours are held.
    from overdub.pipeline import HELD_BY_RETRANSLATE
    from overdub.stages import all_stages
    names = [st.name for st in all_stages(Config())]
    assert list(_STAGES) == names
    assert HELD_BY_RETRANSLATE == set(names[names.index("translate"):]) - {"separate"}


def test_a_resume_over_a_standing_retranslate_mark_holds_that_video_and_runs_the_rest() -> None:
    trace: list = []
    with tempfile.TemporaryDirectory() as d:
        _mark(Path(d), VIDS[1])
        code, out = _drive(Path(d), [FakeStage(n, trace) for n in _STAGES])
    # nothing from translate on, separate included: a held video is out of the batch
    assert _stages_run_for(trace, VIDS[1]) == _UP_TO_THE_SEAM
    assert _held_checks(trace, VIDS[1]) == []
    for other in (VIDS[0], VIDS[2]):
        assert _stages_run_for(trace, other) == list(_STAGES)
    assert f"[hold] {VIDS[1]}  translate.pending stands" in out
    assert "2 ok, 0 failed, 1 unfinished" in out
    assert "1 held by translate.pending" in out
    assert code == 1


def test_a_finished_dub_under_the_mark_is_held_too_and_never_reported_ok() -> None:
    # The case the mark exists for: every artifact of the previous translation is on disk, so each
    # stage would fast-skip and the video would be exported and counted as done.
    trace: list = []
    exported: list[str] = []
    with tempfile.TemporaryDirectory() as d:
        _mark(Path(d), VIDS[0])
        code, out = _drive(Path(d), [FakeStage(n, trace, done_on=VIDS) for n in _STAGES],
                           finalize=lambda ctx: exported.append(ctx.work.root.name) or "out.mkv")
    assert _runs(trace) == [] and exported == [VIDS[1], VIDS[2]]
    assert f"[hold] {VIDS[0]}  translate.pending stands" in out
    assert "2 ok, 0 failed, 1 unfinished" in out and code == 1


def test_force_does_not_override_the_mark() -> None:
    trace: list = []
    with tempfile.TemporaryDirectory() as d:
        _mark(Path(d), VIDS[0])
        code, _ = _drive(Path(d), [FakeStage(n, trace) for n in _STAGES], force=True)
    assert _stages_run_for(trace, VIDS[0]) == _UP_TO_THE_SEAM and code == 1


def test_the_mark_holds_no_stage_that_was_not_asked_for_and_never_separate() -> None:
    # Both sweeps run while the mark stands on every video being translated: the transcript pass
    # of a second batch, and the separate sweep that fills the GPU beside the translate wave.
    for only in ({"download", "transcribe", "diarize"}, {"separate"}):
        trace: list = []
        with tempfile.TemporaryDirectory() as d:
            _mark(Path(d), *VIDS)
            code, out = _drive(Path(d), [FakeStage(n, trace) for n in _STAGES], only=only)
        assert code == 0 and "3 ok, 0 failed, 0 unfinished" in out, only
        assert {s for s, _v in _runs(trace)} == only
    trace = []
    with tempfile.TemporaryDirectory() as d:                 # the cleaned-workdir rebuild
        _mark(Path(d), VIDS[2])
        code, out = _drive(Path(d), [FakeStage(n, trace) for n in _STAGES],
                           only={"synthesize", "verify", "assemble", "separate", "mux"})
    assert _stages_run_for(trace, VIDS[2]) == [] and code == 1
    assert "2 ok, 0 failed, 1 unfinished" in out


def test_the_concurrent_mux_sweep_holds_a_marked_video() -> None:
    trace: list = []
    exported: list[str] = []
    with tempfile.TemporaryDirectory() as d:
        cfg = _cfg(Path(d))
        cfg.mux_concurrency = 2
        _mark(Path(d), VIDS[1])
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            code = cli._run_batch_stage_major(
                URLS, cfg, force=False, only={"mux"}, stages=[FakeStage("mux", trace)],
                finalize=lambda ctx: exported.append(ctx.work.root.name) or "out.mkv")
    assert sorted(_stages_run_for(trace, v) for v in VIDS) == [[], ["mux"], ["mux"]]
    assert exported == [VIDS[0], VIDS[2]] and code == 1
    assert f"[hold] {VIDS[1]}  translate.pending stands" in buf.getvalue()


def test_a_held_video_outranks_a_stop_in_the_exit_code() -> None:
    # 3 tells a supervising script "nothing needs eyes, re-run to resume". A held video does not
    # move on a re-run, so a stop in the same batch must not hide it behind that code.
    trace: list = []
    stages = [FakeStage("translate", trace), FakeStage("synthesize", trace, stop_after={VIDS[1]}),
              FakeStage("verify", trace)]
    with tempfile.TemporaryDirectory() as d:
        _mark(Path(d), VIDS[0])
        code, out = _drive(Path(d), stages)
    assert code == 1 and "STOP file honored" in out and "0 ok, 0 failed, 3 unfinished" in out


def test_video_major_and_the_single_video_run_hold_a_marked_video_too() -> None:
    trace: list = []
    stages = [FakeStage(n, trace) for n in _STAGES]
    real_all, real_export = cli.all_stages, cli._export_output
    cli.all_stages = lambda cfg: stages
    cli._export_output = lambda ctx: "out.mkv"
    try:
        with tempfile.TemporaryDirectory() as d:
            cfg = _cfg(Path(d))
            _mark(Path(d), VIDS[1])
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
                code = cli._run_batch_video_major(URLS, cfg, force=False, only=None)
            out = buf.getvalue()
            assert _stages_run_for(trace, VIDS[1]) == _UP_TO_THE_SEAM
            assert _stages_run_for(trace, VIDS[2]) == list(_STAGES)      # the batch went on
            assert f"[hold] {VIDS[1]}  translate.pending stands" in out
            assert "2 ok, 0 failed, 1 unfinished" in out and code == 1

            toml = Path(d) / "overdub.toml"
            toml.write_text(f'work_root = "{cfg.work_root.as_posix()}"\n'
                            f'output_dir = "{cfg.output_dir.as_posix()}"\n', encoding="utf-8")
            buf = io.StringIO()
            try:
                with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
                    cli.main([URLS[1], "--config", str(toml)])
            except SystemExit as e:
                assert e.code == 1                       # 3 would read as an honored STOP
            else:
                raise AssertionError("a held single-video run exited 0")
            assert f"[hold] {VIDS[1]}  translate.pending stands" in buf.getvalue()
    finally:
        cli.all_stages, cli._export_output = real_all, real_export


# --- a video whose dub already shipped is finished -----------------------------------
# After the post-mux cleanup download and synthesize find none of their files, so the stage gates
# alone would fetch and rebuild every finished video of a queue that is run again.

def _ship(tmp: Path, vid: str):
    """A workdir whose dub shipped and was cleaned, as its mux stamp records it."""
    from overdub.stages.mux import FINGERPRINT
    from overdub.workdir import WorkDir
    work = WorkDir.for_url(f"https://youtu.be/{vid}", tmp / "work")
    work.translation.write_text(json.dumps([{"id": 0, "text_tts": "Раз."}]), encoding="utf-8")
    work.info_json.write_text(json.dumps({"title": "T", "duration": 600.0}), encoding="utf-8")
    work.output.write_bytes(b"mkv")
    work.report.write_text(json.dumps({"mux": {
        "tracks": {"dub": True, "en_srt": True, "ru_srt": True}, "cleaned": True,
        FINGERPRINT: work.translation_fingerprint()}}), encoding="utf-8")
    return work


def _touched(trace, vid: str) -> list:
    """Every done() probe and run() of any stage for `vid`, the prefetch's included."""
    return [t for t in trace if t[-1] == vid]


def test_a_shipped_video_is_out_of_every_sweep_and_counts_as_ok() -> None:
    trace: list = []
    exported: list[str] = []
    rolled: list[str] = []
    real_rollup = cli._rollup_and_print
    cli._rollup_and_print = lambda work, cfg: rolled.append(work.root.name)
    try:
        with tempfile.TemporaryDirectory() as d:
            _ship(Path(d), VIDS[1])
            code, out = _drive(Path(d), [FakeStage(n, trace) for n in _STAGES],
                               finalize=lambda ctx: exported.append(ctx.work.root.name) or "out.mkv")
    finally:
        cli._rollup_and_print = real_rollup
    assert _touched(trace, VIDS[1]) == []                  # not run, not asked, not prefetched
    for other in (VIDS[0], VIDS[2]):
        assert _stages_run_for(trace, other) == list(_STAGES)
    assert out.count(f"[skip] {VIDS[1]}  ") == 1 and "has not changed" in out
    assert f"[ok  ] {VIDS[1]}  out.mkv  (already shipped" in out
    assert "3 ok, 0 failed, 0 unfinished" in out and code == 0
    assert exported == VIDS                                # its export is checked like any other
    assert rolled == [VIDS[0], VIDS[2]]                    # its run.json is its last real run's


def test_a_batch_of_shipped_videos_only_runs_nothing_at_all() -> None:
    # step 3 after a drain that shipped the whole queue
    trace: list = []
    with tempfile.TemporaryDirectory() as d:
        for vid in VIDS:
            _ship(Path(d), vid)
        code, out = _drive(Path(d), [FakeStage(n, trace) for n in _STAGES])
    assert trace == []
    assert "3 ok, 0 failed, 0 unfinished" in out and code == 0


def test_force_and_only_run_a_shipped_video_through_the_stage_gates_as_before() -> None:
    # a bare --force over the translation a shipped video holds rebuilds the dub alone
    from overdub.stages.mux import REBUILD_STAGES
    for how, ran in (({"force": True}, list(REBUILD_STAGES)),
                     ({"only": {"download"}}, ["download"])):
        trace: list = []
        with tempfile.TemporaryDirectory() as d:
            _ship(Path(d), VIDS[1])
            _code, out = _drive(Path(d), [FakeStage(n, trace) for n in _STAGES], **how)
        assert _stages_run_for(trace, VIDS[1]) == ran, how
        assert "[skip] " not in out, how


def test_a_retranslate_mark_on_a_shipped_video_is_a_hold_not_a_skip() -> None:
    trace: list = []
    with tempfile.TemporaryDirectory() as d:
        _ship(Path(d), VIDS[1]).translate_pending.touch()
        code, out = _drive(Path(d), [FakeStage(n, trace) for n in _STAGES])
    assert f"[skip] {VIDS[1]}" not in out
    assert f"[hold] {VIDS[1]}  translate.pending stands" in out
    assert "2 ok, 0 failed, 1 unfinished" in out and code == 1


def test_video_major_and_the_single_video_run_skip_a_shipped_video_too() -> None:
    trace: list = []
    stages = [FakeStage(n, trace) for n in _STAGES]
    real_all, real_export = cli.all_stages, cli._export_output
    cli.all_stages = lambda cfg: stages
    cli._export_output = lambda ctx: "out.mkv"
    try:
        with tempfile.TemporaryDirectory() as d:
            cfg = _cfg(Path(d))
            _ship(Path(d), VIDS[1])
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
                code = cli._run_batch_video_major(URLS, cfg, force=False, only=None)
            out = buf.getvalue()
            assert _touched(trace, VIDS[1]) == []
            assert _stages_run_for(trace, VIDS[2]) == list(_STAGES)
            assert out.count(f"[skip] {VIDS[1]}  ") == 1
            assert f"[ok  ] {VIDS[1]}  out.mkv  (already shipped" in out
            assert "3 ok, 0 failed, 0 unfinished" in out and code == 0

            toml = Path(d) / "overdub.toml"
            toml.write_text(f'work_root = "{cfg.work_root.as_posix()}"\n'
                            f'output_dir = "{cfg.output_dir.as_posix()}"\n', encoding="utf-8")
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
                cli.main([URLS[1], "--config", str(toml)])     # returns: exit code 0
            (line,) = buf.getvalue().splitlines()
            assert line.startswith(f"[skip] {VIDS[1]}  ")
            assert _touched(trace, VIDS[1]) == []
    finally:
        cli.all_stages, cli._export_output = real_all, real_export


def _main(tmp: Path, cfg, *argv: str) -> tuple[int, str]:
    """`-m overdub <argv>` against this config, output captured; (exit code, output)."""
    toml = tmp / "overdub.toml"
    toml.write_text(f'work_root = "{cfg.work_root.as_posix()}"\n'
                    f'output_dir = "{cfg.output_dir.as_posix()}"\n', encoding="utf-8")
    buf = io.StringIO()
    code = 0
    with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
        try:
            cli.main([*argv, "--config", str(toml)])
        except SystemExit as e:
            code = e.code or 0
    return code, buf.getvalue()


def _window_rows(cfg) -> list[dict]:
    path = cfg.work_root / "runs.jsonl"
    return ([json.loads(ln) for ln in path.read_text(encoding="utf-8").splitlines()]
            if path.exists() else [])


def test_the_run_window_row_leaves_out_the_videos_skipped_as_shipped() -> None:
    # runs.jsonl is the audio ÷ elapsed series. A shipped video's ten minutes against the
    # seconds its skip took is a throughput that never happened.
    trace: list = []
    stages = [FakeStage(n, trace) for n in _STAGES]
    real_all, real_export = cli.all_stages, cli._export_output
    cli.all_stages = lambda cfg: stages
    cli._export_output = lambda ctx: "out.mkv"
    try:
        for order in ((), ("--video-major",)):
            with tempfile.TemporaryDirectory() as d:
                cfg = _cfg(Path(d))
                queue = Path(d) / "queue.txt"
                queue.write_text("\n".join(URLS) + "\n", encoding="utf-8")
                _ship(Path(d), VIDS[1])
                code, out = _main(Path(d), cfg, "--batch", str(queue), *order)
                assert code == 0 and "3 ok, 0 failed, 0 unfinished" in out, order
                (row,) = _window_rows(cfg)
                assert row["ids"] == [VIDS[0], VIDS[2]] and row["n"] == 2, order
                assert row["audio_s"] == 0.0 and row["audio_n"] == 0   # the fakes fetch no sidecar

                for vid in (VIDS[0], VIDS[2]):             # the queue run again, all of it shipped
                    _ship(Path(d), vid)
                code, out = _main(Path(d), cfg, "--batch", str(queue), *order)
                assert code == 0 and "3 ok, 0 failed, 0 unfinished" in out, order
                assert _window_rows(cfg) == [row]          # nothing ran: no window to record
                code, _out = _main(Path(d), cfg, URLS[1])  # and the single-video run of one
                assert code == 0 and _window_rows(cfg) == [row]

                # asked for specific work, the same video is a run again, and so is its row
                _main(Path(d), cfg, URLS[1], "--only", "download")
                assert [r["ids"] for r in _window_rows(cfg)] == [row["ids"], [VIDS[1]]]
                assert _window_rows(cfg)[1]["audio_s"] == 600.0
    finally:
        cli.all_stages, cli._export_output = real_all, real_export


def test_the_batch_sweep_counts_only_the_videos_this_run_worked_on() -> None:
    # a shipped video keeps the run.json of the run that built it: its stage walls, its audio
    # and its needs_triage are that run's, and printed in this sweep they read as tonight's
    def seed(cfg) -> None:
        _seed_run_jsons(cfg)
        (cfg.work_root / VIDS[1] / "run.json").write_text(json.dumps({
            "video_id": VIDS[1], "needs_triage": True,
            "timings": {"total_wall_s": 5000.0, "video_sec": 9000.0}}), encoding="utf-8")

    def sweep(out: str) -> str:
        return out[out.index("── batch sweep"):]

    trace: list = []
    stages = [FakeStage("s1", trace)]
    real_all, real_export = cli.all_stages, cli._export_output
    real_build = runreport.build_run_report
    cli.all_stages = lambda cfg: stages
    cli._export_output = lambda ctx: "out.mkv"
    runreport.build_run_report = lambda work, cfg: None    # the real rollup deletes the seeds
    try:
        for order, run in (
                ("stage-major", lambda cfg: cli._run_batch_stage_major(
                    URLS, cfg, force=False, only=None, stages=stages,
                    finalize=lambda ctx: "out.mkv")),
                ("video-major", lambda cfg: cli._run_batch_video_major(
                    URLS, cfg, force=False, only=None))):
            with tempfile.TemporaryDirectory() as d:
                cfg = _cfg(Path(d))
                seed(cfg)
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
                    run(cfg)
                unshipped = sweep(buf.getvalue())          # the same queue with nothing shipped
                assert unshipped.startswith(f"── batch sweep ({order})")
                assert "3 run(s)" in unshipped and f"needs triage (1): {VIDS[1]}" in unshipped

                _ship(Path(d), VIDS[1])
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
                    code = run(cfg)
                out = buf.getvalue()
                assert code == 0 and "3 ok, 0 failed, 0 unfinished" in out, order
                assert "2 run(s)" in sweep(out) and "needs triage (0): none" in sweep(out), order
                assert VIDS[1] not in sweep(out) and "5000" not in sweep(out), order

                for vid in (VIDS[0], VIDS[2]):             # every video shipped: nothing to sweep
                    _ship(Path(d), vid)
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
                    code = run(cfg)
                assert code == 0 and "batch sweep" not in buf.getvalue(), order
    finally:
        cli.all_stages, cli._export_output = real_all, real_export
        runreport.build_run_report = real_build


# --- summary ------------------------------------------------------------------------

def test_summary_counts_and_exit_codes() -> None:
    trace: list = []
    with tempfile.TemporaryDirectory() as d:
        code, out = _drive(Path(d), [FakeStage("s1", trace)])
    assert code == 0 and "3 ok, 0 failed, 0 unfinished" in out

    trace = []
    with tempfile.TemporaryDirectory() as d:
        code, out = _drive(Path(d), [FakeStage("s1", trace, fail_on={VIDS[1]})])
    assert code == 1 and "2 ok, 1 failed, 0 unfinished" in out

    trace = []
    stages = [FakeStage("s1", trace, stop_after={VIDS[0]}), FakeStage("s2", trace)]
    with tempfile.TemporaryDirectory() as d:
        code, out = _drive(Path(d), stages)
    assert code == 3 and "0 ok, 0 failed, 3 unfinished" in out


def _seed_run_jsons(cfg) -> None:
    """A run.json per video — without one the batch-sweep block prints nothing at all."""
    for v in VIDS:
        (cfg.work_root / v).mkdir(parents=True, exist_ok=True)
        (cfg.work_root / v / "run.json").write_text(
            json.dumps({"video_id": v, "timings": {"total_wall_s": 1.0, "video_sec": 2.0}}),
            encoding="utf-8")


def test_the_batch_sweep_names_the_videos_without_speech_apart_from_triage() -> None:
    def sweep(cfg) -> str:
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            cli._summarize([(v, "ok  ", "") for v in VIDS], [], None, cfg, order="stage-major")
        return buf.getvalue()

    with tempfile.TemporaryDirectory() as d:
        cfg = _cfg(Path(d))
        _seed_run_jsons(cfg)
        assert "без речи" not in sweep(cfg)                # every video spoke: no line
        for vid, verdict in ((VIDS[0], {"needs_triage": True}),
                             (VIDS[1], {"needs_triage": False, "no_speech": True})):
            (cfg.work_root / vid / "run.json").write_text(json.dumps({
                "video_id": vid, "timings": {"total_wall_s": 1.0, "video_sec": 2.0},
                **verdict}), encoding="utf-8")
        lines = sweep(cfg).splitlines()
    assert f"needs triage (1): {VIDS[0]}" in lines
    assert f"без речи (1): {VIDS[1]}" in lines


def test_summary_stamps_the_order_it_ran() -> None:
    """Two batches in one work_root are only comparable WITHIN an order: under stage-major a
    model's load time lands on whichever video went first in that stage, so the per-video RTF
    in the sweep means something different. Unstamped, the two read as comparable."""
    trace: list = []
    stages = [FakeStage("s1", trace)]
    real_all, real_export = cli.all_stages, cli._export_output
    real_build = runreport.build_run_report
    cli.all_stages = lambda cfg: stages
    cli._export_output = lambda ctx: "out.mkv"
    # stubbed: the real rollup DELETES run.json when a workdir has neither report.json nor
    # translation.json (its "reset workdir must not serve a stale rollup" branch), which would
    # eat the seeds below. The stamp, not the rollup, is what this test is about.
    runreport.build_run_report = lambda work, cfg: None
    try:
        with tempfile.TemporaryDirectory() as d:
            cfg = _cfg(Path(d))
            _seed_run_jsons(cfg)
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
                cli._run_batch_stage_major(URLS, cfg, force=False, only=None, stages=stages,
                                           finalize=lambda ctx: "out.mkv")
            assert "batch sweep (stage-major)" in buf.getvalue()

        with tempfile.TemporaryDirectory() as d:
            cfg = _cfg(Path(d))
            _seed_run_jsons(cfg)
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
                cli._run_batch_video_major(URLS, cfg, force=False, only=None)
            assert "batch sweep (video-major)" in buf.getvalue()
    finally:
        cli.all_stages, cli._export_output = real_all, real_export
        runreport.build_run_report = real_build


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print(f"ok  {name}")
    print("all batch-order tests passed")
