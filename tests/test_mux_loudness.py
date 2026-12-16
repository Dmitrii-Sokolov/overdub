"""Unit tests for the dub's loudness match in mux — no ffmpeg, no media, no GPU.

Run: .venv-asr/Scripts/python.exe -X utf8 tests/test_mux_loudness.py   (or via pytest)

Contract: the dub gets one static gain, before anything is added under it, that brings its
integrated loudness (ffmpeg ebur128) to that of the whole original track, capped at ±6 dB, and
1.0 when either side has no measurable loudness. The stamp records both loudness values, the
method, the cap and the 0.99 peak guard, and run.json copies them. A stamp written before the
match carries none of these keys, and that alone must not re-mux an export.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from overdub import runreport                                        # noqa: E402
from overdub.config import Config                                    # noqa: E402
from overdub.pipeline import Context                                 # noqa: E402
from overdub.stages import mux as mux_mod                            # noqa: E402
from overdub.stages.mux import (GAIN_METHOD, MuxStage,               # noqa: E402
                                loudness_gain, parse_integrated_lufs)
from overdub.workdir import WorkDir                                  # noqa: E402

SR = 24000
URL = "https://youtu.be/aaaaaaaaaaa"

# The tail of what ffmpeg 7 prints for `-af ebur128=framelog=quiet -f null -`.
_SUMMARY = """[Parsed_ebur128_0 @ 000001] Summary:

  Integrated loudness:
    I:         {i} LUFS
    Threshold: -30.0 LUFS

  Loudness range:
    LRA:         6.1 LU
"""


# --- parse_integrated_lufs ----------------------------------------------------
def test_the_summary_value_is_read() -> None:
    assert parse_integrated_lufs(_SUMMARY.format(i="-19.9")) == -19.9


def test_a_signal_under_the_absolute_gate_has_no_loudness() -> None:
    # what ebur128 prints for digital silence: the gate value itself, not a quiet track
    assert parse_integrated_lufs(_SUMMARY.format(i="-70.0")) is None
    assert parse_integrated_lufs(_SUMMARY.format(i="-inf")) is None
    assert parse_integrated_lufs(_SUMMARY.format(i="nan")) is None


def test_a_log_without_a_summary_raises() -> None:
    with pytest.raises(RuntimeError):
        parse_integrated_lufs("Error opening input file\n")


def test_a_failed_ffmpeg_raises_instead_of_reading_as_silence(monkeypatch) -> None:
    monkeypatch.setattr(mux_mod.subprocess, "run",
                        lambda argv, **kw: subprocess.CompletedProcess(argv, 1, "", "No such file"))
    with pytest.raises(RuntimeError):
        mux_mod.integrated_lufs(Path("missing.wav"))


# --- loudness_gain ------------------------------------------------------------
def test_the_dub_is_brought_to_the_original() -> None:
    gain, capped = loudness_gain(-17.0, -22.0)
    assert round(20 * np.log10(gain), 6) == 5.0 and capped is False
    gain, capped = loudness_gain(-25.0, -21.0)
    assert round(20 * np.log10(gain), 6) == -4.0 and capped is False


def test_the_gain_is_capped_at_six_db_both_ways() -> None:
    gain, capped = loudness_gain(-14.0, -22.0)
    assert round(20 * np.log10(gain), 6) == 6.0 and capped is True
    gain, capped = loudness_gain(-30.0, -20.0)
    assert round(20 * np.log10(gain), 6) == -6.0 and capped is True


def test_exactly_six_db_is_not_reported_as_capped() -> None:
    assert loudness_gain(-16.0, -22.0)[1] is False


def test_a_silent_side_leaves_the_gain_at_one() -> None:
    assert loudness_gain(None, -22.0) == (1.0, False)
    assert loudness_gain(-17.0, None) == (1.0, False)


# --- run(): the gain and the stamp --------------------------------------------
def _tone(sec: float, sr: int, ch: int, amp: float) -> np.ndarray:
    t = np.arange(int(sec * sr)) / sr
    mono = (amp * np.sin(2 * np.pi * 220 * t)).astype("float32")
    return np.stack([mono] * ch, axis=1) if ch > 1 else mono


def _workdir(td: str, *, dub: bool = True) -> Context:
    work = WorkDir.for_url(URL, Path(td))
    cfg = Config()
    cfg.clean_after_mux = False
    work.source_video.write_bytes(b"video")
    if dub:
        work.source_bed.write_bytes(b"bed")
        work.seg_manifest.parent.mkdir(parents=True, exist_ok=True)
        work.seg_manifest.write_text(json.dumps(
            {"units": [{"ids": [0], "start": 0.0, "end": 1.0, "samples": SR, "text_tts": "Один."}],
             "sample_rate": SR, "complete": True, "synth_key": "k"}), encoding="utf-8")
        sf.write(str(work.dub_audio), _tone(2.0, SR, 1, 0.3), SR, subtype="PCM_16")
    return Context(url=URL, cfg=cfg, work=work)


def _fake_media(monkeypatch, *, lufs: dict, amp: float = 0.3) -> dict:
    """Extractions write a tone of `amp`, ebur128 answers `lufs` by extraction name, the encode
    keeps the mixed wav's peak. Returns what the encode saw."""
    seen: dict = {}

    def extract(src, dst, *, sr=mux_mod._MIX_SR, ch=2) -> None:
        sf.write(str(dst), _tone(2.0, sr, ch, amp), sr, subtype="FLOAT")

    class Encode:
        def __init__(self, argv):
            mix = [a for a in argv if str(a).endswith("_mix_ru.wav")]
            if mix:
                seen["peak"] = float(np.abs(sf.read(str(mix[0]), dtype="float32")[0]).max())
            Path(argv[-1]).write_bytes(b"mkv")
            self.returncode = None

        def wait(self):
            self.returncode = 0
            return 0

    monkeypatch.setattr(mux_mod.shutil, "which", lambda _name: "ffmpeg")
    monkeypatch.setattr(mux_mod, "_extract", extract)
    monkeypatch.setattr(mux_mod, "integrated_lufs", lambda path: lufs[Path(path).name])
    monkeypatch.setattr(mux_mod.host, "pin", lambda _proc, _mask: False)
    monkeypatch.setattr(mux_mod, "encoder_available", lambda _name: True)
    monkeypatch.setattr(mux_mod.subprocess, "Popen", Encode)
    monkeypatch.setattr(mux_mod.workdir, "probe_video_size", lambda _path: None)
    return seen


def _stamp(ctx: Context) -> dict:
    return json.loads(ctx.work.report.read_text(encoding="utf-8"))["mux"]


def test_the_stamp_records_the_match(monkeypatch) -> None:
    _fake_media(monkeypatch, lufs={"_mix_orig48.wav": -17.0, "_mix_dub48.wav": -22.0})
    with tempfile.TemporaryDirectory() as td:
        ctx = _workdir(td)
        MuxStage().run(ctx)
        stamp = _stamp(ctx)
    assert stamp["orig_lufs"] == -17.0 and stamp["dub_lufs"] == -22.0
    assert stamp["gain_method"] == GAIN_METHOD
    assert stamp["dub_gain_db"] == 5.0
    assert stamp["gain_capped"] is False
    assert stamp["peak_limit_db"] == 0.0                   # 0.3 × 1.78 + 0.3 stays under 0.99


def test_the_cap_and_the_peak_guard_are_both_recorded(monkeypatch) -> None:
    seen = _fake_media(monkeypatch, lufs={"_mix_orig48.wav": -10.0, "_mix_dub48.wav": -22.0},
                       amp=0.5)
    with tempfile.TemporaryDirectory() as td:
        ctx = _workdir(td)
        MuxStage().run(ctx)
        stamp = _stamp(ctx)
    assert stamp["dub_gain_db"] == 6.0 and stamp["gain_capped"] is True
    peak = 0.5 * 10 ** (6 / 20) + 0.5                       # dub at +6 dB over the bed, both 0.5
    assert stamp["peak_limit_db"] == round(20 * np.log10(0.99 / peak), 2)
    assert seen["peak"] == pytest.approx(0.99, abs=1e-3)


def test_a_silent_original_leaves_the_dub_as_it_is(monkeypatch) -> None:
    _fake_media(monkeypatch, lufs={"_mix_orig48.wav": None, "_mix_dub48.wav": -22.0})
    with tempfile.TemporaryDirectory() as td:
        ctx = _workdir(td)
        MuxStage().run(ctx)
        stamp = _stamp(ctx)
    assert stamp["orig_lufs"] is None and stamp["dub_lufs"] == -22.0
    assert stamp["dub_gain_db"] == 0.0 and stamp["gain_capped"] is False


def test_a_dubless_mux_stamps_none_and_measures_nothing(monkeypatch) -> None:
    _fake_media(monkeypatch, lufs={})                      # any measurement would be a KeyError
    with tempfile.TemporaryDirectory() as td:
        ctx = _workdir(td, dub=False)
        MuxStage().run(ctx)
        stamp = _stamp(ctx)
    for key in ("orig_lufs", "dub_lufs", "gain_method", "gain_capped", "peak_limit_db",
                "dub_gain_db"):
        assert stamp[key] is None, key


# --- done(): an old stamp is not a reason to re-mux ---------------------------
def test_a_stamp_from_before_the_match_does_not_remux() -> None:
    with tempfile.TemporaryDirectory() as td:
        work = WorkDir.for_url(URL, Path(td))
        work.segments_dir.mkdir(parents=True, exist_ok=True)
        work.seg_manifest.write_text(json.dumps({"units": [], "synth_key": "k"}),
                                     encoding="utf-8")
        for path in (work.dub_audio, work.source_bed, work.en_srt, work.ru_srt):
            path.write_bytes(b"x")
            os.utime(path, (1000, 1000))
        work.output.write_bytes(b"mkv")
        os.utime(work.output, (2000, 2000))
        work.report.write_text(json.dumps({"mux": {
            "dub_mix": "bed", "synth_key": "k", "dub_gain_db": 3.94,
            "tracks": {"dub": True, "en_srt": True, "ru_srt": True},
            "orig_passthrough_sec": 0.0, "orig_passthrough_spans": 0}}), encoding="utf-8")
        assert MuxStage().done(Context(url=URL, cfg=Config(), work=work)) is True


# --- the stamp reaches run.json -----------------------------------------------
def test_run_json_carries_the_loudness_keys() -> None:
    with tempfile.TemporaryDirectory() as td:
        work = WorkDir.for_url(URL, Path(td))
        work.report.write_text(json.dumps({"segments": [], "mux": {
            "dub_mix": "bed", "dub_gain_db": 6.0, "orig_lufs": -14.0, "dub_lufs": -21.8,
            "gain_method": GAIN_METHOD, "gain_capped": True, "peak_limit_db": -3.3}}),
            encoding="utf-8")
        mux = runreport.build_run_report(work, Config())["mux"]
    assert (mux["orig_lufs"], mux["dub_lufs"], mux["gain_method"], mux["gain_capped"],
            mux["peak_limit_db"]) == (-14.0, -21.8, GAIN_METHOD, True, -3.3)


def test_an_old_run_json_reads_the_loudness_as_unknown() -> None:
    with tempfile.TemporaryDirectory() as td:
        work = WorkDir.for_url(URL, Path(td))
        work.report.write_text(json.dumps({"segments": [], "mux": {"dub_mix": "bed",
                                                                   "dub_gain_db": 3.0}}),
                               encoding="utf-8")
        mux = runreport.build_run_report(work, Config())["mux"]
    assert mux["gain_method"] is None and mux["orig_lufs"] is None
    assert mux["dub_gain_db"] == 3.0


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
