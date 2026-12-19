"""Unit tests for the Parakeet ASR path — 2026-08-06.

Run: .venv-asr/Scripts/python.exe -X utf8 tests/test_parakeet.py   (or via pytest)
No GPU, no NeMo, no media, no network. `scripts/parakeet_worker.py` imports nothing heavier than
the stdlib at module level (torch, soundfile, silero and nemo are all imported inside functions),
so its pure logic is testable from `.venv-asr` — which is the point: the decision-making code must
not be reachable only from the venv that needs a 5 GB install.

The failure classes this pins:

  * THE HOLE DETECTOR MEASURES THE WRONG GRAIN. It was first written to score whole VAD segments
    and found nothing at all: at min_silence 2000 ms a 12-minute video is often ONE segment, which
    is never entirely empty, so the 41 s hole in dwvBOwDjT64 stayed invisible while the code looked
    like it worked. It has to score GAPS INSIDE a segment.
  * A SEAM TRIM EATS THE END OF A SPEECH BLOCK. With VAD on, consecutive decode windows can belong
    to different blocks with dead air between them. The overlap trim is only valid where windows
    genuinely overlap; applied blindly it silently drops the last 7.5 s of every block.
  * PARAKEET INHERITS WHISPER'S PROVENANCE KEY. Its key must not carry a beam or a cond it does not
    have, and must move when the VAD gate moves — a gated video ships an EMPTY transcript, which is
    as different an artefact as a transcript gets.
  * THE ALIGNMENT GUARD LOOKS ALIVE ON AN ENGINE IT CANNOT WORK ON. floor_run_ratio keys on words
    pinned to the 0.02 s floor; Parakeet stamps on an 80 ms grid, so it is structurally 0.0 and the
    guard can never fire. The stage must not pretend otherwise.
"""

from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_ROOT))
sys.path.insert(0, str(_ROOT / "scripts"))

import parakeet_worker as pw                                       # noqa: E402
from overdub.asr import asr_key, asr_key_core                      # noqa: E402
from overdub.config import Config                                  # noqa: E402
from overdub.pipeline import Context, Session                      # noqa: E402
from overdub.stages.diarize import DiarizeStage                    # noqa: E402
from overdub.stages.transcribe import TranscribeStage              # noqa: E402
from overdub.workdir import WorkDir                                # noqa: E402

URL = "https://youtu.be/xxxxxxxxxxx"


def _w(start: float, end: float, text: str = "x") -> dict:
    return {"text": text, "start": start, "end": end, "seg_end": False}


# --- 1. the hole detector -------------------------------------------------------------

def test_a_gap_inside_a_speech_segment_is_a_hole() -> None:
    # One segment of continuous speech, words at both ends, nothing in the middle: the VAD says
    # someone was talking there and the decoder returned nothing.
    spans = pw.uncovered_spans([(0.0, 51.0)], [_w(0.0, 1.0), _w(50.0, 51.0)])
    assert spans == [(1.0, 50.0)], spans


def test_an_untranscribed_segment_tail_is_a_hole_too() -> None:
    # The tail is where Parakeet actually fails: it stops early and the rest of the window comes
    # back empty (7 videos, 186 words, measured 2026-08-06 before the VAD gate moved the seams).
    spans = pw.uncovered_spans([(0.0, 60.0)], [_w(0.0, 1.0)])
    assert spans == [(1.0, 60.0)], spans


def test_a_short_gap_is_not_a_hole() -> None:
    # Ordinary breathing room. HOLE_MIN_SEC is what separates "a pause" from "missing speech".
    assert pw.uncovered_spans([(0.0, 30.0)], [_w(0.0, 1.0), _w(3.0, 30.0)]) == []


def test_a_whole_empty_segment_is_a_hole() -> None:
    spans = pw.uncovered_spans([(0.0, 10.0), (20.0, 40.0)], [_w(0.0, 9.0)])
    assert spans == [(20.0, 40.0)], spans


def test_holes_are_measured_per_segment_not_across_them() -> None:
    # The silence BETWEEN two segments is not a hole — the VAD already ruled it non-speech, and
    # flagging it would send every inter-segment pause back for a pointless second decode.
    spans = pw.uncovered_spans([(0.0, 10.0), (300.0, 310.0)],
                               [_w(0.0, 10.0), _w(300.0, 310.0)])
    assert spans == [], spans


def test_adjacent_holes_merge_into_one_reread() -> None:
    # Two empty stretches split by a single stray word cost two decodes if taken literally.
    spans = pw.uncovered_spans([(0.0, 40.0)], [_w(0.0, 0.5), _w(20.0, 20.3), _w(39.5, 40.0)])
    assert len(spans) == 1 and spans[0][0] < 20.0 < spans[0][1], spans


def test_no_segments_means_no_holes() -> None:
    # VAD gated the file: an empty transcript is the ANSWER there, not a defect to repair.
    assert pw.uncovered_spans([], []) == []
    assert pw.uncovered_spans([], [_w(0.0, 1.0)]) == []


# --- 2. stitching windows -------------------------------------------------------------

def test_the_seam_trim_applies_only_where_windows_overlap() -> None:
    # Two windows from DIFFERENT speech blocks: 0-100 and 300-400, no overlap. Trimming here would
    # delete every word in the last CHUNK_OVERLAP_SEC/2 of the first block.
    a = [_w(95.0, 99.0, "keep-me")]
    b = [_w(300.0, 301.0, "next")]
    out = pw._stitch([(0.0, 100.0, a), (300.0, 400.0, b)])
    assert [w["text"] for w in out] == ["keep-me", "next"], out


def test_overlapping_windows_are_cut_at_the_middle_of_the_overlap() -> None:
    # 0-600 and 585-1185 overlap by 15 s; the cut lands at 592.5, so each word survives once.
    early = [_w(590.0, 591.0, "early"), _w(596.0, 597.0, "late-from-first")]
    later = [_w(590.0, 591.0, "early-dup"), _w(596.0, 597.0, "late-from-second")]
    out = pw._stitch([(0.0, 600.0, early), (585.0, 1185.0, later)])
    assert [w["text"] for w in out] == ["early", "late-from-second"], out


# --- 3. provenance --------------------------------------------------------------------

def test_parakeet_key_names_the_engine_and_the_gate() -> None:
    cfg = Config(asr_engine="parakeet")
    assert asr_key(cfg) == "parakeet-tdt-0.6b-v3|vad=True", asr_key(cfg)
    assert asr_key(Config(asr_engine="parakeet", parakeet_vad=False)) != asr_key(cfg)


def test_parakeet_key_ignores_whisper_only_knobs() -> None:
    # Beam and context feedback do not exist for a greedy TDT decoder. Carrying them would claim a
    # difference between two transcripts that are byte-identical.
    base = asr_key(Config(asr_engine="parakeet"))
    for field, value in (("whisper_beam_size", 1), ("whisper_condition_on_previous", False),
                         ("whisper_compute_type", "int8_float16"), ("whisper_model", "small")):
        cfg = Config(asr_engine="parakeet")
        setattr(cfg, field, value)
        assert asr_key(cfg) == base, field


def test_parakeet_and_whisper_keys_can_never_collide() -> None:
    # The whole point of the stamp: two workdirs decoded by different engines must not read as one.
    assert asr_key(Config(asr_engine="parakeet")) != asr_key(Config(asr_engine="whisper"))


def test_parakeet_key_core_is_the_whole_key() -> None:
    # asr_key_core exists to drop the cond hatch, which parakeet has no equivalent of — so nothing
    # may be dropped, or a repair would accept a window from the other engine.
    key = asr_key(Config(asr_engine="parakeet"))
    assert asr_key_core(key) == key


def test_repair_style_cond_argument_is_accepted_and_ignored() -> None:
    # repair.py passes cond="mixed" positionally without knowing which engine wrote the file.
    key = asr_key(Config(asr_engine="parakeet"))
    assert asr_key(Config(asr_engine="parakeet"), cond="mixed") == key


# --- 4. the stage ---------------------------------------------------------------------

class _FakeWorker:
    """Stands in for the .venv-parakeet subprocess: returns canned words, counts the calls."""

    def __init__(self, words, meta=None) -> None:
        self.words = words
        self.meta = meta or {"holes": [], "hole_words_recovered": 0, "vad_blocks": 1,
                             "vad_speech_sec": 12.0}
        self.calls = 0

    def transcribe(self, wav):
        self.calls += 1
        return self.words, self.meta


class _FakeSession:
    def __init__(self, worker) -> None:
        self._worker = worker

    def parakeet(self, cfg):
        return self._worker

    def whisper(self, cfg, model, *, role):        # must never be reached on this path
        raise AssertionError("the parakeet path must not load whisper")


def _ctx(tmp: Path, worker) -> Context:
    cfg = Config(asr_engine="parakeet")
    cfg.work_root = tmp
    work = WorkDir(root=tmp / "vid")
    work.root.mkdir(parents=True, exist_ok=True)
    ctx = Context(url=URL, cfg=cfg, work=work)
    ctx.session = _FakeSession(worker)
    return ctx


def test_the_stage_writes_both_artifacts_and_never_touches_whisper() -> None:
    # Sentences long enough to clear MIN_SENT_CHARS — the resegmenter merges ultra-short ones into
    # a neighbour, so a two-word fixture would test _merge_short instead of this path.
    first = "The first sentence is long enough to stand alone."
    second = "And the second one also clears the merge threshold."
    words = ([{"text": t, "start": 0.0 + i * 0.4, "end": 0.3 + i * 0.4, "seg_end": False}
              for i, t in enumerate(first.split())]
             + [{"text": t, "start": 30.0 + i * 0.4, "end": 30.3 + i * 0.4, "seg_end": False}
                for i, t in enumerate(second.split())])
    with tempfile.TemporaryDirectory() as d:
        ctx = _ctx(Path(d), _FakeWorker(words))
        TranscribeStage().run(ctx)
        assert json.loads(ctx.work.words.read_text(encoding="utf-8")) == words
        sents = json.loads(ctx.work.sentences.read_text(encoding="utf-8"))
        assert [s["text"] for s in sents] == [first, second], sents
        assert [s["id"] for s in sents] == [0, 1]


def test_an_empty_transcript_is_written_not_raised() -> None:
    # The VAD gate returning nothing is the CORRECT answer for a silent video, and the pipeline
    # already treats an empty transcript as "ships without a dub" (DECISIONS 2026-08-06).
    with tempfile.TemporaryDirectory() as d:
        ctx = _ctx(Path(d), _FakeWorker([], {"holes": [], "hole_words_recovered": 0,
                                             "vad_blocks": 0, "vad_speech_sec": 0.0}))
        TranscribeStage().run(ctx)
        assert json.loads(ctx.work.sentences.read_text(encoding="utf-8")) == []
        assert json.loads(ctx.work.words.read_text(encoding="utf-8")) == []


def test_the_stage_stamps_the_parakeet_key_and_the_hole_count() -> None:
    meta = {"holes": [[10.0, 20.0], [30.0, 41.0]], "hole_words_recovered": 42,
            "vad_blocks": 2, "vad_speech_sec": 100.0}
    words = [{"text": "One.", "start": 0.0, "end": 0.4, "seg_end": True}]
    with tempfile.TemporaryDirectory() as d:
        ctx = _ctx(Path(d), _FakeWorker(words, meta))
        TranscribeStage().run(ctx)
        detail = json.loads((ctx.work.root / "timings.json").read_text(
            encoding="utf-8"))["detail"]["transcribe"]
        assert detail["asr_key"] == "parakeet-tdt-0.6b-v3|vad=True", detail
        assert detail["asr_repair_windows"] == 2, detail
        assert detail["hole_words_recovered"] == 42, detail


def test_the_stage_stamps_where_the_unrecovered_speech_is() -> None:
    """The worker knows the spans and its meta dies with the process — this stamp is the only
    record. Without it the report can say a video needs an ear but not where to put it, and the
    spans cannot be rebuilt later: they are defined against VAD segments that never hit the disk.
    """
    meta = {"holes": [[10.0, 20.0], [30.0, 41.0]], "hole_words_recovered": 42,
            "holes_unrecovered": [[30.0, 41.0]], "hole_sec_unrecovered": 11.0,
            "vad_blocks": 2, "vad_speech_sec": 100.0}
    words = [{"text": "One.", "start": 0.0, "end": 0.4, "seg_end": True}]
    with tempfile.TemporaryDirectory() as d:
        ctx = _ctx(Path(d), _FakeWorker(words, meta))
        TranscribeStage().run(ctx)
        detail = json.loads((ctx.work.root / "timings.json").read_text(
            encoding="utf-8"))["detail"]["transcribe"]
        assert detail["hole_spans_unrecovered"] == [[30.0, 41.0]], detail
        # The count stays beside them: it is what needs_triage reads, and a run predating the
        # spans still has to be tellable from one that was checked and came back clean.
        assert detail["holes_unrecovered"] == 1, detail


def test_a_new_decode_retires_the_transcript_view_of_the_old_one() -> None:
    # The view is a speaker cut of the PREVIOUS decode's words. Left behind, it kept diarize "done"
    # on the next transcript pass, and transcript.md rendered the old decode's text over this one.
    words = [{"text": "One.", "start": 0.0, "end": 0.4, "seg_end": True}]
    with tempfile.TemporaryDirectory() as d:
        ctx = _ctx(Path(d), _FakeWorker(words))
        ctx.work.translation.write_text("[]", encoding="utf-8")
        ctx.work.transcript_view.write_text("[]", encoding="utf-8")
        assert DiarizeStage(keep_dub=True).done(ctx)          # a transcript pass's resting state
        TranscribeStage().run(ctx)
        assert not ctx.work.transcript_view.exists()
        assert not DiarizeStage(keep_dub=True).done(ctx)


def test_the_stage_collapses_a_repetition_loop() -> None:
    # _dehallucinate is NOT whisper-only: Parakeet produced "That's the seven three" fifteen times
    # over a silent file (2026-08-06). Same defect shape, different engine.
    words = [{"text": "seven", "start": float(i), "end": float(i) + 0.5, "seg_end": False}
             for i in range(6)]
    with tempfile.TemporaryDirectory() as d:
        ctx = _ctx(Path(d), _FakeWorker(words))
        TranscribeStage().run(ctx)
        kept = json.loads(ctx.work.words.read_text(encoding="utf-8"))
        assert len(kept) == 1, kept


# --- 5. where the worker's time went --------------------------------------------------

def _detail(ctx: Context) -> dict:
    return json.loads((ctx.work.root / "timings.json").read_text(
        encoding="utf-8"))["detail"]["transcribe"]


def test_the_stage_records_the_worker_phases_and_its_word_count() -> None:
    # Six words of a repetition loop: the worker returned six, _dehallucinate keeps one. The
    # decoder's own count is the six — words.json and run.json carry the one.
    meta = {"holes": [[10.0, 20.0]], "hole_words_recovered": 0, "vad_blocks": 1,
            "vad_speech_sec": 12.0, "vad_sec": 0.75, "decode_sec": 4.25,
            "hole_reread_sec": 1.5}
    words = [{"text": "seven", "start": float(i), "end": float(i) + 0.5, "seg_end": False}
             for i in range(6)]
    with tempfile.TemporaryDirectory() as d:
        ctx = _ctx(Path(d), _FakeWorker(words, meta))
        TranscribeStage().run(ctx)
        detail = _detail(ctx)
        assert len(json.loads(ctx.work.words.read_text(encoding="utf-8"))) == 1
    assert detail["vad_sec"] == 0.75, detail
    assert detail["decode_sec"] == 4.25, detail
    assert detail["hole_reread_sec"] == 1.5, detail
    assert detail["worker_n_words"] == 6, detail


def test_a_video_without_speech_records_its_vad_time_and_zeros() -> None:
    meta = {"holes": [], "hole_words_recovered": 0, "vad_blocks": 0, "vad_speech_sec": 0.0,
            "vad_sec": 0.4, "decode_sec": 0.0, "hole_reread_sec": 0.0}
    with tempfile.TemporaryDirectory() as d:
        ctx = _ctx(Path(d), _FakeWorker([], meta))
        TranscribeStage().run(ctx)
        detail = _detail(ctx)
    assert (detail["vad_sec"], detail["decode_sec"], detail["hole_reread_sec"],
            detail["worker_n_words"]) == (0.4, 0.0, 0.0, 0), detail
    assert detail["model_load_sec"] == 0.0, detail     # the fake session starts nothing


def test_a_whisper_pass_nulls_the_parakeet_figures_an_earlier_pass_left() -> None:
    # timings.json is merged key by key: without the nulls a whisper transcript would carry the
    # load, phases and word count of the Parakeet worker that decoded the file before it.
    words = [{"text": "One.", "start": 0.0, "end": 0.4, "seg_end": True}]
    meta = {"holes": [], "hole_words_recovered": 0, "vad_blocks": 1, "vad_speech_sec": 1.0,
            "vad_sec": 0.1, "decode_sec": 0.2, "hole_reread_sec": 0.0}
    segment = SimpleNamespace(words=[SimpleNamespace(word="One.", start=0.0, end=0.4)])
    model = SimpleNamespace(transcribe=lambda *a, **kw: ([segment], None))
    with tempfile.TemporaryDirectory() as d:
        ctx = _ctx(Path(d), _FakeWorker(words, meta))
        TranscribeStage().run(ctx)
        assert _detail(ctx)["worker_n_words"] == 1
        ctx.cfg = Config(asr_engine="whisper")
        ctx.cfg.work_root = Path(d)
        ctx.cfg.transcribe_floor_run_max = 0.0             # the alignment guard is not under test
        ctx.session = Session()
        ctx.session.whisper = lambda c, m, *, role: model  # type: ignore[method-assign]
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            TranscribeStage().run(ctx)
        detail = _detail(ctx)
    for key in ("model_load_sec", "vad_sec", "decode_sec", "hole_reread_sec", "worker_n_words",
                "name_list", "name_list_triton"):
        assert key in detail and detail[key] is None, (key, detail)


class _Hypothesis:
    """A NeMo hypothesis as _to_words reads it: word and segment timestamps."""

    def __init__(self, words: list[tuple[str, float, float]]) -> None:
        self.timestamp = {"word": [{"word": t, "start": s, "end": e} for t, s, e in words],
                          "segment": []}


class _FakeModel:
    def __init__(self, words: list[tuple[str, float, float]]) -> None:
        self.words = words

    def transcribe(self, clips, **kw):
        return [_Hypothesis(self.words)]


def _transcribe_one(blocks, segments, words, model=None, **kw) -> tuple[list[dict], dict]:
    import numpy as np

    saved = pw._read_wav, pw.speech_blocks
    pw._read_wav = lambda path: (np.zeros(16000 * 60, dtype="float32"), 60.0)
    pw.speech_blocks = lambda audio, want_segments=False: (blocks, segments)
    try:
        return pw.transcribe_one(model or _FakeModel(words), Path("source.wav"), **kw)
    finally:
        pw._read_wav, pw.speech_blocks = saved


def test_the_worker_reports_its_three_phases() -> None:
    # One segment 0-60 s with words only at the start: a hole, so the second read runs too.
    words, meta = _transcribe_one([(0.0, 60.0)], [(0.0, 60.0)], [("Hello.", 0.0, 0.5)])
    for key in ("vad_sec", "decode_sec", "hole_reread_sec"):
        assert isinstance(meta[key], float) and meta[key] >= 0.0, (key, meta)
    assert meta["holes"], meta                              # the second read did run
    # wall_sec keeps its meaning: the decode and the second read, the VAD outside it
    assert abs(meta["decode_sec"] + meta["hole_reread_sec"] - meta["wall_sec"]) < 0.02, meta


def test_the_worker_without_speech_reports_vad_time_and_zeros() -> None:
    words, meta = _transcribe_one([], [], [])
    assert words == []
    assert isinstance(meta["vad_sec"], float) and meta["vad_sec"] >= 0.0, meta
    assert (meta["decode_sec"], meta["hole_reread_sec"]) == (0.0, 0.0), meta


# --- 6. the name list (parakeet_name_list) ---------------------------------------------

class _FakeNemo:
    """A NeMo model as _set_names drives it: a decoding config, change_decoding_strategy, and the
    live decoder's fusion models. Records the list every transcribe call decoded with."""

    def __init__(self, words) -> None:
        from omegaconf import OmegaConf

        self.words = words
        self.cfg = SimpleNamespace(decoding=OmegaConf.create(
            {"strategy": "greedy_batch", "greedy": {"max_symbols": 10}}))
        self.decoding = SimpleNamespace(decoding=SimpleNamespace(
            decoding_computer=SimpleNamespace(fusion_models=[])))
        self.changes: list = []
        self.seen: list = []

    def change_decoding_strategy(self, cfg, verbose=True) -> None:
        self.changes.append(cfg)
        self.cfg.decoding = cfg
        tree = cfg.greedy.get("boosting_tree")
        self.decoding.decoding.decoding_computer.fusion_models = (
            [SimpleNamespace(use_triton=tree["use_triton"])] if tree else [])

    def transcribe(self, clips, **kw):
        tree = self.cfg.decoding.greedy.get("boosting_tree")
        alpha = self.cfg.decoding.greedy.get("boosting_tree_alpha")
        self.seen.append((list(tree["key_phrases_list"]), alpha) if tree else None)
        return [_Hypothesis(self.words)]


def test_the_name_list_is_off_by_default_and_leaves_the_key_as_it_was() -> None:
    cfg = Config(asr_engine="parakeet")
    assert cfg.parakeet_name_list is False and cfg.parakeet_name_alpha == 2.0
    assert asr_key(cfg) == "parakeet-tdt-0.6b-v3|vad=True", asr_key(cfg)


def test_the_name_list_moves_the_key_with_its_weight() -> None:
    # It changes source text, so a transcript decoded with it must not read as one decoded without.
    on = asr_key(Config(asr_engine="parakeet", parakeet_name_list=True))
    assert on == "parakeet-tdt-0.6b-v3|vad=True|names=a2.0", on
    assert asr_key(Config(asr_engine="parakeet", parakeet_name_list=True,
                          parakeet_name_alpha=1.0)) != on
    # whisper gets no list, so the knob does not move its key
    assert (asr_key(Config(asr_engine="whisper", parakeet_name_list=True))
            == asr_key(Config(asr_engine="whisper")))


def test_without_a_list_the_worker_never_touches_the_decoding_config() -> None:
    # Off is the decoder as it was before the knob: not even a re-application of the same config.
    model = _FakeNemo([("Hello.", 0.0, 0.5)])
    words, meta = _transcribe_one([(0.0, 60.0)], [(0.0, 60.0)], [], model=model)
    assert model.changes == [] and model.seen and set(model.seen) == {None}, model.seen
    assert meta["name_list"] is False and meta["name_list_triton"] is None, meta


def test_the_hole_reread_decodes_with_the_same_list() -> None:
    # Words only at the start of a 60 s segment: a hole, so the second read runs after the window.
    model = _FakeNemo([("Hello.", 0.0, 0.5)])
    phrases = ["Claude", "Claude Code", "Anthropic", "Designing"]
    words, meta = _transcribe_one([(0.0, 60.0)], [(0.0, 60.0)], [], model=model,
                                  phrases=phrases, alpha=2.0)
    assert meta["holes"], meta                                  # the second read did run
    assert len(model.seen) >= 2, model.seen
    assert model.seen == [(phrases, 2.0)] * len(model.seen), model.seen
    assert len(model.changes) == 1, model.changes               # set once, before the first window
    assert meta["name_list"] is True, meta
    # read off the live tree, which carries what _set_names asked for
    assert meta["name_list_triton"] is pw._triton_available(), meta


def test_the_list_is_built_on_the_stock_config_and_taken_off_again() -> None:
    model = _FakeNemo([("Hello.", 0.0, 0.5)])
    _transcribe_one([(0.0, 1.0)], [(0.0, 1.0)], [], model=model, phrases=["A1", "B2"], alpha=2.0)
    _transcribe_one([(0.0, 1.0)], [(0.0, 1.0)], [], model=model, phrases=["C3"], alpha=1.0)
    # the second list replaces the first, it is not added to it
    assert model.seen[-1] == (["C3"], 1.0), model.seen
    _transcribe_one([(0.0, 1.0)], [(0.0, 1.0)], [], model=model, phrases=["C3"], alpha=1.0)
    assert len(model.changes) == 2, model.changes               # the same list is not re-applied
    words, meta = _transcribe_one([(0.0, 1.0)], [(0.0, 1.0)], [], model=model)
    assert model.seen[-1] is None and "boosting_tree" not in model.cfg.decoding.greedy, model.seen
    assert meta["name_list"] is False, meta


def test_a_triton_that_cannot_run_a_kernel_is_not_used() -> None:
    # Installed is not working: a build for another torch or CUDA imports and then fails on the
    # first kernel, and use_triton=True is NeMo's forced mode, which would fail every video.
    calls: list[int] = []

    def broken() -> bool:
        calls.append(1)
        raise RuntimeError("PTX was compiled with an unsupported toolchain")

    saved = pw._triton_selftest, pw._triton_ok
    pw._triton_selftest, pw._triton_ok = broken, None
    try:
        with contextlib.redirect_stderr(io.StringIO()) as err:
            assert pw._triton_available() is False
            assert pw._triton_available() is False
        assert calls == [1], calls                                  # tried once per process
        assert "cannot run a kernel" in err.getvalue(), err.getvalue()
    finally:
        pw._triton_selftest, pw._triton_ok = saved


class _FailingNemo(_FakeNemo):
    """Fails the first change that carries a list after it has half-applied it."""

    def __init__(self, words) -> None:
        super().__init__(words)
        self.fail_next_list = True

    def change_decoding_strategy(self, cfg, verbose=True) -> None:
        super().change_decoding_strategy(cfg, verbose)
        if self.fail_next_list and cfg.greedy.get("boosting_tree"):
            self.fail_next_list = False
            raise RuntimeError("boosting tree build failed")


def test_a_failed_change_is_not_taken_for_the_old_state() -> None:
    # A list change that fails half way leaves the tree in the decoder; the next video without a
    # list must take it out again, not decode on it and report no list.
    model = _FailingNemo([("Hello.", 0.0, 0.5)])
    try:
        _transcribe_one([(0.0, 1.0)], [(0.0, 1.0)], [], model=model, phrases=["A1"], alpha=2.0)
    except RuntimeError:
        pass
    else:
        raise AssertionError("the fake's failure did not surface")
    words, meta = _transcribe_one([(0.0, 1.0)], [(0.0, 1.0)], [], model=model)
    assert len(model.changes) == 2, model.changes               # the stock config went back on
    assert model.seen[-1] is None and meta["name_list"] is False, (model.seen, meta)


def _names_file(d: Path) -> Path:
    p = d / "names.txt"
    p.write_text("# fixed names\nClaude\n\nClaude Code\nAnthropic\n", encoding="utf-8")
    return p


def test_the_list_is_the_file_then_the_title_and_channel_words() -> None:
    from overdub.parakeet import name_list

    with tempfile.TemporaryDirectory() as d:
        f = _names_file(Path(d))
        got = name_list({"title": "Designing Claude Code", "channel": "Anthropic"}, f)
        # "Code" stays a phrase of its own, as in the probe: only a whole phrase is deduplicated
        assert got == ["Claude", "Claude Code", "Anthropic", "Designing", "Code"], got
        got = name_list({"title": "Lesson 3: Effective Deep Dive with the Fluency Framework",
                         "channel": "Anthropic Courses"}, f)
        assert got == ["Claude", "Claude Code", "Anthropic", "Lesson", "Effective", "Deep",
                       "Dive", "Fluency", "Framework", "Courses"], got
        # no sidecar (--transcribe-file): the file's names alone
        assert name_list(None, f) == ["Claude", "Claude Code", "Anthropic"]


def test_the_tracked_names_file_starts_with_the_probes_list() -> None:
    from overdub.parakeet import name_list

    assert name_list(None)[:3] == ["Claude", "Claude Code", "Anthropic"], name_list(None)


class _RecordingWorker(_FakeWorker):
    def __init__(self, words, meta=None) -> None:
        super().__init__(words, meta)
        self.kwargs: list[dict] = []

    def transcribe(self, wav, **kw):
        self.kwargs.append(kw)
        return super().transcribe(wav)


def test_the_stage_sends_the_list_only_when_the_knob_is_on() -> None:
    words = [{"text": "One.", "start": 0.0, "end": 0.4, "seg_end": True}]
    with tempfile.TemporaryDirectory() as d:
        off = _RecordingWorker(words)
        ctx = _ctx(Path(d), off)
        ctx.work.info_json.write_text(json.dumps({"title": "Designing Claude Code",
                                                  "channel": "Anthropic"}), encoding="utf-8")
        TranscribeStage().run(ctx)
        assert off.kwargs == [{}], off.kwargs
        assert _detail(ctx)["name_list"] is False, _detail(ctx)

        on = _RecordingWorker(words, {"holes": [], "hole_words_recovered": 0, "vad_blocks": 1,
                                      "vad_speech_sec": 1.0, "name_list": True,
                                      "name_list_triton": False})
        ctx.session = _FakeSession(on)
        ctx.cfg.parakeet_name_list = True
        TranscribeStage().run(ctx)
        assert on.kwargs == [{"phrases": ["Claude", "Claude Code", "Anthropic", "Designing",
                                          "Code"], "alpha": 2.0}], on.kwargs
        detail = _detail(ctx)
    assert detail["name_list"] is True and detail["name_list_triton"] is False, detail
    assert detail["asr_key"] == "parakeet-tdt-0.6b-v3|vad=True|names=a2.0", detail


def test_transcribe_file_sends_the_files_names_alone() -> None:
    from overdub import transcribefile

    worker = _RecordingWorker([{"text": "One.", "start": 0.0, "end": 0.4, "seg_end": True}])
    cfg = Config(asr_engine="parakeet", parakeet_name_list=True, parakeet_name_alpha=1.0)
    transcribefile._decode(Path("x.wav"), cfg, _FakeSession(worker))
    assert worker.kwargs == [{"phrases": ["Claude", "Claude Code", "Anthropic"], "alpha": 1.0}]
    worker.kwargs.clear()
    transcribefile._decode(Path("x.wav"), Config(asr_engine="parakeet"), _FakeSession(worker))
    assert worker.kwargs == [{}], worker.kwargs


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print(f"ok  {name}")
    print("all parakeet tests passed")
