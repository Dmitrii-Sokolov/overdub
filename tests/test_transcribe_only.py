"""Unit tests for `--transcribe-only` = download (AUDIO ONLY) → transcribe → stop.

Run: .venv-asr/Scripts/python.exe -X utf8 tests/test_transcribe_only.py   (or via pytest)

Filesystem only — no GPU, no network, no ffmpeg, no yt-dlp, no media. subprocess.run is
monkeypatched inside overdub.stages.download and writes plausible files, so what is under test
is the CONTRACT (which argv, which artifacts, which gate) and never a real fetch.

The failure classes guarded here, in the order they would actually bite:

  SILENT FULL DOWNLOAD — on YouTube `-f bestaudio` must carry no '/best' tail. The fallback
    pulls a progressive VIDEO stream at ~20x the bytes, i.e. the mode doing the exact thing it
    exists to prevent. Another host gets `bestaudio/best`, since a podcast page or a Vimeo video
    may have no audio-only format at all, and a fetch that fell back says so with a `[warn]`.
  DESYNCHRONIZED MODE — a truncated stage list with a FULL download (100 GB for a transcript
    pass) or a full list with an audio-only download (mux fails eight hours in).
    transcribe_only_stages constructs both facts in one expression; the stage-list tests pin
    that they stay one fact.
  TORN source.wav — both done() gates are bare existence checks, so an interrupted extraction
    leaves a truncated wav that every later resume accepts as complete. This mode's gate is the
    first in the pipeline with no sibling artifact to contradict it.
  A NO-OP FLAG — --transcribe-only beside --only or --repair-asr would silently do nothing at 2am.
  A LOST TRANSCRIPT ON PROMOTION — the re-download rewrites source.wav; nothing downstream may
    notice, and sentences.json must survive untouched or the transcript pass paid for nothing.
"""

from __future__ import annotations

import contextlib
import io
import json
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from overdub import cli  # noqa: E402
from overdub.config import Config  # noqa: E402
from overdub.pipeline import Context, run_pipeline  # noqa: E402
from overdub.stages import all_stages, transcribe_only_stages  # noqa: E402
from overdub.stages.download import DownloadStage  # noqa: E402
from overdub.stages.transcribe import TranscribeStage  # noqa: E402
from overdub.workdir import WorkDir  # noqa: E402

VIDS = [f"vid0000000{i}" for i in (1, 2, 3)]     # exactly 11 chars, or video_id() falls
URLS = [f"https://youtu.be/{v}" for v in VIDS]   # through to its url-hash branch
URL = URLS[0]


def _quiet(fn, *a, **kw):
    """The modes print their whole report; a test log does not need it."""
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
        out = fn(*a, **kw)
    return out, buf.getvalue()


def _exits(fn, *a, **kw) -> bool:
    try:
        _quiet(fn, *a, **kw)
    except SystemExit:
        return True
    return False


def _usage_error(fn, *a, **kw) -> str:
    """argv that must die at the argparse gate. Returns the captured stderr.

    Deliberately NOT _exits: every guarded path in main() ends in sys.exit(), so "it raised
    SystemExit" is true whether or not the guard exists. Drop (args.transcribe_only,
    "--transcribe-only") from the repair-exclusion tuple and control reaches
    sys.exit(_run_repair(...)) — which, on a workdir with no sentences.json and ids=None, calls
    the missing transcript a legitimate '[skip]' and returns 0. _exits() reports True either
    way: a green test for a deleted feature, i.e. the exact silent no-op this file's docstring
    forbids. argparse exits 2 and _run_repair only ever returns 0/1/3, so the CODE separates
    them; the message is asserted too, so the test pins WHICH guard fired rather than merely
    "some usage error".
    """
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
        try:
            fn(*a, **kw)
        except SystemExit as e:
            code = e.code
        else:
            raise AssertionError("expected a usage error, but the call returned normally")
    assert code == 2, f"expected argparse's exit code 2, got {code!r} — the guard did not fire"
    return buf.getvalue()


def _cfg(tmp: Path) -> Config:
    cfg = Config()
    cfg.work_root = tmp / "work"
    cfg.output_dir = tmp / "out"
    cfg.work_root.mkdir(parents=True, exist_ok=True)
    return cfg


def _cfg_file(tmp: Path) -> Path:
    """A real TOML pointing work_root/output_dir INTO tmp.

    Load-bearing: Config() defaults work_root to ./work, and any test that reaches _run_one
    goes through WorkDir.for_url → mkdir(parents=True). Without this every such test would
    quietly pollute the repo's real work/ directory.

    `download_concurrency = 1` turns the download PREFETCH off for every test driving main from
    here, and that is deliberate rather than convenient. These tests assert the SWEEP's traversal
    order against fake stages whose done() never becomes True, so a pre-pass would show up as a
    second run of every download and drown the property under test. A real download stage makes
    the sweep's pass a `[skip]`, which is why this only ever bites the fakes. The prefetch has its
    own tests in test_batch_order.py.
    """
    p = tmp / "overdub.toml"
    root = str(tmp / "work").replace("\\", "/")
    out = str(tmp / "out").replace("\\", "/")
    p.write_text(f'work_root = "{root}"\noutput_dir = "{out}"\ndownload_concurrency = 1\n',
                 encoding="utf-8")
    return p


def _ctx(tmp: Path, *, url: str = URL) -> Context:
    cfg = _cfg(tmp)
    return Context(url=url, cfg=cfg, work=WorkDir.for_url(url, cfg.work_root))


def _sentences(work: WorkDir, n: int = 3) -> None:
    work.sentences.write_text(json.dumps(
        [{"id": i, "text": f"s{i}", "start": float(i), "end": float(i) + 1.0} for i in range(n)],
        ensure_ascii=False), encoding="utf-8")


class _Recorder:
    """Stands in for a batch driver: records the kwargs main() dispatched with, returns 0."""

    def __init__(self) -> None:
        self.calls: list = []

    def __call__(self, urls, cfg, **kw):
        self.calls.append((list(urls), kw))
        return 0


class FakeStage:
    """Full Stage protocol, appending (stage, video) to a shared trace. done() probes are
    recorded as 3-tuples so "never even PROBED" is assertable, not merely "never ran"."""

    def __init__(self, name, trace):
        self.name, self._trace = name, trace

    def done(self, ctx) -> bool:
        self._trace.append(("done?", self.name, ctx.work.root.name))
        return False

    def run(self, ctx) -> None:
        self._trace.append((self.name, ctx.work.root.name))


def _runs(trace) -> list:
    return [t for t in trace if len(t) == 2]


# --- CLI contract -------------------------------------------------------------------

def test_transcribe_only_with_only_is_a_usage_error() -> None:
    # Not merely "it exited": the guard must fire BEFORE any side effect, so the work_root the
    # config names must not exist afterwards. --only cannot express an audio-only download, so
    # honouring the composition would deliver the mode's opposite.
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        cfgp = tmp / "overdub.toml"
        root = str(tmp / "work").replace("\\", "/")
        cfgp.write_text(f'work_root = "{root}"\n', encoding="utf-8")
        assert _exits(cli.main, [URL, "--transcribe-only", "--only", "transcribe",
                                 "--config", str(cfgp)])
        assert not (tmp / "work").exists()


def test_transcribe_only_with_repair_asr_is_a_usage_error() -> None:
    # Repair runs no stages, so --transcribe-only beside it is a flag that silently does nothing.
    # Both orderings, because argparse order must not decide whether a no-op is caught.
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        cfgp = _cfg_file(tmp)
        for argv in ([URL, "--transcribe-only", "--repair-asr", "auto"],
                     [URL, "--repair-asr", "auto", "--transcribe-only"]):
            err = _usage_error(cli.main, argv + ["--config", str(cfgp)])
            assert "--transcribe-only does not apply to --repair-asr" in err
        # fires before any side effect — the unguarded fall-through reaches WorkDir.for_url,
        # which mkdirs. Mirrors the --only test's assertion.
        assert not (tmp / "work").exists()


def test_transcribe_only_with_force_is_legal() -> None:
    # --force with --transcribe-only re-runs BOTH stages (run_pipeline bypasses done() for the
    # whole list), not just the fetch. Legal, and the help text says so.
    rec = _Recorder()
    real = cli._run_batch_stage_major
    cli._run_batch_stage_major = rec
    try:
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            q = tmp / "queue.txt"
            q.write_text("\n".join(URLS), encoding="utf-8")
            assert _exits(cli.main, ["--batch", str(q), "--transcribe-only", "--force",
                                     "--config", str(_cfg_file(tmp))])
    finally:
        cli._run_batch_stage_major = real
    assert len(rec.calls) == 1
    assert rec.calls[0][1]["transcribe_only"] is True and rec.calls[0][1]["force"] is True


def test_transcribe_only_with_video_major_and_no_batch_is_still_a_usage_error() -> None:
    # --transcribe-only must not sneak a single-video run past the --video-major guard.
    with tempfile.TemporaryDirectory() as d:
        cfgp = _cfg_file(Path(d))
        assert _exits(cli.main, [URL, "--transcribe-only", "--video-major",
                                 "--config", str(cfgp)])


def test_transcribe_only_single_url_reaches_the_driver() -> None:
    seen: list = []
    real = cli._run_one
    cli._run_one = lambda url, cfg, **kw: seen.append((url, kw)) or None
    try:
        with tempfile.TemporaryDirectory() as d:
            _quiet(cli.main, [URL, "--transcribe-only", "--config", str(_cfg_file(Path(d)))])
    finally:
        cli._run_one = real
    assert len(seen) == 1
    assert seen[0][0] == URL and seen[0][1]["transcribe_only"] is True


# --- stage list ---------------------------------------------------------------------

def test_stage_list_is_download_transcribe_diarize() -> None:
    # diarize belongs to the transcript pass: a multi-speaker re-cut of sentences.json after the
    # translate wave would throw that wave's translation away
    assert ([s.name for s in transcribe_only_stages(Config())]
            == ["download", "transcribe", "diarize"])


def test_stage_list_is_a_strict_prefix_of_all_stages() -> None:
    # A promoted video re-enters the FULL pipeline on the artifacts these two produced. If the
    # truncated list ever stops being a prefix, promotion resumes onto a workdir built by a
    # different sequence and the fast-skips stop meaning what they say.
    cfg = Config()
    short = [s.name for s in transcribe_only_stages(cfg)]
    assert short == [s.name for s in all_stages(cfg)][:len(short)]


def test_transcribe_only_download_is_audio_only_and_the_full_one_is_not() -> None:
    # The desynchronization guard: truncated list + full download = 100 GB for a transcript
    # pass; full list + audio-only download = mux failing at the end of an eight-hour run.
    cfg = Config()
    assert transcribe_only_stages(cfg)[0].audio_only is True
    assert all_stages(cfg)[0].audio_only is False


def test_transcribe_only_diarize_keeps_a_finished_dub_and_the_full_one_does_not() -> None:
    # a transcript is a read: it must not cost the dub. The full run is the one that may re-cut.
    cfg = Config()
    assert transcribe_only_stages(cfg)[2].keep_dub is True
    assert next(s for s in all_stages(cfg) if s.name == "diarize").keep_dub is False


def test_extract_wav_takes_the_first_audio_track() -> None:
    # our own MKV: a:0 is the original, a:1 the dub, and ffmpeg's unmapped pick follows the dub's
    # default flag, so a local dubbed file would come back as a transcript of the Russian voice
    from overdub.stages import download

    with tempfile.TemporaryDirectory() as d, \
            mock.patch.object(download.subprocess, "run") as run, \
            mock.patch.object(download, "replace_retry"), \
            mock.patch.object(download, "_tool_exe", return_value="ffmpeg"):
        download._extract_wav(Path(d) / "in.mkv", Path(d) / "out.wav")
    argv = run.call_args.args[0]
    assert argv[argv.index("-map") + 1] == "0:a:0", argv


def test_transcribe_only_runs_no_stage_after_transcribe() -> None:
    """Through cli.main, so what is pinned is that main SELECTS the truncated list.

    Patching cli.transcribe_only_stages (not cli.all_stages) is the point: patching the latter
    would leave the mode untested and the assertion green.
    """
    trace: list = []
    short = [FakeStage(n, trace) for n in ("download", "transcribe")]
    full = short + [FakeStage(n, trace) for n in
                    ("translate", "synthesize", "verify", "assemble", "separate", "mux")]
    real_short, real_all = cli.transcribe_only_stages, cli.all_stages
    cli.transcribe_only_stages = lambda cfg: short
    cli.all_stages = lambda cfg: full
    try:
        with tempfile.TemporaryDirectory() as d:
            _quiet(cli.main, [URL, "--transcribe-only", "--config", str(_cfg_file(Path(d)))])
    finally:
        cli.transcribe_only_stages, cli.all_stages = real_short, real_all
    assert _runs(trace) == [("download", VIDS[0]), ("transcribe", VIDS[0])]
    # not even a done() PROBE for a later stage — an --only composition would have swept all 8
    assert not [t for t in trace if len(t) == 3 and t[1] not in ("download", "transcribe")]


# --- download gate ------------------------------------------------------------------

def test_video_gate_requires_both_artifacts() -> None:
    with tempfile.TemporaryDirectory() as d:
        ctx = _ctx(Path(d))
        st = DownloadStage()
        ctx.work.source_audio.write_bytes(b"wav")
        assert st.done(ctx) is False                     # wav alone is not a video
        ctx.work.source_audio.unlink()
        ctx.work.source_video.write_bytes(b"mkv")
        assert st.done(ctx) is False                     # mkv alone is not enough either
        ctx.work.source_audio.write_bytes(b"wav")
        assert st.done(ctx) is True


def test_audio_gate_is_satisfied_by_source_wav_alone() -> None:
    with tempfile.TemporaryDirectory() as d:
        ctx = _ctx(Path(d))
        ctx.work.source_audio.write_bytes(b"wav")
        assert DownloadStage(audio_only=True).done(ctx) is True
        assert not ctx.work.source_video.exists()


def test_audio_download_fast_skips_when_source_wav_exists() -> None:
    # Resume: a second --transcribe-only pass over the same queue must cost seconds, not a
    # re-fetch.
    with tempfile.TemporaryDirectory() as d:
        ctx = _ctx(Path(d))
        ctx.work.source_audio.write_bytes(b"wav")
        st = DownloadStage(audio_only=True)

        def boom(_ctx):
            raise AssertionError("audio download re-ran despite source.wav being present")

        st.run = boom
        _, out = _quiet(run_pipeline, ctx, [st])
    assert "[skip] download" in out


# --- download argv / artifacts ------------------------------------------------------

def _fake_ytdlp(calls, tmp_root: Path, *, ext: str = "webm", sidecar: bool = True,
                extra: list[str] | None = None, info: dict | None = None):
    """subprocess.run stand-in: records argv and writes what the real tool would leave behind."""
    def run(argv, **kw):
        calls.append(list(argv))
        if argv[0] == "yt-dlp":
            out = Path(argv[argv.index("-o") + 1])
            media = Path(str(out).replace("%(ext)s", ext))
            media.write_bytes(b"\0" * 1234567)
            if sidecar:
                (media.parent / f"{media.name}.info.json").write_text(
                    json.dumps(info or {"title": "Fetched Title", "duration": 2530.0}),
                    encoding="utf-8")
            for name in (extra or []):
                (media.parent / name).write_bytes(b"\0" * 10)
        else:                                            # ffmpeg
            Path(argv[-1]).write_bytes(b"RIFFfake")
        return subprocess.CompletedProcess(argv, 0)
    return run


def _with_fake_subprocess(fn):
    """Swap subprocess.run inside the download module only — nothing else in the process.

    _tool_exe is neutralized to identity for the same reason subprocess.run is faked: the
    real resolver probes the HOST's venv/PATH (this file's contract is "no yt-dlp, no
    ffmpeg installed"), and every assertion below keys on the bare tool name in argv[0].
    The resolver itself is covered by tests/test_download_preflight.py."""
    from overdub.stages import download as dl
    real = dl.subprocess.run
    real_tool = dl._tool_exe
    dl._tool_exe = lambda name: name
    try:
        return fn(dl)
    finally:
        dl.subprocess.run = real
        dl._tool_exe = real_tool


def test_audio_ytdlp_argv() -> None:
    calls: list = []
    with tempfile.TemporaryDirectory() as d:
        ctx = _ctx(Path(d))

        def body(dl):
            dl.subprocess.run = _fake_ytdlp(calls, ctx.work.root)
            _quiet(DownloadStage(audio_only=True).run, ctx)

        _with_fake_subprocess(body)
        yt = next(c for c in calls if c[0] == "yt-dlp")
        fmt = yt[yt.index("-f") + 1]
        assert fmt == "bestaudio"
        # '/best' would silently pull a full progressive VIDEO stream — the mode's opposite,
        # at ~20x the bytes. A hard FAIL is the correct outcome for a source without an
        # audio-only format.
        assert "/best" not in fmt and "/b" not in fmt
        assert "--merge-output-format" not in yt
        assert yt[yt.index("-o") + 1].endswith("source.audio.%(ext)s")
        assert not ctx.work.source_video.exists()        # never a container
        assert ctx.work.source_audio.exists()
        # Retries are part of the contract, not an incidental flag: a 12-video batch arrives at
        # YouTube as one burst (stage-major hoists every download into the first minutes), and
        # the two videos lost that way on 2026-07-20 both succeeded on a plain re-run. Backing
        # off inside the run spends seconds to save a human-initiated retry.
        assert yt[yt.index("--retries") + 1] == "10"
        assert yt[yt.index("--extractor-retries") + 1] == "5"
        assert yt[yt.index("--retry-sleep") + 1].startswith("exp=")
        # a `watch?v=X&list=…` queue line must fetch X alone, not the playlist over one workdir
        assert "--no-playlist" in yt
        assert "--write-thumbnail" not in yt and "--convert-thumbnails" not in yt


def _audio_fetch(url: str, **fake) -> tuple[list, str]:
    """One audio-only download of `url` under the fake yt-dlp: (yt-dlp argv, printed output)."""
    calls: list = []
    with tempfile.TemporaryDirectory() as d:
        ctx = _ctx(Path(d), url=url)

        def body(dl):
            dl.subprocess.run = _fake_ytdlp(calls, ctx.work.root, **fake)
            return _quiet(DownloadStage(audio_only=True).run, ctx)[1]

        out = _with_fake_subprocess(body)
    return next(c for c in calls if c[0] == "yt-dlp"), out


def _fmt(argv: list) -> str:
    return argv[argv.index("-f") + 1]


def test_another_host_may_fall_back_to_a_stream_with_video() -> None:
    # A podcast page, a Vimeo video, a direct file link: none is promised an audio-only format,
    # and without one a bare `bestaudio` fails the video out of the digest.
    for url in ("https://player.vimeo.com/video/76979871",
                "https://example.com/podcast/episode-12.mp3",
                "HTTPS://Media.Example.org/a/b"):
        yt, _ = _audio_fetch(url)
        assert _fmt(yt) == "bestaudio/best", (url, yt)


def test_every_youtube_url_keeps_bestaudio_with_no_fallback() -> None:
    # Pages with no video id hash their workdir like any other site, yet stay YouTube: the
    # fallback there would pull a full video stream for nothing.
    for url in ("https://youtu.be/vid00000001",
                "https://www.youtube.com/watch?v=vid00000001&list=PL1",
                "https://www.youtube.com/@somechannel/live",
                "https://www.youtube.com/playlist?list=PLabc",
                "https://music.YouTube.com/channel/UCabc",
                "https://youtu.be/",
                "youtu.be/short",
                "https://www.youtube-nocookie.com/somewhere"):
        yt, _ = _audio_fetch(url)
        assert _fmt(yt) == "bestaudio", (url, yt)


def test_a_fallback_to_video_warns_beside_the_audio_line() -> None:
    url = "https://player.vimeo.com/video/76979871"
    for fake in ({"ext": "mp4", "info": {"title": "T", "vcodec": "avc1.64001F"}},
                 {"ext": "webm", "info": {"title": "T", "vcodec": "vp9"}},
                 {"ext": "mp4", "info": {"title": "T"}}):        # no vcodec: the extension says
        _, out = _audio_fetch(url, **fake)
        lines = out.splitlines()
        audio = next(i for i, ln in enumerate(lines) if "[audio]" in ln)
        assert "1.2 MB" in lines[audio], lines                    # the line itself is unchanged
        assert lines[audio + 1].startswith("[warn]") and "video" in lines[audio + 1], (fake, lines)


def test_an_audio_only_answer_does_not_warn() -> None:
    for url, fake in (
            ("https://example.com/ep.mp3", {"ext": "mp3", "info": {"title": "T", "vcodec": "none"}}),
            ("https://example.com/ep.mp3", {"ext": "mp3", "info": {"title": "T"}}),
            # an audio-only answer in an extension a video could have: vcodec decides
            ("https://example.com/ep", {"ext": "mp4", "info": {"title": "T", "vcodec": "none"}}),
            ("https://example.com/ep", {"ext": "webm", "info": {"title": "T"}}),
            # YouTube never falls back, so there is nothing to warn about
            ("https://youtu.be/vid00000001", {"ext": "mp4", "info": {"title": "T", "vcodec": "avc1"}}),
    ):
        _, out = _audio_fetch(url, **fake)
        assert "[audio]" in out and "[warn]" not in out, (url, fake, out)


def test_audio_ffmpeg_argv_and_atomic_write() -> None:
    calls: list = []
    with tempfile.TemporaryDirectory() as d:
        ctx = _ctx(Path(d))

        def body(dl):
            dl.subprocess.run = _fake_ytdlp(calls, ctx.work.root)
            _quiet(DownloadStage(audio_only=True).run, ctx)

        _with_fake_subprocess(body)
    ff = next(c for c in calls if c[0] == "ffmpeg")
    for pair in (("-ac", "1"), ("-ar", "16000"), ("-c:a", "pcm_s16le")):
        assert ff[ff.index(pair[0]) + 1] == pair[1]
    # -f wav is NOT cosmetic, and this pairing is the whole reason it exists: the output path
    # ends in ".tmp", from which ffmpeg cannot infer a muxer, so it exits non-zero before
    # writing anything (verified: exit 127 on ffmpeg 7.1.1). subprocess.run is faked in every
    # test in this file, so this assertion is the only thing standing between the repo and a
    # download stage that fails on its very first REAL invocation — in both modes. Asserting
    # the tmp name alone once pinned an argv that ffmpeg rejected outright.
    assert ff[ff.index("-f") + 1] == "wav"
    # ffmpeg writes a .tmp; source.wav only ever appears via replace_retry, so an interrupted
    # extraction can never leave a truncated file that done() accepts as complete. Matched by
    # membership, not final position — a flag appended after the path must not make this vacuous.
    assert any(a.endswith("source.wav.tmp") for a in ff)


def test_torn_extraction_leaves_no_source_wav() -> None:
    with tempfile.TemporaryDirectory() as d:
        ctx = _ctx(Path(d))

        def body(dl):
            def run(argv, **kw):
                if argv[0] == "yt-dlp":
                    media = Path(str(argv[argv.index("-o") + 1]).replace("%(ext)s", "webm"))
                    media.write_bytes(b"\0" * 100)
                    return subprocess.CompletedProcess(argv, 0)
                Path(argv[-1]).write_bytes(b"RIFF")       # a SHORT tmp, then death
                raise subprocess.CalledProcessError(1, argv)

            dl.subprocess.run = run
            try:
                _quiet(DownloadStage(audio_only=True).run, ctx)
            except subprocess.CalledProcessError:
                pass

        _with_fake_subprocess(body)
        # the gate must stay False, so a re-run redoes the extraction instead of transcribing
        # a truncated wav and shipping a short sentences.json with nothing ever saying so
        assert not ctx.work.source_audio.exists()
        assert DownloadStage(audio_only=True).done(ctx) is False


def test_audio_info_json_is_normalized() -> None:
    # Left as source.audio.webm.info.json, NOTHING reads it: _title_of pays a 30 s networked
    # lookup per video (~50 min over a 100-video queue) and a promoted run.json silently
    # downgrades video_sec_source from "info_json" to ffprobe/sentences.
    calls: list = []
    with tempfile.TemporaryDirectory() as d:
        ctx = _ctx(Path(d))

        def body(dl):
            dl.subprocess.run = _fake_ytdlp(calls, ctx.work.root)
            _quiet(DownloadStage(audio_only=True).run, ctx)

        _with_fake_subprocess(body)
        assert ctx.work.info_json.exists()
        assert not list(ctx.work.root.glob("source.audio*.info.json"))
        doc = json.loads(ctx.work.info_json.read_text(encoding="utf-8"))
        assert doc["title"] == "Fetched Title" and doc["duration"] == 2530.0

        # and _title_of finds it WITHOUT a subprocess call of its own
        import overdub.cli as c
        real = c.subprocess.run
        c.subprocess.run = lambda *a, **kw: (_ for _ in ()).throw(
            AssertionError("_title_of made a network call despite a normalized info.json"))
        try:
            assert cli._title_of(ctx) == "Fetched Title"
        finally:
            c.subprocess.run = real


def test_audio_info_json_prefers_the_fresh_sidecar() -> None:
    # _title_of's backfill writes {"title": ...} and nothing else. Keeping that over the fetch's
    # full sidecar would drop `duration` and re-introduce exactly the video_sec_source downgrade
    # the normalization exists to prevent, so the rename is unconditional.
    calls: list = []
    with tempfile.TemporaryDirectory() as d:
        ctx = _ctx(Path(d))
        ctx.work.info_json.write_text(json.dumps({"title": "Stale Backfill"}), encoding="utf-8")

        def body(dl):
            dl.subprocess.run = _fake_ytdlp(calls, ctx.work.root)
            _quiet(DownloadStage(audio_only=True).run, ctx)

        _with_fake_subprocess(body)
        doc = json.loads(ctx.work.info_json.read_text(encoding="utf-8"))
    assert doc["title"] == "Fetched Title"
    assert doc["duration"] == 2530.0


def test_audio_download_fails_loud_on_an_ambiguous_media_glob() -> None:
    # Picking the first would transcribe whichever container sorted lowest — and one of the two
    # is by definition not what yt-dlp just fetched.
    calls: list = []
    with tempfile.TemporaryDirectory() as d:
        ctx = _ctx(Path(d))

        def body(dl):
            dl.subprocess.run = _fake_ytdlp(calls, ctx.work.root, extra=["source.audio.m4a"])
            try:
                _quiet(DownloadStage(audio_only=True).run, ctx)
            except RuntimeError as e:
                return str(e)
            raise AssertionError("ambiguous source.audio.* glob did not raise")

        msg = _with_fake_subprocess(body)
    assert "source.audio.m4a" in msg and "source.audio.webm" in msg


def test_the_full_download_fetches_one_video_and_no_preview() -> None:
    calls: list = []
    with tempfile.TemporaryDirectory() as d:
        ctx = _ctx(Path(d))

        def body(dl):
            dl.subprocess.run = _fake_ytdlp(calls, ctx.work.root, ext="mkv")
            _quiet(DownloadStage().run, ctx)

        _with_fake_subprocess(body)
        yt = next(c for c in calls if c[0] == "yt-dlp")
        assert "--no-playlist" in yt                     # same guard as the audio-only branch
        assert "--write-thumbnail" not in yt and "--convert-thumbnails" not in yt


def test_audio_download_cleans_a_stale_audio_file_before_fetching() -> None:
    calls: list = []
    with tempfile.TemporaryDirectory() as d:
        ctx = _ctx(Path(d))
        (ctx.work.root / "source.audio.m4a").write_bytes(b"orphan")   # crashed prior fetch

        def body(dl):
            dl.subprocess.run = _fake_ytdlp(calls, ctx.work.root)
            _quiet(DownloadStage(audio_only=True).run, ctx)

        _with_fake_subprocess(body)                       # must not hit the one-file invariant
        assert not (ctx.work.root / "source.audio.m4a").exists()
        assert ctx.work.source_audio.exists()


# --- promotion ----------------------------------------------------------------------

def test_promotion_does_not_retranscribe() -> None:
    # The REAL TranscribeStage.done(), not a fake: the whole point of the pre-pass is that the
    # expensive transcription is paid once. done() is a bare sentences.json existence check —
    # no mtime, no key stamp, no dependency on source.wav.
    with tempfile.TemporaryDirectory() as d:
        ctx = _ctx(Path(d))
        ctx.work.source_audio.write_bytes(b"wav")
        _sentences(ctx.work)
        before = (ctx.work.sentences.read_bytes(), ctx.work.sentences.stat().st_mtime_ns)
        st = TranscribeStage()
        assert st.done(ctx) is True

        def boom(_ctx):
            raise AssertionError("promotion re-ran transcribe")

        st.run = boom
        _, out = _quiet(run_pipeline, ctx, [st])
        after = (ctx.work.sentences.read_bytes(), ctx.work.sentences.stat().st_mtime_ns)
    assert "[skip] transcribe" in out
    assert before == after


def test_promotion_refetches_because_source_mkv_is_missing() -> None:
    # Deliberate, DECISIONS 2026-07-20: ~5% extra traffic buys zero new machinery. Do NOT
    # "fix" this by letting the video gate accept source.wav — mux would get a container with
    # no video stream.
    with tempfile.TemporaryDirectory() as d:
        ctx = _ctx(Path(d))
        ctx.work.source_audio.write_bytes(b"wav")
        _sentences(ctx.work)
        assert DownloadStage().done(ctx) is False


def test_promotion_download_does_not_invalidate_the_transcript() -> None:
    # The re-download REWRITES source.wav. No done() anywhere compares its mtime (mux keys on
    # output/dub_audio/source_bed, separate is a bare existence check), so the rewrite must
    # cascade into exactly zero re-runs.
    calls: list = []
    with tempfile.TemporaryDirectory() as d:
        ctx = _ctx(Path(d))
        ctx.work.source_audio.write_bytes(b"OLD BYTES")
        _sentences(ctx.work)
        ctx.work.words.write_text("[]", encoding="utf-8")
        sent_before = ctx.work.sentences.read_bytes()

        def body(dl):
            dl.subprocess.run = _fake_ytdlp(calls, ctx.work.root)
            _quiet(DownloadStage(audio_only=True).run, ctx)

        _with_fake_subprocess(body)
        assert ctx.work.source_audio.read_bytes() != b"OLD BYTES"   # genuinely rewritten
        assert ctx.work.sentences.read_bytes() == sent_before
        assert ctx.work.words.exists()
        assert TranscribeStage().done(ctx) is True


# --- batch orders, summary, exit codes ----------------------------------------------

def _drive_main(tmp: Path, argv_extra: list[str], short, full):
    """cli.main over a 3-URL queue with both stage lists patched. Returns (code, output).

    _export_output is deliberately NOT patched. The mode's finalize is _transcript_status, so
    the real _export_output is never reached anyway — but patching it to a success value is what
    lets a mutant that reverts `finalize` to _export_output return "out.mkv" and keep every
    assertion below green. The status feature could then be deleted wholesale with a green suite.
    """
    q = tmp / "queue.txt"
    q.write_text("\n".join(URLS), encoding="utf-8")
    real_short, real_all = cli.transcribe_only_stages, cli.all_stages
    cli.transcribe_only_stages = lambda cfg: short
    cli.all_stages = lambda cfg: full
    code = None
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            try:
                cli.main(["--batch", str(q), "--transcribe-only",
                          "--config", str(_cfg_file(tmp))] + argv_extra)
            except SystemExit as e:
                code = e.code
    finally:
        cli.transcribe_only_stages, cli.all_stages = real_short, real_all
    return code, buf.getvalue()


def test_transcribe_only_runs_in_stage_major_order() -> None:
    trace: list = []
    short = [FakeStage(n, trace) for n in ("download", "transcribe")]
    with tempfile.TemporaryDirectory() as d:
        code, _ = _drive_main(Path(d), [], short, short + [FakeStage("mux", trace)])
    assert code == 0
    assert _runs(trace) == [(s, v) for s in ("download", "transcribe") for v in VIDS]


def test_transcribe_only_runs_in_video_major_order() -> None:
    trace: list = []
    short = [FakeStage(n, trace) for n in ("download", "transcribe")]
    with tempfile.TemporaryDirectory() as d:
        code, out = _drive_main(Path(d), ["--video-major"], short,
                                short + [FakeStage("mux", trace)])
    assert code == 0
    assert _runs(trace) == [(s, v) for v in VIDS for s in ("download", "transcribe")]
    # video-major picks _transcript_status too, via _run_one — BOTH drivers must cover the
    # finalize wiring, or a revert in one order hides behind the other order's test
    assert out.count("transcribed · ") == 3


def test_clean_transcribe_only_batch_exits_zero() -> None:
    # Absence of output.mkv is NOT a failure in this mode — the whole contract is that there
    # is none. No new exit codes: 0/1/2/3 keep their meanings.
    trace: list = []
    short = [FakeStage(n, trace) for n in ("download", "transcribe")]
    with tempfile.TemporaryDirectory() as d:
        code, out = _drive_main(Path(d), [], short, short)
    assert code == 0
    assert "3 ok, 0 failed, 0 unfinished" in out
    # POSITIVE: every row came from _transcript_status. The bare `not in` below cannot pin the
    # finalize CHOICE on its own — _export_output returning any truthy name satisfies it too,
    # so without this the whole status feature could be reverted with a green suite.
    assert out.count("transcribed · ") == 3
    assert "(no output.mkv)" not in out


def test_transcribe_only_failure_exits_1_and_stop_exits_3() -> None:
    """The shared _summarize contract must survive the 2-stage list."""
    from overdub.pipeline import STOP_NAME

    class Failing(FakeStage):
        def run(self, ctx):
            super().run(ctx)
            if ctx.work.root.name == VIDS[1]:
                raise RuntimeError("boom")

    class Stopping(FakeStage):
        def run(self, ctx):
            super().run(ctx)
            if ctx.work.root.name == VIDS[0]:
                (ctx.cfg.work_root / STOP_NAME).write_text("", encoding="utf-8")

    trace: list = []
    short = [FakeStage("download", trace), Failing("transcribe", trace)]
    with tempfile.TemporaryDirectory() as d:
        code, out = _drive_main(Path(d), [], short, short)
    assert code == 1 and "2 ok, 1 failed" in out

    trace = []
    short = [Stopping("download", trace), FakeStage("transcribe", trace)]
    with tempfile.TemporaryDirectory() as d:
        code, out = _drive_main(Path(d), [], short, short)
    assert code == 3 and "STOP file honored" in out


def _translated(tmp: Path, vid: str) -> Path:
    """A dubbed video's workdir as far as the forced-pass refusal looks: its translation.json."""
    root = tmp / "work" / vid
    root.mkdir(parents=True, exist_ok=True)
    (root / "translation.json").write_text("[]", encoding="utf-8")
    return root / "translation.json"


def test_forced_transcript_pass_refuses_a_translated_video_and_runs_the_rest() -> None:
    """--force re-decodes sentences.json without the speaker cut and deletes diar.json, so on a
    dubbed video the next full run re-cuts it and discards the translation and the dub — the one
    thing a transcript pass promises never to cost. That video FAILS before any of its stages run
    (the forced audio re-fetch included) and says why; the rest of the batch goes through. Both
    orders, because each reaches the check by its own path."""
    for order in ([], ["--video-major"]):
        trace: list = []
        short = [FakeStage(n, trace) for n in ("download", "transcribe")]
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            tr = _translated(tmp, VIDS[1])
            code, out = _drive_main(tmp, ["--force"] + order, short, short)
            assert tr.read_text(encoding="utf-8") == "[]"
        assert code == 1 and "2 ok, 1 failed" in out, (order, out)
        assert f"[FAIL] {VIDS[1]}" in out and "translation.json" in out, (order, out)
        assert {v for _s, v in _runs(trace)} == {VIDS[0], VIDS[2]}, (order, trace)


def test_retry_hint_is_printed_only_when_a_rerun_can_change_a_failure() -> None:
    """A refused forced pass fails the same way on every re-run, so a batch whose only failures
    are refusals must not advise one; a batch with a stage failure beside the refusal must."""
    hint = "re-run the same command to retry failed videos"

    class Failing(FakeStage):
        def run(self, ctx):
            super().run(ctx)
            if ctx.work.root.name == VIDS[2]:
                raise RuntimeError("boom")

    for order in ([], ["--video-major"]):
        trace: list = []
        short = [FakeStage(n, trace) for n in ("download", "transcribe")]
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            _translated(tmp, VIDS[1])
            code, out = _drive_main(tmp, ["--force"] + order, short, short)
        assert code == 1 and "2 ok, 1 failed" in out, (order, out)
        assert hint not in out, (order, out)

        trace = []
        short = [FakeStage("download", trace), Failing("transcribe", trace)]
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            _translated(tmp, VIDS[1])
            code, out = _drive_main(tmp, ["--force"] + order, short, short)
        assert code == 1 and "1 ok, 2 failed" in out, (order, out)
        assert hint in out, (order, out)


def test_unforced_transcript_pass_still_reads_a_translated_video() -> None:
    # The refusal is about --force alone: a plain pass over a dubbed video only re-renders.
    trace: list = []
    short = [FakeStage(n, trace) for n in ("download", "transcribe")]
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        _translated(tmp, VIDS[1])
        code, out = _drive_main(tmp, [], short, short)
    assert code == 0 and "3 ok, 0 failed" in out, out
    assert VIDS[1] in {v for _s, v in _runs(trace)}


def test_forced_transcript_pass_refuses_a_single_translated_video() -> None:
    trace: list = []
    short = [FakeStage(n, trace) for n in ("download", "transcribe")]
    real = cli.transcribe_only_stages
    cli.transcribe_only_stages = lambda cfg: short
    try:
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            _translated(tmp, VIDS[0])
            try:
                _quiet(cli._run_one, URL, _cfg(tmp), force=True, only=None, transcribe_only=True)
            except RuntimeError as e:
                assert "translation.json" in str(e) and "--force" in str(e), e
            else:
                raise AssertionError("a forced transcript pass ran over a translation")
    finally:
        cli.transcribe_only_stages = real
    assert _runs(trace) == [], trace


def test_status_line_reports_sentences_and_duration() -> None:
    with tempfile.TemporaryDirectory() as d:
        ctx = _ctx(Path(d))
        _sentences(ctx.work, n=431)
        ctx.work.info_json.write_text(json.dumps({"duration": 2530.0}), encoding="utf-8")
        line = cli._transcript_status(ctx)
        assert "transcribed" in line and "431 sentences" in line
        assert "42:10" in line                            # 2530 s, M:SS
        assert "no output.mkv" not in line


def test_status_reports_an_unreadable_transcript_instead_of_raising() -> None:
    # _transcript_status is the stage-major driver's `finalize`; raising there would turn a
    # perfectly transcribed video into a FAIL row.
    with tempfile.TemporaryDirectory() as d:
        ctx = _ctx(Path(d))
        ctx.work.sentences.write_text("{not json", encoding="utf-8")
        assert cli._transcript_status(ctx) == "transcribed · no readable sentences.json"


def test_status_falls_back_to_sentence_ends_for_duration() -> None:
    with tempfile.TemporaryDirectory() as d:
        ctx = _ctx(Path(d))
        _sentences(ctx.work, n=5)                         # last end = 5.0
        assert "0:05" in cli._transcript_status(ctx)


def test_finish_sweep_writes_no_run_json_and_no_output() -> None:
    # The property the run report depends on: build_run_report returns None and
    # self-clears run.json when report.json and translation.json are both absent, which is
    # exactly a transcript-only workdir's shape.
    trace: list = []
    short = [FakeStage(n, trace) for n in ("download", "transcribe")]
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        code, _ = _drive_main(tmp, [], short, short)
        assert code == 0
        for v in VIDS:
            assert not (tmp / "work" / v / "run.json").exists()
            assert not (tmp / "work" / v / "output.mkv").exists()


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print(f"ok  {name}")
    print("all transcribe-only tests passed")
