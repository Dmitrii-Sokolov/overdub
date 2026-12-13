"""Unit tests for scripts/drain.py — the per-video drain that runs beside the Sonnet wave.

Run: .venv-asr/Scripts/python.exe -X utf8 tests/test_drain.py   (or via pytest)
Filesystem only; `drain_one` is replaced so no subprocess, GPU or network is touched.

The properties worth pinning are all about what the scheduler must NEVER do, because it runs
unattended beside a wave and every failure mode here is silent: it must not treat a half-written
draft as ready, must not consume a STOP that the pipeline is the one able to report, and must not
let a video it could not drain disappear — the queue is the human's and a scheduler never shortens
it (queue-contract §3).
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import drain  # noqa: E402
from overdub.pipeline import STOP_NAME  # noqa: E402
from overdub.workdir import WorkDir  # noqa: E402

VIDS = [f"vid0000000{i}" for i in (1, 2)]
URLS = [f"https://youtu.be/{v}" for v in VIDS]


def _setup(tmp: Path) -> tuple[Path, Path]:
    """A queue file plus a config pointing work_root into tmp. Returns (queue, config)."""
    q = tmp / "queue.txt"
    q.write_text("\n".join(URLS) + "\n", encoding="utf-8")
    c = tmp / "overdub.toml"
    root = str(tmp / "work").replace("\\", "/")
    c.write_text(f'work_root = "{root}"\noutput_dir = "{str(tmp / "out").replace(chr(92), "/")}"\n',
                 encoding="utf-8")
    (tmp / "work").mkdir(parents=True, exist_ok=True)
    return q, c


def _work(tmp: Path, vid: str) -> WorkDir:
    return WorkDir.for_url(f"https://youtu.be/{vid}", tmp / "work")


def _draft(work: WorkDir, text: str) -> None:
    (work.root / "translation.draft.json").write_text(text, encoding="utf-8")


def _sentences(work: WorkDir, n: int) -> None:
    work.sentences.write_text(
        json.dumps([{"id": i, "text": "Hi.", "start": i, "end": i + 1} for i in range(n)]),
        encoding="utf-8")


def _done(work: WorkDir, after: float = 1.0) -> None:
    """The agent's translate.done, stamped `after` seconds past the draft's own mtime (negative:
    a previous attempt's marker)."""
    at = (work.root / "translation.draft.json").stat().st_mtime + after
    work.translate_done.write_text("", encoding="utf-8")
    os.utime(work.translate_done, (at, at))


def _full_draft(work: WorkDir, n: int) -> None:
    """A draft covering every id AND marked finished by its agent — what readiness requires."""
    _sentences(work, n)
    _draft(work, json.dumps([{"id": i, "text_ru": "Привет."} for i in range(n)]))
    _done(work)


class _FakeMuxes(drain.MuxPool):
    """MuxPool without children: a started mux exits on the next reap with `result`."""
    started: list = []
    result = (True, "drained")

    def start(self, url: str, need: int) -> None:
        _FakeMuxes.started.append((url, len(self.running)))
        self.running[url] = (None, None, need)

    def reap(self, block: bool = False):
        out = [(u, *_FakeMuxes.result) for u in self.running]
        self.running.clear()
        return out


class _HeldMuxes(drain.MuxPool):
    """MuxPool without children whose muxes run until the drain WAITS for one (a blocking reap).
    `on_wait` fires at that moment — where an operator's STOP lands while the drain waits."""
    started: list = []
    on_wait = None

    def start(self, url: str, need: int) -> None:
        _HeldMuxes.started.append(url)
        self.running[url] = (None, None, need)

    def reap(self, block: bool = False):
        if not block:
            return []
        if _HeldMuxes.on_wait is not None:
            _HeldMuxes.on_wait()
        out = [(u, True, "drained") for u in self.running]
        self.running.clear()
        return out


class _Clock:
    """Stands in for drain's `time`: a sleep advances the clock instead of waiting. `on_read`
    runs on every reading of it — the one moment between a sweep and the deadline check."""

    def __init__(self) -> None:
        self.now = 0.0
        self.on_read = None

    def monotonic(self) -> float:
        if self.on_read is not None:
            self.on_read(self)
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


def _main(argv: list[str], *, pool=_FakeMuxes, clock: _Clock | None = None) -> tuple[int, str]:
    """drain.main(argv) with `pool` for the muxes and, when given, `clock` for the time."""
    buf = io.StringIO()
    real_pool, real_time = drain.MuxPool, drain.time
    drain.MuxPool = pool
    pool.started = []
    if clock is not None:
        drain.time = clock
    try:
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            code = drain.main(argv)
    finally:
        drain.MuxPool, drain.time = real_pool, real_time
    return code, buf.getvalue()


def _run(q: Path, c: Path, *extra: str, pool=_FakeMuxes) -> tuple[int, str]:
    return _main(["--queue", str(q), "--config", str(c),
                  "--timeout", "0.2", "--poll", "0.01", *extra], pool=pool)


# --- readiness is COVERAGE, not parseability ----------------------------------
def test_a_VALID_but_PARTIAL_draft_is_not_ready() -> None:
    # The regression this exists for, measured 2026-08-07: a sub-agent builds the draft in
    # batches and rewrites the whole file each time, so every intermediate state is well-formed
    # JSON holding a prefix. A parse-only check waved two of ten videos through, the build then
    # exited on the missing ids, and both were reported failed while their agents still worked.
    with tempfile.TemporaryDirectory() as d:
        w = _work(Path(d), VIDS[0])
        _sentences(w, 165)
        _draft(w, json.dumps([{"id": i, "text_ru": "Привет."} for i in range(100)]))
        _done(w)                                          # coverage still decides, marker or not
        assert drain.draft_ready(w) is False
        _full_draft(w, 165)
        assert drain.draft_ready(w) is True


def test_a_COMPLETE_draft_is_not_ready_until_its_agent_marks_it_done() -> None:
    # Measured 2026-10-31: 1 of 5 per-video drafts was rewritten after it had been built from —
    # it covered every id and its agent was still correcting it. Coverage cannot see that.
    with tempfile.TemporaryDirectory() as d:
        w = _work(Path(d), VIDS[0])
        _sentences(w, 3)
        _draft(w, json.dumps([{"id": i, "text_ru": "Привет."} for i in range(3)]))
        assert drain.draft_ready(w) is False              # no marker: the agent is still writing
        _done(w, after=-60)
        assert drain.draft_ready(w) is False              # a previous attempt's marker
        _done(w, after=0)
        assert drain.draft_ready(w) is True
        _done(w, after=30)
        assert drain.draft_ready(w) is True


def test_a_half_written_draft_is_not_ready() -> None:
    with tempfile.TemporaryDirectory() as d:
        w = _work(Path(d), VIDS[0])
        _sentences(w, 3)
        _draft(w, '[{"id": 0, "text_ru": "Прив')
        _done(w)
        assert drain.draft_ready(w) is False


def test_an_absent_or_empty_draft_is_not_ready() -> None:
    with tempfile.TemporaryDirectory() as d:
        w = _work(Path(d), VIDS[0])
        _sentences(w, 3)
        assert drain.draft_ready(w) is False              # absent
        _draft(w, "[]")
        _done(w)
        assert drain.draft_ready(w) is False              # present but carries nothing


def test_a_draft_without_a_transcript_to_check_against_is_not_ready() -> None:
    # Nothing to compare coverage to is UNKNOWN, never "complete" — the same missing-vs-empty
    # discipline the rest of the repo keeps.
    with tempfile.TemporaryDirectory() as d:
        w = _work(Path(d), VIDS[0])
        _draft(w, json.dumps([{"id": 0, "text_ru": "Привет."}]))
        _done(w)
        assert drain.draft_ready(w) is False


# --- already_built ------------------------------------------------------------
def test_a_translation_older_than_its_transcript_is_not_built() -> None:
    # A re-transcribe (or a repair) makes the existing translation describe a file that no longer
    # exists; draining on it would ship a dub keyed to the wrong ids.
    import os
    with tempfile.TemporaryDirectory() as d:
        w = _work(Path(d), VIDS[0])
        w.translation.write_text("[]", encoding="utf-8")
        w.sentences.write_text("[]", encoding="utf-8")
        os.utime(w.translation, (1_000_000, 1_000_000))
        os.utime(w.sentences, (2_000_000, 2_000_000))
        assert drain.already_built(w) is False
        os.utime(w.translation, (3_000_000, 3_000_000))
        assert drain.already_built(w) is True


# --- the loop -----------------------------------------------------------------
def test_a_video_with_a_draft_is_drained_and_one_without_stays_pending() -> None:
    # "Pending" is the whole point: the step-3 resume still owes that video, and nothing here
    # may decide otherwise.
    seen: list = []
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        q, c = _setup(tmp)
        _full_draft(_work(tmp, VIDS[0]), 3)
        real = drain.drain_one
        drain.drain_one = lambda url, work, stages, config, **_: (seen.append(work.root.name), (True, "tail"))[1]
        try:
            code, out = _run(q, c)
        finally:
            drain.drain_one = real
    assert code == 0
    assert seen == [VIDS[0]]
    assert "1 drained, 0 failed, 1 pending" in out
    assert VIDS[1] in out and "still owes it" in out


def test_a_retranslate_in_flight_is_pending_and_never_drained_on_the_text_it_replaces() -> None:
    # A current translation.json beside a NEWER draft its agent has not marked finished. Drained
    # now, the video would be dubbed from the outranked translation and reported done; failed now,
    # it would be lost to a look that came too early. It waits.
    base = 1_700_000_000.0
    seen: list = []
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        q, c = _setup(tmp)
        w = _work(tmp, VIDS[0])
        _sentences(w, 3)
        os.utime(w.sentences, (base + 100, base + 100))
        w.translation.write_text("[]", encoding="utf-8")
        os.utime(w.translation, (base + 200, base + 200))
        _draft(w, json.dumps([{"id": i, "text_ru": "Привет."} for i in range(3)]))
        os.utime(w.root / "translation.draft.json", (base + 300, base + 300))
        real = drain.drain_one
        drain.drain_one = lambda url, work, stages, config, **_: (seen.append(work.root.name), (True, "tail"))[1]
        try:
            code, out = _run(q, c)
            assert seen == [] and "0 drained, 0 failed, 2 pending" in out and code == 0
            _done(w)                                       # the agent finishes: now it drains
            code, out = _run(q, c)
        finally:
            drain.drain_one = real
    assert seen == [VIDS[0]]
    assert "1 drained, 0 failed, 1 pending" in out


def test_a_failed_drain_is_reported_and_never_silently_dropped() -> None:
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        q, c = _setup(tmp)
        for v in VIDS:
            _full_draft(_work(tmp, v), 3)
        real = drain.drain_one
        drain.drain_one = lambda url, work, stages, config, **_: (False, "pipeline exit 1: boom")
        try:
            code, out = _run(q, c)
        finally:
            drain.drain_one = real
    assert code == 1                                       # a failure reaches the exit code
    assert "0 drained, 2 failed" in out
    assert "boom" in out


def test_a_STOP_is_observed_and_not_consumed() -> None:
    # check_stop consumes at honor time and exactly one (stage, video) pair may observe it. This
    # scheduler reports nothing per video, so consuming here would swallow the operator's halt.
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        q, c = _setup(tmp)
        _draft(_work(tmp, VIDS[0]), json.dumps([{"id": 0, "text_ru": "Привет."}]))
        (tmp / "work" / STOP_NAME).write_text("", encoding="utf-8")
        real = drain.drain_one
        drain.drain_one = lambda url, work, stages, config, **_: (True, "tail")
        try:
            code, out = _run(q, c)
        finally:
            drain.drain_one = real
        assert (tmp / "work" / STOP_NAME).exists()         # left for the pipeline to honor
    assert "STOP present" in out


def _stop_during_a_wait(*, mux_width: int, ram) -> tuple[list, int, str, bool]:
    """Two ready videos; the operator writes STOP while the drain waits on the first video's mux.
    Returns (videos whose tail ran, exit code, output, STOP still on disk)."""
    from overdub import host
    seen: list = []
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        q, c = _setup(tmp)
        with c.open("a", encoding="utf-8") as f:
            f.write(f"mux_concurrency = {mux_width}\n")
        for v in VIDS:
            _full_draft(_work(tmp, v), 3)
        stop = tmp / "work" / STOP_NAME
        real_one, real_ram = drain.drain_one, host.available_ram
        drain.drain_one = lambda url, work, stages, config, **_: (seen.append(work.root.name), (True, "tail"))[1]
        host.available_ram = ram
        _HeldMuxes.on_wait = lambda: stop.write_text("", encoding="utf-8")
        try:
            code, out = _run(q, c, pool=_HeldMuxes)
        finally:
            drain.drain_one, host.available_ram = real_one, real_ram
            _HeldMuxes.on_wait = None
        return seen, code, out, stop.exists()


def test_a_STOP_made_while_waiting_for_RAM_starts_no_tail() -> None:
    # Unreadable RAM: the second tail waits for the first mux. A STOP written during that wait used
    # to be checked only at the top of the loop, so the next tail child started, removed the file
    # as stale at its own startup, and the rest of the queue drained as if nobody had asked.
    seen, code, out, kept = _stop_during_a_wait(mux_width=4, ram=lambda: None)
    assert seen == [VIDS[0]]
    assert kept
    assert _HeldMuxes.started == [URLS[0]]
    assert "1 drained, 0 failed, 1 pending" in out and "before the STOP" in out
    assert code == 0


def test_a_STOP_made_while_waiting_for_a_mux_slot_starts_no_mux() -> None:
    # One mux slot: the second video's tail runs beside the first mux, then waits for the slot.
    # The mux child would remove a STOP written during that wait just the same.
    seen, code, out, kept = _stop_during_a_wait(mux_width=1, ram=lambda: 2**40)
    assert seen == VIDS
    assert kept
    assert _HeldMuxes.started == [URLS[0]]                 # the second mux never started
    assert "1 drained, 0 failed, 1 pending" in out
    assert code == 0


def test_a_tail_halted_by_STOP_stops_the_drain_and_is_not_a_failure() -> None:
    # The tail child honors a STOP at a stage boundary, consumes it and exits 3. Read as a plain
    # failure, the drain went on to the next video with the file already gone.
    seen: list = []
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        q, c = _setup(tmp)
        for v in VIDS:
            _full_draft(_work(tmp, v), 3)
        real = drain.drain_one
        drain.drain_one = lambda url, work, stages, config, **_: (seen.append(work.root.name),
                                                     (None, "tail halted by STOP"))[1]
        try:
            code, out = _run(q, c)
        finally:
            drain.drain_one = real
    assert seen == [VIDS[0]]
    assert "0 drained, 0 failed, 2 pending" in out and "honored the STOP" in out
    assert code == 0


def test_drain_one_reads_exit_3_as_a_STOP_and_checks_STOP_before_the_tail() -> None:
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        w = _work(tmp, VIDS[0])
        calls: list = []
        real = drain._run
        try:
            drain._run = lambda argv: (calls.append(argv), (0 if len(calls) == 1 else 3, "[stop] x"))[1]
            ok, detail = drain.drain_one(URLS[0], w, ["synthesize"], tmp / "overdub.toml")
            assert ok is None and "STOP" in detail and len(calls) == 2
            # a STOP written during the build: the tail child would delete it, so it never starts
            calls.clear()
            (tmp / "work" / STOP_NAME).write_text("", encoding="utf-8")
            ok, detail = drain.drain_one(URLS[0], w, ["synthesize"], tmp / "overdub.toml")
            assert ok is None and len(calls) == 1
            assert (tmp / "work" / STOP_NAME).exists()
        finally:
            drain._run = real


def test_drain_one_announces_the_tail_only_once_it_starts() -> None:
    # The line used to be printed before the build, so a failed build, a STOP and a shipped video
    # that is skipped all claimed a tail that never ran.
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        ok, _detail, calls = _drain_one_calls(300.0, done=True, build_exit=1)
    assert ok is False and calls == ["build"] and "tail" not in buf.getvalue()
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        ok, _detail, calls = _drain_one_calls(300.0, done=True)
    assert ok is True and calls == ["build", "tail"]
    assert buf.getvalue() == f"[drain] {VIDS[0]} built — running its tail\n"
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        w = _work(tmp, VIDS[0])
        (tmp / "work" / STOP_NAME).write_text("", encoding="utf-8")
        real = drain._run
        drain._run = lambda argv: (0, "")
        buf = io.StringIO()
        try:
            with contextlib.redirect_stdout(buf):
                ok, _detail = drain.drain_one(URLS[0], w, ["synthesize"], tmp / "overdub.toml")
        finally:
            drain._run = real
    assert ok is None and "tail" not in buf.getvalue()


def _drain_one_calls(draft_at: float | None, *, done: bool = False, build_exit: int = 0,
                     n: int = 3, subs_only: bool = False) -> tuple[bool | None, str, list[str]]:
    """drain_one over a workdir whose `n`-sentence transcript is stamped t=100 and whose CURRENT
    translation.json t=200, with the draft at `draft_at` (None: no draft) and optionally its
    translate.done. Returns (ok, detail, the children it started: "build" / "tail")."""
    base = 1_700_000_000.0
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        w = _work(tmp, VIDS[0])
        _sentences(w, n)
        os.utime(w.sentences, (base + 100, base + 100))
        w.translation.write_text("[]", encoding="utf-8")
        os.utime(w.translation, (base + 200, base + 200))
        if draft_at is not None:
            _draft(w, json.dumps([{"id": i, "text_ru": "Привет."} for i in range(3)]))
            os.utime(w.root / "translation.draft.json", (base + draft_at, base + draft_at))
            if done:
                _done(w)
        calls: list[str] = []

        def run(argv):
            kind = "build" if "build_translation.py" in " ".join(argv) else "tail"
            calls.append(kind)
            return (build_exit, "[FAIL] refused") if kind == "build" else (0, "")

        real = drain._run
        drain._run = run
        try:
            ok, detail = drain.drain_one(URLS[0], w, ["synthesize"], tmp / "overdub.toml",
                                         subs_only=subs_only)
        finally:
            drain._run = real
        return ok, detail, calls


def test_drain_one_rebuilds_a_finished_video_and_skips_the_build_only_where_it_would_refuse() -> None:
    # The build re-derives text_tts with today's normalizer and dictionary, so a finished video
    # drained again after either changed must go through it — skipping there synthesizes the old
    # reading with nothing said.
    ok, _detail, calls = _drain_one_calls(draft_at=150, done=True)
    assert ok is True and calls == ["build", "tail"]
    # The two states the build cannot take, though the translation is good: a draft without the
    # agent's marker (joined from chunks, or written before the markers existed), and the `[]` of
    # a video with no speech, which has no draft. Asking would only collect a refusal and fail a
    # finished video.
    ok, _detail, calls = _drain_one_calls(draft_at=150, done=False, build_exit=1)
    assert ok is True and calls == ["tail"]
    ok, _detail, calls = _drain_one_calls(draft_at=None, n=0, build_exit=1)
    assert ok is True and calls == ["tail"]


def _dubbed(tmp: Path, vid: str, *, done_at: float | None = None,
            chunks: dict[str, tuple[float, float | None]] | None = None,
            pending: bool = False) -> WorkDir:
    """A video translated on an earlier run: transcript t=100, draft t=150, translation.json
    t=200. `done_at` stamps the per-video translate.done (None: no marker). `chunks` describes a
    draft --join assembled: chunk name -> (file time, its .done time or None). `pending` is the
    orchestrator's mark that the video is being translated again."""
    base = 1_700_000_000.0

    def at(path: Path, t: float, text: str = "") -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        os.utime(path, (base + t, base + t))

    w = _work(tmp, vid)
    _sentences(w, 3)
    os.utime(w.sentences, (base + 100, base + 100))
    at(w.root / "translation.draft.json", 150,
       json.dumps([{"id": i, "text_ru": "Привет."} for i in range(3)]))
    at(w.translation, 200, "[]")
    if done_at is not None:
        at(w.translate_done, done_at)
    for name, (file_at, marker_at) in (chunks or {}).items():
        at(w.translate_dir / f"{name}.json", file_at, "[]")
        if marker_at is not None:
            at(w.translate_dir / f"{name}.done", marker_at)
    if pending:
        at(w.translate_pending, 250)
    return w


_JOINED = {"0-1": (120.0, 130.0), "2-2": (125.0, 135.0)}       # two finished chunks, then --join


def test_a_finished_translation_stands_unless_a_retranslate_is_announced() -> None:
    # Until the new agent's first write, a video about to be re-translated is the same files as a
    # finished one. The agents' markers cannot tell the two apart — an old workdir has none, a
    # joined one keeps its chunk markers through a per-video re-run — so the orchestrator's mark is
    # the only thing that does.
    def stands(**state) -> bool:
        with tempfile.TemporaryDirectory() as d:
            return drain.translation_stands(_dubbed(Path(d), VIDS[0], **state))

    for finished in ({"done_at": 160.0},                   # per-video translator
                     {"chunks": _JOINED},                  # joined from chunks
                     {},                                   # translated before the markers existed
                     {"done_at": 140.0}):                  # a marker from an attempt before the draft
        assert stands(**finished) is True, finished
        assert stands(**finished, pending=True) is False, finished


def test_only_the_retranslate_mark_holds_a_finished_video_back_in_the_drain() -> None:
    # VIDS[0] was joined from chunks and is now sent WHOLE to the per-video translator: its chunk
    # markers stay on disk, the new agent has written nothing. VIDS[1] predates the markers and
    # nobody is translating it. The first must wait, the second must not hold the drain.
    calls: list = []

    def run(argv):
        line = " ".join(argv)
        calls.append(("build" if "build_translation.py" in line else "tail",
                      next(v for v in VIDS if v in line)))
        return 0, ""

    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        q, c = _setup(tmp)
        resent = _dubbed(tmp, VIDS[0], chunks=_JOINED, pending=True)
        _dubbed(tmp, VIDS[1])
        real = drain._run
        drain._run = run
        try:
            code, out = _run(q, c)
            assert calls == [("tail", VIDS[1])]
            assert "1 drained, 0 failed, 1 pending" in out and code == 0
            # the new agent finishes: its draft is newer than the translation and marked done,
            # and that draft is what the tail then runs on
            calls.clear()
            _draft(resent, json.dumps([{"id": i, "text_ru": "Снова."} for i in range(3)]))
            _done(resent)
            code, out = _run(q, c)
        finally:
            drain._run = real
    assert calls == [("build", VIDS[0]), ("tail", VIDS[0]), ("tail", VIDS[1])]
    assert "2 drained, 0 failed, 0 pending" in out and code == 0


def _shipped(tmp: Path, vid: str, **state) -> WorkDir:
    """_dubbed, and its dub shipped: output.mkv with the stamp of a mux that cleaned the workdir
    and recorded the translation it was built from."""
    w = _dubbed(tmp, vid, **state)
    w.output.write_bytes(b"mkv")
    w.report.write_text(json.dumps({"mux": {
        "tracks": {"dub": True, "en_srt": True, "ru_srt": True}, "cleaned": True,
        drain.mux_stage.FINGERPRINT: w.translation_fingerprint()}}), encoding="utf-8")
    return w


def test_a_shipped_video_whose_translation_did_not_change_gets_no_tail_and_no_mux() -> None:
    # After the cleanup the tail's stage gates would fetch the source and rebuild the dub: the
    # tail runs with --only, which leaves those gates as they are. So the drain decides, and it
    # decides AFTER the build, which rewrites translation.json whether or not the text moved.
    calls: list = []

    def run(argv):
        line = " ".join(argv)
        vid = next(v for v in VIDS if v in line)
        kind = "build" if "build_translation.py" in line else "tail"
        calls.append((kind, vid))
        if kind == "build":                                # the same records, written again
            _work(Path(d), vid).translation.write_text("[ ]", encoding="utf-8")
        return 0, ""

    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        q, c = _setup(tmp)
        _shipped(tmp, VIDS[0], done_at=160.0)              # a fresh translate.done: it is rebuilt
        retranslated = _shipped(tmp, VIDS[1])
        retranslated.translation.write_text('[{"id": 0, "text_tts": "Снова."}]', encoding="utf-8")
        real = drain._run
        drain._run = run
        try:
            code, out = _run(q, c)
        finally:
            drain._run = real
    assert calls == [("build", VIDS[0]), ("tail", VIDS[1])]
    assert [u for u, _n in _FakeMuxes.started] == [URLS[1]]
    # the skipped video's whole output is its [skip] line: no line announcing a tail it never ran
    skipped = [ln for ln in out.splitlines() if VIDS[0] in ln]
    assert len(skipped) == 1 and skipped[0].startswith(f"[skip] {VIDS[0]}  ")
    assert "has not changed" in skipped[0]
    assert f"[drain] {VIDS[1]} built — running its tail" in out
    assert f"[skip] {VIDS[1]}" not in out
    assert "2 drained, 0 failed, 0 pending" in out and code == 0


def test_the_summary_names_a_standing_retranslate_mark_and_not_a_missing_draft() -> None:
    # VIDS[0] has a current translation and a mark nobody is translating under: it is pending in
    # every drain, and "no usable draft — the resume still owes it" names neither the cause nor a
    # command that moves it, since the resume holds a marked video too. VIDS[1] has no mark and
    # no draft, and keeps the old line. A STOP does not take the mark's place as the reason.
    def pending_lines(out: str) -> dict[str, str]:
        return {v: next(ln for ln in out.splitlines() if ln.startswith("[    ]") and v in ln)
                for v in VIDS}

    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        q, c = _setup(tmp)
        _dubbed(tmp, VIDS[0], pending=True)
        _sentences(_work(tmp, VIDS[1]), 3)
        real = drain._run
        drain._run = lambda argv: (0, "")
        try:
            code, out = _run(q, c)
            (tmp / "work" / STOP_NAME).write_text("", encoding="utf-8")
            _, stopped = _run(q, c)
        finally:
            drain._run = real
    assert "0 drained, 0 failed, 2 pending" in out and code == 0
    held, undrafted = pending_lines(out)[VIDS[0]], pending_lines(out)[VIDS[1]]
    assert "translate.pending stands" in held
    assert "no usable draft" not in held and "still owes it" not in held
    assert "no usable draft" in undrafted and "translate.pending" not in undrafted
    assert "translate.pending stands" in pending_lines(stopped)[VIDS[0]]
    assert "before the STOP" in pending_lines(stopped)[VIDS[1]]


def test_a_no_speech_video_translated_on_an_earlier_run_is_drained_without_a_draft() -> None:
    # An empty transcript has no agent, no draft and no marker: TranslateStage wrote its `[]`
    # itself. Read as "a re-translate in flight" it would wait for a draft nobody will write and
    # hold the drain to its full timeout after every other video was done.
    ok, _detail, calls = _drain_one_calls(draft_at=None, n=0)
    assert ok is True and calls == ["tail"]
    base = 1_700_000_000.0
    seen: list = []
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        q, c = _setup(tmp)
        w = _work(tmp, VIDS[0])
        _sentences(w, 0)
        os.utime(w.sentences, (base + 100, base + 100))
        w.translation.write_text("[]", encoding="utf-8")
        os.utime(w.translation, (base + 200, base + 200))
        _full_draft(_work(tmp, VIDS[1]), 3)
        real = drain.drain_one
        drain.drain_one = lambda url, work, stages, config, **_: (seen.append(work.root.name), (True, "tail"))[1]
        try:
            code, out = _run(q, c)
        finally:
            drain.drain_one = real
    assert seen == VIDS and code == 0
    assert "2 drained, 0 failed, 0 pending" in out


def test_drain_one_never_runs_a_tail_on_a_translation_its_draft_outranks() -> None:
    # A current translation.json whose draft is gone, or is being written anew, is the one a
    # re-translate is replacing. Skipping the build there would dub the outranked text and report
    # the video drained; the build is asked instead, and its refusal is a visible failure.
    for draft_at in (None, 300):
        ok, detail, calls = _drain_one_calls(draft_at=draft_at, build_exit=1)
        assert ok is False and calls == ["build"], draft_at
        assert detail.startswith("build failed"), draft_at
    # and once that newer draft is finished, it is what gets built
    ok, _detail, calls = _drain_one_calls(draft_at=300, done=True)
    assert ok is True and calls == ["build", "tail"]


def test_a_build_refused_on_length_short_fails_the_video_and_runs_no_tail() -> None:
    # The drain cannot pass --allow-incomplete, so the refusal is a failed video, and the reason
    # the operator sees is the build's last line. The build child here is the real script, run in
    # process, over a draft whose every other line is another video's short one.
    import build_translation
    calls: list[str] = []

    def run(argv):
        if "build_translation.py" not in " ".join(argv):
            calls.append("tail")
            return 0, ""
        calls.append("build")
        out = io.StringIO()
        try:
            with contextlib.redirect_stdout(out):
                build_translation.main(argv[4:])
        except SystemExit as e:
            return (1, out.getvalue() + f"{e.code}\n") if e.code else (0, out.getvalue())
        return 0, out.getvalue()

    en = "This sentence is long enough to be checked for its length."
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        q, c = _setup(tmp)
        w = _work(tmp, VIDS[0])
        w.sentences.write_text(json.dumps([{"id": i, "text": en, "start": i, "end": i + 1}
                                           for i in range(10)]), encoding="utf-8")
        _draft(w, json.dumps([{"id": i, "text_ru": "Добавьте соли." if i % 2 else
                               "Это предложение достаточно длинное, чтобы проверить длину."}
                              for i in range(10)], ensure_ascii=False))
        _done(w)
        real = drain._run
        drain._run = run
        try:
            code, out = _run(q, c)
        finally:
            drain._run = real
        assert not w.translation.exists()
    assert calls == ["build"] and code == 1
    assert "0 drained, 1 failed, 1 pending" in out
    line = next(ln for ln in out.splitlines() if VIDS[0] in ln and "build failed" in ln)
    assert "length_short on 50.0% of lines" in line, line


def test_a_build_refused_on_the_echo_fails_the_video_and_runs_no_tail() -> None:
    # A draft of another video's lines whose lengths fit, so length_short is quiet: only the echo
    # -- each record's first words of the English it was written for -- tells them apart. The
    # build child is the real script, run in process.
    import build_translation
    calls: list[str] = []

    def run(argv):
        if "build_translation.py" not in " ".join(argv):
            calls.append("tail")
            return 0, ""
        calls.append("build")
        out = io.StringIO()
        try:
            with contextlib.redirect_stdout(out):
                build_translation.main(argv[4:])
        except SystemExit as e:
            return (1, out.getvalue() + f"{e.code}\n") if e.code else (0, out.getvalue())
        return 0, out.getvalue()

    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        q, c = _setup(tmp)
        w = _work(tmp, VIDS[0])
        w.sentences.write_text(json.dumps(
            [{"id": i, "text": f"Sentence number {i} of the workstation video is about cooling.",
              "start": i, "end": i + 1} for i in range(10)]), encoding="utf-8")
        _draft(w, json.dumps([{"id": i, "en": "Step one of",
                               "text_ru": f"Шаг {i} рецепта: добавьте щепотку соли и перемешайте."}
                              for i in range(10)], ensure_ascii=False))
        _done(w)
        real = drain._run
        drain._run = run
        try:
            code, out = _run(q, c)
        finally:
            drain._run = real
        assert not w.translation.exists()
    assert calls == ["build"] and code == 1
    assert "0 drained, 1 failed, 1 pending" in out
    line = next(ln for ln in out.splitlines() if VIDS[0] in ln and "build failed" in ln)
    assert "10/10 lines carry an 'en'" in line and "ids 0-9 --" in line, line


def test_a_mux_child_halted_by_STOP_is_neither_drained_nor_failed() -> None:
    class _Proc:
        returncode = 3

        def poll(self):
            return 3

    pool = drain.MuxPool(width=2, admits=_admits(10))
    log = tempfile.TemporaryFile(mode="w+", encoding="utf-8")
    log.write("[stop] STOP file honored\n")
    pool.running["u"] = (_Proc(), log, 0)
    assert pool.reap() == [("u", None, "mux exit 3: [stop] STOP file honored")]


# --- the deadlines ------------------------------------------------------------
def _unmarked(work: WorkDir, n: int = 3) -> None:
    """A draft covering every id that its agent has not marked finished: `_done` makes it ready."""
    _sentences(work, n)
    _draft(work, json.dumps([{"id": i, "text_ru": "Привет."} for i in range(n)]))


def _watch(q: Path, c: Path, *deadlines: str, clock: _Clock, tail=None,
           pool=_FakeMuxes) -> tuple[int, str]:
    """The drain over queue `q` on a fake clock, polling every 10 s, with `tail` for drain_one."""
    real = drain.drain_one
    drain.drain_one = tail or (lambda url, work, stages, config, **_: (True, "tail"))
    try:
        return _main(["--queue", str(q), "--config", str(c), "--poll", "10", *deadlines],
                     pool=pool, clock=clock)
    finally:
        drain.drain_one = real


def test_a_video_that_becomes_ready_inside_another_videos_tail_is_drained() -> None:
    # Measured 2026-10-25: 7 of 25 videos were reported pending although each had been ready for
    # hours. Every one was unready when the sweep passed it, became ready while the sweep sat in a
    # later video's tail, and the deadline — checked right after that sweep — ended the loop.
    for deadline in ("--timeout", "--idle-timeout"):
        seen: list = []
        clock = _Clock()
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            q, c = _setup(tmp)
            early = _work(tmp, VIDS[0])
            _unmarked(early)
            _full_draft(_work(tmp, VIDS[1]), 3)

            def tail(url, work, stages, config, **_):
                seen.append(work.root.name)
                if work.root.name == VIDS[1]:
                    clock.now += 500                       # the tail outlasts the deadline,
                    _done(early)                           # and the earlier agent finishes under it
                return True, "tail"

            code, out = _watch(q, c, deadline, "100", clock=clock, tail=tail)
        assert seen == [VIDS[1], VIDS[0]], deadline
        assert "2 drained, 0 failed, 0 pending" in out and code == 0, deadline


def test_a_deadline_that_fires_gets_one_more_pass_and_the_loop_ends_only_on_an_empty_one() -> None:
    # The sweep reads the later video as unready, its agent finishes, the clock is read and the
    # deadline fires: without one more pass that video is pending while ready. And the pass that
    # drains it makes the EARLIER video ready behind its back, so one extra pass is not enough.
    for deadline, fired in (("--timeout", "[drain] timeout —"),
                            ("--idle-timeout", "[drain] idle timeout —")):
        seen: list = []
        clock = _Clock()
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            q, c = _setup(tmp)
            early, late = _work(tmp, VIDS[0]), _work(tmp, VIDS[1])
            _unmarked(early)
            _unmarked(late)

            def finish_late(clk):
                if clk.now > 100 and not late.translate_done.exists():
                    _done(late)

            def tail(url, work, stages, config, **_):
                seen.append(work.root.name)
                if work.root.name == VIDS[1]:
                    _done(early)
                return True, "tail"

            clock.on_read = finish_late
            code, out = _watch(q, c, deadline, "100", clock=clock, tail=tail)
        assert fired in out, deadline
        assert seen == [VIDS[1], VIDS[0]], deadline
        assert "2 drained, 0 failed, 0 pending" in out and code == 0, deadline


def test_idle_time_is_counted_from_the_last_activity_not_from_the_start() -> None:
    # The first tail ends at t=80 and the second video's agent finishes at t=150: 70 s of nothing,
    # under an idle timeout of 100. Counted from the start, the same 100 leaves it pending.
    clock = _Clock()
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        q, c = _setup(tmp)
        _full_draft(_work(tmp, VIDS[0]), 3)
        late = _work(tmp, VIDS[1])
        _unmarked(late)

        def finish_late(clk):
            if clk.now >= 150 and not late.translate_done.exists():
                _done(late)

        def tail(url, work, stages, config, **_):
            if work.root.name == VIDS[0]:
                clock.now += 80
            return True, "tail"

        clock.on_read = finish_late
        code, out = _watch(q, c, "--idle-timeout", "100", clock=clock, tail=tail)
    assert "2 drained, 0 failed, 0 pending" in out and code == 0
    assert "idle timeout —" not in out


class _SlowMuxes(drain.MuxPool):
    """MuxPool without children whose muxes all exit when `clock` reaches `until`; a blocking
    reap waits for that moment."""
    started: list = []
    clock: _Clock | None = None
    until = 0.0

    def start(self, url: str, need: int) -> None:
        self.running[url] = (None, None, need)

    def reap(self, block: bool = False):
        clock = _SlowMuxes.clock
        if block:
            clock.now = max(clock.now, _SlowMuxes.until)
        if clock.now < _SlowMuxes.until:
            return []
        out = [(u, True, "drained") for u in self.running]
        self.running.clear()
        return out


def test_a_running_mux_is_not_idle_time() -> None:
    # The first video's mux runs until t=300 and the second video's agent finishes at t=250. Had
    # the idle timeout of 100 fired under the mux, the drain would have stopped watching, waited
    # the mux out, and exited with a video pending that had been ready for the last 50 s of it.
    from overdub import host
    clock = _Clock()
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        q, c = _setup(tmp)
        with c.open("a", encoding="utf-8") as f:
            f.write("mux_concurrency = 2\n")
        _full_draft(_work(tmp, VIDS[0]), 3)
        late = _work(tmp, VIDS[1])
        _unmarked(late)

        def finish_late(clk):
            if clk.now >= 250 and not late.translate_done.exists():
                _done(late)

        clock.on_read = finish_late
        _SlowMuxes.clock, _SlowMuxes.until = clock, 300.0
        real_ram, host.available_ram = host.available_ram, lambda: 2**40
        try:
            code, out = _watch(q, c, "--idle-timeout", "100", clock=clock, pool=_SlowMuxes)
        finally:
            host.available_ram = real_ram
            _SlowMuxes.clock = None
    assert "2 drained, 0 failed, 0 pending" in out and code == 0
    assert "idle timeout —" not in out


def test_with_nothing_ready_the_idle_timeout_is_waited_out_and_every_video_is_pending() -> None:
    clock = _Clock()
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        q, c = _setup(tmp)
        for v in VIDS:
            _unmarked(_work(tmp, v))
        code, out = _watch(q, c, "--idle-timeout", "100", clock=clock)
    assert "0 drained, 0 failed, 2 pending" in out and code == 0
    assert "[drain] idle timeout — nothing became ready for 100s" in out
    assert 100 < clock.now <= 120                          # the timeout, plus at most two polls


def test_timeout_bounds_the_whole_run_and_both_of_its_lines_say_so() -> None:
    # The first video's agent finishes at t=90, so the idle clock restarts there and alone would
    # keep the drain watching past t=190. --timeout 150 ends the wait, whatever the idle clock says.
    clock = _Clock()
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        q, c = _setup(tmp)
        first = _work(tmp, VIDS[0])
        _unmarked(first)
        _unmarked(_work(tmp, VIDS[1]))

        def finish_first(clk):
            if clk.now >= 90 and not first.translate_done.exists():
                _done(first)

        clock.on_read = finish_first
        code, out = _watch(q, c, "--idle-timeout", "100", "--timeout", "150", clock=clock)
    assert "1 drained, 0 failed, 1 pending" in out and code == 0
    assert 150 < clock.now <= 170
    assert "[drain] timeout 150s: upper bound on the whole run, counted from the start" in out
    assert "[drain] timeout — 150s since the start, the upper bound on the whole run" in out
    assert "[drain] idle timeout 100s:" in out and "[drain] idle timeout —" not in out


def test_the_default_idle_timeout_outlasts_a_chunked_wave_and_the_run_bound_outlasts_both() -> None:
    args = drain.parse_args(["--url", URLS[0]])
    assert args.idle_timeout == 3 * 3600 > 7296            # the chunked wave of 2026-10-31
    assert args.timeout > args.idle_timeout


# --- the queue ----------------------------------------------------------------
def test_url_and_queue_are_alternatives_and_one_of_them_is_required() -> None:
    args = drain.parse_args(["--url", URLS[0]])
    assert args.url == URLS[0] and args.queue is None
    args = drain.parse_args(["--queue", "queue.txt"])
    assert args.queue == Path("queue.txt") and args.url is None
    for bad in ([], ["--url", URLS[0], "--queue", "queue.txt"]):
        try:
            with contextlib.redirect_stderr(io.StringIO()):
                drain.parse_args(bad)
        except SystemExit as e:
            assert e.code == 2, bad
        else:
            raise AssertionError(f"accepted {bad}")


def _no_queue_reader(path: Path) -> list[str]:
    raise AssertionError(f"read a queue file: {path}")


def test_url_watches_that_one_video_and_the_queue_form_reads_the_file() -> None:
    real = drain._read_queue
    drain._read_queue = _no_queue_reader
    try:
        assert drain.watched_urls(drain.parse_args(["--url", URLS[1]])) == [URLS[1]]
    finally:
        drain._read_queue = real
    with tempfile.TemporaryDirectory() as d:
        q, _c = _setup(Path(d))
        assert drain.watched_urls(drain.parse_args(["--queue", str(q)])) == URLS


def test_url_drains_one_video_with_no_queue_file() -> None:
    # A single-URL run has no queue.txt of its own: watching one anyway means draining whatever
    # a previous run left in it. Both videos are ready here and only the named one may be touched.
    seen: list = []
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        q, c = _setup(tmp)
        q.unlink()
        for v in VIDS:
            _full_draft(_work(tmp, v), 3)
        real_one, real_reader = drain.drain_one, drain._read_queue
        drain.drain_one = lambda url, work, stages, config, **_: (seen.append(url), (True, "tail"))[1]
        drain._read_queue = _no_queue_reader
        try:
            code, out = _main(["--url", URLS[1], "--config", str(c),
                               "--timeout", "0.2", "--poll", "0.01"])
        finally:
            drain.drain_one, drain._read_queue = real_one, real_reader
    assert seen == [URLS[1]]
    assert [u for u, _n in _FakeMuxes.started] == [URLS[1]]
    assert "watching 1 video(s)" in out
    assert "1 drained, 0 failed, 0 pending" in out and code == 0


def test_two_spellings_of_one_video_are_drained_once() -> None:
    # They share a workdir: drained twice, two background muxes would overwrite each other's
    # intermediate files there. The BOM is what Notepad and PowerShell put on line 1.
    from overdub.workdir import video_id
    alias = f"https://www.youtube.com/watch?v={VIDS[0]}"
    assert video_id(alias) == video_id(URLS[0])
    seen: list = []
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        q, c = _setup(tmp)
        q.write_text("﻿" + "\n".join([URLS[0], alias, URLS[1]]) + "\n", encoding="utf-8")
        for v in VIDS:
            _full_draft(_work(tmp, v), 3)
        real = drain.drain_one
        drain.drain_one = lambda url, work, stages, config, **_: (seen.append(url), (True, "tail"))[1]
        try:
            code, out = _run(q, c)
        finally:
            drain.drain_one = real
    assert seen == [URLS[0], URLS[1]]
    assert [u for u, _n in _FakeMuxes.started] == [URLS[0], URLS[1]]
    assert "2 drained, 0 failed, 0 pending" in out and "[dup ]" in out
    assert code == 0


# --- the config reaches every child -------------------------------------------
def test_every_child_reads_the_drains_config() -> None:
    # Without it the children read the root overdub.toml and work in ITS work_root: the tail
    # re-downloads into another tree, and mux builds an MKV from a workdir the drain never watched.
    argvs: list = []
    configs: list = []

    class Pool(_FakeMuxes):
        def start(self, url: str, need: int) -> None:
            configs.append(self.config)
            super().start(url, need)

    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        q, c = _setup(tmp)
        _full_draft(_work(tmp, VIDS[0]), 3)
        real = drain._run
        drain._run = lambda argv: (argvs.append(argv), (0, ""))[1]
        try:
            code, _out = _run(q, c, pool=Pool)
        finally:
            drain._run = real
        want = str(c.resolve())
    assert code == 0 and len(argvs) == 2                   # the build, then the tail
    for argv in argvs:
        assert argv[argv.index("--config") + 1] == want
    assert [str(p) for p in configs] == [want]


def test_a_background_mux_child_is_given_the_config() -> None:
    got: list = []

    class Popen:
        def __init__(self, argv, **kw):
            got.append(argv)

    real = drain.subprocess.Popen
    drain.subprocess.Popen = Popen
    try:
        pool = drain.MuxPool(width=1, admits=_admits(10), config=Path("C:/x/exp.toml"))
        pool.start(URLS[0], 0)
        pool.running[URLS[0]][1].close()
        bare = drain.MuxPool(width=1, admits=_admits(10))
        bare.start(URLS[1], 0)
        bare.running[URLS[1]][1].close()
    finally:
        drain.subprocess.Popen = real
    assert got[0][got[0].index("--config") + 1] == str(Path("C:/x/exp.toml"))
    assert got[0][-2:] == ["--only", "mux"]
    assert "--config" not in got[1]


# --- --subs-only --------------------------------------------------------------
def test_subs_only_children_run_the_build_and_one_subs_only_run_and_no_tail() -> None:
    # Without the flag on its children a video drained with --subs-only would get a dub. The flag
    # cannot ride on an --only list, so the build is followed by no tail child and the background
    # child is the video's whole `--subs-only` run; the shipped skip is not asked either.
    argvs: list = []
    pools: list = []

    class Pool(_FakeMuxes):
        def start(self, url: str, need: int) -> None:
            pools.append((self.subs_only, need))
            super().start(url, need)

    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        q, c = _setup(tmp)
        _full_draft(_work(tmp, VIDS[0]), 3)
        real_run, real_shipped = drain._run, drain.mux_stage.shipped_unchanged
        drain._run = lambda argv: (argvs.append(argv), (0, ""))[1]
        drain.mux_stage.shipped_unchanged = lambda work: "would have been skipped"
        try:
            code, out = _run(q, c, "--subs-only", pool=Pool)
        finally:
            drain._run, drain.mux_stage.shipped_unchanged = real_run, real_shipped
    assert code == 0, out
    assert len(argvs) == 1 and "build_translation.py" in " ".join(argvs[0])   # the build alone
    assert pools == [(True, 0)]
    assert "[skip]" not in out and "subs-only run started in the background" in out


def test_drain_one_with_subs_only_runs_the_build_and_nothing_after_it() -> None:
    ok, detail, calls = _drain_one_calls(draft_at=150, done=True, subs_only=True)
    assert ok is True and detail == "built"
    assert calls == ["build"]


def test_a_subs_only_background_child_runs_the_subs_only_mode() -> None:
    got: list = []

    class Popen:
        def __init__(self, argv, **kw):
            got.append(argv)

    real = drain.subprocess.Popen
    drain.subprocess.Popen = Popen
    try:
        pool = drain.MuxPool(width=1, admits=_admits(10), config=Path("C:/x/exp.toml"),
                             subs_only=True)
        pool.start(URLS[0], 0)
        pool.running[URLS[0]][1].close()
    finally:
        drain.subprocess.Popen = real
    assert got[0][got[0].index("--config") + 1] == str(Path("C:/x/exp.toml"))
    assert got[0][-1] == "--subs-only" and "--only" not in got[0]


# --- mux in the background ----------------------------------------------------
def test_the_tail_stops_before_mux_and_mux_runs_in_the_background() -> None:
    # mux needs no GPU, so it is split off the serial tail; the tail must still run every OTHER
    # stage, or a video would reach mux without its dub
    got: list = []
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        q, c = _setup(tmp)
        for v in VIDS:
            _full_draft(_work(tmp, v), 3)
        real = drain.drain_one
        drain.drain_one = lambda url, work, stages, config, **_: (got.append(list(stages)), (True, "tail"))[1]
        try:
            code, out = _run(q, c)
        finally:
            drain.drain_one = real
    assert code == 0
    assert "mux" not in got[0] and {"synthesize", "assemble", "separate"} <= set(got[0])
    assert [u for u, _n in _FakeMuxes.started] == URLS
    assert "2 drained, 0 failed, 0 pending" in out


def test_a_failed_background_mux_is_a_failed_video() -> None:
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        q, c = _setup(tmp)
        _full_draft(_work(tmp, VIDS[0]), 3)
        real = drain.drain_one
        drain.drain_one = lambda url, work, stages, config, **_: (True, "tail")
        _FakeMuxes.result = (False, "mux exit 1: encoder died")
        try:
            code, out = _run(q, c)
        finally:
            drain.drain_one = real
            _FakeMuxes.result = (True, "drained")
    assert code == 1
    assert "encoder died" in out and "0 drained, 1 failed, 1 pending" in out


def test_the_tail_needs_no_RAM_for_a_separate_that_will_skip() -> None:
    # separate is the largest single allocation in the pipeline: counted for a video whose separate
    # is a no-op, it held the tail back until the background muxes finished, for RAM nobody uses.
    from overdub.config import Config
    with tempfile.TemporaryDirectory() as d:
        w = _work(Path(d), VIDS[0])
        _sentences(w, 3)
        w.info_json.write_text(json.dumps({"duration": 1800}), encoding="utf-8")
        cfg = Config()
        assert drain.tail_ram_need(URLS[0], w, cfg) > 0   # bed mode, speech, no bed yet
        cfg.dub_mix = "duck"
        assert drain.tail_ram_need(URLS[0], w, cfg) == 0  # no bed wanted
        cfg.dub_mix = "bed"
        w.source_bed.write_bytes(b"")
        assert drain.tail_ram_need(URLS[0], w, cfg) == 0  # bed already separated


def _admits(free):
    """host.ram_admission's rule over a host reporting `free` bytes beyond the headroom (None:
    unreadable)."""
    from overdub import host
    real = host.available_ram
    host.available_ram = lambda: None if free is None else host._RAM_HEADROOM + free
    try:
        with contextlib.redirect_stderr(io.StringIO()):
            return host.ram_admission()
    finally:
        host.available_ram = real


def test_the_mux_pool_admits_by_ram_and_always_one() -> None:
    pool = drain.MuxPool(width=4, admits=_admits(10))
    assert pool.fits(50)                                   # nothing running: always admitted
    pool.running["a"] = (None, None, 6)
    assert pool.fits(4) and not pool.fits(5)               # 6 + 5 > 10
    # the next video's tail is checked the same way, but is never refused by the width cap
    pool.running["b"] = (None, None, 0)
    pool.width = 2
    assert pool.fits_beside(4) and not pool.fits_beside(5) and not pool.fits(0)
    pool = drain.MuxPool(width=1, admits=_admits(10))
    pool.running["a"] = (None, None, 0)
    assert not pool.fits(0)                                # the width cap holds under a budget


def test_unreadable_ram_runs_the_drain_serially() -> None:
    # The host contract is "a host we cannot read runs as before", and before the background pool
    # the drain muxed inline: no second mux, and no tail beside a running one.
    pool = drain.MuxPool(width=4, admits=_admits(None))
    assert pool.fits(10**12)                               # nothing running: still admitted
    pool.running["a"] = (None, None, 0)
    assert not pool.fits(0) and not pool.fits_beside(0)


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print(f"ok  {name}")
    print("all drain tests passed")
