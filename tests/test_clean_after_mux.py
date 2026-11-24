"""The cleanup after a successful mux — tmpdir, fake ffmpeg and yt-dlp, tiny wavs, no models.

Run: .venv-asr/Scripts/python.exe -X utf8 tests/test_clean_after_mux.py   (or via pytest)

A mux that shipped the dub deletes the binaries it was built from: source.mkv, source.wav,
source_bed.wav, dub_ru.wav and segments/. The failure classes this pins:

  THE WRONG THING DELETED — a text artifact, or anything at all behind a mux that shipped no dub
    (those sources are still owed to the dub) or with clean_after_mux off.
  THE 2026-08-04 SHAPE — a manifest left behind without its unit wavs: synthesize fast-skips on
    it and the next assemble writes a dub of silence. The manifest goes with the wavs, so
    synthesize is not done and a planned run renders the units again.
  A DUB-LESS CONTAINER OVER THE EXPORT — with source.mkv gone the video source is output.mkv
    itself, read back as picture + first audio track. Re-muxing it with no dub on disk would
    replace the only copy of the dub.
  A STAGE THAT CANNOT COPE — the transcript pass, the report and the bed separation all meet a
    workdir without its sources.
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
import soundfile as sf

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from overdub import cli, queueview, runreport, workdir                # noqa: E402
from overdub.config import Config                                    # noqa: E402
from overdub.pipeline import Context, run_pipeline                   # noqa: E402
from overdub.stages import download as download_mod                  # noqa: E402
from overdub.stages import mux as mux_mod                            # noqa: E402
from overdub.stages import separate as separate_mod                  # noqa: E402
from overdub.stages.assemble import AssembleStage                    # noqa: E402
from overdub.stages.mux import MuxStage                              # noqa: E402
from overdub.stages.synthesize import SynthesizeStage                # noqa: E402
from overdub.stages.verify import VerifyStage                        # noqa: E402
from overdub.workdir import WorkDir                                  # noqa: E402

URL = "https://youtu.be/aaaaaaaaaaa"
SR = 24000
BINARIES = ("source.mkv", "source.wav", "source_bed.wav", "dub_ru.wav", "segments")
SENTS = [{"id": 0, "text": "One.", "start": 0.0, "end": 1.0},
         {"id": 1, "text": "Two.", "start": 4.0, "end": 5.0}]
TRANS = [{"id": 0, "src_en": "One.", "text_ru": "Один.", "text_tts": "Один.",
          "start": 0.0, "end": 1.0, "status": "ok"},
         {"id": 1, "src_en": "Two.", "text_ru": "Два.", "text_tts": "Два.",
          "start": 4.0, "end": 5.0, "status": "ok"}]
# every text artifact a finished workdir holds, with the bytes the test writes into it
TEXT = {
    "sentences.json": json.dumps(SENTS),
    "words.json": "[]",
    "diar.json": json.dumps({"speakers": 1, "segments": [], "meta": {}}),
    "translation.json": json.dumps(TRANS, ensure_ascii=False),
    "pronounce_audit.json": "{}",
    "en.srt": "1\n00:00:00,000 --> 00:00:01,000\nOne.\n",
    "ru.srt": "1\n00:00:00,000 --> 00:00:01,000\nОдин.\n",
    "transcript.md": "# transcript\n",
    "clean.md": "# clean\n",
    "run.json": json.dumps({"video_id": "aaaaaaaaaaa"}),
    "source.info.json": json.dumps({"title": "T", "duration": 6.0, "width": 640, "height": 360}),
}


def _tone(seconds: float, sr: int, channels: int = 1) -> np.ndarray:
    t = np.arange(int(seconds * sr)) / sr
    mono = (0.3 * np.sin(2 * np.pi * 220 * t)).astype("float32")
    return np.stack([mono] * channels, axis=1) if channels > 1 else mono


def _cfg(td: str, **over) -> Config:
    cfg = Config()
    cfg.work_root = Path(td)                               # run_pipeline looks for STOP there
    cfg.output_dir = Path(td) / "out"
    for key, value in over.items():
        setattr(cfg, key, value)
    return cfg


def _ctx(td: str, cfg: Config | None = None) -> Context:
    cfg = cfg or _cfg(td)
    return Context(url=URL, cfg=cfg, work=WorkDir.for_url(URL, cfg.work_root))


def _write_dub(work: WorkDir) -> None:
    """The dub and everything mux reads beside it: the manifest, its unit wavs, the bed."""
    work.segments_dir.mkdir(exist_ok=True)
    units = [{"ids": [t["id"]], "start": t["start"], "end": t["end"], "samples": SR,
              "text_tts": t["text_tts"]} for t in TRANS]
    work.seg_manifest.write_text(
        json.dumps({"units": units, "sample_rate": SR, "complete": True}), encoding="utf-8")
    for t in TRANS:
        sf.write(str(work.seg_wav(t["id"])), _tone(1.0, SR), SR, subtype="PCM_16")
    sf.write(str(work.dub_audio), _tone(5.0, SR), SR, subtype="PCM_16")
    work.source_bed.write_bytes(b"bed")


def _dubbed(td: str, cfg: Config | None = None) -> Context:
    """A workdir one step before mux: both sources, the bed, the dub, and every text artifact."""
    ctx = _ctx(td, cfg)
    ctx.work.source_video.write_bytes(b"video")
    ctx.work.source_audio.write_bytes(b"wav")
    _write_dub(ctx.work)
    for name, text in TEXT.items():
        (ctx.work.root / name).write_text(text, encoding="utf-8")
    return ctx


def _fake_media(monkeypatch) -> SimpleNamespace:
    """mux with no ffmpeg: extractions write a tone, the encode writes the container it was told
    to. Returns what was asked for — `extracted` sources by file name, `encodes` as argv."""
    seen = SimpleNamespace(extracted=[], encodes=[])

    def extract(src, dst, *, sr=mux_mod._MIX_SR, ch=2) -> None:
        seen.extracted.append(Path(src).name)
        sf.write(str(dst), _tone(5.0, sr, ch), sr, subtype="PCM_16")

    class Encode:
        def __init__(self, argv):
            seen.encodes.append([str(a) for a in argv])
            Path(argv[-1]).write_bytes(b"muxed " + str(len(seen.encodes)).encode())
            self.returncode = None

        def wait(self):
            self.returncode = 0
            return 0

    monkeypatch.setattr(mux_mod.shutil, "which", lambda _name: "ffmpeg")
    monkeypatch.setattr(mux_mod, "_extract", extract)
    monkeypatch.setattr(mux_mod.host, "pin", lambda _proc, _mask: False)
    monkeypatch.setattr(mux_mod.subprocess, "Popen", Encode)
    return seen


def _cleaned(td: str, monkeypatch, cfg: Config | None = None) -> tuple[Context, SimpleNamespace]:
    """A finished video: the real mux ran over a dubbed workdir and cleaned up after itself."""
    seen = _fake_media(monkeypatch)
    ctx = _dubbed(td, cfg)
    MuxStage().run(ctx)
    return ctx, seen


def _present(work: WorkDir) -> list[str]:
    return [name for name in BINARIES if (work.root / name).exists()]


# --- what the cleanup deletes, and when ------------------------------------------------
def test_a_mux_that_shipped_the_dub_deletes_the_five_binaries_and_no_text(monkeypatch) -> None:
    assert Config().clean_after_mux is True                # on unless a config turns it off
    with tempfile.TemporaryDirectory() as td:
        ctx, _seen = _cleaned(td, monkeypatch)
        assert _present(ctx.work) == []
        assert {n: (ctx.work.root / n).read_text(encoding="utf-8") for n in TEXT} == TEXT
        assert ctx.work.output.read_bytes() == b"muxed 1"
        stamp = json.loads(ctx.work.report.read_text(encoding="utf-8"))["mux"]
        assert stamp["tracks"] == {"dub": True, "en_srt": True, "ru_srt": True}


def test_clean_after_mux_false_deletes_nothing(monkeypatch) -> None:
    with tempfile.TemporaryDirectory() as td:
        ctx, _seen = _cleaned(td, monkeypatch, _cfg(td, clean_after_mux=False))
        assert _present(ctx.work) == list(BINARIES)
        assert ctx.work.seg_manifest.exists()
        assert all(ctx.work.seg_wav(t["id"]).exists() for t in TRANS)
        assert ctx.work.output.read_bytes() == b"muxed 1"


def test_a_mux_without_a_dub_deletes_nothing(monkeypatch) -> None:
    # translate has not happened yet: the container ships without a dub, and the same sources
    # are what the dub will be built from
    _fake_media(monkeypatch)
    with tempfile.TemporaryDirectory() as td:
        ctx = _ctx(td)
        ctx.work.source_video.write_bytes(b"video")
        ctx.work.source_audio.write_bytes(b"wav")
        ctx.work.source_bed.write_bytes(b"bed")
        ctx.work.sentences.write_text(json.dumps(SENTS), encoding="utf-8")
        ctx.work.en_srt.write_text(TEXT["en.srt"], encoding="utf-8")
        MuxStage().run(ctx)
        assert ctx.work.output.exists()
        assert _present(ctx.work) == ["source.mkv", "source.wav", "source_bed.wav", "segments"]
        # the mux stamps report.json, and any report makes the workdir a "run"; what the queue
        # page tells "pending" from "transcribed" by is source.mkv, and that is still here
        ctx.work.report.unlink()
        assert queueview.classify_workdir(ctx.work) == "pending"


def test_a_manifest_that_cannot_be_removed_keeps_its_unit_wavs(monkeypatch) -> None:
    # the order is the point: unit wavs never go while the manifest that names them stays
    with tempfile.TemporaryDirectory() as td:
        ctx = _dubbed(td)
        ctx.work.seg_manifest.unlink()
        ctx.work.seg_manifest.mkdir()                      # unlink() of a directory fails
        removed, failed = ctx.work.clean_after_mux()
        assert all(ctx.work.seg_wav(t["id"]).exists() for t in TRANS)
        assert "segments/" not in removed
        assert len(failed) == 1 and failed[0].startswith("segments/")
        assert _present(ctx.work) == ["segments"]          # the other four are independent


# --- the state it leaves: nothing reads as done over missing audio ----------------------
class _Engine:
    """A TTS engine that renders every unit as half a second of tone."""
    supports_seed = False

    def __init__(self, sample_rate: int) -> None:
        self.sample_rate = sample_rate
        self.calls: list[str] = []

    def begin_video(self) -> None:
        return None

    def synthesize(self, text, path, *, seed=None, voice=None, **kw):
        self.calls.append(text)
        sf.write(str(path), _tone(0.5, self.sample_rate), self.sample_rate, format="WAV")


def test_a_cleaned_workdir_has_no_done_synthesis_and_a_planned_run_builds_a_real_dub(
        monkeypatch) -> None:
    # no filter and no lowpass, so assemble needs no ffmpeg; the units are 4 s apart, so each
    # is its own unit and neither is sped up
    with tempfile.TemporaryDirectory() as td:
        cfg = _cfg(td, atempo_floor=1.0, dub_lowpass_hz=0)
        _cleaned(td, monkeypatch, cfg)
        ctx = _ctx(td, cfg)                                # the next run: segments/ is back, empty
        assert SynthesizeStage().done(ctx) is False
        assert AssembleStage().done(ctx) is True           # nothing to assemble from yet
        assert MuxStage().done(ctx) is True                # the vanished dub is not a reason

        engine = _Engine(cfg.tts_sample_rate)
        ctx.session.tts_engine = lambda _cfg: engine       # type: ignore[method-assign]
        run_pipeline(ctx, [SynthesizeStage(), VerifyStage(), AssembleStage()])

        assert engine.calls == ["Один.", "Два."]           # every unit rendered again
        rep = json.loads(ctx.work.report.read_text(encoding="utf-8"))
        assert [s.get("assemble_flag") for s in rep["segments"]] == [None, None]
        assert "degraded" not in rep["assemble"]
        assert mux_mod.dub_peak_dbfs(ctx.work.dub_audio) > -20.0
        assert MuxStage().done(ctx) is False               # the rebuilt dub is newer: re-mux


def test_assemble_alone_on_a_cleaned_workdir_is_skipped_not_degraded(monkeypatch) -> None:
    # without the manifest it would write source-timed subtitles and stamp the shipped dub
    # `no_synthesis`
    with tempfile.TemporaryDirectory() as td:
        ctx, _seen = _cleaned(td, monkeypatch)
        ru_srt = ctx.work.ru_srt.read_bytes()
        run_pipeline(ctx, [AssembleStage()])
        rep = json.loads(ctx.work.report.read_text(encoding="utf-8"))
        assert "assemble" not in rep
        assert ctx.work.ru_srt.read_bytes() == ru_srt
        assert not ctx.work.dub_audio.exists()


def test_assemble_still_degrades_where_no_dub_was_ever_shipped() -> None:
    with tempfile.TemporaryDirectory() as td:
        ctx = _ctx(td)
        ctx.work.translation.write_text(TEXT["translation.json"], encoding="utf-8")
        assert AssembleStage().done(ctx) is False
        ctx.work.output.write_bytes(b"dub-less export")
        ctx.work.report.write_text(json.dumps(
            {"mux": {"tracks": {"dub": False, "en_srt": True, "ru_srt": True}}}), encoding="utf-8")
        assert AssembleStage().done(ctx) is False


# --- re-mux with output.mkv as the video source -----------------------------------------
def test_a_remux_without_source_mkv_takes_picture_and_original_from_output_mkv(
        monkeypatch) -> None:
    with tempfile.TemporaryDirectory() as td:
        ctx, seen = _cleaned(td, monkeypatch)
        assert seen.extracted == ["dub_ru.wav", "source.mkv", "source_bed.wav"]
        _write_dub(ctx.work)                               # the dub was rebuilt; no source.mkv
        seen.extracted.clear()
        MuxStage().run(ctx)

        argv = seen.encodes[-1]
        output = str(ctx.work.output)
        assert argv[argv.index("-i") + 1] == output        # input 0 is the previous container
        maps = [argv[i + 1] for i, tok in enumerate(argv) if tok == "-map"]
        assert maps[:2] == ["0:v:0", "0:a:0"]              # its picture and its ORIGINAL track
        assert argv[argv.index("-c:v") + 1] == "copy"      # never re-encoded
        assert argv[-1] == output + ".tmp"                 # written beside it, then swapped in
        assert seen.extracted == ["dub_ru.wav", "output.mkv", "source_bed.wav"]
        assert ctx.work.output.read_bytes() == b"muxed 2"
        assert _present(ctx.work) == []                    # and cleaned again


def test_the_extraction_names_the_first_audio_track(monkeypatch) -> None:
    # in our own output.mkv the dub is the default track, and an unmapped read follows that
    # flag: the "original" under the new dub would be the previous mix
    calls: list[list[str]] = []
    monkeypatch.setattr(mux_mod.subprocess, "run", lambda argv, **kw: calls.append(list(argv)))
    mux_mod._extract("output.mkv", "orig.wav")
    argv = calls[0]
    assert argv[argv.index("-map") + 1] == "0:a:0"
    assert argv.index("-i") < argv.index("-map") < len(argv) - 1


def test_a_remux_with_no_dub_on_disk_refuses_to_replace_the_dubbed_export(monkeypatch) -> None:
    with tempfile.TemporaryDirectory() as td:
        ctx, seen = _cleaned(td, monkeypatch)
        with pytest.raises(RuntimeError, match="dub-less container"):
            MuxStage().run(ctx)                            # what --force --only mux would do
        assert len(seen.encodes) == 1                      # refused before any encode
        assert ctx.work.output.read_bytes() == b"muxed 1"

        ctx.work.report.unlink()                           # no stamp: unknown is not "dub-less"
        with pytest.raises(RuntimeError, match="dub-less container"):
            MuxStage().run(ctx)
        assert ctx.work.output.read_bytes() == b"muxed 1"


def test_a_refetched_source_mkv_does_not_reopen_the_dubless_remux(monkeypatch) -> None:
    # the next run's download puts source.mkv back, and a bed sweep leaves a file newer than
    # output.mkv: mux is due again with a video source and still no dub. The dub is where it
    # was — inside the container that mux would replace.
    with tempfile.TemporaryDirectory() as td:
        ctx, seen = _cleaned(td, monkeypatch)
        ctx.work.source_video.write_bytes(b"video")
        ctx.work.source_audio.write_bytes(b"wav")
        ctx.work.source_bed.write_bytes(b"bed")
        with pytest.raises(RuntimeError, match="dub-less container"):
            MuxStage().run(ctx)
        assert len(seen.encodes) == 1
        assert ctx.work.output.read_bytes() == b"muxed 1"


def test_a_rebuild_that_stopped_before_assemble_does_not_reopen_it_either(monkeypatch) -> None:
    # further into the same rebuild: source.mkv is back AND synthesize has rewritten the manifest
    # and the unit wavs, but assemble failed or was interrupted, so there is still no dub_ru.wav.
    # Nothing on disk looks cleaned any more; the stamp of the mux that cleaned is what says it.
    with tempfile.TemporaryDirectory() as td:
        ctx, seen = _cleaned(td, monkeypatch)
        assert json.loads(ctx.work.report.read_text(encoding="utf-8"))["mux"]["cleaned"] is True
        ctx.work.source_video.write_bytes(b"video")
        ctx.work.source_audio.write_bytes(b"wav")
        _write_dub(ctx.work)
        ctx.work.dub_audio.unlink()
        with pytest.raises(RuntimeError, match="dub-less container"):
            MuxStage().run(ctx)
        assert len(seen.encodes) == 1
        assert ctx.work.output.read_bytes() == b"muxed 1"

        _write_dub(ctx.work)                               # assemble finished: the rebuild muxes
        MuxStage().run(ctx)
        assert ctx.work.output.read_bytes() == b"muxed 2"


def test_a_dub_deleted_by_hand_beside_its_manifest_still_drops_the_track(monkeypatch) -> None:
    # not the cleanup's shape: the manifest is still here, so the missing dub is an operator's act
    with tempfile.TemporaryDirectory() as td:
        ctx, _seen = _cleaned(td, monkeypatch, _cfg(td, clean_after_mux=False))
        ctx.work.dub_audio.unlink()
        MuxStage().run(ctx)
        assert ctx.work.output.read_bytes() == b"muxed 2"
        stamp = json.loads(ctx.work.report.read_text(encoding="utf-8"))["mux"]
        assert stamp["tracks"]["dub"] is False


def test_a_dubless_export_is_still_remuxed_from_itself(monkeypatch) -> None:
    # the stamp says this container never carried a dub, so there is nothing to lose
    seen = _fake_media(monkeypatch)
    with tempfile.TemporaryDirectory() as td:
        ctx = _ctx(td)
        ctx.work.source_video.write_bytes(b"video")
        ctx.work.en_srt.write_text(TEXT["en.srt"], encoding="utf-8")
        MuxStage().run(ctx)
        ctx.work.source_video.unlink()
        MuxStage().run(ctx)
        argv = seen.encodes[-1]
        assert argv[argv.index("-i") + 1] == str(ctx.work.output)
        assert ctx.work.output.read_bytes() == b"muxed 2"


def test_mux_with_neither_container_still_names_the_download(monkeypatch) -> None:
    _fake_media(monkeypatch)
    with tempfile.TemporaryDirectory() as td, pytest.raises(RuntimeError, match="run download"):
        MuxStage().run(_ctx(td))


# --- the other stages on a cleaned workdir ----------------------------------------------
def test_a_transcript_pass_over_a_cleaned_workdir_refetches_the_audio_and_costs_nothing_else(
        monkeypatch) -> None:
    def fake_run(argv, **kw):
        if argv[0] == "yt-dlp":
            media = Path(str(argv[argv.index("-o") + 1]).replace("%(ext)s", "webm"))
            media.write_bytes(b"\0" * 1000)
            (media.parent / f"{media.name}.info.json").write_text(
                json.dumps({"title": "T", "duration": 6.0}), encoding="utf-8")
        else:                                              # ffmpeg: the wav extraction
            Path(argv[-1]).write_bytes(b"RIFFfake")
        return subprocess.CompletedProcess(argv, 0)

    with tempfile.TemporaryDirectory() as td:
        ctx, _seen = _cleaned(td, monkeypatch)
        kept = {n: (ctx.work.root / n).read_bytes()
                for n in ("sentences.json", "translation.json", "output.mkv")}
        monkeypatch.setattr(download_mod.subprocess, "run", fake_run)
        monkeypatch.setattr(download_mod, "_tool_exe", lambda name: name)
        monkeypatch.setattr(workdir, "probe_video_size", lambda _path: None)

        status = cli._run_one(URL, ctx.cfg, force=False, only=None, transcribe_only=True)

        assert status.startswith("transcribed · ") and "FAILED" not in status
        assert ctx.work.source_audio.exists()              # the audio came back
        assert not ctx.work.source_video.exists()          # and nothing else did
        assert {n: (ctx.work.root / n).read_bytes() for n in kept} == kept
        assert "One." in ctx.work.transcript_md.read_text(encoding="utf-8")


def test_a_cleaned_workdir_is_a_run_and_its_report_keeps_the_fetched_size(monkeypatch) -> None:
    def probe(path):
        raise AssertionError(f"ffprobe was asked for the size of {path}")

    with tempfile.TemporaryDirectory() as td:
        ctx, _seen = _cleaned(td, monkeypatch)
        assert queueview.classify_workdir(ctx.work) == "run"
        # the sidecar still describes the picture, which now lives in output.mkv: a 360p fetch
        # must stay a reason for triage after its source.mkv is gone
        monkeypatch.setattr(workdir, "probe_video_size", probe)
        run = runreport.build_run_report(ctx.work, ctx.cfg)
        assert run["download"]["width"] == 640 and run["download"]["height"] == 360
        assert "low_resolution_360p" in run["degraded"]


def test_the_size_probe_reads_output_mkv_once_source_mkv_is_gone(monkeypatch) -> None:
    asked: list[str] = []

    def probe(path):
        asked.append(Path(path).name)
        return (854, 480)

    monkeypatch.setattr(workdir, "probe_video_size", probe)
    with tempfile.TemporaryDirectory() as td:
        work = _ctx(td).work
        work.info_json.write_text(json.dumps({"title": "no size here"}), encoding="utf-8")
        assert work.source_size() == (None, None, "none")  # audio-only: nothing to probe
        work.output.write_bytes(b"container")
        assert work.source_size() == (854, 480, "ffprobe")
        work.source_video.write_bytes(b"container")
        assert work.source_size() == (854, 480, "ffprobe")
    assert asked == ["output.mkv", "source.mkv"]


def _separate(td: str, *, container: str | None) -> list[list[str]]:
    """Run SeparateStage with every subprocess faked over a workdir holding only `container`."""
    cfg = _cfg(td, demucs_python=Path(sys.executable))
    ctx = _ctx(td, cfg)
    if container:
        (ctx.work.root / container).write_bytes(b"")
    calls: list[list[str]] = []

    def fake_run(argv, **kw):
        calls.append([str(a) for a in argv])
        if argv[0] == "ffprobe":
            return SimpleNamespace(stdout="600.0\n")
        if "demucs.separate" in argv:
            bed = (Path(argv[argv.index("-o") + 1]) / "htdemucs" / Path(argv[-1]).stem
                   / "no_vocals.wav")
            bed.parent.mkdir(parents=True, exist_ok=True)
            bed.write_bytes(b"")
        return None

    real_run, real_which = separate_mod.subprocess.run, separate_mod.shutil.which
    separate_mod.subprocess.run = fake_run
    separate_mod.shutil.which = lambda name: name
    try:
        separate_mod.SeparateStage().run(ctx)
    finally:
        separate_mod.subprocess.run, separate_mod.shutil.which = real_run, real_which
    return calls


def test_separate_builds_the_bed_from_the_original_track_of_output_mkv() -> None:
    with tempfile.TemporaryDirectory() as td:
        calls = _separate(td, container="output.mkv")
        output = str(WorkDir.for_url(URL, Path(td)).output)
    probe = next(c for c in calls if c[0] == "ffprobe")
    ffmpeg = next(c for c in calls if c[0] == "ffmpeg")
    assert probe[-1] == output
    assert ffmpeg[ffmpeg.index("-i") + 1] == output
    assert ffmpeg[ffmpeg.index("-map") + 1] == "0:a:0"     # the original, not the default dub


def test_a_chunked_extraction_names_the_original_track_too(monkeypatch) -> None:
    calls: list[list[str]] = []
    monkeypatch.setattr(separate_mod.subprocess, "run",
                        lambda argv, **kw: calls.append([str(a) for a in argv]))
    with tempfile.TemporaryDirectory() as td:
        separate_mod._extract_chunks(Path(td) / "output.mkv", Path(td) / "_parts",
                                     [(0.0, 10.0), (5.0, 20.0)])
    assert [c[c.index("-map") + 1] for c in calls] == ["0:a:0", "0:a:0"]
    assert all(c.index("-i") < c.index("-map") < len(c) - 1 for c in calls)


def test_separate_with_neither_container_still_names_the_download() -> None:
    with tempfile.TemporaryDirectory() as td, pytest.raises(RuntimeError, match="run download"):
        _separate(td, container=None)


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
