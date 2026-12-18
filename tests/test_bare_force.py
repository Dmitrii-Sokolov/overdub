"""A bare `--force` (no `--only`, not `--transcribe-only`, not `--subs-only`) on a video that
already has its translation.json rebuilds the dub and leaves the text alone. Tmpdir, fake stages
except the real TranslateStage, no media.

Run: .venv-asr/Scripts/python.exe -X utf8 tests/test_bare_force.py   (or via pytest)

The failure classes this pins:

  A TRANSCRIPT REWRITTEN UNDER ITS TRANSLATION — the forced transcribe re-decodes sentences.json
    and deletes diar.json, and the forced translate then raises over the translation.json it was
    never meant to replace: the workdir is left with a new transcript beside the old translation.
  A RULE APPLIED BATCH-WIDE — in a batch each video is judged on its own translation.json.
  A RULE THAT LEAKS — a video with no translation, an explicit --only, the subtitle-only run and
    the translate.pending hold all behave as before.
"""

from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from overdub import cli                                              # noqa: E402
from overdub.stages.mux import REBUILD_STAGES                        # noqa: E402
from overdub.stages.translate import TranslateStage                  # noqa: E402
from overdub.workdir import WorkDir                                  # noqa: E402

VIDS = [f"vid0000000{i}" for i in (1, 2)]        # exactly 11 chars, or video_id() falls
URLS = [f"https://youtu.be/{v}" for v in VIDS]   # through to its url-hash branch
URL = URLS[0]
ALL = ("download", "transcribe", "diarize", "translate", "synthesize", "verify", "assemble",
       "separate", "mux")
TEXT = ("words.json", "sentences.json", "diar.json", "translation.json")
FULL_REDO = "delete translation.json"


class FakeStage:
    """Records (stage, video) on run. Its done() never holds, so only --force or --only decide."""

    def __init__(self, name: str, trace: list) -> None:
        self.name, self._trace = name, trace

    def done(self, ctx) -> bool:
        return False

    def run(self, ctx) -> None:
        self._trace.append((self.name, ctx.work.root.name))


class FakeTranscribe(FakeStage):
    """What the real forced transcribe does to the text: a new decode, and no diar.json. A video
    with no speech decodes to no speech again."""

    def run(self, ctx) -> None:
        super().run(ctx)
        silent = ctx.work.sentences.read_text(encoding="utf-8") == "[]"
        ctx.work.words.write_text("[]" if silent else '[{"w": "new"}]', encoding="utf-8")
        ctx.work.sentences.write_text(
            "[]" if silent else '[{"id": 0, "text": "New.", "start": 0.0, "end": 1.0}]',
            encoding="utf-8")
        ctx.work.diar.unlink(missing_ok=True)


class RecordedTranslate(TranslateStage):
    """The real stage, recorded: it raises over a transcript with speech and no translation,
    and writes [] over an empty one."""

    def __init__(self, trace: list) -> None:
        self._trace = trace

    def run(self, ctx) -> None:
        self._trace.append((self.name, ctx.work.root.name))
        super().run(ctx)


def _stages(trace: list) -> list:
    out = []
    for name in ALL:
        if name == "transcribe":
            out.append(FakeTranscribe(name, trace))
        elif name == "translate":
            out.append(RecordedTranslate(trace))
        else:
            out.append(FakeStage(name, trace))
    return out


def _cfg_file(tmp: Path) -> Path:
    """work_root and output_dir inside tmp; the download prefetch off (fake stages)."""
    p = tmp / "overdub.toml"
    root = str(tmp / "work").replace("\\", "/")
    out = str(tmp / "out").replace("\\", "/")
    p.write_text(f'work_root = "{root}"\noutput_dir = "{out}"\ndownload_concurrency = 1\n'
                 f'mux_concurrency = 1\n', encoding="utf-8")
    return p


def _work(tmp: Path, url: str) -> WorkDir:
    return WorkDir.for_url(url, tmp / "work")


def _transcribed(tmp: Path, url: str, *, sentences: str | None = None) -> WorkDir:
    w = _work(tmp, url)
    w.words.write_text('[{"w": "old"}]', encoding="utf-8")
    w.sentences.write_text(sentences if sentences is not None else
                           '[{"id": 0, "text": "Old.", "start": 0.0, "end": 1.0}]',
                           encoding="utf-8")
    w.diar.write_text('{"speakers": 2}', encoding="utf-8")
    return w


def _translated(tmp: Path, url: str) -> WorkDir:
    w = _transcribed(tmp, url)
    w.translation.write_text(json.dumps([{"id": 0, "src_en": "Old.", "text_ru": "Старый.",
                                          "text_tts": "Старый.", "start": 0.0, "end": 1.0,
                                          "status": "ok"}], ensure_ascii=False),
                             encoding="utf-8")
    return w


def _text(w: WorkDir) -> dict:
    return {n: (w.root / n).read_bytes() if (w.root / n).exists() else None for n in TEXT}


def _main(tmp: Path, argv: list[str], trace: list) -> tuple[object, str]:
    """cli.main with the stage list replaced and the export stubbed. Returns (exit code, output)."""
    real_all, real_export = cli.all_stages, cli._export_output
    cli.all_stages = lambda cfg: _stages(trace)
    cli._export_output = lambda ctx: "out.mkv"
    code = None
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            try:
                cli.main(argv + ["--config", str(_cfg_file(tmp))])
            except SystemExit as e:
                code = e.code
    finally:
        cli.all_stages, cli._export_output = real_all, real_export
    return code, buf.getvalue()


def _ran(trace: list, vid: str) -> list[str]:
    return [s for s, v in trace if v == vid]


def _batch(tmp: Path, urls: list[str] = URLS) -> Path:
    q = tmp / "queue.txt"
    q.write_text("\n".join(urls), encoding="utf-8")
    return q


# --- a translated video: the dub is rebuilt, the text stays --------------------------
def test_bare_force_on_a_translated_video_rebuilds_the_dub_and_keeps_the_text() -> None:
    trace: list = []
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        w = _translated(tmp, URL)
        before = _text(w)
        code, out = _main(tmp, [URL, "--force"], trace)
        assert code is None, out
        assert _ran(trace, VIDS[0]) == list(REBUILD_STAGES), out
        assert _text(w) == before


def test_the_run_says_once_that_the_text_was_kept_and_how_to_redo_it_all() -> None:
    trace: list = []
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        _translated(tmp, URL)
        _code, out = _main(tmp, [URL, "--force"], trace)
    lines = [ln for ln in out.splitlines() if FULL_REDO in ln]
    assert len(lines) == 1, out
    assert VIDS[0] in lines[0] and "kept" in lines[0], lines[0]


@pytest.mark.parametrize("order", [[], ["--video-major"]])
def test_a_batch_judges_every_video_on_its_own_translation(order) -> None:
    trace: list = []
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        done = _translated(tmp, URLS[0])
        before = _text(done)
        _transcribed(tmp, URLS[1], sentences="[]")      # no speech: its translate writes []
        code, out = _main(tmp, ["--batch", str(_batch(tmp)), "--force"] + order, trace)
        assert code == 0, out
        assert _ran(trace, VIDS[0]) == list(REBUILD_STAGES), (order, out)
        assert _ran(trace, VIDS[1]) == list(ALL), (order, out)
        assert _text(done) == before
        assert _work(tmp, URLS[1]).translation.read_text(encoding="utf-8") == "[]"
    assert len([ln for ln in out.splitlines() if FULL_REDO in ln]) == 1, out


# --- no translation: as before ------------------------------------------------------
def test_bare_force_without_a_translation_still_stops_at_the_seam() -> None:
    trace: list = []
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        w = _transcribed(tmp, URL)
        # a batch of one: a single video lets the seam's RuntimeError out of main
        code, out = _main(tmp, ["--batch", str(_batch(tmp, [URL])), "--force"], trace)
        assert code == 1, out
        assert _ran(trace, VIDS[0]) == ["download", "transcribe", "diarize", "translate"], out
        assert "translation.json is missing for" in out
        assert not w.translation.exists()
    assert FULL_REDO not in out


def test_bare_force_on_an_empty_transcript_still_writes_an_empty_translation() -> None:
    trace: list = []
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        w = _transcribed(tmp, URL, sentences="[]")
        code, out = _main(tmp, [URL, "--force"], trace)
        assert code is None, out
        assert _ran(trace, VIDS[0]) == list(ALL), out
        assert w.translation.read_text(encoding="utf-8") == "[]"
    assert FULL_REDO not in out


# --- the other forced modes: as before -----------------------------------------------
def test_force_with_only_runs_the_stages_it_names_on_a_translated_video() -> None:
    trace: list = []
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        _translated(tmp, URL)
        code, out = _main(tmp, [URL, "--force", "--only", "transcribe"], trace)
    assert code is None, out
    assert _ran(trace, VIDS[0]) == ["transcribe"]
    assert FULL_REDO not in out


def test_a_forced_subs_only_run_on_a_translated_video_keeps_its_own_list(monkeypatch) -> None:
    calls = []
    monkeypatch.setattr(cli, "run_pipeline",
                        lambda ctx, stages, *, force, only: calls.append((stages, force, only)))
    monkeypatch.setattr(cli, "_rollup_and_print", lambda work, cfg: None)
    monkeypatch.setattr(cli, "_export_output", lambda ctx: "out.mkv")
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        _translated(tmp, URL)
        cfg = cli.Config.load(_cfg_file(tmp))
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            cli._run_one(URL, cfg, force=True, only=None, subs_only=True)
    (stages, force, only), = calls
    assert [st.name for st in stages] == ["translate", "assemble", "mux"]
    assert force is False and only is None and stages[2].force is True
    assert FULL_REDO not in buf.getvalue()


def test_the_translate_pending_hold_still_holds_a_forced_translated_video() -> None:
    trace: list = []
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        w = _translated(tmp, URL)
        w.translate_pending.write_text("", encoding="utf-8")
        before = _text(w)
        code, out = _main(tmp, [URL, "--force"], trace)
        assert code == 1, out
        assert "[hold] " + VIDS[0] in out
        assert "synthesize" not in _ran(trace, VIDS[0])
        assert _text(w) == before


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
