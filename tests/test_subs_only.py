"""`--subs-only`: the run after the translate seam that ships the original audio with both subtitle
tracks and no dub, as the intended result. Tmpdir, fake ffmpeg, tiny wavs, no models.

Run: .venv-asr/Scripts/python.exe -X utf8 tests/test_subs_only.py   (or via pytest)

The failure classes this pins:

  A DUB AFTER ALL — a leftover dub_ru.wav or manifest reaching the export, or a stage list that
    runs synthesize, separate or verify.
  A NO-OP FLAG — --subs-only beside --only, --transcribe-only, --transcribe-file or --repair-asr.
  --force THAT BREAKS THE RUN — forcing translate raises on any video with speech and would
    overwrite the seam's wall in timings.json; the force reaches mux alone.
  A SHIPPED DUB REPLACED — over an export that carries a dub (cleaned after mux or not) or has no
    readable stamp, assemble and mux refuse before writing anything.
  A SECOND RUN REFUSED — the run over its own dub-less export goes through.
  A STAMP THAT OUTLIVES THE MODE — the next run without the flag builds the dub as usual.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
import soundfile as sf

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from overdub import cli, runreport, workdir                          # noqa: E402
from overdub.config import Config                                    # noqa: E402
from overdub.pipeline import Context, run_pipeline                   # noqa: E402
from overdub.stages import subs_only_stages                          # noqa: E402
from overdub.stages import mux as mux_mod                            # noqa: E402
from overdub.stages.assemble import AssembleStage                    # noqa: E402
from overdub.stages.mux import MuxStage                              # noqa: E402
from overdub.stages.translate import TranslateStage                  # noqa: E402
from overdub.workdir import WorkDir                                  # noqa: E402

URL = "https://youtu.be/aaaaaaaaaaa"
SR = 24000
TRANS = [{"id": 0, "src_en": "One.", "text_ru": "Один.", "text_tts": "Один.",
          "start": 0.0, "end": 1.0, "status": "ok"},
         {"id": 1, "src_en": "Two.", "text_ru": "Два.", "text_tts": "Два.",
          "start": 4.0, "end": 5.0, "status": "ok"}]
SEAM_WALL = 123.0


def _tone(seconds: float, sr: int, channels: int = 1) -> np.ndarray:
    t = np.arange(int(seconds * sr)) / sr
    mono = (0.3 * np.sin(2 * np.pi * 220 * t)).astype("float32")
    return np.stack([mono] * channels, axis=1) if channels > 1 else mono


def _cfg(td: str) -> Config:
    cfg = Config()
    cfg.work_root = Path(td)
    cfg.output_dir = Path(td) / "out"
    cfg.mux_concurrency = 1
    return cfg


def _translated(td: str) -> Context:
    """A workdir past the translate seam: source.mkv, the transcript, translation.json, and the
    seam's wall in timings.json."""
    cfg = _cfg(td)
    ctx = Context(url=URL, cfg=cfg, work=WorkDir.for_url(URL, cfg.work_root))
    w = ctx.work
    w.source_video.write_bytes(b"video")
    w.sentences.write_text(json.dumps([{"id": t["id"], "text": t["src_en"], "start": t["start"],
                                        "end": t["end"]} for t in TRANS]), encoding="utf-8")
    w.translation.write_text(json.dumps(TRANS, ensure_ascii=False), encoding="utf-8")
    (w.root / "timings.json").write_text(json.dumps({"stages": {"translate": SEAM_WALL}}),
                                         encoding="utf-8")
    return ctx


def _leftover_dub(w: WorkDir) -> None:
    """A dub assembled by an earlier ordinary run: dub_ru.wav, its manifest and unit wavs."""
    w.segments_dir.mkdir(exist_ok=True)
    units = [{"ids": [t["id"]], "start": t["start"], "end": t["end"], "samples": SR,
              "text_tts": t["text_tts"]} for t in TRANS]
    w.seg_manifest.write_text(json.dumps({"units": units, "sample_rate": SR, "complete": True,
                                          "units_key": "u1", "synth_key": "s1"}),
                              encoding="utf-8")
    for t in TRANS:
        sf.write(str(w.seg_wav(t["id"])), _tone(1.0, SR), SR, subtype="PCM_16")
    sf.write(str(w.dub_audio), _tone(5.0, SR), SR, subtype="PCM_16")
    w.report.write_text(json.dumps({"assemble": {"synth_key": "s1", "units_key": "u1"}}),
                        encoding="utf-8")


def _shipped_dub(w: WorkDir, *, cleaned: bool) -> None:
    """output.mkv with a dub, as the mux of an ordinary run stamped it."""
    w.output.write_bytes(b"dubbed export")
    w.en_srt.write_text("1\n00:00:00,000 --> 00:00:01,000\nOne.\n", encoding="utf-8")
    w.ru_srt.write_text("1\n00:00:00,500 --> 00:00:01,200\nОдин.\n", encoding="utf-8")
    rep = json.loads(w.report.read_text(encoding="utf-8")) if w.report.exists() else {}
    rep["mux"] = {"tracks": {"dub": True, "en_srt": True, "ru_srt": True}, "cleaned": cleaned,
                  "dub_mix": "bed"}
    w.report.write_text(json.dumps(rep), encoding="utf-8")


def _fake_media(monkeypatch) -> SimpleNamespace:
    """mux with no ffmpeg: the encode writes the container it was told to and records its argv;
    the size probe knows no size, so the picture check is skipped."""
    seen = SimpleNamespace(encodes=[])

    class Encode:
        def __init__(self, argv):
            seen.encodes.append([str(a) for a in argv])
            Path(argv[-1]).write_bytes(b"muxed " + str(len(seen.encodes)).encode())
            self.returncode = None

        def wait(self):
            self.returncode = 0
            return 0

    def no_extract(*_a, **_kw):
        raise AssertionError("a subtitle-only mux decoded audio")

    monkeypatch.setattr(mux_mod.shutil, "which", lambda _name: "ffmpeg")
    monkeypatch.setattr(mux_mod, "_extract", no_extract)
    monkeypatch.setattr(mux_mod.host, "pin", lambda _proc, _mask: False)
    monkeypatch.setattr(mux_mod.subprocess, "Popen", Encode)
    monkeypatch.setattr(workdir, "probe_video_size", lambda _path: None)
    return seen


def _quiet(fn, *a, **kw):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
        return fn(*a, **kw)


def _run(ctx: Context, *, force: bool = False) -> None:
    _quiet(run_pipeline, ctx, subs_only_stages(ctx.cfg, force=force), force=False)


def _usage_error(argv: list[str]) -> str:
    """cli.main(argv) must die at the argparse gate (exit 2). Returns what it printed."""
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
        with pytest.raises(SystemExit) as e:
            cli.main(argv)
    assert e.value.code == 2, f"expected argparse's exit code 2, got {e.value.code!r}"
    return buf.getvalue()


# --- the stage list and the flag ------------------------------------------------
def test_the_list_is_translate_assemble_mux_with_force_reaching_mux_alone() -> None:
    stages = subs_only_stages(Config(), force=True)
    assert [st.name for st in stages] == ["translate", "assemble", "mux"]
    translate, assemble, mux = stages
    assert isinstance(translate, TranslateStage)
    assert assemble.subs_only is True and mux.subs_only is True and mux.force is True
    assert subs_only_stages(Config())[2].force is False
    assert AssembleStage().subs_only is False and MuxStage().subs_only is False


@pytest.mark.parametrize("extra, other", [
    (["--only", "mux"], "--only does not apply to --subs-only"),
    (["--transcribe-only"], "--transcribe-only and --subs-only are two different runs"),
    (["--repair-asr", "auto"], "--subs-only does not apply to --repair-asr"),
])
def test_subs_only_is_refused_beside_another_stage_selecting_mode(extra, other) -> None:
    assert other in _usage_error([URL, "--subs-only", *extra])


def test_subs_only_is_refused_beside_transcribe_file() -> None:
    with tempfile.TemporaryDirectory() as td:
        media = Path(td) / "a.mp3"
        media.write_bytes(b"x")
        out = _usage_error(["--transcribe-file", str(media), "--subs-only"])
    assert "--subs-only does not apply to --transcribe-file" in out


def test_a_single_video_runs_the_subs_only_list_and_skips_no_shipped_video(monkeypatch) -> None:
    calls = []
    monkeypatch.setattr(cli, "run_pipeline",
                        lambda ctx, stages, *, force, only: calls.append((stages, force)))
    monkeypatch.setattr(cli, "shipped_unchanged", lambda work: "already shipped")
    with tempfile.TemporaryDirectory() as td:
        _quiet(cli._run_one, URL, _cfg(td), force=True, only=None, subs_only=True)
    (stages, force), = calls
    assert [st.name for st in stages] == ["translate", "assemble", "mux"]
    assert force is False and stages[2].force is True


def test_both_batch_drivers_pass_the_flag_on(monkeypatch) -> None:
    seen = []
    monkeypatch.setattr(cli, "_run_stage", lambda j, st, *, force, only: (
        seen.append((st.name, getattr(st, "subs_only", None), force)), (None, None, None))[1])
    with tempfile.TemporaryDirectory() as td:
        code = _quiet(cli._run_batch_stage_major, [URL], _cfg(td), force=True, only=None,
                      subs_only=True)
    assert code == 0
    assert seen == [("translate", None, False), ("assemble", True, False), ("mux", True, False)]

    kwargs = []
    monkeypatch.setattr(cli, "_run_one", lambda url, cfg, **kw: (kwargs.append(kw), None)[1])
    with tempfile.TemporaryDirectory() as td:
        _quiet(cli._run_batch_video_major, [URL], _cfg(td), force=False, only=None,
               subs_only=True)
    assert kwargs[0]["subs_only"] is True


def _toml(td: str) -> Path:
    """A config pointing work_root and output_dir into td: main() reads only a file."""
    p = Path(td) / "overdub.toml"
    root, out = (str(Path(td) / name).replace("\\", "/") for name in ("work", "out"))
    p.write_text(f'work_root = "{root}"\noutput_dir = "{out}"\nmux_concurrency = 1\n'
                 f'download_concurrency = 1\n', encoding="utf-8")
    return p


def test_main_hands_the_flag_to_the_single_video_and_the_batch_run(monkeypatch) -> None:
    single = []
    monkeypatch.setattr(cli, "run_pipeline", lambda ctx, stages, *, force, only: single.append(
        [(st.name, getattr(st, "subs_only", None)) for st in stages]))
    batch = []
    monkeypatch.setattr(cli, "_run_stage", lambda j, st, *, force, only: (
        batch.append((st.name, getattr(st, "subs_only", None))), (None, None, None))[1])
    want = [("translate", None), ("assemble", True), ("mux", True)]
    with tempfile.TemporaryDirectory() as td:
        _quiet(cli.main, [URL, "--config", str(_toml(td)), "--subs-only"])
        queue = Path(td) / "queue.txt"
        queue.write_text(URL + "\n", encoding="utf-8")
        with pytest.raises(SystemExit) as e:
            _quiet(cli.main, ["--batch", str(queue), "--config", str(_toml(td)), "--subs-only"])
    assert single == [want]
    assert e.value.code == 0 and batch == want


# --- the run ----------------------------------------------------------------------
def test_the_export_carries_the_subtitles_and_no_dub_whatever_the_workdir_holds(
        monkeypatch) -> None:
    seen = _fake_media(monkeypatch)
    with tempfile.TemporaryDirectory() as td:
        ctx = _translated(td)
        w = ctx.work
        _leftover_dub(w)
        dub, man = w.dub_audio.read_bytes(), w.seg_manifest.read_bytes()
        _run(ctx)
        rep = json.loads(w.report.read_text(encoding="utf-8"))
        assert rep["assemble"] == {"subs_only": True, "wrote": ["en.srt", "ru.srt"]}
        assert rep["mux"]["tracks"] == {"dub": False, "en_srt": True, "ru_srt": True}
        assert rep["mux"]["cleaned"] is False
        # the leftover dub was neither muxed nor touched, and nothing was cleaned
        (argv,) = seen.encodes
        assert str(w.dub_audio) not in argv and "-c:a:1" not in argv
        assert w.dub_audio.read_bytes() == dub and w.seg_manifest.read_bytes() == man
        assert w.source_video.exists()
        # ru.srt follows the translation's source timings, not a dub's placement
        assert "00:00:04,000 --> 00:00:05,000" in w.ru_srt.read_text(encoding="utf-8")
        # translate only checked: the seam's wall is untouched
        stages = json.loads((w.root / "timings.json").read_text(encoding="utf-8"))["stages"]
        assert stages["translate"] == SEAM_WALL and "synthesize" not in stages


def test_the_completeness_check_runs_on_the_text_the_subtitles_ship(monkeypatch) -> None:
    # verify is not in this list, and it is where the check runs in an ordinary run: without it
    # here a lost number in ru.srt would reach the report as zeros, or as an earlier run's counts
    _fake_media(monkeypatch)
    lost = [dict(TRANS[0], src_en="I have 5 cats.", text_ru="У меня есть кошки."), TRANS[1]]
    with tempfile.TemporaryDirectory() as td:
        ctx = _translated(td)
        w = ctx.work
        w.translation.write_text(json.dumps(lost, ensure_ascii=False), encoding="utf-8")
        w.report.write_text(json.dumps({"completeness": {"n_sentences": 9, "n_flagged": 0}}),
                            encoding="utf-8")
        _run(ctx)
        rep = json.loads(w.report.read_text(encoding="utf-8"))
        run = runreport.build_run_report(w, ctx.cfg)
    assert rep["completeness"]["n_sentences"] == 2 and rep["completeness"]["n_num_loss"] == 1
    seg0 = next(s for s in rep["segments"] if s["id"] == 0)
    assert "num_loss" in seg0["completeness_flags"]
    assert seg0["status"] == TRANS[0]["status"]           # the row is the translation's, as verify's
    # num_loss is advisory: counted and printed, not a reason to open the video
    assert run["subs_only"] is True and run["completeness"]["n_flagged"] == 1
    assert run["completeness"]["n_advisory"] == 1 and run["needs_triage"] is False


def test_a_second_run_over_its_own_export_goes_through_and_force_re_muxes(monkeypatch) -> None:
    seen = _fake_media(monkeypatch)
    with tempfile.TemporaryDirectory() as td:
        ctx = _translated(td)
        _leftover_dub(ctx.work)
        _run(ctx)
        # a leftover dub newer than the export is not a reason to re-mux in this mode
        later = ctx.work.output.stat().st_mtime + 10
        os.utime(ctx.work.dub_audio, (later, later))
        _run(ctx)
        assert len(seen.encodes) == 1                       # current: mux skipped
        _run(ctx, force=True)
        assert len(seen.encodes) == 2                       # forced: muxed again, not refused
        rep = json.loads(ctx.work.report.read_text(encoding="utf-8"))
        assert rep["mux"]["tracks"]["dub"] is False


def test_the_next_run_without_the_flag_builds_the_dub(monkeypatch) -> None:
    _fake_media(monkeypatch)
    with tempfile.TemporaryDirectory() as td:
        ctx = _translated(td)
        _leftover_dub(ctx.work)
        _run(ctx)
        # nothing on disk keeps the mode: the ordinary gates both see work to do
        assert AssembleStage().done(ctx) is False           # the stamp names no synth_key
        assert _quiet(MuxStage().done, ctx) is False        # the dub is a track gained


@pytest.mark.parametrize("cleaned", [True, False])
def test_a_shipped_dub_is_never_replaced_and_nothing_is_written(monkeypatch, cleaned) -> None:
    # cleaned: the dub exists only in output.mkv. Not cleaned (clean_after_mux off): the dub is
    # still on disk beside its manifest, which an ordinary mux would take as deleted by hand.
    seen = _fake_media(monkeypatch)
    with tempfile.TemporaryDirectory() as td:
        ctx = _translated(td)
        w = ctx.work
        if not cleaned:
            _leftover_dub(w)
        _shipped_dub(w, cleaned=cleaned)
        before = {p: p.read_bytes() for p in (w.report, w.ru_srt, w.en_srt, w.output)}
        with pytest.raises(RuntimeError, match="--subs-only refuses to replace it"):
            _run(ctx, force=True)
        with pytest.raises(RuntimeError, match="--subs-only refuses to replace it"):
            _quiet(MuxStage(subs_only=True).run, ctx)
        assert {p: p.read_bytes() for p in before} == before
        assert seen.encodes == []


def test_an_export_with_no_readable_stamp_is_refused(monkeypatch) -> None:
    _fake_media(monkeypatch)
    with tempfile.TemporaryDirectory() as td:
        ctx = _translated(td)
        ctx.work.output.write_bytes(b"unknown export")
        with pytest.raises(RuntimeError, match="--subs-only refuses"):
            _run(ctx)
        assert not ctx.work.report.exists()


def test_a_dubless_export_of_an_ordinary_run_may_be_replaced(monkeypatch) -> None:
    seen = _fake_media(monkeypatch)
    with tempfile.TemporaryDirectory() as td:
        ctx = _translated(td)
        ctx.work.output.write_bytes(b"degraded export")
        ctx.work.report.write_text(json.dumps({"mux": {"tracks": {
            "dub": False, "en_srt": True, "ru_srt": False}}}), encoding="utf-8")
        _run(ctx)
        assert len(seen.encodes) == 1


def test_a_video_with_no_speech_behaves_as_today(monkeypatch) -> None:
    _fake_media(monkeypatch)
    with tempfile.TemporaryDirectory() as td:
        ctx = _translated(td)
        ctx.work.sentences.write_text("[]", encoding="utf-8")
        ctx.work.translation.write_text("[]", encoding="utf-8")
        _run(ctx)
        rep = json.loads(ctx.work.report.read_text(encoding="utf-8"))
        assert rep["assemble"]["degraded"] == "no_transcript"
        assert "subs_only" not in rep["assemble"]


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
