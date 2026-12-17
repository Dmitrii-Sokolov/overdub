"""Unit tests for the tail-stability harness — no GPU, no model, no ffmpeg.

Run: .venv-asr/Scripts/python.exe -X utf8 tests/test_tail_stability.py   (or via pytest)
Contract: equal bytes are "побитово"; audio of the same shape within 1e-3 is "в допуске"; another
length or sample rate, or text that differs, is "нестабилен"; the manifest is compared without the
fields of a render attempt; the run toml carries the three overrides; mux's `_mix_ru.wav` survives
the child run while every other unlink still happens; and a busy card is refused before anything
is copied.
"""

from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
import tomllib
from pathlib import Path
from unittest import mock

import numpy as np
import soundfile as sf

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import tail_stability as ts  # noqa: E402

BUSY = {"util": 5, "mem_used": 9000, "mem_total": 12282, "temp": 60, "sm_clock": 210}


def _wav(path: Path, data, sr: int = 48000) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    sf.write(str(path), np.asarray(data, dtype="float32"), sr, subtype="PCM_16")
    return path


def _tone(n: int = 4800) -> np.ndarray:
    return 0.5 * np.sin(np.linspace(0, 200, n))


def test_toml_carries_the_overrides_on_top_of_the_copy() -> None:
    text = ts.toml_text({"tts_voice": "eugene", "dub_mix": "replace", "clean_after_mux": True,
                         "tts_sample_rate": 48000},
                        {**ts.OVERRIDES, "work_root": "D:/x/run1"})
    doc = tomllib.loads(text)
    assert doc == {"tts_voice": "eugene", "dub_mix": "bed", "clean_after_mux": False,
                   "tts_sample_rate": 48000, "work_root": "D:/x/run1"}


def test_toml_refuses_a_table() -> None:
    try:
        ts.toml_text({"section": {"a": 1}}, {})
    except ValueError as e:
        assert "section" in str(e)
    else:
        raise AssertionError("a table was written")


def test_equal_bytes_are_bitwise() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        a = _wav(Path(tmp) / "a.wav", _tone())
        b = _wav(Path(tmp) / "b.wav", _tone())
        row = ts.compare_audio(a, b)
    assert row["same"] and row["max_abs"] == 0.0
    assert ts.verdict("dub_ru.wav", [row, row]) == "побитово"


def test_small_pcm_difference_is_within_tolerance_and_a_large_one_is_not() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        ref = _wav(Path(tmp) / "ref.wav", _tone())
        near = _wav(Path(tmp) / "near.wav", _tone() + 5e-4)
        far = _wav(Path(tmp) / "far.wav", _tone() + 5e-3)
        same = ts.compare_audio(ref, ref)
        r_near = ts.compare_audio(ref, near)
        r_far = ts.compare_audio(ref, far)
    assert not r_near["same"] and r_near["max_abs"] < 1e-3
    assert ts.verdict("dub_ru.wav", [same, r_near]) == "в допуске"
    assert ts.verdict("dub_ru.wav", [r_near, r_far]) == "нестабилен"


def test_another_length_or_rate_is_unstable() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        ref = _wav(Path(tmp) / "ref.wav", _tone())
        longer = _wav(Path(tmp) / "longer.wav", _tone(4801))
        rate = _wav(Path(tmp) / "rate.wav", _tone(), sr=24000)
        r_len = ts.compare_audio(ref, longer)
        r_rate = ts.compare_audio(ref, rate)
    assert "length" in r_len["why"] and "sample rate" in r_rate["why"]
    assert ts.verdict("source_bed.wav", [r_len]) == "нестабилен"
    assert ts.verdict("source_bed.wav", [r_rate]) == "нестабилен"


def test_segments_fold_into_one_row() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        for run, shift in (("r1", 0.0), ("r2", 0.0), ("r3", 2e-4)):
            _wav(root / run / "00000.wav", _tone())
            _wav(root / run / "00003.wav", _tone() + shift)
        _wav(root / "r4" / "00000.wav", _tone())
        same = ts.compare_segments(root / "r1", root / "r2")
        near = ts.compare_segments(root / "r1", root / "r3")
        fewer = ts.compare_segments(root / "r1", root / "r4")
        empty = ts.compare_segments(root / "r1", root / "none")
    assert same["same"] and same["units"] == 2 and same["units_differ"] == 0
    assert not near["same"] and near["units_differ"] == 1 and near["max_abs"] < 1e-3
    assert same["sha256"] != near["sha256"]
    assert ts.verdict(ts.SEGMENTS, [same, near]) == "в допуске"
    assert "unit set" in fewer["why"] and ts.verdict(ts.SEGMENTS, [fewer]) == "нестабилен"
    assert "no unit wavs" in empty["why"] and ts.verdict(ts.SEGMENTS, [empty]) == "нестабилен"


def test_manifest_ignores_the_render_attempt_but_not_the_result() -> None:
    unit = {"ids": [0], "samples": 100, "text_tts": "да", "attempts": 1, "seed": None,
            "synth_sim": None}
    doc = {"units_key": "k", "n_retried": 0, "units": [unit]}
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        for run, patch in (("a", {}), ("b", {"attempts": 3, "synth_sim": 0.9}),
                           ("c", {"samples": 101})):
            d = root / run / "segments"
            d.mkdir(parents=True)
            body = {**doc, "n_retried": 1 if patch.get("attempts") else 0,
                    "units": [{**unit, **patch}]}
            (d / "manifest.json").write_text(json.dumps(body), encoding="utf-8")
        art = "segments/manifest.json"
        retried = ts.compare(art, root / "a", root / "b")
        longer = ts.compare(art, root / "a", root / "c")
    assert retried["same"] and ts.verdict(art, [retried]) == "побитово"
    assert not longer["same"] and ts.verdict(art, [retried, longer]) == "нестабилен"


def test_srt_is_compared_as_it_is() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        for run, text in (("a", "1\n00:00:00,000 --> 00:00:01,000\nда\n"),
                          ("b", "1\n00:00:00,000 --> 00:00:01,000\nда\n"),
                          ("c", "1\n00:00:00,000 --> 00:00:01,040\nда\n")):
            (root / run).mkdir()
            (root / run / "ru.srt").write_text(text, encoding="utf-8")
        same = ts.compare("ru.srt", root / "a", root / "b")
        moved = ts.compare("ru.srt", root / "a", root / "c")
        gone = ts.compare("en.srt", root / "a", root / "b")
    assert ts.verdict("ru.srt", [same]) == "побитово"
    assert ts.verdict("ru.srt", [same, moved]) == "нестабилен"
    assert "missing" in gone["why"] and ts.verdict("en.srt", [gone]) == "нестабилен"


def test_child_keeps_the_mix_and_nothing_else() -> None:
    seen = {}

    class FakeMux:
        name = "mux"

        def done(self, ctx):
            return True                                    # --force must run it anyway

        def run(self, ctx):
            for name in ("_mix_ru.wav", "_mix_dub48.wav"):
                (ctx.work.root / name).write_bytes(b"x")
            for name in ("_mix_ru.wav", "_mix_dub48.wav"):
                (ctx.work.root / name).unlink(missing_ok=True)
            seen["ran"] = True

    class FakeDownload(FakeMux):
        name = "download"

        def run(self, ctx):
            raise AssertionError("a stage outside the tail ran")

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        toml = root / "run1.toml"
        toml.write_text(ts.toml_text({}, {"work_root": (root / "run1").as_posix()}),
                        encoding="utf-8")
        with mock.patch("overdub.stages.all_stages", return_value=[FakeDownload(), FakeMux()]), \
                contextlib.redirect_stdout(io.StringIO()):
            assert ts.run_child(toml, ["XAREKtxKFW4"]) == 0
        work = root / "run1" / "XAREKtxKFW4"
        assert seen == {"ran": True}
        assert (work / "_mix_ru.wav").exists() and not (work / "_mix_dub48.wav").exists()
    probe = Path(tempfile.mkdtemp()) / "_mix_ru.wav"
    probe.write_bytes(b"x")
    probe.unlink()                                         # the patch ends with the child run
    assert not probe.exists()


def test_busy_card_is_refused_before_anything_is_copied() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        src = root / "work" / "abcdefghijk"
        src.mkdir(parents=True)
        for name in ts.REQUIRED:
            (src / name).write_bytes(b"x")
        out = root / "out"
        argv = ["--ids", "abcdefghijk", "--source-work", str(root / "work"), "--out", str(out),
                "--config", str(root / "none.toml")]
        with mock.patch.object(ts.host_guard, "sample", return_value=[BUSY] * 3), \
                contextlib.redirect_stderr(io.StringIO()):
            try:
                ts.main(argv)
            except SystemExit as e:
                assert "--allow-busy-gpu" in str(e)
            else:
                raise AssertionError("a busy card was not refused")
        assert not out.exists()


def test_missing_frozen_input_is_named() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "work" / "abcdefghijk").mkdir(parents=True)
        try:
            ts.main(["--ids", "abcdefghijk", "--source-work", str(root / "work"),
                     "--out", str(root / "out")])
        except SystemExit as e:
            assert "abcdefghijk/source.mkv" in str(e)
        else:
            raise AssertionError("missing inputs were not refused")


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print(f"ok  {name}")
    print("all tail stability tests passed")
