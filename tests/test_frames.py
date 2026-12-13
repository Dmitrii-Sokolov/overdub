"""Unit tests for scripts/frames.py — which frames of a local video the digest gets to read.

Run: .venv-asr/Scripts/python.exe -X utf8 tests/test_frames.py   (or via pytest)
No media and no ffmpeg: the selection is pure, and the tests that reach `main` stub the tool
lookup and `subprocess.run`, answering ffprobe with canned JSON and failing on any ffmpeg call.
"""

from __future__ import annotations

import contextlib
import io
import json
import subprocess
import sys
import tempfile
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_ROOT))
sys.path.insert(0, str(_ROOT / "scripts"))

import frames  # noqa: E402


# --- selection ---------------------------------------------------------------------------------

def test_one_20s_window_keeps_only_its_highest_score() -> None:
    cands = [(3.0, 0.4), (8.0, 0.9), (15.0, 0.6), (21.0, 0.5)]
    # 3, 15 and 21 all lie within 20 s of the 0.9 at 8 s.
    assert frames.thin_by_window(cands) == [(8.0, 0.9)]


def test_frames_20s_apart_both_stay() -> None:
    assert frames.thin_by_window([(0.0, 0.5), (20.0, 0.4)]) == [(0.0, 0.5), (20.0, 0.4)]


def test_a_tie_keeps_the_earlier_frame() -> None:
    assert frames.thin_by_window([(12.0, 0.7), (5.0, 0.7)]) == [(5.0, 0.7)]


def test_no_more_than_30_frames_the_best_scores_in_time_order() -> None:
    # 40 frames 30 s apart, so the window removes none; the score rises with an odd pattern.
    cands = [(i * 30.0, ((i * 7) % 40) / 40 + 0.3) for i in range(40)]
    got = frames.select_frames(cands, duration=1200.0)
    assert len(got) == frames.MAX_FRAMES
    assert [t for t, _ in got] == sorted(t for t, _ in got)
    best = sorted(cands, key=lambda c: -c[1])[:frames.MAX_FRAMES]
    assert set(got) == set(best)


def test_the_window_runs_before_the_cap_of_30() -> None:
    # 60 frames 10 s apart: the window leaves at most one per 20 s, i.e. 30 of 600 s.
    cands = [(i * 10.0, 0.3 + (i % 2) * 0.5) for i in range(60)]
    got = frames.select_frames(cands, duration=600.0)
    assert len(got) == 30
    assert all(score == 0.8 for _, score in got)
    assert all(b - a >= frames.WINDOW_SEC for (a, _), (b, _) in zip(got, got[1:]))


def test_five_frames_after_the_filters_stay_scene_frames() -> None:
    cands = [(i * 25.0, 0.5) for i in range(5)]
    assert frames.select_frames(cands, duration=600.0) == cands


def test_fewer_than_5_after_the_filters_falls_back_to_the_grid() -> None:
    # 8 candidates, but all inside 20 s: one survives the window, so the grid takes over.
    cands = [(100.0 + i, 0.5 + i / 100) for i in range(8)]
    got = frames.select_frames(cands, duration=1200.0)
    assert all(score is None for _, score in got)
    times = [t for t, _ in got]
    step = 1200.0 / frames.GRID_PARTS                     # 60 s, above the 20 s floor
    assert len(times) == frames.GRID_PARTS
    assert all(abs((b - a) - step) < 1e-6 for a, b in zip(times, times[1:]))


def test_no_scene_frames_at_all_falls_back_to_the_grid() -> None:
    got = frames.select_frames([], duration=300.0)
    assert got and all(score is None for _, score in got)


def test_the_grid_step_on_a_short_video_is_never_under_20s() -> None:
    times = frames.even_grid(100.0)                       # 100 / 20 = 5 s, floored at 20 s
    assert times == [10.0, 30.0, 50.0, 70.0, 90.0]
    assert all(b - a >= frames.WINDOW_SEC for a, b in zip(times, times[1:]))


def test_a_video_shorter_than_half_a_step_gets_one_frame_in_its_middle() -> None:
    assert frames.even_grid(6.0) == [3.0]


def test_the_grid_stays_inside_the_video() -> None:
    assert all(0 < t < 3600.0 for t in frames.even_grid(3600.0))


# --- the ffmpeg log and the names --------------------------------------------------------------

_LOG = """\
[Parsed_showinfo_1 @ 0001] config in time_base: 1/1000, frame_rate: 24/1
[Parsed_showinfo_1 @ 0001] n:   0 pts:  14354 pts_time:14.354  duration:     41
[Parsed_metadata_2 @ 0002] frame:0    pts:14354   pts_time:14.354
[Parsed_metadata_2 @ 0002] lavfi.scene_score=0.875271
[Parsed_showinfo_1 @ 0001] color_range:tv color_space:bt709
[Parsed_showinfo_1 @ 0001] n:   1 pts:  19979 pts_time:19.979  duration:     41
[Parsed_metadata_2 @ 0002] frame:1    pts:19979   pts_time:19.979
[Parsed_metadata_2 @ 0002] lavfi.scene_score=1.000000
"""


def test_the_scene_log_pairs_each_score_with_its_frame_time() -> None:
    assert frames.parse_scene_log(_LOG) == [(14.354, 0.875271), (19.979, 1.0)]


def test_names_and_clocks() -> None:
    assert frames.file_name(1, 754.9) == "001_00-12-34.jpg"
    assert frames.file_name(12, 3725.0) == "012_01-02-05.jpg"
    assert frames.clock(754.9) == "12:34"
    assert frames.clock(65.0) == "1:05"
    assert frames.clock(3725.0) == "1:02:05"


def test_cover_art_is_not_a_picture_stream() -> None:
    probe = {"streams": [{"codec_type": "audio"},
                         {"codec_type": "video", "disposition": {"attached_pic": 1}},
                         {"codec_type": "video", "disposition": {"attached_pic": 0}}]}
    assert frames.picture_stream(probe) == 1


def test_the_grid_spans_the_picture_not_a_longer_dub() -> None:
    probe = {"streams": [{"codec_type": "video", "tags": {"DURATION": "00:09:06.280000000"}},
                         {"codec_type": "audio", "tags": {"DURATION": "00:12:00.000000000"}}],
             "format": {"duration": "720.0"}}
    assert frames.picture_duration(probe, 0) == 546.28


def test_a_stream_duration_wins_and_the_container_is_the_last_resort() -> None:
    assert frames.picture_duration({"streams": [{"codec_type": "video", "duration": "61.5"}],
                                    "format": {"duration": "90"}}, 0) == 61.5
    assert frames.picture_duration({"streams": [{"codec_type": "video"}],
                                    "format": {"duration": "90"}}, 0) == 90.0


# --- main with a stubbed ffprobe ---------------------------------------------------------------

def _run_main(probe: dict | None, missing: str | None = None) -> tuple[int, list, Path | None]:
    """main() over a dummy file with the tools stubbed: ffprobe answers `probe`, `missing`
    names a tool the lookup reports absent. Returns (exit code, the argv of every subprocess
    call, frames.json's path when it was written)."""
    calls: list = []

    def tool(name: str) -> str:
        if name == missing:
            raise RuntimeError(f"required tool '{name}' not found")
        return name

    def fake_run(argv, **kw):
        calls.append(argv)
        if argv[0] == "ffprobe":
            return subprocess.CompletedProcess(argv, 0, json.dumps(probe), "")
        raise AssertionError(f"ffmpeg must not run here: {argv}")

    saved_tool, saved_run = frames._tool_exe, frames.subprocess.run
    frames._tool_exe, frames.subprocess.run = tool, fake_run
    try:
        with tempfile.TemporaryDirectory() as d:
            video = Path(d) / "talk.m4a"
            video.write_bytes(b"\0")
            out = Path(d) / "1-talk"
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                code = frames.main([str(video), "--out", str(out)])
            listed = out / "frames.json"
            written = json.loads(listed.read_text(encoding="utf-8")) if listed.exists() else None
    finally:
        frames._tool_exe, frames.subprocess.run = saved_tool, saved_run
    return code, calls, written


def test_a_file_with_no_video_stream_gives_an_empty_list_and_exit_0() -> None:
    probe = {"streams": [{"codec_type": "audio", "disposition": {"attached_pic": 0}}],
             "format": {"duration": "600.0"}}
    code, calls, written = _run_main(probe)
    assert code == 0
    assert written == []
    assert [c[0] for c in calls] == ["ffprobe"]


def test_a_file_whose_only_picture_is_cover_art_gives_an_empty_list_and_exit_0() -> None:
    probe = {"streams": [{"codec_type": "audio", "disposition": {"attached_pic": 0}},
                         {"codec_type": "video", "codec_name": "mjpeg",
                          "disposition": {"attached_pic": 1}}],
             "format": {"duration": "600.0"}}
    code, calls, written = _run_main(probe)
    assert code == 0
    assert written == []
    assert [c[0] for c in calls] == ["ffprobe"]


def test_frame_times_are_used_as_ffmpeg_prints_them_whatever_the_start_time() -> None:
    # ffmpeg already counts pts_time from the file's start, so a container start_time must not
    # be subtracted a second time: here it would push every frame to 0.
    pts = [30.0, 60.0, 90.0, 120.0, 150.0]
    log = "".join(f"[Parsed_showinfo_1 @ 1] n: {i} pts: 1 pts_time:{t}\n"
                  f"[Parsed_metadata_2 @ 2] lavfi.scene_score=0.5\n" for i, t in enumerate(pts))
    probe = {"streams": [{"codec_type": "video", "disposition": {"attached_pic": 0}}],
             "format": {"start_time": "101.400000", "duration": "180.0"}}
    seeks: list = []

    def fake_run(argv, **kw):
        if argv[0] == "ffprobe":
            return subprocess.CompletedProcess(argv, 0, json.dumps(probe), "")
        if "-ss" in argv:
            seeks.append(float(argv[argv.index("-ss") + 1]))
            Path(argv[-1]).write_bytes(b"jpg")
            return subprocess.CompletedProcess(argv, 0, "", "")
        return subprocess.CompletedProcess(argv, 0, "", log)

    saved_tool, saved_run = frames._tool_exe, frames.subprocess.run
    frames._tool_exe, frames.subprocess.run = (lambda name: name), fake_run
    try:
        with tempfile.TemporaryDirectory() as d:
            rows, has_picture = frames.run(Path(d) / "capture.ts", Path(d) / "1-capture")
    finally:
        frames._tool_exe, frames.subprocess.run = saved_tool, saved_run
    assert has_picture
    assert [r["t_sec"] for r in rows] == pts
    assert seeks == pts
    assert rows[0]["file"] == "001_00-00-30.jpg" and rows[0]["clock"] == "0:30"


def _scene_log(times: list[float]) -> str:
    return "".join(f"[Parsed_showinfo_1 @ 1] n: {i} pts: 1 pts_time:{t}\n"
                   f"[Parsed_metadata_2 @ 2] lavfi.scene_score=0.5\n" for i, t in enumerate(times))


def _main_with_ffmpeg(probe: dict, scene_log: str = "", packets: str = "",
                      cuts=lambda t: True, stale: tuple = (), locked: tuple = ()
                      ) -> tuple[int, list, list, str, str]:
    """main() with ffprobe answering `probe` (and `packets` for a packet scan), the scene pass
    printing `scene_log`, and a frame cut writing its file only where `cuts(t)` holds — exit 0
    either way, as ffmpeg does on a seek past the last frame. Returns (exit code, frames.json,
    the files in the folder, stdout, stderr)."""
    def fake_run(argv, **kw):
        if argv[0] == "ffprobe":
            out = packets if "-select_streams" in argv else json.dumps(probe)
            return subprocess.CompletedProcess(argv, 0, out, "")
        if "-ss" in argv:
            if cuts(float(argv[argv.index("-ss") + 1])):
                Path(argv[-1]).write_bytes(b"jpg")
            return subprocess.CompletedProcess(argv, 0, "", "")
        return subprocess.CompletedProcess(argv, 0, "", scene_log)

    saved_tool, saved_run = frames._tool_exe, frames.subprocess.run
    frames._tool_exe, frames.subprocess.run = (lambda name: name), fake_run
    out, err = io.StringIO(), io.StringIO()
    try:
        with tempfile.TemporaryDirectory() as d:
            video = Path(d) / "talk.mkv"
            video.write_bytes(b"\0")
            folder = Path(d) / "1-talk"
            for name in stale:                                   # an earlier run's frames
                folder.mkdir(exist_ok=True)
                (folder / name).write_bytes(b"old")
            for name in locked:            # a path unlink refuses, as a file Windows holds open
                (folder / name).mkdir(parents=True)
                (folder / name / "keep").write_bytes(b"")
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = frames.main([str(video), "--out", str(folder)])
            listed = folder / "frames.json"
            written = json.loads(listed.read_text(encoding="utf-8")) if listed.exists() else None
            files = sorted(p.name for p in folder.glob("*.jpg")) if folder.exists() else []
    finally:
        frames._tool_exe, frames.subprocess.run = saved_tool, saved_run
    return code, written, files, out.getvalue(), err.getvalue()


_PICTURE = {"codec_type": "video", "disposition": {"attached_pic": 0}}


def test_a_frame_that_cannot_be_cut_is_skipped_and_the_rest_kept() -> None:
    probe = {"streams": [_PICTURE], "format": {"duration": "180.0"}}
    code, written, files, _, err = _main_with_ffmpeg(
        probe, _scene_log([30.0, 60.0, 90.0, 120.0, 150.0, 175.0]), cuts=lambda t: t != 90.0)
    assert code == 0
    assert [r["t_sec"] for r in written] == [30.0, 60.0, 120.0, 150.0, 175.0]
    assert [r["file"] for r in written] == files                # numbered without a gap
    assert files[2] == "003_00-02-00.jpg"
    assert "[warn]" in err and "1:30" in err


def test_an_earlier_runs_file_of_the_same_name_does_not_pass_for_a_failed_cut() -> None:
    probe = {"streams": [_PICTURE], "format": {"duration": "180.0"}}
    code, written, files, _, err = _main_with_ffmpeg(
        probe, _scene_log([30.0, 60.0, 90.0, 120.0, 150.0]), cuts=lambda t: t != 90.0,
        stale=("003_00-01-30.jpg",))
    assert code == 0
    assert 90.0 not in [r["t_sec"] for r in written]
    assert "003_00-01-30.jpg" not in files
    assert "[warn]" in err and "1:30" in err


def test_an_earlier_file_that_cannot_be_removed_skips_that_frame_only() -> None:
    probe = {"streams": [_PICTURE], "format": {"duration": "180.0"}}
    code, written, files, _, err = _main_with_ffmpeg(
        probe, _scene_log([30.0, 60.0, 90.0, 120.0, 150.0]), locked=("003_00-01-30.jpg",))
    assert code == 0
    assert [r["t_sec"] for r in written] == [30.0, 60.0, 120.0, 150.0]
    assert [r["file"] for r in written] == [f for f in files if f != "003_00-01-30.jpg"]
    assert "[warn]" in err and "003_00-01-30.jpg" in err


def test_a_picture_with_no_duration_in_the_probe_gets_its_grid_from_the_packets() -> None:
    probe = {"streams": [_PICTURE], "format": {}}
    packets = "".join(f"{i * 0.04:.6f},0.040000\n" for i in range(int(300 / 0.04)))
    code, written, files, out, _ = _main_with_ffmpeg(probe, scene_log="", packets=packets)
    assert code == 0
    assert written and all(r["score"] is None for r in written)
    assert [r["t_sec"] for r in written] == frames.even_grid(300.0)
    assert "no video stream" not in out


def test_a_picture_that_yields_no_frame_is_an_error_not_an_audio_file() -> None:
    probe = {"streams": [_PICTURE], "format": {}}
    code, written, files, out, err = _main_with_ffmpeg(probe, scene_log="", packets="")
    assert code == 1
    assert written == [] and files == []
    assert "no video stream" not in out and "video stream" in err


def test_no_ffmpeg_is_an_error() -> None:
    probe = {"streams": [{"codec_type": "audio"}], "format": {"duration": "600.0"}}
    code, calls, written = _run_main(probe, missing="ffmpeg")
    assert code != 0
    assert calls == [] and written is None


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print(f"ok  {name}")
    print("all frames tests passed")
