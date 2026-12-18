"""The cleanup after a successful mux — tmpdir, fake ffmpeg and yt-dlp, tiny wavs, no models.

Run: .venv-asr/Scripts/python.exe -X utf8 tests/test_clean_after_mux.py   (or via pytest)

A mux that shipped the dub deletes the binaries it was built from: source.mkv, source.wav,
source_bed.wav, dub_ru.wav and segments/. The failure classes this pins:

  THE WRONG THING DELETED — a text artifact, or anything at all behind a mux that shipped no dub
    (those sources are still owed to the dub) or with clean_after_mux off.
  THE 2026-08-04 SHAPE — a manifest left behind without its unit wavs: synthesize fast-skips on
    it and the next assemble writes a dub of silence. The manifest goes with the wavs, so
    synthesize is not done and a planned run renders the units again.
  A DUB-LESS CONTAINER OVER THE EXPORT — after the cleanup the dub exists only inside
    output.mkv. Re-muxing with no dub on disk would replace the only copy of it.
  OUTPUT.MKV READ AS A SOURCE — its duration is that of its longest track, and the dub can
    outlast the original, so a bed cut to it ends in silence. mux and separate read source.mkv
    and nothing else: without it they refuse before writing, and the rebuild of a cleaned
    workdir is a planned run that fetches the source again.
  A STAGE THAT CANNOT COPE — the transcript pass and the report both meet a workdir without its
    sources.
  A FINISHED VIDEO REBUILT, OR A CHANGED ONE LEFT — download and synthesize read as not done on
    a cleaned workdir, so a planned run would fetch and rebuild every shipped video. The mux
    stamp records the fingerprint of the translation the dub was built from: unchanged text is a
    skip with nothing run, changed text is a rebuild.
  A NEW TEXT'S FINGERPRINT ON AN OLD DUB — a translation built again before mux is not what the
    container speaks. The stamp takes the fingerprint synthesize left in its manifest, and none
    at all when the dub was not assembled from that manifest or assemble wrote the subtitles
    from another text.
  A SUBTITLE EDIT LOST IN A KEPT WORKDIR — with clean_after_mux off every stage reads as done,
    and a text_ru-only edit leaves units_key alone. The manifest's fingerprint wakes synthesize
    (every unit reused) and then assemble, so ru.srt and the container follow the text.
  A SMALLER PICTURE OVER THE EXPORT — the rebuild's fetch can come back at 640x360 with exit 0,
    and mux copies the video stream. A source.mkv with a shorter short side than output.mkv's is
    refused before anything is written. The way out that fetches again deletes the refused
    fetch's sidecar too, or the report reads its size as the export's; a transcript pass writes
    no export and is not refused.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
import soundfile as sf

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from overdub import cli, queueview, runreport, workdir                # noqa: E402
from overdub.config import Config                                    # noqa: E402
from overdub.pipeline import Context, Session, run_pipeline          # noqa: E402
from overdub.stages import all_stages                                # noqa: E402
from overdub.stages import download as download_mod                  # noqa: E402
from overdub.stages import mux as mux_mod                            # noqa: E402
from overdub.stages import separate as separate_mod                  # noqa: E402
from overdub.stages.assemble import ASSEMBLED_AGAINST, AssembleStage  # noqa: E402
from overdub.stages.diarize import DiarizeStage                      # noqa: E402
from overdub.stages.mux import FINGERPRINT, MuxStage                 # noqa: E402
from overdub.stages.synthesize import SynthesizeStage                # noqa: E402
from overdub.stages.transcribe import TranscribeStage                # noqa: E402
from overdub.stages.translate import TranslateStage                  # noqa: E402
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


def _ctx(td: str, cfg: Config | None = None, url: str = URL) -> Context:
    cfg = cfg or _cfg(td)
    return Context(url=url, cfg=cfg, work=WorkDir.for_url(url, cfg.work_root))


def _write_dub(work: WorkDir) -> None:
    """The dub and everything mux reads beside it: the manifest, its unit wavs, the bed, and the
    two records that tie them to a text — synthesize's fingerprint of the translation it rendered
    and assemble's stamp of the manifest and the translation it built the dub and the subtitles
    from."""
    work.segments_dir.mkdir(exist_ok=True)
    units = [{"ids": [t["id"]], "start": t["start"], "end": t["end"], "samples": SR,
              "text_tts": t["text_tts"]} for t in TRANS]
    text = workdir.translation_fingerprint(TRANS)
    work.seg_manifest.write_text(
        json.dumps({"units": units, "sample_rate": SR, "complete": True, "units_key": "u1",
                    FINGERPRINT: text}), encoding="utf-8")
    work.report.write_text(json.dumps({"assemble": {"units_key": "u1", FINGERPRINT: text}}),
                           encoding="utf-8")
    for t in TRANS:
        sf.write(str(work.seg_wav(t["id"])), _tone(1.0, SR), SR, subtype="PCM_16")
    sf.write(str(work.dub_audio), _tone(5.0, SR), SR, subtype="PCM_16")
    work.source_bed.write_bytes(b"bed")


def _dubbed(td: str, cfg: Config | None = None, url: str = URL) -> Context:
    """A workdir one step before mux: both sources, the bed, the dub, and every text artifact."""
    ctx = _ctx(td, cfg, url)
    ctx.work.source_video.write_bytes(b"video")
    ctx.work.source_audio.write_bytes(b"wav")
    _write_dub(ctx.work)
    for name, text in TEXT.items():
        (ctx.work.root / name).write_text(text, encoding="utf-8")
    return ctx


def _fake_media(monkeypatch) -> SimpleNamespace:
    """mux with no ffmpeg: extractions write a tone, the encode writes the container it was told
    to, and the size probe knows no size, so mux's picture check is skipped. Returns what was
    asked for — `extracted` sources by file name, `encodes` as argv."""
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
    monkeypatch.setattr(mux_mod, "integrated_lufs", lambda _path: None)
    monkeypatch.setattr(mux_mod.host, "pin", lambda _proc, _mask: False)
    monkeypatch.setattr(mux_mod, "encoder_available", lambda _name: True)
    monkeypatch.setattr(mux_mod.subprocess, "Popen", Encode)
    monkeypatch.setattr(workdir, "probe_video_size", lambda _path: None)
    return seen


def _fake_tools(monkeypatch) -> list[list[str]]:
    """Every subprocess.run a stage makes, faked; returns the argv list it fills. yt-dlp writes
    the container it was asked for and its sidecar, ffprobe answers six seconds, demucs writes
    one stem per input, ffmpeg writes its output file."""
    calls: list[list[str]] = []

    def run(argv, **kw):
        argv = [str(a) for a in argv]
        calls.append(argv)
        tool = Path(argv[0]).stem
        if "demucs.separate" in argv:
            stem = Path(argv[argv.index("-o") + 1]) / "htdemucs" / Path(argv[-1]).stem
            stem.mkdir(parents=True, exist_ok=True)
            (stem / "no_vocals.wav").write_bytes(b"bed")
        elif tool == "yt-dlp":
            media = Path(argv[argv.index("-o") + 1])
            media.write_bytes(b"video")
            (media.parent / "source.info.json").write_text(TEXT["source.info.json"],
                                                           encoding="utf-8")
        elif tool == "ffprobe":
            return SimpleNamespace(stdout="6.0\n")
        elif tool == "ffmpeg":
            Path(argv[-1]).write_bytes(b"RIFFfake")
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(mux_mod.shutil, "which", lambda name: name)
    monkeypatch.setattr(download_mod, "_tool_exe", lambda name: name)
    return calls


def _scratch(work: WorkDir) -> list[str]:
    """What mux and separate write on the way to their artifact, if any of it is on disk."""
    names = ("_mix_dub48.wav", "_mix_orig48.wav", "_mix_bed48.wav", "_mix_ru.wav",
             "output.mkv.tmp", "source_full.wav", "_parts", "_demucs", "_bed.wav")
    return [name for name in names if (work.root / name).exists()]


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
        # the mux stamps report.json, and any report makes the workdir a "run"; what the run
        # report tells "pending" from "transcribed" by is source.mkv, and that is still here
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


def _mux_stamp(work: WorkDir) -> dict:
    return json.loads(work.report.read_text(encoding="utf-8"))["mux"]


def _retext(work: WorkDir, tts: str) -> None:
    """The translation with its first sentence reworded: a re-translate's result."""
    changed = [dict(TRANS[0], text_ru=tts, text_tts=tts), TRANS[1]]
    work.translation.write_text(json.dumps(changed, ensure_ascii=False), encoding="utf-8")


def test_a_planned_run_after_the_text_changed_fetches_the_source_and_rebuilds_the_dub(
        monkeypatch) -> None:
    def never(self, ctx):
        raise AssertionError(f"{self.name} ran over a workdir whose text is on disk")

    with tempfile.TemporaryDirectory() as td:
        cfg = _cfg(td, atempo_floor=1.0, dub_lowpass_hz=0, demucs_python=Path(sys.executable))
        ctx, seen = _cleaned(td, monkeypatch, cfg)
        shipped = _mux_stamp(ctx.work)[FINGERPRINT]
        _retext(ctx.work, "Раз.")
        text = {n: (ctx.work.root / n).read_bytes()
                for n in ("sentences.json", "translation.json")}
        gates = {st.name: st.done(ctx) for st in all_stages(cfg)}
        assert gates["download"] is False and gates["synthesize"] is False
        assert gates["transcribe"] is True and gates["translate"] is True

        calls = _fake_tools(monkeypatch)
        engine = _Engine(cfg.tts_sample_rate)
        monkeypatch.setattr(Session, "tts_engine", lambda self, _cfg: engine)
        monkeypatch.setattr(TranscribeStage, "run", never)
        monkeypatch.setattr(TranslateStage, "run", never)
        seen.extracted.clear()

        cli._run_one(URL, cfg, force=False, only=None)     # `-m overdub <url>`, no --only

        assert len([c for c in calls if c[0] == "yt-dlp"]) == 1
        assert engine.calls == ["Раз.", "Два."]
        bed = next(c for c in calls if c[0] == "ffmpeg" and c[-1].endswith("source_full.wav"))
        assert bed[bed.index("-i") + 1] == str(ctx.work.source_video)
        argv = seen.encodes[-1]
        assert argv[argv.index("-i") + 1] == str(ctx.work.source_video)
        assert seen.extracted == ["dub_ru.wav", "source.mkv", "source_bed.wav"]
        assert ctx.work.output.read_bytes() == b"muxed 2"
        stamp = _mux_stamp(ctx.work)
        assert stamp["tracks"]["dub"] is True
        assert stamp[FINGERPRINT] == ctx.work.translation_fingerprint() != shipped
        assert {n: (ctx.work.root / n).read_bytes() for n in text} == text
        assert _present(ctx.work) == []                    # and cleaned again
        assert mux_mod.shipped_unchanged(ctx.work)         # the new dub is the finished one now


# --- a shipped video is finished: a planned run leaves it alone -------------------------
def test_the_fingerprint_follows_what_the_translation_says_not_its_bytes() -> None:
    with tempfile.TemporaryDirectory() as td:
        work = _ctx(td).work
        assert work.translation_fingerprint() is None      # no file
        work.translation.write_text(TEXT["translation.json"], encoding="utf-8")
        first = work.translation_fingerprint()
        assert len(first) == 64

        # what a rebuild or an editor does to an unchanged translation: other bytes, a new mtime
        saved_again = json.dumps([dict(reversed(list(rec.items()))) for rec in TRANS], indent=4)
        assert saved_again.encode() != TEXT["translation.json"].encode()
        work.translation.write_text(saved_again, encoding="utf-8")
        assert work.translation_fingerprint() == first

        for field, value in (("text_tts", "Раз."), ("text_ru", "Раз."), ("end", 1.5)):
            changed = [dict(TRANS[0], **{field: value}), TRANS[1]]
            work.translation.write_text(json.dumps(changed, ensure_ascii=False), encoding="utf-8")
            assert work.translation_fingerprint() not in (None, first), field
        work.translation.write_text('[{"id": 0, "text_ru": "Оди', encoding="utf-8")
        assert work.translation_fingerprint() is None      # torn: unknown, never "unchanged"


def test_a_mux_that_shipped_the_dub_stamps_the_fingerprint_of_its_translation(monkeypatch) -> None:
    for clean in (True, False):                            # the stamp does not depend on the cleanup
        with tempfile.TemporaryDirectory() as td:
            ctx, _seen = _cleaned(td, monkeypatch, _cfg(td, clean_after_mux=clean))
            stamp = _mux_stamp(ctx.work)
            assert stamp["cleaned"] is clean
            assert stamp[FINGERPRINT] == ctx.work.translation_fingerprint()
            assert len(stamp[FINGERPRINT]) == 64


def test_synthesize_names_in_its_manifest_the_translation_it_rendered() -> None:
    class Rebuilding(_Engine):
        """The translation is built again while the units render."""
        def synthesize(self, text, path, **kw):
            super().synthesize(text, path, **kw)
            _retext(ctx.work, "Раз.")

    with tempfile.TemporaryDirectory() as td:
        cfg = _cfg(td)
        ctx = _ctx(td, cfg)
        ctx.work.translation.write_text(TEXT["translation.json"], encoding="utf-8")
        rendered = ctx.work.translation_fingerprint()
        engine = Rebuilding(cfg.tts_sample_rate)
        ctx.session.tts_engine = lambda _cfg: engine       # type: ignore[method-assign]
        SynthesizeStage().run(ctx)
        assert engine.calls == ["Один.", "Два."]
        man = json.loads(ctx.work.seg_manifest.read_text(encoding="utf-8"))
        assert man[FINGERPRINT] == rendered != ctx.work.translation_fingerprint()


def test_a_mux_after_the_translation_was_built_again_stamps_the_text_of_the_dub_it_ships(
        monkeypatch) -> None:
    # `--only mux` behind a new translation, or a translation built between assemble and mux
    with tempfile.TemporaryDirectory() as td:
        _fake_media(monkeypatch)
        ctx = _dubbed(td)
        spoken = ctx.work.translation_fingerprint()
        _retext(ctx.work, "Раз.")
        MuxStage().run(ctx)
        stamp = _mux_stamp(ctx.work)
        assert stamp["cleaned"] is True and stamp["tracks"]["dub"] is True
        assert stamp[FINGERPRINT] == spoken != ctx.work.translation_fingerprint()
        # the container speaks the old text: the planned run rebuilds it, and goes on doing so
        assert cli._shipped_skip(ctx.work, force=False, only=None, transcribe_only=False) is None
        assert _mux_stamp(ctx.work) == stamp


def test_a_mux_that_cannot_tell_which_translation_its_dub_speaks_stamps_none(monkeypatch) -> None:
    def muxed(td: str, *, manifest: dict | None = None, report: dict | None = None) -> WorkDir:
        ctx = _dubbed(td)
        if manifest is not None:
            man = json.loads(ctx.work.seg_manifest.read_text(encoding="utf-8"))
            man.update(manifest)
            ctx.work.seg_manifest.write_text(json.dumps(man), encoding="utf-8")
        if report is not None:
            ctx.work.report.write_text(json.dumps(report), encoding="utf-8")
        MuxStage().run(ctx)
        return ctx.work

    _fake_media(monkeypatch)
    current = workdir.translation_fingerprint(TRANS)
    other = workdir.translation_fingerprint([dict(TRANS[0], text_ru="Раз."), TRANS[1]])
    for case in (
            # synthesize ran again after assemble: the manifest describes wavs not in the dub
            {"manifest": {"units_key": "u2"}},
            {"report": {"assemble": {"units_key": "u0", FINGERPRINT: current}}},
            {"report": {}},                                # nothing says what the dub was built from
            {"report": {"assemble": {"degraded": "no_synthesis", "wrote": []}}},
            {"manifest": {"units_key": None},
             "report": {"assemble": {"units_key": None, FINGERPRINT: current}}},
            {"manifest": {FINGERPRINT: None}},
            # the same units, another text: text_ru is in the subtitles and not in units_key
            {"manifest": {FINGERPRINT: other}},
            {"report": {"assemble": {"units_key": "u1", FINGERPRINT: other}}},
            {"report": {"assemble": {"units_key": "u1"}}},  # assembled before it named its text
            {"report": {"assemble": {"units_key": "u1", FINGERPRINT: None}}}):
        with tempfile.TemporaryDirectory() as td:
            work = muxed(td, **case)
            stamp = _mux_stamp(work)
            assert stamp["cleaned"] is True and stamp[FINGERPRINT] is None, case
            # rebuilt by the next planned run, and never taken on trust as an older stamp is
            assert work.translation_fingerprint() == current
            assert mux_mod.shipped_unchanged(work) is None, case
            assert _mux_stamp(work) == stamp, case

    with tempfile.TemporaryDirectory() as td:              # a manifest from before the fingerprint
        ctx = _dubbed(td)
        man = json.loads(ctx.work.seg_manifest.read_text(encoding="utf-8"))
        del man[FINGERPRINT]
        ctx.work.seg_manifest.write_text(json.dumps(man), encoding="utf-8")
        MuxStage().run(ctx)
        stamp = _mux_stamp(ctx.work)
        assert FINGERPRINT in stamp and stamp[FINGERPRINT] is None
        assert mux_mod.shipped_unchanged(ctx.work) is None
        assert _mux_stamp(ctx.work) == stamp


def _records(work: WorkDir) -> tuple[dict, dict]:
    """The manifest and assemble's stamp: the two fingerprints mux compares."""
    return (json.loads(work.seg_manifest.read_text(encoding="utf-8")),
            json.loads(work.report.read_text(encoding="utf-8"))["assemble"])


def _shipped_uncleaned(td: str, monkeypatch) -> tuple[Context, _Engine]:
    """A video the real stages dubbed and muxed with clean_after_mux off: every binary stays."""
    cfg = _cfg(td, atempo_floor=1.0, dub_lowpass_hz=0, clean_after_mux=False)
    _fake_media(monkeypatch)
    ctx = _ctx(td, cfg)
    ctx.work.source_video.write_bytes(b"video")
    ctx.work.source_bed.write_bytes(b"bed")
    ctx.work.translation.write_text(TEXT["translation.json"], encoding="utf-8")
    engine = _Engine(cfg.tts_sample_rate)
    ctx.session.tts_engine = lambda _cfg: engine           # type: ignore[method-assign]
    run_pipeline(ctx, [SynthesizeStage(), VerifyStage(), AssembleStage(), MuxStage()])
    assert ctx.work.output.read_bytes() == b"muxed 1"
    assert _mux_stamp(ctx.work)[FINGERPRINT] == ctx.work.translation_fingerprint()
    # into the past, the container still newer than what it was muxed from: a file written later
    # in the test is newer than output.mkv on any clock tick
    for dep in (ctx.work.dub_audio, ctx.work.source_bed, ctx.work.en_srt, ctx.work.ru_srt):
        _backdate(dep, 20)
    _backdate(ctx.work.output, 10)
    return ctx, engine


def _backdate(path: Path, seconds: float) -> None:
    t = time.time() - seconds
    os.utime(path, (t, t))


def _retext_ru(work: WorkDir, ru: str) -> None:
    """The translation with the subtitle text of its first sentence alone edited."""
    changed = [dict(TRANS[0], text_ru=ru), TRANS[1]]
    work.translation.write_text(json.dumps(changed, ensure_ascii=False), encoding="utf-8")


_TAIL = (SynthesizeStage, VerifyStage, AssembleStage, MuxStage)


def test_a_resynthesis_over_a_text_ru_only_change_does_not_vouch_for_the_old_subtitles(
        monkeypatch) -> None:
    # units_key covers text_tts and survives this change; the manifest's fingerprint does not,
    # so synthesize re-stamps it, assemble writes ru.srt again and mux ships it
    with tempfile.TemporaryDirectory() as td:
        ctx, engine = _shipped_uncleaned(td, monkeypatch)
        man, _ = _records(ctx.work)
        _retext_ru(ctx.work, "Раз.")
        assert SynthesizeStage().done(ctx) is False

        run_pipeline(ctx, [st() for st in _TAIL])           # no --force
        assert engine.calls == ["Один.", "Два."]           # no unit rendered again
        again, assembled = _records(ctx.work)
        assert again["units_key"] == man["units_key"]
        new = ctx.work.translation_fingerprint()
        assert again[FINGERPRINT] == assembled[FINGERPRINT] == new != man[FINGERPRINT]
        assert "Раз." in ctx.work.ru_srt.read_text(encoding="utf-8")
        assert ctx.work.output.read_bytes() == b"muxed 2"
        stamp = _mux_stamp(ctx.work)
        assert stamp["cleaned"] is False and stamp["tracks"]["dub"] is True
        assert stamp[FINGERPRINT] == new


def test_a_translation_built_again_after_synthesize_passed_reaches_the_stamp_next_run(
        monkeypatch) -> None:
    # the rebuild lands between synthesize's gate and assemble's: assemble compares with the
    # manifest, not with translation.json, so it waits for synthesize to re-stamp the manifest,
    # and the next run carries the new text through with a pair mux can vouch for
    class Rebuild:
        name = "rebuild"

        def done(self, ctx) -> bool:
            return False

        def run(self, ctx) -> None:
            _retext_ru(ctx.work, "Раз.")

    with tempfile.TemporaryDirectory() as td:
        ctx, engine = _shipped_uncleaned(td, monkeypatch)
        shipped = _mux_stamp(ctx.work)
        run_pipeline(ctx, [SynthesizeStage(), Rebuild(), VerifyStage(), AssembleStage(),
                           MuxStage()])
        assert ctx.work.output.read_bytes() == b"muxed 1"  # nothing ran past the rebuild
        assert _mux_stamp(ctx.work) == shipped

        run_pipeline(ctx, [st() for st in _TAIL])
        assert engine.calls == ["Один.", "Два."]
        assert "Раз." in ctx.work.ru_srt.read_text(encoding="utf-8")
        assert ctx.work.output.read_bytes() == b"muxed 2"
        stamp = _mux_stamp(ctx.work)
        assert stamp[FINGERPRINT] is not None
        assert stamp[FINGERPRINT] == ctx.work.translation_fingerprint() != shipped[FINGERPRINT]


def test_a_translation_built_again_after_synthesize_ran_reaches_the_stamp_next_run(
        monkeypatch) -> None:
    # synthesize re-stamps the manifest, the translation is built again, assemble writes the
    # subtitles from the newer text and mux stamps None; the next synthesize re-stamps again,
    # and assemble sees a manifest other than the one it read
    class Rebuild:
        name = "rebuild"

        def done(self, ctx) -> bool:
            return False

        def run(self, ctx) -> None:
            _retext_ru(ctx.work, "Три.")

    with tempfile.TemporaryDirectory() as td:
        ctx, engine = _shipped_uncleaned(td, monkeypatch)
        _retext_ru(ctx.work, "Раз.")
        run_pipeline(ctx, [SynthesizeStage(), Rebuild(), VerifyStage(), AssembleStage(),
                           MuxStage()])
        assert _mux_stamp(ctx.work)[FINGERPRINT] is None
        for dep in (ctx.work.dub_audio, ctx.work.en_srt, ctx.work.ru_srt):
            _backdate(dep, 20)                             # only a new assemble re-muxes
        _backdate(ctx.work.output, 10)

        run_pipeline(ctx, [st() for st in _TAIL])
        assert engine.calls == ["Один.", "Два."]
        assert "Три." in ctx.work.ru_srt.read_text(encoding="utf-8")
        assert _mux_stamp(ctx.work)[FINGERPRINT] == ctx.work.translation_fingerprint()


def test_a_text_ru_change_wakes_nothing_where_a_fingerprint_is_missing(monkeypatch) -> None:
    # missing, null and not a string read alike: no fingerprint, no comparison
    for gone in ("missing", None, 7):
        # the manifest names no translation: neither synthesize nor assemble wakes
        with tempfile.TemporaryDirectory() as td:
            ctx, engine = _shipped_uncleaned(td, monkeypatch)
            man, _ = _records(ctx.work)
            if gone == "missing":
                del man[FINGERPRINT]
            else:
                man[FINGERPRINT] = gone
            ctx.work.seg_manifest.write_text(json.dumps(man), encoding="utf-8")
            ru_srt = ctx.work.ru_srt.read_bytes()
            _retext_ru(ctx.work, "Раз.")
            assert SynthesizeStage().done(ctx) is True, gone
            assert AssembleStage().done(ctx) is True, gone
            run_pipeline(ctx, [st() for st in _TAIL])
            assert ctx.work.ru_srt.read_bytes() == ru_srt, gone
            assert ctx.work.output.read_bytes() == b"muxed 1", gone

        # assemble's stamp names no translation: assemble does not wake, whatever the manifest
        # says — synthesize compares the manifest with translation.json, a comparison of its own
        with tempfile.TemporaryDirectory() as td:
            ctx, engine = _shipped_uncleaned(td, monkeypatch)
            rep = json.loads(ctx.work.report.read_text(encoding="utf-8"))
            for key in (FINGERPRINT, ASSEMBLED_AGAINST):
                if gone == "missing":
                    del rep["assemble"][key]
                else:
                    rep["assemble"][key] = gone
            ctx.work.report.write_text(json.dumps(rep, ensure_ascii=False), encoding="utf-8")
            ru_srt = ctx.work.ru_srt.read_bytes()
            _retext_ru(ctx.work, "Раз.")
            run_pipeline(ctx, [SynthesizeStage()])          # re-stamps the manifest, renders nothing
            assert engine.calls == ["Один.", "Два."], gone
            man, _ = _records(ctx.work)
            assert man[FINGERPRINT] == ctx.work.translation_fingerprint()
            assert AssembleStage().done(ctx) is True, gone
            run_pipeline(ctx, [st() for st in _TAIL])
            assert ctx.work.ru_srt.read_bytes() == ru_srt, gone
            assert ctx.work.output.read_bytes() == b"muxed 1", gone


def test_an_assemble_stamp_from_before_the_manifest_key_still_carries_a_text_ru_change(
        monkeypatch) -> None:
    # such a stamp holds the subtitles' fingerprint alone, which then was the manifest's too
    with tempfile.TemporaryDirectory() as td:
        ctx, engine = _shipped_uncleaned(td, monkeypatch)
        rep = json.loads(ctx.work.report.read_text(encoding="utf-8"))
        del rep["assemble"][ASSEMBLED_AGAINST]
        ctx.work.report.write_text(json.dumps(rep, ensure_ascii=False), encoding="utf-8")
        _retext_ru(ctx.work, "Раз.")
        run_pipeline(ctx, [st() for st in _TAIL])
        assert engine.calls == ["Один.", "Два."]
        assert "Раз." in ctx.work.ru_srt.read_text(encoding="utf-8")
        assert _mux_stamp(ctx.work)[FINGERPRINT] == ctx.work.translation_fingerprint()
        assert _records(ctx.work)[1][ASSEMBLED_AGAINST] == ctx.work.translation_fingerprint()


def test_a_text_ru_change_never_wakes_synthesize_into_rendering_units(monkeypatch,
                                                                      capsys) -> None:
    # a synth_key or grouping that no longer matches the config only warns without --force; the
    # fingerprint wakes synthesize only where the run would reuse every unit and re-stamp
    def manifest_with(**fields):
        def edit(ctx):
            man, _ = _records(ctx.work)
            man.update(fields)
            ctx.work.seg_manifest.write_text(json.dumps(man, ensure_ascii=False),
                                             encoding="utf-8")
        return edit

    def unit_flagged(ctx):
        man, _ = _records(ctx.work)
        man["units"][1]["flag"] = "synth_error"
        ctx.work.seg_manifest.write_text(json.dumps(man, ensure_ascii=False), encoding="utf-8")

    def regrouped(ctx):
        ctx.cfg.group_gap_max = 5.0                        # the two sentences would now join

    def wav_gone(ctx):
        ctx.work.seg_wav(1).unlink()

    # and the skip is loud: what was not carried through, which unit or key stops it, --force
    for name, change, why in (
            ("synth_key", manifest_with(synth_key="other-engine|key"), "synth key changed"),
            ("grouping", regrouped, "grouping changed"),
            ("synth_error", unit_flagged, "u1 is flagged synth_error"),
            ("wav", wav_gone, "the wav of u1 is missing")):
        with tempfile.TemporaryDirectory() as td:
            ctx, engine = _shipped_uncleaned(td, monkeypatch)
            change(ctx)
            man = ctx.work.seg_manifest.read_bytes()
            capsys.readouterr()
            assert SynthesizeStage().done(ctx) is True, name   # unchanged text: no warning
            assert "text_ru" not in capsys.readouterr().err, name
            _retext_ru(ctx.work, "Раз.")
            assert SynthesizeStage().done(ctx) is True, name
            warn = [ln for ln in capsys.readouterr().err.splitlines() if "text_ru" in ln]
            assert len(warn) == 1 and "[warn]" in warn[0] and why in warn[0], (name, warn)
            assert "NOT carried to ru.srt" in warn[0], name
            # a bare --force would also run download and translate
            assert (f"`-m overdub {URL} --force --only synthesize verify assemble mux`"
                    in warn[0]), name
            run_pipeline(ctx, [SynthesizeStage()])
            assert engine.calls == ["Один.", "Два."], name
            assert ctx.work.seg_manifest.read_bytes() == man, name


def test_an_assemble_past_a_blocked_synthesize_does_not_rebuild_on_every_run(monkeypatch) -> None:
    # synthesize keeps the manifest on the old text (its key no longer matches the config), while
    # assemble runs for its own reason and writes the subtitles from the new one: the manifest's
    # fingerprint and assemble's then differ for good, and that must not re-assemble every run
    with tempfile.TemporaryDirectory() as td:
        ctx, engine = _shipped_uncleaned(td, monkeypatch)
        man, _ = _records(ctx.work)
        man["synth_key"] = "other-engine|key"              # wakes assemble, blocks synthesize
        ctx.work.seg_manifest.write_text(json.dumps(man, ensure_ascii=False), encoding="utf-8")
        _retext_ru(ctx.work, "Раз.")
        run_pipeline(ctx, [st() for st in _TAIL])
        assert engine.calls == ["Один.", "Два."]
        assert "Раз." in ctx.work.ru_srt.read_text(encoding="utf-8")
        assert _records(ctx.work)[1][FINGERPRINT] != man[FINGERPRINT]
        assert ctx.work.output.read_bytes() == b"muxed 2"
        muxed = ctx.work.output.read_bytes()
        _backdate(ctx.work.dub_audio, 20)
        _backdate(ctx.work.ru_srt, 20)
        _backdate(ctx.work.en_srt, 20)
        _backdate(ctx.work.output, 10)

        for _ in range(2):
            assert AssembleStage().done(ctx) is True
            assert MuxStage().done(ctx) is True
            run_pipeline(ctx, [st() for st in _TAIL])
            assert ctx.work.output.read_bytes() == muxed


def test_a_run_over_an_unchanged_translation_skips_synthesize_assemble_and_mux(
        monkeypatch) -> None:
    with tempfile.TemporaryDirectory() as td:
        ctx, engine = _shipped_uncleaned(td, monkeypatch)
        before = {p: p.read_bytes() for p in (ctx.work.seg_manifest, ctx.work.report,
                                              ctx.work.ru_srt, ctx.work.dub_audio)}
        assert all(st().done(ctx) for st in _TAIL)
        run_pipeline(ctx, [st() for st in _TAIL])
        assert engine.calls == ["Один.", "Два."]
        assert ctx.work.output.read_bytes() == b"muxed 1"
        assert {p: p.read_bytes() for p in before} == before


def test_assemble_stamps_the_translation_it_wrote_the_subtitles_from() -> None:
    with tempfile.TemporaryDirectory() as td:
        cfg = _cfg(td, atempo_floor=1.0, dub_lowpass_hz=0)
        ctx = _ctx(td, cfg)
        ctx.work.translation.write_text(TEXT["translation.json"], encoding="utf-8")
        engine = _Engine(cfg.tts_sample_rate)
        ctx.session.tts_engine = lambda _cfg: engine       # type: ignore[method-assign]
        run_pipeline(ctx, [SynthesizeStage(), VerifyStage()])
        synthesized = ctx.work.translation_fingerprint()
        # built again between synthesize and assemble: the subtitles are the new text's
        changed = [dict(TRANS[0], text_ru="Раз."), TRANS[1]]
        ctx.work.translation.write_text(json.dumps(changed, ensure_ascii=False), encoding="utf-8")
        run_pipeline(ctx, [AssembleStage()])
        stamp = json.loads(ctx.work.report.read_text(encoding="utf-8"))["assemble"]
        assert "Раз." in ctx.work.ru_srt.read_text(encoding="utf-8")
        assert stamp[FINGERPRINT] == ctx.work.translation_fingerprint() != synthesized
        man = json.loads(ctx.work.seg_manifest.read_text(encoding="utf-8"))
        assert mux_mod.built_from(ctx.work, man) is None   # the unit wavs are the older text's


def test_a_mux_without_a_dub_stamps_no_fingerprint(monkeypatch) -> None:
    _fake_media(monkeypatch)
    with tempfile.TemporaryDirectory() as td:
        ctx = _ctx(td)
        ctx.work.source_video.write_bytes(b"video")
        ctx.work.translation.write_text(TEXT["translation.json"], encoding="utf-8")
        MuxStage().run(ctx)
        stamp = _mux_stamp(ctx.work)
        assert stamp["tracks"]["dub"] is False and stamp[FINGERPRINT] is None
        assert mux_mod.shipped_unchanged(ctx.work) is None


def _nothing_may_run(monkeypatch, cfg: Config) -> None:
    """From here on a stage that is asked or run fails the test, and so does any child process:
    yt-dlp, ffmpeg and ffprobe are every way this pipeline reaches the network or the media."""
    def never(*args, **kw):
        raise AssertionError(f"something ran over a shipped workdir: {args[:2]}")

    for st in all_stages(cfg):
        monkeypatch.setattr(type(st), "done", never)
        monkeypatch.setattr(type(st), "run", never)
    monkeypatch.setattr(subprocess, "run", never)
    monkeypatch.setattr(subprocess, "Popen", never)


def _files(work: WorkDir) -> dict[str, bytes]:
    return {str(p.relative_to(work.root)): p.read_bytes()
            for p in sorted(work.root.rglob("*")) if p.is_file()}


def test_a_planned_run_over_a_shipped_workdir_runs_nothing_and_says_so_in_one_line(
        monkeypatch, capsys) -> None:
    with tempfile.TemporaryDirectory() as td:
        cfg = _cfg(td)
        ctx, _seen = _cleaned(td, monkeypatch, cfg)
        _nothing_may_run(monkeypatch, cfg)
        before = _files(ctx.work)
        capsys.readouterr()

        detail = cli._run_one(URL, cfg, force=False, only=None)    # `-m overdub <url>`

        printed = capsys.readouterr()
        skip, out = printed.out.splitlines()               # the export was not in out/ yet
        assert skip.startswith("[skip] aaaaaaaaaaa  ") and "has not changed" in skip
        assert out.startswith("[out ] ") and printed.err == ""
        assert "already shipped" in detail
        assert (cfg.output_dir / "T [aaaaaaaaaaa].mkv").read_bytes() == b"muxed 1"
        assert _files(ctx.work) == before                  # no report, rollup or timing rewritten

        cli._run_one(URL, cfg, force=False, only=None)     # the ordinary case: the export is there
        printed = capsys.readouterr()
        assert printed.out.splitlines() == [skip] and printed.err == ""

        # a transcript sweep with --only fetched the source again: still the same finished video
        ctx.work.source_video.write_bytes(b"video")
        ctx.work.source_audio.write_bytes(b"wav")
        cli._run_one(URL, cfg, force=False, only=None)
        assert capsys.readouterr().out.splitlines() == [skip]
        assert {n: (ctx.work.root / n).read_bytes() for n in ("source.mkv", "source.wav")} == {
            "source.mkv": b"video", "source.wav": b"wav"}
        assert ctx.work.output.read_bytes() == b"muxed 1"


def test_a_shipped_video_with_no_title_on_disk_is_skipped_without_asking_for_one(
        monkeypatch, capsys) -> None:
    # the export is named by the title, and a sidecar without one is completed over the network
    with tempfile.TemporaryDirectory() as td:
        cfg = _cfg(td)
        ctx, _seen = _cleaned(td, monkeypatch, cfg)
        ctx.work.info_json.write_text(json.dumps({"duration": 6.0}), encoding="utf-8")
        _nothing_may_run(monkeypatch, cfg)
        capsys.readouterr()
        cli._run_one(URL, cfg, force=False, only=None)
        (line,) = capsys.readouterr().out.splitlines()
        assert line.startswith("[skip] aaaaaaaaaaa  ")
        assert not cfg.output_dir.exists()


def test_a_translation_saved_again_with_the_same_content_is_still_skipped(
        monkeypatch, capsys) -> None:
    # scripts/build_translation.py rewrites the file on every build, so its mtime says nothing
    with tempfile.TemporaryDirectory() as td:
        cfg = _cfg(td)
        ctx, _seen = _cleaned(td, monkeypatch, cfg)
        _nothing_may_run(monkeypatch, cfg)
        later = ctx.work.output.stat().st_mtime + 3600
        ctx.work.translation.write_text(json.dumps(TRANS, indent=2), encoding="utf-8")
        os.utime(ctx.work.translation, (later, later))
        assert ctx.work.translation.read_text(encoding="utf-8") != TEXT["translation.json"]
        capsys.readouterr()
        cli._run_one(URL, cfg, force=False, only=None)
        assert capsys.readouterr().out.startswith("[skip] aaaaaaaaaaa  ")
        assert ctx.work.output.read_bytes() == b"muxed 1"


def test_a_shipped_workdir_stamped_before_the_fingerprint_is_skipped_and_gets_one(
        monkeypatch, capsys) -> None:
    with tempfile.TemporaryDirectory() as td:
        cfg = _cfg(td)
        ctx, _seen = _cleaned(td, monkeypatch, cfg)
        rep = json.loads(ctx.work.report.read_text(encoding="utf-8"))
        current = rep["mux"].pop(FINGERPRINT)
        ctx.work.report.write_text(json.dumps(rep), encoding="utf-8")
        _nothing_may_run(monkeypatch, cfg)
        capsys.readouterr()

        cli._run_one(URL, cfg, force=False, only=None)

        skip = capsys.readouterr().out.splitlines()[0]
        assert skip.startswith("[skip] aaaaaaaaaaa  ") and "recorded" in skip
        after = json.loads(ctx.work.report.read_text(encoding="utf-8"))
        assert after["mux"].pop(FINGERPRINT) == current == ctx.work.translation_fingerprint()
        assert after == rep                                # nothing else in the report moved
        assert ctx.work.output.read_bytes() == b"muxed 1"

        # from now on the stamp answers for itself: a change of text is a rebuild
        _retext(ctx.work, "Раз.")
        assert mux_mod.shipped_unchanged(ctx.work) is None
        assert _mux_stamp(ctx.work)[FINGERPRINT] == current


def test_the_skip_is_a_planned_runs_and_only_over_a_cleaned_dub_with_its_text(monkeypatch) -> None:
    def skipped(work: WorkDir, **how) -> bool:
        how = {"force": False, "only": None, "transcribe_only": False, **how}
        return cli._shipped_skip(work, **how) is not None

    def restamp(work: WorkDir, **fields) -> None:
        rep = json.loads(work.report.read_text(encoding="utf-8"))
        rep["mux"].update(fields)
        work.report.write_text(json.dumps(rep), encoding="utf-8")

    with tempfile.TemporaryDirectory() as td:
        ctx, _seen = _cleaned(td, monkeypatch)
        work = ctx.work
        good = work.report.read_bytes()
        assert skipped(work)
        # asked for specific work: the stage gates decide, as they did
        assert not skipped(work, force=True)
        assert not skipped(work, only={"synthesize", "verify", "assemble", "separate", "mux"})
        assert not skipped(work, transcribe_only=True)

        work.translate_pending.touch()                     # being translated again: not finished
        assert not skipped(work)
        assert work.report.read_bytes() == good
        work.translate_pending.unlink()

        restamp(work, **{FINGERPRINT: None})               # that mux could not name its dub's text
        assert not skipped(work)
        work.report.write_bytes(good)
        restamp(work, cleaned=False)                       # the binaries are here: the gates know
        assert not skipped(work)
        work.report.write_bytes(good)
        restamp(work, tracks={"dub": False, "en_srt": True, "ru_srt": True})
        assert not skipped(work)

        work.report.write_bytes(good)
        work.translation.write_text("[", encoding="utf-8")  # unreadable: nothing to compare
        assert not skipped(work)
        work.translation.write_text(TEXT["translation.json"], encoding="utf-8")
        assert skipped(work)
        work.report.unlink()                               # no stamp, no claim
        assert not skipped(work)
        work.report.write_bytes(good)
        work.output.unlink()                               # and no container, no finished video
        assert not skipped(work)


def test_assemble_alone_on_a_cleaned_workdir_is_skipped_not_degraded(monkeypatch) -> None:
    # without the manifest it would write source-timed subtitles and stamp the shipped dub
    # `no_synthesis`
    with tempfile.TemporaryDirectory() as td:
        ctx, _seen = _cleaned(td, monkeypatch)
        ru_srt = ctx.work.ru_srt.read_bytes()
        report = ctx.work.report.read_bytes()
        run_pipeline(ctx, [AssembleStage()])
        assert ctx.work.report.read_bytes() == report      # the stamp of the real assembly stays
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


# --- a re-mux never reads output.mkv ----------------------------------------------------
def test_a_remux_without_source_mkv_refuses_and_names_the_download(monkeypatch) -> None:
    # the dub was rebuilt on a cleaned workdir with no fetch: output.mkv holds a picture and an
    # original track, and mux still does not take them from there
    with tempfile.TemporaryDirectory() as td:
        ctx, seen = _cleaned(td, monkeypatch)
        assert seen.extracted == ["dub_ru.wav", "source.mkv", "source_bed.wav"]
        _write_dub(ctx.work)
        seen.extracted.clear()
        with pytest.raises(RuntimeError, match="run download"):
            MuxStage().run(ctx)
        assert seen.extracted == [] and len(seen.encodes) == 1     # refused before any read
        assert ctx.work.output.read_bytes() == b"muxed 1"
        assert _scratch(ctx.work) == []
        assert _present(ctx.work) == ["source_bed.wav", "dub_ru.wav", "segments"]  # nothing cleaned


def test_the_extraction_names_the_first_audio_track(monkeypatch) -> None:
    # a:0 is the track mux_args ships as the original, so the loudness reference and the duck
    # base are read from that same track whatever else the container carries
    calls: list[list[str]] = []
    monkeypatch.setattr(mux_mod.subprocess, "run", lambda argv, **kw: calls.append(list(argv)))
    mux_mod._extract("source.mkv", "orig.wav")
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
        assert _scratch(ctx.work) == []


def test_an_export_whose_stamp_is_lost_is_not_replaced_by_a_dubless_one(monkeypatch) -> None:
    # unknown is not "dub-less": with report.json gone or torn nothing says what output.mkv
    # carries, and neither a fetched source.mkv nor a manifest synthesize rewrote makes it known
    with tempfile.TemporaryDirectory() as td:
        ctx, seen = _cleaned(td, monkeypatch)
        ctx.work.report.unlink()
        with pytest.raises(RuntimeError, match="dub-less container"):
            MuxStage().run(ctx)
        ctx.work.source_video.write_bytes(b"video")
        with pytest.raises(RuntimeError, match="dub-less container"):
            MuxStage().run(ctx)
        _write_dub(ctx.work)
        ctx.work.dub_audio.unlink()
        ctx.work.report.write_text('{"mux": {"tracks"', encoding="utf-8")
        with pytest.raises(RuntimeError, match="dub-less container"):
            MuxStage().run(ctx)
        assert len(seen.encodes) == 1
        assert ctx.work.output.read_bytes() == b"muxed 1"
        assert _scratch(ctx.work) == []


def _commands_named(refusal: str) -> list[list[str]]:
    """The arguments of each command a refusal prints, taken from between its backticks."""
    return [command.split() for command in re.findall(r"`([^`]+)`", refusal)]


def _rebuild_named(refusal: str) -> list[str]:
    """The rebuild command of a refusal: the first one it prints."""
    return _commands_named(refusal)[0]


def test_the_refusal_on_a_cleaned_workdir_names_the_rebuild_and_the_dubless_run(
        monkeypatch, capsys) -> None:
    # neither source.mkv nor the dub is here, and a run without --only skips this video as
    # shipped: the way to a new dub is a stage list that starts at the fetch. The other way out
    # is for a video that is to ship without a dub, and it names its run too: with output.mkv
    # gone a run without --only is no longer a skip, it synthesizes the translation again.
    def never(self, ctx):
        raise AssertionError(f"{self.name} ran in the run that ships no dub")

    with tempfile.TemporaryDirectory() as td:
        cfg = _cfg(td)
        ctx, seen = _cleaned(td, monkeypatch, cfg)
        with pytest.raises(RuntimeError) as refusal:
            MuxStage().run(ctx)
        text = str(refusal.value)
        rebuild, dubless = _commands_named(text)
        assert rebuild == mux_mod.rebuild_command(URL).split()
        assert "\n" not in text and "delete output.mkv and run" in text
        assert len(seen.encodes) == 1 and ctx.work.output.read_bytes() == b"muxed 1"

        assert dubless[:4] == ["-m", "overdub", URL, "--only"] and "--force" not in dubless
        only = set(dubless[4:])
        assert only <= {st.name for st in all_stages(cfg)}
        ctx.work.output.unlink()                           # the second way out, taken
        # what the message says of a run without --only: not skipped, and synthesize is due
        assert cli._shipped_skip(ctx.work, force=False, only=None, transcribe_only=False) is None
        assert TranslateStage().done(ctx) is True and SynthesizeStage().done(ctx) is False

        calls = _fake_tools(monkeypatch)
        for stage in (TranscribeStage, TranslateStage, SynthesizeStage, AssembleStage):
            monkeypatch.setattr(stage, "run", never)
        capsys.readouterr()

        cli._run_one(URL, cfg, force=False, only=only)     # the run the message names

        ran = re.findall(r"^\[run \] (\w+)$", capsys.readouterr().out, flags=re.MULTILINE)
        assert ran == ["download", "mux"]
        assert len([c for c in calls if c[0] == "yt-dlp"]) == 1
        assert ctx.work.output.read_bytes() == b"muxed 2"
        argv = seen.encodes[-1]
        assert not any(a.endswith("_mix_ru.wav") for a in argv)    # no dub went into it
        stamp = _mux_stamp(ctx.work)
        assert stamp["tracks"] == {"dub": False, "en_srt": True, "ru_srt": True}
        assert stamp["cleaned"] is False


def test_verify_alone_on_a_cleaned_workdir_names_it_cleaned_and_the_rebuild(monkeypatch) -> None:
    # `run synthesize before verify` would be advice that cannot work: the unit wavs it renders
    # are deleted again by the mux that follows
    with tempfile.TemporaryDirectory() as td:
        ctx, _seen = _cleaned(td, monkeypatch)
        before = _files(ctx.work)
        assert VerifyStage().done(ctx) is False            # `--only verify` gets as far as run()
        with pytest.raises(RuntimeError) as refusal:
            VerifyStage().run(ctx)
        text = str(refusal.value)
        assert "cleaned after mux" in text and "\n" not in text
        named = _rebuild_named(text)
        assert named == mux_mod.rebuild_command(URL).split()
        assert "verify" in named[named.index("--only"):]
        assert "--force" in text and "--force" not in named
        assert _files(ctx.work) == before


OLD_VERIFY_REFUSAL = "segments/manifest.json missing — run synthesize before verify"


def test_verify_without_a_manifest_where_no_cleanup_ran_still_names_synthesize(
        monkeypatch) -> None:
    with tempfile.TemporaryDirectory() as td:              # translated, never synthesized
        ctx = _ctx(td)
        ctx.work.translation.write_text(TEXT["translation.json"], encoding="utf-8")
        with pytest.raises(RuntimeError) as refusal:
            VerifyStage().run(ctx)
        assert str(refusal.value) == OLD_VERIFY_REFUSAL
    with tempfile.TemporaryDirectory() as td:              # shipped, the binaries kept
        ctx, _seen = _cleaned(td, monkeypatch, _cfg(td, clean_after_mux=False))
        ctx.work.seg_manifest.unlink()
        with pytest.raises(RuntimeError) as refusal:
            VerifyStage().run(ctx)
        assert str(refusal.value) == OLD_VERIFY_REFUSAL


def test_the_rebuild_both_refusals_name_ships_a_new_dub_through_the_stage_gates(
        monkeypatch, capsys) -> None:
    def never(self, ctx):
        raise AssertionError(f"{self.name} ran over a workdir whose text is on disk")

    with tempfile.TemporaryDirectory() as td:
        cfg = _cfg(td, atempo_floor=1.0, dub_lowpass_hz=0, demucs_python=Path(sys.executable))
        ctx, seen = _cleaned(td, monkeypatch, cfg)
        named = []
        for stage in (VerifyStage(), MuxStage()):
            with pytest.raises(RuntimeError) as refusal:
                stage.run(ctx)
            named.append(_rebuild_named(str(refusal.value)))
        assert named[0] == named[1]                        # one command in both messages
        assert named[0][:4] == ["-m", "overdub", URL, "--only"]
        only = set(named[0][4:])
        assert only <= {st.name for st in all_stages(cfg)}
        # the text has not changed, so the same video without --only is a skip, not a rebuild
        assert mux_mod.shipped_unchanged(ctx.work)
        text = {n: (ctx.work.root / n).read_bytes()
                for n in ("sentences.json", "translation.json")}

        calls = _fake_tools(monkeypatch)
        engine = _Engine(cfg.tts_sample_rate)
        monkeypatch.setattr(Session, "tts_engine", lambda self, _cfg: engine)
        monkeypatch.setattr(TranscribeStage, "run", never)
        monkeypatch.setattr(TranslateStage, "run", never)
        seen.extracted.clear()
        capsys.readouterr()

        cli._run_one(URL, cfg, force=False, only=only)     # no --force: every gate is asked

        ran = re.findall(r"^\[run \] (\w+)$", capsys.readouterr().out, flags=re.MULTILINE)
        assert ran == ["download", "synthesize", "verify", "assemble", "separate", "mux"]
        assert len([c for c in calls if c[0] == "yt-dlp"]) == 1
        assert engine.calls == ["Один.", "Два."]
        assert seen.extracted == ["dub_ru.wav", "source.mkv", "source_bed.wav"]
        assert ctx.work.output.read_bytes() == b"muxed 2"
        stamp = _mux_stamp(ctx.work)
        assert stamp["tracks"]["dub"] is True and stamp["cleaned"] is True
        assert stamp[FINGERPRINT] == ctx.work.translation_fingerprint()
        assert {n: (ctx.work.root / n).read_bytes() for n in text} == text
        assert _present(ctx.work) == []                    # cleaned again, as after any mux

        # What verify's refusal says about --force. The report now holds verify's verdict on
        # these units, as after any full run, and the same text rendered again carries their
        # keys: the gate skips verify, and only --force has it judge them a second time.
        cli._run_one(URL, cfg, force=False, only=only)
        out = capsys.readouterr().out
        assert "[skip] verify" in out and "[run ] verify" not in out
        cli._run_one(URL, cfg, force=True, only=only)
        assert "[run ] verify" in capsys.readouterr().out
        assert ctx.work.output.read_bytes() == b"muxed 4"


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


def test_a_dubless_export_is_not_remuxed_from_itself(monkeypatch) -> None:
    # nothing to lose here, the stamp says this container never carried a dub — and still
    # output.mkv is not a source: one rule for every workdir without source.mkv
    seen = _fake_media(monkeypatch)
    with tempfile.TemporaryDirectory() as td:
        ctx = _ctx(td)
        ctx.work.source_video.write_bytes(b"video")
        ctx.work.en_srt.write_text(TEXT["en.srt"], encoding="utf-8")
        MuxStage().run(ctx)
        ctx.work.source_video.unlink()
        with pytest.raises(RuntimeError, match="run download"):
            MuxStage().run(ctx)
        assert len(seen.encodes) == 1
        assert ctx.work.output.read_bytes() == b"muxed 1"
        assert _scratch(ctx.work) == []


def test_mux_with_no_source_mkv_at_all_names_the_download(monkeypatch) -> None:
    _fake_media(monkeypatch)
    with tempfile.TemporaryDirectory() as td, pytest.raises(RuntimeError, match="run download"):
        MuxStage().run(_ctx(td))


# --- a smaller picture never replaces a larger one --------------------------------------
def _sizes(monkeypatch, **by_name) -> list[str]:
    """workdir.probe_video_size answering by file name (`source_mkv=(640, 360)`); a name not
    given answers None. Returns the names it was asked for."""
    asked: list[str] = []

    def probe(path):
        asked.append(Path(path).name)
        return by_name.get(Path(path).name.replace(".", "_"))

    monkeypatch.setattr(workdir, "probe_video_size", probe)
    return asked


def test_a_fetch_smaller_than_the_export_is_refused_before_anything_is_written(
        monkeypatch) -> None:
    # the SABR shape: YouTube served format 18 with exit 0, and the rebuild's mux would put that
    # 640x360 picture over the 1080p one the export carries
    seen = _fake_media(monkeypatch)
    _sizes(monkeypatch, source_mkv=(640, 360), output_mkv=(1920, 1080))
    with tempfile.TemporaryDirectory() as td:
        ctx = _dubbed(td)
        ctx.work.output.write_bytes(b"1080p export")
        with pytest.raises(RuntimeError) as refusal:
            MuxStage().run(ctx)
        text = str(refusal.value)
        assert "\n" not in text
        assert "1920x1080 → 640x360" in text
        assert "delete source.mkv, source.wav and source.info.json" in text
        assert _commands_named(text) == [mux_mod.rebuild_command(URL).split()]
        assert "delete output.mkv and run the same command" in text
        assert ctx.work.output.read_bytes() == b"1080p export"
        assert seen.extracted == [] and seen.encodes == []
        assert _scratch(ctx.work) == []
        assert _present(ctx.work) == list(BINARIES)        # nothing cleaned either


@pytest.mark.parametrize("sizes", [
    {"source_mkv": (1920, 1080), "output_mkv": (1920, 1080)},     # the same
    {"source_mkv": (1440, 1080), "output_mkv": (1920, 1080)},     # narrower, same short side
    {"source_mkv": (1920, 1080), "output_mkv": (640, 360)},       # larger
    {"source_mkv": None, "output_mkv": (1920, 1080)},             # no answer for the fetch
    {"source_mkv": (640, 360), "output_mkv": None},               # no answer for the export
])
def test_a_fetch_as_large_or_unknown_is_muxed_as_before(monkeypatch, sizes) -> None:
    seen = _fake_media(monkeypatch)
    _sizes(monkeypatch, **sizes)
    with tempfile.TemporaryDirectory() as td:
        ctx = _dubbed(td)
        ctx.work.output.write_bytes(b"old export")
        MuxStage().run(ctx)
        assert ctx.work.output.read_bytes() == b"muxed 1"
        assert len(seen.encodes) == 1 and _present(ctx.work) == []


def test_the_first_mux_has_no_export_to_compare_and_probes_nothing(monkeypatch) -> None:
    _fake_media(monkeypatch)
    asked = _sizes(monkeypatch, source_mkv=(640, 360))
    with tempfile.TemporaryDirectory() as td:
        ctx = _dubbed(td)
        MuxStage().run(ctx)
        assert ctx.work.output.read_bytes() == b"muxed 1"
    assert asked == []


def test_in_a_stage_major_batch_the_smaller_fetch_fails_alone(monkeypatch) -> None:
    urls = [f"https://youtu.be/{c * 11}" for c in "bcd"]
    shrunk = "c" * 11

    def probe(path):
        path = Path(path)
        if path.parent.name != shrunk:
            return None
        return (640, 360) if path.name == "source.mkv" else (1920, 1080)

    _fake_media(monkeypatch)
    monkeypatch.setattr(workdir, "probe_video_size", probe)
    with tempfile.TemporaryDirectory() as td:
        cfg = _cfg(td)
        works = [_dubbed(td, cfg, url).work for url in urls]
        works[1].output.write_bytes(b"1080p export")
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = cli._run_batch_stage_major(urls, cfg, force=True, only=None,
                                              stages=[MuxStage()], finalize=lambda ctx: "out.mkv")
        summary = out.getvalue().split("batch summary", 1)[1]
        assert code == 1
        assert works[1].output.read_bytes() == b"1080p export"
        assert all(w.output.read_bytes().startswith(b"muxed ") for w in (works[0], works[2]))
        assert f"[ok  ] {'b' * 11}  out.mkv" in summary
        assert f"[ok  ] {'d' * 11}  out.mkv" in summary
        (failed,) = [line for line in summary.splitlines() if line.startswith("[FAIL]")]
        assert failed.startswith(f"[FAIL] {shrunk}  mux: RuntimeError: ")
        assert "1920x1080 → 640x360" in failed and "delete source.mkv, source.wav and source.info.json" in failed


def test_a_rebuild_whose_fetch_is_smaller_stops_at_download_and_every_later_run_stops_there(
        monkeypatch, capsys) -> None:
    # the refusal at mux came after synthesize, verify, assemble and separate had run for nothing,
    # and the stamp still said `cleaned`, so the next planned run skipped the video as shipped
    def never(self, ctx):
        raise AssertionError(f"{self.name} ran after the fetch came back smaller")

    with tempfile.TemporaryDirectory() as td:
        cfg = _cfg(td)
        ctx, seen = _cleaned(td, monkeypatch, cfg)
        calls = _fake_tools(monkeypatch)
        _sizes(monkeypatch, source_mkv=(640, 360), output_mkv=(1920, 1080))
        for stage in (TranscribeStage, TranslateStage, SynthesizeStage, VerifyStage,
                      AssembleStage, separate_mod.SeparateStage, MuxStage):
            monkeypatch.setattr(stage, "run", never)
        capsys.readouterr()

        texts = []
        with pytest.raises(RuntimeError) as refusal:       # the rebuild a refusal names
            cli._run_one(URL, cfg, force=False, only=set(mux_mod.REBUILD_STAGES))
        texts.append(str(refusal.value))
        assert re.findall(r"^\[run \] (\w+)$", capsys.readouterr().out, re.MULTILINE) == [
            "download"]
        assert len([c for c in calls if c[0] == "yt-dlp"]) == 1

        # the next planned run is not a skip: it stops at download with the same refusal, and
        # neither it nor --force fetches again over the smaller source.mkv
        assert cli._shipped_skip(ctx.work, force=False, only=None, transcribe_only=False) is None
        for force in (False, True):
            with pytest.raises(RuntimeError) as refusal:
                cli._run_one(URL, cfg, force=force, only=None)
            texts.append(str(refusal.value))
        assert len(set(texts)) == 1 and "1920x1080 → 640x360" in texts[0]
        assert "\n" not in texts[0] and "delete source.mkv, source.wav and source.info.json" in texts[0]
        assert len([c for c in calls if c[0] == "yt-dlp"]) == 1
        assert ctx.work.output.read_bytes() == b"muxed 1" and len(seen.encodes) == 1

        # the first way out taken: with the fetch deleted the video is a shipped skip again
        ctx.work.source_video.unlink()
        ctx.work.source_audio.unlink()
        assert cli._shipped_skip(ctx.work, force=False, only=None, transcribe_only=False)


TRANSCRIPT_SIDE = {"download", "transcribe", "diarize"}     # route B's transcript pass


def _shrunk(td: str, monkeypatch, cfg: Config, url: str = URL) -> Context:
    """A cleaned workdir whose fetch came back at 640x360 under a 1080p export, the moment the
    refusal is raised: source.mkv and source.wav on disk beside output.mkv."""
    _fake_media(monkeypatch)
    ctx = _dubbed(td, cfg, url)
    MuxStage().run(ctx)
    ctx.work.source_video.write_bytes(b"video")
    ctx.work.source_audio.write_bytes(b"wav")
    return ctx


@pytest.mark.parametrize("sidecars", [
    ("source.info.json",),                              # the merge path
    ("source.mkv.info.json",),                          # the single-format '/b' fallback
    ("source.info.json", "source.mkv.info.json"),
    (),
])
def test_the_way_out_that_fetches_again_deletes_the_sidecar_so_the_report_keeps_the_export_size(
        monkeypatch, sidecars) -> None:
    # left behind, the sidecar of the refused fetch described its 640x360 picture as the one in
    # the 1080p output.mkv, and every later run.json sent the export to triage as 360p
    with tempfile.TemporaryDirectory() as td:
        ctx = _shrunk(td, monkeypatch, _cfg(td))
        _sizes(monkeypatch, source_mkv=(640, 360), output_mkv=(1920, 1080))
        ctx.work.info_json.unlink()
        for name in sidecars:
            (ctx.work.root / name).write_text(TEXT["source.info.json"], encoding="utf-8")

        text = mux_mod.smaller_picture_refusal(ctx.work, URL)
        named = re.split(r", | and ", re.search(
            r"To fetch the source again, delete (.+?) and run `", text).group(1))
        assert sorted(named) == sorted(["source.mkv", "source.wav", *sidecars])
        for name in named:                                 # the way out, taken as written
            (ctx.work.root / name).unlink()

        _fake_ffprobe(monkeypatch, original="00:00:06.000000000\n")
        run = runreport.build_run_report(ctx.work, ctx.cfg)
        assert (run["download"]["width"], run["download"]["height"]) == (1920, 1080)
        assert "low_resolution_360p" not in run["degraded"]


def _transcript_stages_pass(monkeypatch) -> None:
    for stage in (TranscribeStage, DiarizeStage):
        monkeypatch.setattr(stage, "run", lambda self, ctx: None)


def test_a_transcript_pass_over_a_smaller_fetch_neither_refuses_nor_fetches_again(
        monkeypatch, capsys) -> None:
    # the export is not this run's to write, so the refusal that guards it has nothing to stop
    with tempfile.TemporaryDirectory() as td:
        cfg = _cfg(td)
        ctx = _shrunk(td, monkeypatch, cfg)
        calls = _fake_tools(monkeypatch)
        _sizes(monkeypatch, source_mkv=(640, 360), output_mkv=(1920, 1080))
        _transcript_stages_pass(monkeypatch)
        capsys.readouterr()

        cli._run_one(URL, cfg, force=False, only=set(TRANSCRIPT_SIDE))

        assert "[skip] download  (artifact exists)" in capsys.readouterr().out
        assert [c for c in calls if c[0] == "yt-dlp"] == []
        assert ctx.work.output.read_bytes() == b"muxed 1"

        # every run that builds the dub still refuses, before it fetches: a planned run, the
        # rebuild the refusal names, an --only with mux, and the scripts/drain.py tail, whose mux
        # follows in a child of its own
        tail = {st.name for st in all_stages(cfg)} - {"mux"}
        for only in (None, set(mux_mod.REBUILD_STAGES), {"download", "mux"}, tail):
            with pytest.raises(RuntimeError, match="1920x1080 → 640x360"):
                cli._run_one(URL, cfg, force=False, only=only)
        assert [c for c in calls if c[0] == "yt-dlp"] == []
        assert ctx.work.output.read_bytes() == b"muxed 1"


def test_a_transcript_pass_whose_own_fetch_comes_back_smaller_finishes_and_the_rebuild_refuses(
        monkeypatch) -> None:
    with tempfile.TemporaryDirectory() as td:
        cfg = _cfg(td)
        ctx, _seen = _cleaned(td, monkeypatch, cfg)
        calls = _fake_tools(monkeypatch)
        _sizes(monkeypatch, source_mkv=(640, 360), output_mkv=(1920, 1080))
        _transcript_stages_pass(monkeypatch)

        cli._run_one(URL, cfg, force=False, only=set(TRANSCRIPT_SIDE))
        assert ctx.work.source_video.exists()              # fetched, and kept
        assert len([c for c in calls if c[0] == "yt-dlp"]) == 1
        # its sidecar says 640x360, and the export it did not touch is 1080p: the report follows
        # the export, so the video does not go to triage as a 360p fetch
        run = json.loads((ctx.work.root / "run.json").read_text(encoding="utf-8"))
        assert (run["download"]["width"], run["download"]["height"]) == (1920, 1080)
        assert "low_resolution_360p" not in run["degraded"]

        with pytest.raises(RuntimeError, match="1920x1080 → 640x360"):
            cli._run_one(URL, cfg, force=False, only=None)
        assert len([c for c in calls if c[0] == "yt-dlp"]) == 1
        assert ctx.work.output.read_bytes() == b"muxed 1"


def test_a_stage_major_transcript_pass_over_smaller_fetches_prefetches_nothing(monkeypatch) -> None:
    urls = [f"https://youtu.be/{c * 11}" for c in "bc"]
    with tempfile.TemporaryDirectory() as td:
        cfg = _cfg(td, download_concurrency=2)
        works = [_shrunk(td, monkeypatch, cfg, url).work for url in urls]
        calls = _fake_tools(monkeypatch)
        _sizes(monkeypatch, source_mkv=(640, 360), output_mkv=(1920, 1080))
        _transcript_stages_pass(monkeypatch)
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = cli._run_batch_stage_major(urls, cfg, force=False, only=set(TRANSCRIPT_SIDE),
                                              finalize=lambda ctx: "out.mkv")
        assert code == 0, out.getvalue()
        assert "prefetch" not in out.getvalue()
        assert [c for c in calls if c[0] == "yt-dlp"] == []
        assert all(w.output.read_bytes() == b"muxed 1" for w in works)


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


def _reported(run: dict) -> dict:
    """What a recomputed run.json may not move once the sources are gone."""
    return {"video_sec": run["timings"]["video_sec"],
            "video_sec_source": run["timings"]["video_sec_source"],
            "width": run["download"]["width"], "height": run["download"]["height"],
            "degraded": run["degraded"]}


def test_run_json_recomputed_on_a_cleaned_workdir_keeps_duration_size_and_degraded(
        monkeypatch) -> None:
    def no_probe(*args, **kw):
        raise AssertionError(f"a media probe was run: {args}")

    with tempfile.TemporaryDirectory() as td:
        ctx, _seen = _cleaned(td, monkeypatch, _cfg(td, clean_after_mux=False))
        before = _reported(runreport.build_run_report(ctx.work, ctx.cfg))   # sources on disk
        assert before == {"video_sec": 6.0, "video_sec_source": "info_json",
                          "width": 640, "height": 360, "degraded": ["low_resolution_360p"]}
        ctx.work.clean_after_mux()
        assert _present(ctx.work) == []
        monkeypatch.setattr(workdir, "probe_video_size", no_probe)
        monkeypatch.setattr(runreport.subprocess, "run", no_probe)
        assert _reported(runreport.build_run_report(ctx.work, ctx.cfg)) == before
        assert _reported(runreport.build_run_report(ctx.work, ctx.cfg)) == before


def _fake_ffprobe(monkeypatch, *, original: str) -> list[list[str]]:
    """ffprobe over a video whose original audio runs 9.5 s under an 11 s dub. source.wav and
    source.mkv answer 9.5; output.mkv answers 11.0 as a whole, and `original` for the DURATION
    tag of one stream. Returns the argv list it fills."""
    asked: list[list[str]] = []

    def ffprobe(argv, **kw):
        argv = [str(a) for a in argv]
        asked.append(argv)
        if Path(argv[-1]).name != "output.mkv":
            return SimpleNamespace(stdout="9.5\n")
        return SimpleNamespace(stdout=original if "-select_streams" in argv else "11.0\n")

    monkeypatch.setattr(runreport.subprocess, "run", ffprobe)
    return asked


NO_DURATION = json.dumps({"title": "T", "width": 640, "height": 360})   # a sidecar without one


def test_without_a_sidecar_duration_a_cleaned_workdir_keeps_the_length_of_the_original_track(
        monkeypatch) -> None:
    with tempfile.TemporaryDirectory() as td:
        ctx, _seen = _cleaned(td, monkeypatch, _cfg(td, clean_after_mux=False))
        ctx.work.info_json.write_text(NO_DURATION, encoding="utf-8")
        asked = _fake_ffprobe(monkeypatch, original="00:00:09.500000000\n")
        before = _reported(runreport.build_run_report(ctx.work, ctx.cfg))   # sources on disk
        assert (before["video_sec"], before["video_sec_source"]) == (9.5, "ffprobe")
        assert [Path(argv[-1]).name for argv in asked] == ["source.wav"]

        ctx.work.clean_after_mux()
        asked.clear()
        assert _reported(runreport.build_run_report(ctx.work, ctx.cfg)) == before
        (argv,) = asked                                    # one probe, of output.mkv
        assert argv[argv.index("-select_streams") + 1] == "a:0"     # the original, not the dub
        assert "format=duration" not in " ".join(argv)     # never the container's own length


def test_an_output_mkv_that_names_no_track_length_leaves_the_sentence_bound(monkeypatch) -> None:
    with tempfile.TemporaryDirectory() as td:
        ctx, _seen = _cleaned(td, monkeypatch)
        ctx.work.info_json.write_text(NO_DURATION, encoding="utf-8")
        for answer in ("\n", "N/A\n"):                     # no tag, or one with no time in it
            _fake_ffprobe(monkeypatch, original=answer)
            timings = runreport.build_run_report(ctx.work, ctx.cfg)["timings"]
            assert (timings["video_sec"], timings["video_sec_source"]) == (5.0, "sentences")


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
    assert asked == ["output.mkv", "source.mkv", "output.mkv"]   # the export, beside the fetch


def _separate_ctx(td: str, *containers: str) -> Context:
    """A workdir holding only `containers`, for a SeparateStage whose demucs venv "exists"."""
    ctx = _ctx(td, _cfg(td, demucs_python=Path(sys.executable)))
    for name in containers:
        (ctx.work.root / name).write_bytes(b"")
    return ctx


def test_separate_builds_the_bed_from_the_first_audio_track_of_source_mkv(monkeypatch) -> None:
    calls = _fake_tools(monkeypatch)
    with tempfile.TemporaryDirectory() as td:
        ctx = _separate_ctx(td, "source.mkv", "output.mkv")
        separate_mod.SeparateStage().run(ctx)
        source = str(ctx.work.source_video)
        assert ctx.work.source_bed.read_bytes() == b"bed"
    probe = next(c for c in calls if c[0] == "ffprobe")
    ffmpeg = next(c for c in calls if c[0] == "ffmpeg")
    assert probe[-1] == source                             # the plan is cut to the source's length
    assert ffmpeg[ffmpeg.index("-i") + 1] == source
    assert ffmpeg[ffmpeg.index("-map") + 1] == "0:a:0"     # the track mux ships as the original


def test_a_chunked_extraction_names_the_first_audio_track_too(monkeypatch) -> None:
    calls: list[list[str]] = []
    monkeypatch.setattr(separate_mod.subprocess, "run",
                        lambda argv, **kw: calls.append([str(a) for a in argv]))
    with tempfile.TemporaryDirectory() as td:
        separate_mod._extract_chunks(Path(td) / "source.mkv", Path(td) / "_parts",
                                     [(0.0, 10.0), (5.0, 20.0)])
    assert [c[c.index("-map") + 1] for c in calls] == ["0:a:0", "0:a:0"]
    assert all(c.index("-i") < c.index("-map") < len(c) - 1 for c in calls)


def test_separate_without_source_mkv_refuses_and_names_the_download(monkeypatch) -> None:
    # output.mkv is as long as its longest track, and a dub that outlasts the original would
    # stretch the chunk plan and pad the bed with silence
    calls = _fake_tools(monkeypatch)
    with tempfile.TemporaryDirectory() as td:
        ctx = _separate_ctx(td, "output.mkv")
        with pytest.raises(RuntimeError, match="run download"):
            separate_mod.SeparateStage().run(ctx)
        assert calls == []                                 # refused before any probe or decode
        assert not ctx.work.source_bed.exists() and _scratch(ctx.work) == []
        assert ctx.work.output.read_bytes() == b""


def test_separate_with_no_container_at_all_names_the_download(monkeypatch) -> None:
    calls = _fake_tools(monkeypatch)
    with tempfile.TemporaryDirectory() as td:
        with pytest.raises(RuntimeError, match="run download"):
            separate_mod.SeparateStage().run(_separate_ctx(td))
    assert calls == []


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
