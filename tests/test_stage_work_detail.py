"""Every stage that leaves a wall in timings.json leaves its work figure beside it.

Run: .venv-asr/Scripts/python.exe -X utf8 tests/test_stage_work_detail.py   (or via pytest)

Tmpdir, tiny wavs, faked yt-dlp / ffmpeg / whisper — no network, no GPU, no media.

run.json's `work_complete` is true only when each stage in `stages` has a `detail[x].work_sec`
that does not exceed its wall, so the thing pinned here is the PAIR, not the key: each stage is
driven through run_pipeline, which is what writes the wall, and the result is read back through
runreport._stage_overhead, the function that decides whether the pair counts. A work_sec under a
wrong stage name, or one larger than its wall, passes a "the key exists" check and fails this.

The clock is replaced for the whole process during a test, so the pipeline's wall and the
stage's own figure are read off one clock and the expected numbers are exact:

  download, assemble, mux, translate — the whole wall is work, overhead 0.0
  verify — the model load is left out of work_sec and written beside it as model_load_sec
  transcribe (Parakeet) — the same, for the start of the worker the session hands every video
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_ROOT))
sys.path.insert(0, str(_ROOT / "scripts"))

import build_translation                                             # noqa: E402
from overdub import parakeet as parakeet_mod                         # noqa: E402
from overdub import runreport, timings                               # noqa: E402
from overdub.config import Config                                    # noqa: E402
from overdub.pipeline import Context, Session, run_pipeline          # noqa: E402
from overdub.stages import assemble as assemble_mod                  # noqa: E402
from overdub.stages import download as download_mod                  # noqa: E402
from overdub.stages import mux as mux_mod                            # noqa: E402
from overdub.stages import verify as verify_mod                      # noqa: E402
from overdub.stages.transcribe import TranscribeStage                # noqa: E402
from overdub.stages.translate import TranslateStage                  # noqa: E402
from overdub.workdir import WorkDir                                  # noqa: E402

URL = "https://youtu.be/vid00000001"
SR = 24000
TRANS = [{"id": 0, "src_en": "One.", "text_ru": "Один.", "text_tts": "Один.",
          "start": 0.0, "end": 1.0, "status": "ok"},
         {"id": 1, "src_en": "Two.", "text_ru": "Два.", "text_tts": "Два.",
          "start": 1.0, "end": 2.0, "status": "ok"}]


class _Clock:
    """A perf_counter that moves only when a fake says the work took time."""

    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t

    def tick(self, seconds: float) -> None:
        self.t += seconds


@pytest.fixture
def clock(monkeypatch) -> _Clock:
    c = _Clock()
    monkeypatch.setattr(time, "perf_counter", c)
    return c


def _ctx(tmp: str) -> Context:
    cfg = Config()
    cfg.work_root = Path(tmp)
    return Context(url=URL, cfg=cfg, work=WorkDir.for_url(URL, cfg.work_root))


def _drive(ctx: Context, stage, *, force: bool = False) -> None:
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
        run_pipeline(ctx, [stage], force=force, only=None)


def _timings(ctx: Context) -> tuple[dict, dict, dict]:
    """(stages, detail, overhead) — the overhead as run.json would compute it."""
    doc = json.loads((ctx.work.root / "timings.json").read_text(encoding="utf-8"))
    stages, detail = doc.get("stages", {}), doc.get("detail", {})
    return stages, detail, runreport._stage_overhead(stages, detail)[0]


def _tone(seconds: float, sr: int, channels: int = 1) -> np.ndarray:
    t = np.arange(int(seconds * sr)) / sr
    mono = (0.3 * np.sin(2 * np.pi * 220 * t)).astype("float32")
    return np.stack([mono] * channels, axis=1) if channels > 1 else mono


def _dubbed(ctx: Context) -> None:
    """translation.json, a two-unit manifest and the two unit wavs it names."""
    w = ctx.work
    w.translation.write_text(json.dumps(TRANS, ensure_ascii=False), encoding="utf-8")
    units = [{"ids": [t["id"]], "start": t["start"], "end": t["end"], "samples": SR,
              "text_tts": t["text_tts"]} for t in TRANS]
    w.seg_manifest.write_text(json.dumps(
        {"units": units, "sample_rate": SR, "synth_key": "k", "units_key": "u",
         "complete": True}), encoding="utf-8")
    for t in TRANS:
        sf.write(str(w.seg_wav(t["id"])), _tone(1.0, SR), SR, subtype="PCM_16")


# --- download ------------------------------------------------------------------
@pytest.mark.parametrize("audio_only", [False, True])
def test_download_bills_the_fetch_and_the_extraction_as_work(monkeypatch, clock,
                                                             audio_only) -> None:
    def run(argv, **kw):
        if argv[0] == "yt-dlp":
            out = argv[argv.index("-o") + 1]
            Path(out.replace("%(ext)s", "webm")).write_bytes(b"\0" * 64)
            clock.tick(30.0)
        else:                                              # ffmpeg: the wav extraction
            Path(argv[-1]).write_bytes(b"RIFFfake")
            clock.tick(2.0)
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr(download_mod.subprocess, "run", run)
    monkeypatch.setattr(download_mod, "_tool_exe", lambda name: name)
    with tempfile.TemporaryDirectory() as td:
        ctx = _ctx(td)
        _drive(ctx, download_mod.DownloadStage(audio_only=audio_only))
        stages, detail, overhead = _timings(ctx)
    assert stages == {"download": 32.0}
    # the client stamp is written into the same entry and has to survive beside the figure
    assert detail["download"] == {"client": "web_embedded", "work_sec": 32.0}
    assert overhead == {"download": 0.0}


# --- verify --------------------------------------------------------------------
def _loads_in(clock: _Clock, seconds: float):
    def whisper(cfg, model, *, role):
        clock.tick(seconds)
        return object()
    return whisper


def test_verify_keeps_the_model_load_out_of_work_and_records_it_beside(monkeypatch,
                                                                       clock) -> None:
    def roundtrip(model, wav, ref, lang):
        clock.tick(2.0)
        return 1.0, "heard", "heard"

    monkeypatch.setattr(verify_mod, "roundtrip_similarity", roundtrip)
    with tempfile.TemporaryDirectory() as td:
        ctx = _ctx(td)
        ctx.cfg.verify_roundtrip = True
        ctx.session.whisper = _loads_in(clock, 5.0)        # type: ignore[method-assign]
        _dubbed(ctx)
        _drive(ctx, verify_mod.VerifyStage())
        stages, detail, overhead = _timings(ctx)
    assert stages == {"verify": 9.0}
    assert detail["verify"] == {"work_sec": 4.0, "model_load_sec": 5.0}    # two units, 2 s each
    assert overhead == {"verify": 5.0}


def test_verify_with_the_roundtrip_off_overwrites_an_earlier_load_with_zero(monkeypatch,
                                                                            clock) -> None:
    # The detail entry is merged, not replaced: a run that loads nothing must still write the
    # field, or the workdir keeps the load of an earlier round-trip run beside this run's wall.
    def normalize(text):
        clock.tick(0.5)
        return text

    monkeypatch.setattr(verify_mod, "normalize_for_compare", normalize)
    with tempfile.TemporaryDirectory() as td:
        ctx = _ctx(td)
        assert ctx.cfg.verify_roundtrip is False           # the shipped default
        ctx.session.whisper = _loads_in(clock, 5.0)        # type: ignore[method-assign]
        _dubbed(ctx)
        timings.record_stage_detail(ctx.work, "verify", work_sec=4.0, model_load_sec=5.0)
        _drive(ctx, verify_mod.VerifyStage())
        stages, detail, overhead = _timings(ctx)
    assert stages == {"verify": 1.0}                       # two units, 0.5 s of text work each
    assert detail["verify"] == {"work_sec": 1.0, "model_load_sec": 0.0}
    assert overhead == {"verify": 0.0}


# --- transcribe (Parakeet) -----------------------------------------------------
_SENTENCE = "The first sentence is long enough to stand alone."


def _starting_worker(clock: _Clock, *, load: float, decode: float):
    """A ParakeetWorker stand-in: its constructor is the model load, transcribe the decode."""
    class _Worker:
        def __init__(self, python, **kw) -> None:
            clock.tick(load)

        def transcribe(self, wav):
            clock.tick(decode)
            words = [{"text": t, "start": i * 0.4, "end": i * 0.4 + 0.3, "seg_end": False}
                     for i, t in enumerate(_SENTENCE.split())]
            return words, {"holes": [], "hole_words_recovered": 0, "vad_blocks": 1,
                           "vad_speech_sec": 4.0, "vad_sec": 0.5, "decode_sec": 2.0,
                           "hole_reread_sec": 0.0}

        def close(self) -> None:
            pass
    return _Worker


def _transcribe_sweep(monkeypatch, clock: _Clock, td: str) -> list[tuple[Context, str]]:
    """Two videos through the transcribe stage on one session, as the stage-major driver runs a
    sweep: the first starts the worker (20 s), each decode takes 3 s. → [(ctx, output)]."""
    monkeypatch.setattr(parakeet_mod, "ParakeetWorker",
                        _starting_worker(clock, load=20.0, decode=3.0))
    session = Session()
    out = []
    for url in ("https://youtu.be/vid00000001", "https://youtu.be/vid00000002"):
        cfg = Config(asr_engine="parakeet")
        cfg.work_root = Path(td)
        ctx = Context(url=url, cfg=cfg, work=WorkDir.for_url(url, cfg.work_root),
                      session=session)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            run_pipeline(ctx, [TranscribeStage()], force=False, only=None, owns_session=False)
        out.append((ctx, buf.getvalue()))
    session.clear()
    return out


def test_transcribe_keeps_the_worker_start_out_of_work_and_records_it_beside(monkeypatch,
                                                                             clock) -> None:
    with tempfile.TemporaryDirectory() as td:
        (first, _), (second, _) = _transcribe_sweep(monkeypatch, clock, td)
        stages1, detail1, overhead1 = _timings(first)
        stages2, detail2, overhead2 = _timings(second)
    assert stages1 == {"transcribe": 23.0}
    assert detail1["transcribe"]["work_sec"] == 3.0
    assert detail1["transcribe"]["model_load_sec"] == 20.0
    assert overhead1 == {"transcribe": 20.0}
    # the second video gets the running worker: no load, and the field is written at 0.0
    assert stages2 == {"transcribe": 3.0}
    assert detail2["transcribe"]["work_sec"] == 3.0
    assert detail2["transcribe"]["model_load_sec"] == 0.0
    assert overhead2 == {"transcribe": 0.0}


def test_the_transcribe_line_prints_the_work_and_the_load_apart(monkeypatch, clock) -> None:
    with tempfile.TemporaryDirectory() as td:
        (_, out1), (_, out2) = _transcribe_sweep(monkeypatch, clock, td)
    line1 = next(ln for ln in out1.splitlines() if "sentences" in ln)
    line2 = next(ln for ln in out2.splitlines() if "sentences" in ln)
    assert "(3.0s work, 20.0s model load)" in line1, line1
    assert "(3.0s work, 0.0s model load)" in line2, line2


# --- assemble ------------------------------------------------------------------
def test_assemble_bills_its_whole_wall_as_work(monkeypatch, clock) -> None:
    monkeypatch.setattr(assemble_mod.shutil, "which", lambda _name: "ffmpeg")
    monkeypatch.setattr(assemble_mod, "_apply_lowpass", lambda path, sr, hz: clock.tick(3.0))
    with tempfile.TemporaryDirectory() as td:
        ctx = _ctx(td)
        ctx.cfg.dub_lowpass_hz = 4000                      # low enough to apply at 24 kHz
        _dubbed(ctx)
        _drive(ctx, assemble_mod.AssembleStage())
        assert ctx.work.dub_audio.exists()                 # the full path ran, not a degraded exit
        stages, detail, overhead = _timings(ctx)
    assert stages == {"assemble": 3.0}
    assert detail["assemble"] == {"work_sec": 3.0}
    assert overhead == {"assemble": 0.0}


def test_a_degraded_assemble_reports_its_work_too(monkeypatch, clock) -> None:
    # The degraded exits return, so the pipeline records a wall for them; a wall with no work
    # figure beside it would leave every dub-less video at work_complete False.
    monkeypatch.setattr(assemble_mod, "_write_srt", lambda path, rows, **kw: clock.tick(1.5))
    with tempfile.TemporaryDirectory() as td:
        ctx = _ctx(td)
        ctx.work.sentences.write_text(json.dumps(
            [{"id": 0, "text": "One.", "start": 0.0, "end": 1.0}]), encoding="utf-8")
        _drive(ctx, assemble_mod.AssembleStage())
        rep = json.loads(ctx.work.report.read_text(encoding="utf-8"))
        stages, detail, overhead = _timings(ctx)
    assert rep["assemble"]["degraded"] == "no_translation"
    assert stages == {"assemble": 1.5}
    assert detail["assemble"] == {"work_sec": 1.5}
    assert overhead == {"assemble": 0.0}


# --- mux -----------------------------------------------------------------------
def _muxable(ctx: Context) -> None:
    w = ctx.work
    _dubbed(ctx)
    w.source_video.write_bytes(b"video")
    w.source_bed.write_bytes(b"bed")
    sf.write(str(w.dub_audio), _tone(2.0, SR), SR, subtype="PCM_16")


def test_mux_bills_the_extractions_and_the_encode_as_work(monkeypatch, clock) -> None:
    def extract(src, dst, *, sr=mux_mod._MIX_SR, ch=2) -> None:
        sf.write(str(dst), _tone(2.0, sr, ch), sr, subtype="PCM_16")
        clock.tick(1.0)

    class _Encode:
        def __init__(self, argv) -> None:
            self._out = Path(argv[-1])
            self.returncode = None

        def wait(self) -> int:
            self._out.write_bytes(b"mkv")
            clock.tick(40.0)
            self.returncode = 0
            return 0

    monkeypatch.setattr(mux_mod.shutil, "which", lambda _name: "ffmpeg")
    monkeypatch.setattr(mux_mod, "_extract", extract)
    monkeypatch.setattr(mux_mod, "integrated_lufs", lambda _path: None)
    monkeypatch.setattr(mux_mod.host, "pin", lambda _proc, _mask: False)
    monkeypatch.setattr(mux_mod, "encoder_available", lambda _name: True)
    monkeypatch.setattr(mux_mod.subprocess, "Popen", _Encode)
    with tempfile.TemporaryDirectory() as td:
        ctx = _ctx(td)
        _muxable(ctx)
        _drive(ctx, mux_mod.MuxStage())
        assert ctx.work.output.read_bytes() == b"mkv"
        stages, detail, overhead = _timings(ctx)
    assert stages == {"mux": 43.0}                         # dub, original and bed, then the encode
    assert detail["mux"] == {"work_sec": 43.0}
    assert overhead == {"mux": 0.0}


def test_a_stage_that_raises_writes_no_work_figure(monkeypatch, clock) -> None:
    # The pipeline writes a wall only for a stage that returned. A figure written on the way out
    # of a raise would pair with the wall of an earlier run.
    monkeypatch.setattr(mux_mod.shutil, "which", lambda _name: "ffmpeg")
    with tempfile.TemporaryDirectory() as td:
        ctx = _ctx(td)                                     # no source.mkv: mux has nothing to mux
        with pytest.raises(RuntimeError, match="mux input missing"):
            _drive(ctx, mux_mod.MuxStage())
        assert not (ctx.work.root / "timings.json").exists()


# --- translate -----------------------------------------------------------------
_BASE = 1_700_000_000.0


def _stamp(path: Path, at: float, text: str = "") -> None:
    path.write_text(text, encoding="utf-8")
    os.utime(path, (_BASE + at, _BASE + at))


def _seam(tmp: Path, *, marker_at: float | None) -> None:
    """A finished two-sentence draft: transcript at t=0, draft at t=100, translate.done at t=160,
    and the wave's start marker at `marker_at` (None leaves it out)."""
    work = WorkDir(root=tmp)
    _stamp(work.sentences, 0, json.dumps(
        [{"id": i, "text": f"line {i}", "start": i * 2.0, "end": i * 2.0 + 1.5}
         for i in range(2)]))
    _stamp(tmp / "translation.draft.json", 100, json.dumps(
        [{"id": i, "text_ru": f"строка {i}", "src": "ok"} for i in range(2)], ensure_ascii=False))
    _stamp(work.translate_done, 160)
    if marker_at is not None:
        _stamp(tmp / "translate.started", marker_at)
    with contextlib.redirect_stdout(io.StringIO()):
        build_translation.main([str(tmp), "--config", str(tmp / "absent.toml")])


def test_the_translate_wave_is_work_in_full() -> None:
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        _seam(tmp, marker_at=10)
        doc = json.loads((tmp / "timings.json").read_text(encoding="utf-8"))
    assert doc["stages"] == {"translate": 90.0}            # marker at 10, last write at 100
    assert doc["detail"] == {"translate": {"work_sec": 90.0}}
    assert runreport._stage_overhead(doc["stages"], doc["detail"])[0] == {"translate": 0.0}


def test_an_untimed_wave_writes_neither_a_wall_nor_a_work_figure() -> None:
    # No usable start marker means no wall for the seam; a work figure alone would be a number
    # about a stage the file says did not run.
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        _seam(tmp, marker_at=None)
        assert (tmp / "translation.json").exists()
        assert not (tmp / "timings.json").exists()


def test_the_no_speech_exit_of_the_translate_stage_reports_its_work(clock) -> None:
    # An empty transcript is the one case the pipeline's own translate stage returns from, so it
    # is the one case where the wall is written by the pipeline and no wave helper ever runs.
    with tempfile.TemporaryDirectory() as td:
        ctx = _ctx(td)
        ctx.work.sentences.write_text("[]", encoding="utf-8")
        _drive(ctx, TranslateStage())
        assert ctx.work.translation.read_text(encoding="utf-8") == "[]"
        stages, detail, overhead = _timings(ctx)
    assert stages == {"translate": 0.0}
    assert detail["translate"] == {"work_sec": 0.0}
    assert overhead == {"translate": 0.0}


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
