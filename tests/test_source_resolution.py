"""Unit tests for the fetched video's size in run.json and the reasons a run is degraded.

Run: .venv-asr/Scripts/python.exe -X utf8 tests/test_source_resolution.py   (or via pytest)

Filesystem only: a prepared workdir, no media, no ffprobe — workdir.probe_video_size is replaced
in every case, so the result is the same whether or not ffprobe is installed.

What is pinned:

  THE 720p CLASS, NOT 720 LINES — a 720p rendition of a picture wider than 16:9 keeps 1280
    columns and has fewer than 720 rows. It is not low resolution; 360p and 480p are.
  WHERE THE SIZE COMES FROM — the one sidecar on disk, else ffprobe on source.mkv; two sidecars
    are not believed; no source.mkv means no size and no probe.
  `degraded` IS THE LIST OF REASONS — and an unknown size is never one of them.
"""

from __future__ import annotations

import contextlib
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from overdub import runreport, workdir  # noqa: E402
from overdub.config import Config  # noqa: E402
from overdub.workdir import WorkDir  # noqa: E402

_CFG = Config()


@contextlib.contextmanager
def _probe(answer):
    """workdir.probe_video_size replaced for the block: a (width, height) pair or None is what
    the probe says, the string "forbidden" makes any probe a test failure."""
    def probe(path):
        if answer == "forbidden":
            raise AssertionError(f"ffprobe was asked for the size of {path}")
        return answer

    orig = workdir.probe_video_size
    workdir.probe_video_size = probe
    try:
        yield
    finally:
        workdir.probe_video_size = orig


def _clean_report() -> dict:
    """Two clean units: nothing here asks for triage, so the size alone decides it."""
    segs = [{"id": i, "group_id": i - i % 2, "status": "ok", "verify_flag": None,
             "combined_factor": 1.0, "speed_factor": 1.0, "assemble_flag": None,
             "completeness_flags": [], "translate_flag": None} for i in range(4)]
    return {"segments": segs,
            "verify": {"n_units": 2, "n_segments": 4, "n_flagged": 0},
            "completeness": {"n_sentences": 4, "n_flagged": 0}}


def _workdir(tmp, *, info=None, mkv_info=None, report=None, mkv: bool = True) -> WorkDir:
    """A translated workdir. The sidecar always carries a duration: without one the report's
    duration ladder would run a real ffprobe over the fake container."""
    work = WorkDir(Path(tmp))
    (work.root / "segments").mkdir(parents=True, exist_ok=True)
    work.report.write_text(json.dumps(_clean_report() if report is None else report),
                           encoding="utf-8")
    work.translation.write_text(json.dumps([{"id": i, "status": "ok"} for i in range(4)]),
                                encoding="utf-8")
    work.info_json.write_text(json.dumps({"duration": 100.0, **(info or {})}), encoding="utf-8")
    if mkv_info is not None:
        work.info_paths[1].write_text(json.dumps(mkv_info), encoding="utf-8")
    if mkv:
        work.source_video.write_bytes(b"not a real container")
    return work


def _run(info, **kw) -> dict:
    with tempfile.TemporaryDirectory() as d:
        return runreport.build_run_report(_workdir(d, info=info, **kw), _CFG)


# --- the class rule -------------------------------------------------------------

def test_a_360p_source_is_named_degraded_and_sent_to_triage() -> None:
    # The download that exits 0 on the single progressive format: nothing failed, the export
    # name is unchanged, and until this reached run.json nothing recorded the resolution.
    with tempfile.TemporaryDirectory() as d, _probe("forbidden"):
        work = _workdir(d, info={"title": "T", "width": 640, "height": 360})
        run = runreport.build_run_report(work, _CFG)
        on_disk = json.loads((work.root / "run.json").read_text(encoding="utf-8"))
    assert run["download"] == {"client": None, "width": 640, "height": 360,
                               "height_source": "info_json"}
    assert run["degraded"] == ["low_resolution_360p"], run["degraded"]
    assert run["needs_triage"] is True
    assert run["flags_actionable"] == 0                     # the size, not a flag, decided
    assert on_disk["download"]["height"] == 360 and on_disk["degraded"] == run["degraded"]


def test_480p_is_degraded() -> None:
    with _probe("forbidden"):
        run = _run({"width": 644, "height": 480})
    assert run["degraded"] == ["low_resolution_480p"] and run["needs_triage"] is True


def test_a_720p_rendition_wider_than_16_9_is_not_low_resolution() -> None:
    # Same 1280 columns as any 720p video; the rows are missing because the PICTURE is wider,
    # not because a smaller format was fetched. Judged by height alone these went to triage.
    for width, height in ((1280, 694), (1280, 700), (1280, 558)):
        with _probe("forbidden"):
            run = _run({"width": width, "height": height})
        assert run["download"]["width"] == width and run["download"]["height"] == height
        assert run["degraded"] == [], (width, height, run["degraded"])
        assert run["needs_triage"] is False, (width, height)


def test_720p_and_above_is_not_degraded() -> None:
    for width, height in ((1280, 720), (1920, 1080), (960, 720), (720, 1280)):
        with _probe("forbidden"):
            run = _run({"width": width, "height": height})
        assert run["degraded"] == [] and run["needs_triage"] is False, (width, height)


def test_the_class_is_long_side_1280_or_short_side_720() -> None:
    low = [(640, 360), (640, 320), (644, 480), (854, 480), (480, 480), (480, 558), (480, 854),
           (1279, 719)]
    fine = [(1280, 694), (1280, 536), (1280, 720), (794, 720), (720, 1280), (1080, 1080),
            (1920, 1080), (3840, 2160)]
    assert [wh for wh in low if not runreport._below_720p(*wh)] == []
    assert [wh for wh in fine if runreport._below_720p(*wh)] == []
    # an unknown width leaves the height to decide; an unknown height decides nothing
    assert runreport._below_720p(None, 360) is True
    assert runreport._below_720p(None, 720) is False
    assert runreport._below_720p(None, None) is False
    assert runreport._below_720p(640, None) is False


# --- where the size comes from --------------------------------------------------

def test_the_size_falls_back_to_ffprobe_when_the_sidecar_names_none() -> None:
    with _probe((854, 480)):
        run = _run({"title": "backfilled title only"})
    assert run["download"] == {"client": None, "width": 854, "height": 480,
                               "height_source": "ffprobe"}
    assert run["degraded"] == ["low_resolution_480p"] and run["needs_triage"] is True


def test_a_probed_wide_720p_file_is_not_low_resolution_either() -> None:
    with _probe((1280, 694)):
        run = _run({"title": "backfilled title only"})
    assert run["download"]["height_source"] == "ffprobe"
    assert run["degraded"] == [] and run["needs_triage"] is False


def test_two_sidecars_are_not_believed_about_the_size() -> None:
    # An attempt that failed after format selection left source.info.json describing 1080p; the
    # fetch that then delivered the file fell back to the progressive format and wrote
    # source.mkv.info.json. The first name read would call a 360p file 1080p.
    with _probe((640, 360)):
        run = _run({"width": 1920, "height": 1080}, mkv_info={"width": 640, "height": 360})
    assert run["download"]["height"] == 360
    assert run["download"]["height_source"] == "ffprobe"
    assert run["degraded"] == ["low_resolution_360p"]


def test_an_unknown_size_is_not_a_degradation() -> None:
    with _probe(None):
        run = _run({"title": "T"})
    assert run["download"] == {"client": None, "width": None, "height": None,
                               "height_source": "none"}
    assert run["degraded"] == [] and run["needs_triage"] is False


def test_a_workdir_without_source_mkv_gets_no_size_check() -> None:
    # Audio-only: there is no container to have a resolution. A size in the sidecar describes
    # a file that is not here, and probing is pointless — so neither is consulted.
    with _probe("forbidden"):
        run = _run({"width": 640, "height": 360}, mkv=False)
    assert run["download"]["height"] is None and run["download"]["width"] is None
    assert run["degraded"] == [] and run["needs_triage"] is False


# --- the list of reasons --------------------------------------------------------

def test_degraded_lists_every_reason_in_one_place() -> None:
    rep = _clean_report()
    rep["assemble"] = {"degraded": "no_translation", "wrote": ["en.srt"]}
    rep["mux"] = {"dub_mix": "bed", "tracks": {"dub": False, "en_srt": True, "ru_srt": False}}
    with _probe("forbidden"):
        run = _run({"width": 640, "height": 360}, report=rep)
    assert run["degraded"] == ["no_translation", "no_dub", "no_ru_srt",
                               "low_resolution_360p"], run["degraded"]
    assert run["needs_triage"] is True


def test_a_complete_container_has_an_empty_degraded_list() -> None:
    rep = _clean_report()
    rep["mux"] = {"dub_mix": "bed", "tracks": {"dub": True, "en_srt": True, "ru_srt": True}}
    with _probe("forbidden"):
        run = _run({"width": 1920, "height": 1080}, report=rep)
    assert run["degraded"] == [] and run["needs_triage"] is False


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print(f"ok  {name}")
    print("all source resolution tests passed")
