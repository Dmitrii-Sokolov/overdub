"""Unit tests for the transcribe variance harness — no GPU, no NeMo, no worker process.

Run: .venv-asr/Scripts/python.exe -X utf8 tests/test_transcribe_variance.py   (or via pytest)
Contract: words are compared as raw text sequences, so one changed word is a different stream
and a moved timestamp alone is not; the first decode of a warm series is a warm-up, kept out of
the timing spread but not out of the word count; the pass picks only videos with speech; and the
script refuses a busy card before it starts a single worker unless told otherwise.
"""

from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import transcribe_variance as tv  # noqa: E402

BUSY = {"util": 5, "mem_used": 9000, "mem_total": 12282, "temp": 60, "sm_clock": 210}


def _w(*texts, shift=0.0):
    return [{"text": t, "start": i + shift, "end": i + 0.5 + shift} for i, t in enumerate(texts)]


def _row(series, i, words, client, **meta):
    return {"series": series, "i": i, "client_sec": client, "load_sec": None,
            "meta": {"wall_sec": client - 0.5, "vad_sec": 0.2, "decode_sec": client - 0.6,
                     "hole_reread_sec": 0.1, "holes": [], **meta}, "words": words}


def test_spread_skips_nulls() -> None:
    assert tv.spread([3, None, 1, 2]) == {"min": 1.0, "median": 2.0, "max": 3.0, "n": 3}
    assert tv.spread([None]) is None


def test_identical_words_are_the_same_stream() -> None:
    d = tv.word_diff(_w("a", "b", "c"), _w("a", "b", "c"))
    assert d["same_text"] and not d["timing_only"] and d["ratio"] == 1.0


def test_moved_timestamps_alone_are_timing_only() -> None:
    d = tv.word_diff(_w("a", "b"), _w("a", "b", shift=0.08))
    assert d["same_text"] and d["timing_only"]


def test_one_lost_word_is_a_different_stream_and_counted() -> None:
    d = tv.word_diff(_w("путь", "модифицирующие", "слова", "здесь"), _w("путь", "здесь"))
    assert not d["same_text"] and d["deleted"] == 2 and d["n_got"] == 2
    d = tv.word_diff(_w("a", "b"), _w("a", "B"))
    assert d["replaced"] == 1 and not d["timing_only"]


def test_case_and_punctuation_are_not_normalised() -> None:
    assert not tv.word_diff(_w("Hello,"), _w("hello"))["same_text"]


def test_warmup_is_out_of_the_timing_spread_but_its_words_count() -> None:
    ref = _w("a", "b")
    rows = [_row("warm", 0, _w("a", "x"), 40.0), _row("warm", 1, ref, 2.0),
            _row("warm", 2, ref, 3.0)]
    f = tv.fold_series(rows, ref)
    assert f["warmup"]["client_sec"] == 40.0
    assert f["client_sec"]["max"] == 3.0 and f["client_sec"]["n"] == 2
    assert f["differs_text"] == 1 and f["distinct_streams"] == 2
    assert f["n_words"]["n"] == 3


def test_cold_series_has_no_warmup_and_spreads_the_load() -> None:
    ref = _w("a")
    rows = [dict(_row("cold", i, ref, 2.0 + i), load_sec=20.0 + i) for i in range(3)]
    f = tv.fold_series(rows, ref)
    assert "warmup" not in f and f["client_sec"]["n"] == 3
    assert f["model_load_sec"] == {"min": 20.0, "median": 21.0, "max": 22.0, "n": 3}
    assert f["differs_text"] == 0


def test_residual_is_what_the_worker_clocks_leave_out() -> None:
    ref = _w("a")
    row = _row("cold", 0, ref, 10.0)
    row["meta"].update(wall_sec=2.0, vad_sec=1.0)
    assert tv.fold_series([row], ref)["residual_sec"]["max"] == 7.0


def test_processes_tell_a_stream_fixed_per_process_from_one_varying_inside() -> None:
    a, b = _w("TOPS."), _w("tops.")
    rows = [_row("warm", 0, a, 2.0), _row("warm", 1, a, 2.0),
            _row("cold", 0, b, 2.0), _row("cold", 1, a, 2.0),
            _row("load", 0, b, 2.0), _row("load", 1, b, 2.0)]
    p = tv.fold_processes(rows)
    assert p["processes"] == 4 and p["distinct_streams"] == 2
    assert p["varies_inside_a_process"] == []
    assert sorted(sorted(keys) for _, keys in p["streams"]) == [["cold-0", "load"],
                                                                 ["cold-1", "warm"]]
    rows.append(_row("warm", 2, b, 2.0))
    assert tv.fold_processes(rows)["varies_inside_a_process"] == ["warm"]


def test_pass_picks_videos_with_speech_of_a_bounded_length() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)

        def make(vid, sec, sentences):
            d = root / vid
            d.mkdir()
            (d / "source.wav").write_bytes(b"\0" * int(sec * 32000))
            if sentences is not None:
                (d / "sentences.json").write_text(json.dumps(sentences), encoding="utf-8")

        make("a_ok", 300, [{"text": "x"}])
        make("b_silent", 300, [])
        make("c_short", 60, [{"text": "x"}])
        make("d_no_transcript", 300, None)
        make("e_ok", 600, [{"text": "x"}])
        make("z_first", 200, [{"text": "x"}])
        assert tv.pick_pass_ids(root, 10, first="z_first") == ["z_first", "a_ok", "e_ok"]
        assert tv.pick_pass_ids(root, 1) == ["a_ok"]


def test_settle_on_the_clock_ignores_a_memory_baseline_but_not_a_boost() -> None:
    boosted = dict(BUSY, sm_clock=2430)
    with mock.patch.object(tv.host_guard, "sample", side_effect=[[boosted] * 3, [BUSY] * 3]), \
            mock.patch.object(tv.time, "sleep"):
        v, _ = tv.settle(3600.0, clock_only=True)
    assert v["busy"] and v["sm_clock"] == 210


def test_a_video_the_pass_did_not_finish_is_failed_not_the_previous_pass() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        done = {"stages": {"transcribe": 3.0},
                "detail": {"transcribe": {"work_sec": 2.5, "vad_sec": 1.5, "decode_sec": 1.0}}}
        for vid in ("ok", "broken", "half"):
            (root / vid).mkdir()
            (root / vid / "source.wav").write_bytes(b"\0" * 32000)
            (root / vid / "timings.json").write_text(json.dumps(done), encoding="utf-8")
        tv.clear_pass_records(root, ["ok", "broken", "half"])
        # The next pass finishes "ok", writes a stage-less record for "half", nothing for "broken".
        (root / "ok" / "timings.json").write_text(
            json.dumps({**done, "stages": {"transcribe": 4.0}}), encoding="utf-8")
        (root / "half" / "timings.json").write_text(json.dumps({"stages": {"download": 1.0}}),
                                                    encoding="utf-8")
        per = tv.collect_pass(root, ["ok", "broken", "half"])
    assert per["ok"]["stage_sec"] == 4.0 and per["ok"]["decode_sec"] == 1.0
    assert "timings.json" in per["broken"]["failed"] and "stage_sec" not in per["broken"]
    assert "transcribe" in per["half"]["failed"]
    report = tv.report({"pass": {"passes": [{"exit": 1, "wall_sec": 9.0, "videos": per}]}})
    assert any("broken" in ln and "FAILED" in ln for ln in report.splitlines())


class _WorkerStarted(Exception):
    pass


def _main_on_busy_card(*argv):
    """(the refusal message or None, the Worker stand-in): main() on a card the guard reads busy,
    stopped at the first worker it tries to start."""
    started = mock.Mock(side_effect=_WorkerStarted)
    with tempfile.TemporaryDirectory() as tmp:
        wav = Path(tmp) / "source.wav"
        wav.write_bytes(b"\0" * 64)
        with mock.patch.object(tv.host_guard, "sample", return_value=[BUSY] * 3), \
                mock.patch.object(tv, "Worker", started), \
                mock.patch.object(tv, "SETTLE_SEC", 0.0), \
                contextlib.redirect_stderr(io.StringIO()):
            try:
                tv.main(["--wav", str(wav), "--out", tmp, *argv])
            except SystemExit as e:
                return str(e), started
            except _WorkerStarted:
                return None, started
    return None, started


def test_every_series_refuses_a_busy_card_before_any_worker() -> None:
    for series in ("warm", "cold", "load"):
        msg, started = _main_on_busy_card("--series", series)
        assert msg and "--allow-busy-gpu" in msg
        started.assert_not_called()


def test_allow_busy_gpu_goes_past_the_guard() -> None:
    msg, started = _main_on_busy_card("--series", "warm", "--allow-busy-gpu")
    assert msg is None and started.called


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print(f"ok  {name}")
    print("all transcribe variance tests passed")
