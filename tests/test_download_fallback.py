"""Unit tests for the download stage's client fallback.

Run: .venv-asr/Scripts/python.exe -X utf8 tests/test_download_fallback.py   (or via pytest)

Filesystem only — no network, no yt-dlp, no ffmpeg. subprocess.run is replaced inside
overdub.stages.download, so the fake has to do what `check=True` would: a failing yt-dlp call
RAISES CalledProcessError here, because nothing else turns an exit code into an exception.

What is pinned:

  ONE MORE ATTEMPT, NOT A LOOP — a failed fetch with the pinned client is followed by exactly one
    yt-dlp process on the default client chain, and a second failure propagates.
  A SEPARATE PROCESS, NOT A POOLED CLIENT LIST — the second argv is the first minus the client
    pin; it never names two clients in one call.
  THE STAMP NAMES THE CLIENT THAT DELIVERED — detail.download.client, written only on success.
  THE FAILED ATTEMPT'S SCRAPS DO NOT REACH THE SECOND ONE — in audio mode a partial file or a
    sidecar left by the first attempt would trip the one-file invariant or be renamed into
    source.info.json in place of the fresh one; in video mode its per-format files would stay
    as orphans and its sidecar would sit beside the delivering fetch's own under the other name.
    What was in the workdir before the fetch is not a scrap and survives.
"""

from __future__ import annotations

import contextlib
import io
import json
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from overdub import runreport, workdir  # noqa: E402
from overdub.config import Config  # noqa: E402
from overdub.pipeline import Context  # noqa: E402
from overdub.stages import download as dl  # noqa: E402
from overdub.stages.download import DownloadStage  # noqa: E402
from overdub.workdir import WorkDir  # noqa: E402

URL = "https://youtu.be/vid00000001"
PIN = ["--extractor-args", "youtube:player_client=web_embedded"]


def _ctx(tmp: Path) -> Context:
    cfg = Config()
    cfg.work_root = tmp / "work"
    cfg.output_dir = tmp / "out"
    cfg.work_root.mkdir(parents=True, exist_ok=True)
    return Context(url=URL, cfg=cfg, work=WorkDir.for_url(URL, cfg.work_root))


def _quiet(fn, *a, **kw):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
        return fn(*a, **kw), buf.getvalue()


def _fetch(argv, *, ext: str, info: dict | None = None) -> None:
    """What a successful yt-dlp leaves behind for this argv's -o template."""
    out = Path(argv[argv.index("-o") + 1])
    media = Path(str(out).replace("%(ext)s", ext))
    media.write_bytes(b"\0" * 4096)
    (media.parent / f"{media.name}.info.json").write_text(
        json.dumps(info or {"title": "Fetched Title", "duration": 2530.0}), encoding="utf-8")


def _fake(calls, outcomes, *, seen=None):
    """subprocess.run stand-in. `outcomes` is consumed one per yt-dlp call: a callable runs with
    the argv and then the call fails (it is the failed attempt's scraps), a string is the
    extension a successful fetch writes, an (extension, sidecar) pair also sets the sidecar.
    ffmpeg always succeeds. `seen` collects the `source.*` names on disk as each yt-dlp call
    STARTS — what that process would find."""
    queue = list(outcomes)

    def run(argv, **kw):
        if argv[0] != "yt-dlp":
            Path(argv[-1]).write_bytes(b"RIFFfake")
            return subprocess.CompletedProcess(argv, 0)
        calls.append(list(argv))
        if seen is not None:
            root = Path(argv[argv.index("-o") + 1]).parent
            seen.append(sorted(p.name for p in root.glob("source.*")))
        outcome = queue.pop(0)
        if callable(outcome):
            outcome(argv)
            raise subprocess.CalledProcessError(1, argv)
        ext, info = outcome if isinstance(outcome, tuple) else (outcome, None)
        _fetch(argv, ext=ext, info=info)
        return subprocess.CompletedProcess(argv, 0)

    return run


@contextlib.contextmanager
def _patched(run):
    real_run, real_tool = dl.subprocess.run, dl._tool_exe
    dl.subprocess.run = run
    dl._tool_exe = lambda name: name
    try:
        yield
    finally:
        dl.subprocess.run = real_run
        dl._tool_exe = real_tool


@contextlib.contextmanager
def _size_probe(probe):
    """The ffprobe size call replaced for the block — a (width, height) pair is the answer it
    gives, a callable is called instead. No test here may depend on ffprobe being installed."""
    real = workdir.probe_video_size
    workdir.probe_video_size = probe if callable(probe) else (lambda path: probe)
    try:
        yield
    finally:
        workdir.probe_video_size = real


def _client(ctx: Context):
    doc = json.loads((ctx.work.root / "timings.json").read_text(encoding="utf-8"))
    return doc["detail"]["download"]["client"]


def _nothing(_argv) -> None:
    pass


# --- video mode -----------------------------------------------------------------

def test_a_failed_pinned_fetch_gets_one_attempt_on_the_default_client() -> None:
    calls: list = []
    with tempfile.TemporaryDirectory() as d:
        ctx = _ctx(Path(d))
        with _patched(_fake(calls, [_nothing, "mkv"])):
            _quiet(DownloadStage().run, ctx)
        assert len(calls) == 2, calls
        first, second = calls
        i = first.index(PIN[0])
        assert first[i:i + 2] == PIN
        # the same request minus the pin, never a second client pooled into one call
        assert second == first[:i] + first[i + 2:]
        assert "--extractor-args" not in second
        assert ctx.work.source_video.exists() and ctx.work.source_audio.exists()
        assert _client(ctx) == "default"


def test_a_clean_fetch_runs_once_and_names_the_pinned_client() -> None:
    calls: list = []
    with tempfile.TemporaryDirectory() as d:
        ctx = _ctx(Path(d))
        with _patched(_fake(calls, ["mkv"])):
            _quiet(DownloadStage().run, ctx)
        assert len(calls) == 1, calls
        assert _client(ctx) == "web_embedded"


def test_two_failures_propagate_after_exactly_two_attempts() -> None:
    calls: list = []
    with tempfile.TemporaryDirectory() as d:
        ctx = _ctx(Path(d))
        with _patched(_fake(calls, [_nothing, _nothing])):
            try:
                _quiet(DownloadStage().run, ctx)
            except subprocess.CalledProcessError:
                pass
            else:
                raise AssertionError("a fetch that failed on both clients did not raise")
        assert len(calls) == 2, calls
        assert not ctx.work.source_audio.exists()
        # no fetch, no claim about which client delivered one
        assert not (ctx.work.root / "timings.json").exists()


def test_only_a_ytdlp_exit_code_triggers_the_second_attempt() -> None:
    # A missing binary or a dead disk is not a client problem; asking another client would
    # only repeat the failure and bury its message under a second one.
    calls: list = []

    def run(argv, **kw):
        calls.append(list(argv))
        raise OSError("disk gone")

    with tempfile.TemporaryDirectory() as d:
        ctx = _ctx(Path(d))
        with _patched(run):
            try:
                _quiet(DownloadStage().run, ctx)
            except OSError:
                pass
            else:
                raise AssertionError("an OSError from the fetch was swallowed")
    assert len(calls) == 1, calls


def _video_scraps(argv) -> None:
    """A fetch that picked 1080p, finished the video stream and died with 403 on the audio."""
    root = Path(argv[argv.index("-o") + 1]).parent
    (root / "source.info.json").write_text(
        json.dumps({"title": "T", "duration": 60.0, "width": 1920, "height": 1080}),
        encoding="utf-8")
    (root / "source.f399.mp4").write_bytes(b"\0" * 9000)
    (root / "source.f251.webm.part").write_bytes(b"\0" * 10)
    (root / "source.f251.webm.ytdl").write_bytes(b"{}")
    (root / "source.webp").write_bytes(b"\0" * 10)


def test_the_failed_video_attempt_leaves_nothing_for_the_second() -> None:
    calls: list = []
    seen: list = []
    low = {"title": "T", "duration": 60.0, "width": 640, "height": 360}
    with tempfile.TemporaryDirectory() as d:
        ctx = _ctx(Path(d))
        with _patched(_fake(calls, [_video_scraps, ("mkv", low)], seen=seen)):
            _quiet(DownloadStage().run, ctx)
        assert seen == [[], []], seen                    # the second process starts clean
        # ...so the only sidecar is the delivering fetch's, and it alone answers for the height
        assert not ctx.work.info_json.exists()
        assert not ctx.work.info_is_ambiguous()
        assert not list(ctx.work.root.glob("source.f*"))
        ctx.work.translation.write_text(json.dumps([{"id": 0, "status": "ok"}]),
                                        encoding="utf-8")

        def forbidden(path):
            raise AssertionError(f"ffprobe was asked for the size of {path}")

        with _size_probe(forbidden):
            run = runreport.build_run_report(ctx.work, ctx.cfg)
    assert run["download"] == {"client": "default", "width": 640, "height": 360,
                               "height_source": "info_json"}
    assert run["degraded"] == ["low_resolution_360p"], run["degraded"]


def test_a_container_finished_by_the_failed_attempt_is_not_kept() -> None:
    # Kept, the second process would report it already downloaded and write a sidecar for the
    # formats IT selected — a 1080p description over whatever the first attempt fetched.
    calls: list = []
    seen: list = []

    def finished_then_failed(argv) -> None:
        _fetch(argv, ext="mkv", info={"title": "T", "duration": 60.0, "height": 360})

    with tempfile.TemporaryDirectory() as d:
        ctx = _ctx(Path(d))
        with _patched(_fake(calls, [finished_then_failed, "mkv"], seen=seen)):
            _quiet(DownloadStage().run, ctx)
    assert seen == [[], []], seen


def test_a_promoted_video_keeps_its_title_and_duration_when_both_attempts_fail() -> None:
    # A video promoted from an audio-only pass: that pass left source.wav and source.info.json.
    # The failed first attempt REWRITES source.info.json with its own — yt-dlp writes the sidecar
    # before the media — so clearing "what the attempt wrote" by deletion would take the only
    # record of the title and the duration with it. When the second attempt fails as well, the
    # workdir must still name both: the audio pass's sidecar comes back, byte for byte.
    calls: list = []
    seen: list = []
    audio_pass = json.dumps({"title": "From The Audio Pass", "duration": 60.0})

    def rewrote_the_sidecar(argv) -> None:
        root = Path(argv[argv.index("-o") + 1]).parent
        (root / "source.info.json").write_text(
            json.dumps({"title": "From The Audio Pass", "duration": 60.0,
                        "width": 1920, "height": 1080, "format_id": "399+251"}),
            encoding="utf-8")
        (root / "source.f399.mp4.part").write_bytes(b"\0" * 10)

    with tempfile.TemporaryDirectory() as d:
        ctx = _ctx(Path(d))
        ctx.work.source_audio.write_bytes(b"AUDIO PASS WAV")
        ctx.work.info_json.write_text(audio_pass, encoding="utf-8")
        with _patched(_fake(calls, [rewrote_the_sidecar, _nothing], seen=seen)):
            try:
                _quiet(DownloadStage().run, ctx)
            except subprocess.CalledProcessError:
                pass
            else:
                raise AssertionError("a fetch that failed on both clients did not raise")
        assert len(calls) == 2, calls
        # the second process finds the workdir as the fetch found it: no partial, the old sidecar
        assert seen == [["source.info.json", "source.wav"]] * 2, seen
        assert ctx.work.info_json.read_text(encoding="utf-8") == audio_pass
        assert ctx.work.info()["title"] == "From The Audio Pass"
        assert ctx.work.source_duration() == 60.0
        assert ctx.work.source_audio.read_bytes() == b"AUDIO PASS WAV"


def test_a_sidecar_the_failed_attempt_created_is_removed_not_restored() -> None:
    # Nothing was there before the fetch, so there is nothing to put back: the attempt's own
    # sidecar describes formats that were never delivered and goes with its other files.
    calls: list = []
    with tempfile.TemporaryDirectory() as d:
        ctx = _ctx(Path(d))
        with _patched(_fake(calls, [_video_scraps, _nothing])):
            try:
                _quiet(DownloadStage().run, ctx)
            except subprocess.CalledProcessError:
                pass
        assert not ctx.work.info_json.exists()
        assert ctx.work.info() is None


# --- audio mode -----------------------------------------------------------------

def test_audio_mode_gets_the_same_fallback() -> None:
    calls: list = []

    def scraps(argv) -> None:
        # m4a sorts BEFORE the webm the second attempt fetches, so an uncleared sidecar is the
        # one the stage would pick up, and the partial file is a second media candidate.
        root = Path(argv[argv.index("-o") + 1]).parent
        (root / "source.audio.m4a.part").write_bytes(b"\0" * 100)
        (root / "source.audio.m4a.info.json").write_text(
            json.dumps({"title": "Stale Attempt"}), encoding="utf-8")

    with tempfile.TemporaryDirectory() as d:
        ctx = _ctx(Path(d))
        with _patched(_fake(calls, [scraps, "webm"])):
            _quiet(DownloadStage(audio_only=True).run, ctx)
        assert len(calls) == 2, calls
        first, second = calls
        i = first.index(PIN[0])
        assert second == first[:i] + first[i + 2:]
        assert second[second.index("-f") + 1] == "bestaudio"
        assert ctx.work.source_audio.exists()
        assert not ctx.work.source_video.exists()            # still never a container
        assert not list(ctx.work.root.glob("source.audio.*"))
        info = json.loads(ctx.work.info_json.read_text(encoding="utf-8"))
        assert info == {"title": "Fetched Title", "duration": 2530.0}, info
        assert _client(ctx) == "default"


def test_another_host_keeps_its_format_fallback_on_the_second_attempt() -> None:
    # The second process asks for what the first did, the format choice included: only the
    # client pin is dropped, and for a host other than YouTube that choice is `bestaudio/best`.
    calls: list = []
    url = "https://example.com/podcast/episode-12.mp3"
    with tempfile.TemporaryDirectory() as d:
        ctx = _ctx(Path(d))
        ctx = Context(url=url, cfg=ctx.cfg, work=WorkDir.for_url(url, ctx.cfg.work_root))
        with _patched(_fake(calls, [_nothing, "mp3"])):
            _quiet(DownloadStage(audio_only=True).run, ctx)
        first, second = calls
        i = first.index(PIN[0])
        assert second == first[:i] + first[i + 2:]
        assert first[first.index("-f") + 1] == second[second.index("-f") + 1] == "bestaudio/best"
        assert ctx.work.source_audio.exists() and _client(ctx) == "default"


# --- the stamp reaches run.json -------------------------------------------------

def test_the_client_reaches_run_json() -> None:
    calls: list = []
    with tempfile.TemporaryDirectory() as d:
        ctx = _ctx(Path(d))
        with _patched(_fake(calls, [_nothing, "mkv"])):
            _quiet(DownloadStage().run, ctx)
        ctx.work.translation.write_text(json.dumps([{"id": 0, "status": "ok"}]),
                                        encoding="utf-8")
        with _size_probe((1920, 1080)):
            run = runreport.build_run_report(ctx.work, ctx.cfg)
        assert run["timings"]["detail"]["download"]["client"] == "default", run["timings"]
        assert run["download"]["client"] == "default", run["download"]
        on_disk = json.loads((ctx.work.root / "run.json").read_text(encoding="utf-8"))
        assert on_disk["timings"]["detail"]["download"]["client"] == "default"


def test_an_audio_only_fetch_is_never_checked_for_height() -> None:
    # The mode writes no container, so there is no resolution to be low. The sidecar here
    # carries a height on purpose and the probe is forbidden: neither may be consulted.
    calls: list = []

    def fetch_with_height(argv, **kw):
        if argv[0] != "yt-dlp":
            Path(argv[-1]).write_bytes(b"RIFFfake")
            return subprocess.CompletedProcess(argv, 0)
        calls.append(list(argv))
        media = Path(argv[argv.index("-o") + 1].replace("%(ext)s", "webm"))
        media.write_bytes(b"\0" * 4096)
        (media.parent / f"{media.name}.info.json").write_text(
            json.dumps({"title": "T", "duration": 60.0, "width": 640, "height": 360}),
            encoding="utf-8")
        return subprocess.CompletedProcess(argv, 0)

    def forbidden(path):
        raise AssertionError(f"ffprobe was asked for the size of {path}")

    with tempfile.TemporaryDirectory() as d:
        ctx = _ctx(Path(d))
        with _patched(fetch_with_height):
            _quiet(DownloadStage(audio_only=True).run, ctx)
        assert json.loads(ctx.work.info_json.read_text(encoding="utf-8"))["height"] == 360
        ctx.work.translation.write_text(json.dumps([{"id": 0, "status": "ok"}]),
                                        encoding="utf-8")
        with _size_probe(forbidden):
            run = runreport.build_run_report(ctx.work, ctx.cfg)
    assert run["download"] == {"client": "web_embedded", "width": None, "height": None,
                               "height_source": "none"}
    assert run["degraded"] == [] and run["needs_triage"] is False


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print(f"ok  {name}")
    print("all download fallback tests passed")
