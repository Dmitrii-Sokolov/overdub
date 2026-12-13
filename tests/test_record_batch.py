"""Unit tests for scripts/record_batch.py — the route-B batch capacity record.

Run: .venv-asr/Scripts/python.exe tests/test_record_batch.py   (or via pytest)
Filesystem only: a temp work root with hand-written run.json files and a temp output file.
"""

from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_ROOT))
sys.path.insert(0, str(_ROOT / "scripts"))

import record_batch  # noqa: E402

_FIELDS = ["recorded", "n", "ids", "not_done", "audio_s", "step1_s", "step1b_s", "step2_s",
           "step3_s", "machine_s", "capacity", "config_key"]


def _done(sec: object) -> dict:
    """A run.json of a video that reached mux."""
    return {"timings": {"video_sec": sec},
            "mux": {"tracks": {"dub": True, "en_srt": True, "ru_srt": True}}}


def _stopped(sec: object) -> dict:
    """A run.json of a video that failed or was held before mux: mux stamped nothing."""
    return {"timings": {"video_sec": sec}, "mux": {"tracks": None}}


def _setup(tmp: Path, runs: dict[str, object]) -> tuple[Path, Path]:
    """A work root holding one run.json per id (a value of None writes no file) and a config
    pointing at it. Returns (config path, output path)."""
    work = tmp / "work"
    for vid, run in runs.items():
        (work / vid).mkdir(parents=True)
        if run is not None:
            (work / vid / "run.json").write_text(json.dumps(run), encoding="utf-8")
    cfg = tmp / "overdub.toml"
    cfg.write_text(f"work_root = {json.dumps(str(work))}\n", encoding="utf-8")
    return cfg, tmp / "out" / "batches.jsonl"


def _run(cfg: Path, out: Path, *args: str) -> tuple[int, str, str]:
    so, se = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(so), contextlib.redirect_stderr(se):
        code = record_batch.main(["--config", str(cfg), "--out", str(out), *args])
    return code, so.getvalue(), se.getvalue()


def _rows(out: Path) -> list[dict]:
    return [json.loads(line) for line in out.read_text(encoding="utf-8").splitlines()]


def test_appends_one_row_with_every_field() -> None:
    with tempfile.TemporaryDirectory() as d:
        cfg, out = _setup(Path(d), {"a": _done(3600.04), "b": _done(1800)})
        code, so, _ = _run(cfg, out, "--step1", "600", "--step1b", "41",
                           "--step2-ms", "1234567", "--step3", "900", "a", "b")
        assert code == 0
        [row] = _rows(out)
        assert list(row) == _FIELDS
        assert row["n"] == 2 and row["ids"] == ["a", "b"] and row["not_done"] == []
        assert row["audio_s"] == 5400.0
        assert (row["step1_s"], row["step1b_s"], row["step2_s"], row["step3_s"]) == \
            (600.0, 41.0, 1234.6, 900.0)
        assert row["machine_s"] == 2775.6
        assert row["capacity"] == round(5400.04 / 2775.567, 2) == 1.95
        assert row["config_key"] and row["config_key"] != "unknown"
        assert row["recorded"].endswith("+00:00")
        assert "×1.95" in so


def test_step1b_is_null_when_the_step_did_not_run() -> None:
    with tempfile.TemporaryDirectory() as d:
        cfg, out = _setup(Path(d), {"a": _done(100)})
        code, _, _ = _run(cfg, out, "--step1", "10", "--step2-ms", "20000", "--step3", "20", "a")
        assert code == 0
        [row] = _rows(out)
        assert row["step1b_s"] is None
        assert row["machine_s"] == 50.0 and row["capacity"] == 2.0


def test_second_record_appends() -> None:
    with tempfile.TemporaryDirectory() as d:
        cfg, out = _setup(Path(d), {"a": _done(100), "b": _done(300)})
        assert _run(cfg, out, "--step1", "10", "--step2-ms", "0", "--step3", "40", "a")[0] == 0
        assert _run(cfg, out, "--step1", "10", "--step2-ms", "0", "--step3", "40", "b")[0] == 0
        rows = _rows(out)
        assert [r["ids"] for r in rows] == [["a"], ["b"]]
        assert [r["capacity"] for r in rows] == [2.0, 6.0]


def test_repeated_id_counts_once() -> None:
    with tempfile.TemporaryDirectory() as d:
        cfg, out = _setup(Path(d), {"a": _done(100)})
        assert _run(cfg, out, "--step1", "50", "--step2-ms", "0", "--step3", "0", "a", "a")[0] == 0
        [row] = _rows(out)
        assert (row["n"], row["ids"], row["audio_s"], row["capacity"]) == (1, ["a"], 100.0, 2.0)


def test_video_that_did_not_reach_mux_is_named_and_its_audio_left_out() -> None:
    with tempfile.TemporaryDirectory() as d:
        cfg, out = _setup(Path(d), {"a": _done(100), "failed": _stopped(5000),
                                    "legacy": {"timings": {"video_sec": 5000}}})
        code, so, _ = _run(cfg, out, "--step1", "50", "--step2-ms", "0", "--step3", "0",
                           "a", "failed", "legacy")
        assert code == 0
        [row] = _rows(out)
        assert row["n"] == 3 and row["ids"] == ["a", "failed", "legacy"]
        assert row["not_done"] == ["failed", "legacy"]
        assert row["audio_s"] == 100.0 and row["capacity"] == 2.0
        assert "failed legacy" in so


def test_no_video_reached_mux_writes_nothing() -> None:
    with tempfile.TemporaryDirectory() as d:
        cfg, out = _setup(Path(d), {"x": _stopped(100), "y": _stopped(200)})
        code, so, se = _run(cfg, out, "--step1", "50", "--step2-ms", "0", "--step3", "0",
                            "x", "y")
        assert code == 1
        assert not out.exists()
        assert "mux" in se and "x y" in se
        assert so == ""


def test_missing_run_json_or_video_sec_writes_nothing() -> None:
    with tempfile.TemporaryDirectory() as d:
        cfg, out = _setup(Path(d), {"ok": _done(100),
                                    "norun": None,
                                    "nosec": {"timings": {}},
                                    "nulled": _done(None)})
        code, so, se = _run(cfg, out, "--step1", "10", "--step2-ms", "0", "--step3", "10",
                            "ok", "norun", "nosec", "nulled")
        assert code == 1
        assert not out.exists()
        for vid in ("norun", "nosec", "nulled"):
            assert vid in se
        assert " ok" not in se and "run.json" in se
        assert so == ""


def test_empty_id_list_writes_nothing() -> None:
    with tempfile.TemporaryDirectory() as d:
        cfg, out = _setup(Path(d), {})
        code, _, se = _run(cfg, out, "--step1", "10", "--step2-ms", "0", "--step3", "10")
        assert code == 1
        assert not out.exists()
        assert "empty" in se


def test_zero_machine_time_writes_nothing() -> None:
    with tempfile.TemporaryDirectory() as d:
        cfg, out = _setup(Path(d), {"a": _done(100)})
        code, _, se = _run(cfg, out, "--step1", "0", "--step2-ms", "0", "--step3", "0", "a")
        assert code == 1
        assert not out.exists()
        assert "machine time" in se


def test_non_finite_or_negative_step_writes_nothing() -> None:
    with tempfile.TemporaryDirectory() as d:
        cfg, out = _setup(Path(d), {"a": _done(100)})
        for flag, value in [("--step2-ms", "nan"), ("--step2-ms", "inf"), ("--step3", "-5"),
                            ("--step1b", "nan"), ("--step1b", "-1")]:
            args = {"--step1": "100", "--step2-ms": "1000", "--step3": "100"}
            args[flag] = value
            argv = [x for kv in args.items() for x in kv] + ["a"]
            code, so, se = _run(cfg, out, *argv)
            assert code == 1, (flag, value)
            assert flag in se and "finite" in se, (flag, value)
            assert so == ""
        assert not out.exists()


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print(f"ok  {name}")
    print("all record_batch tests passed")
