"""Unit tests for scripts/build_clean.py — the route-E chunk planner and transcript assembler.

Run: .venv-asr/Scripts/python.exe tests/test_build_clean.py   (or via pytest)
Filesystem only. Guards the two contracts this route rests on: the chunk cut covers every id
exactly once (so a plan and its join can never disagree), and a chunk draft that is short, foreign
or duplicated fails LOUD instead of shipping a transcript quietly missing a paragraph.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import tempfile
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_ROOT))
sys.path.insert(0, str(_ROOT / "scripts"))

import build_clean  # noqa: E402
from overdub.workdir import WorkDir  # noqa: E402


def _sent(i, text="A sentence of ordinary length.", start=None, end=None):
    return {"id": i, "text": text, "start": i * 2.0 if start is None else start,
            "end": i * 2.0 + 1.5 if end is None else end}


def _join(sentences: list[dict], drafts: dict[str, list[dict]], chunks=None):
    """Write sentences + chunk drafts into a tmp workdir, run join(), return (records, stats)."""
    with tempfile.TemporaryDirectory() as d:
        work = WorkDir(root=Path(d))
        work.sentences.write_text(json.dumps(sentences, ensure_ascii=False), encoding="utf-8")
        work.clean_dir.mkdir(parents=True, exist_ok=True)
        for name, rows in drafts.items():
            (work.clean_dir / name).write_text(json.dumps(rows, ensure_ascii=False),
                                               encoding="utf-8")
        return build_clean.join(work, chunks or build_clean.plan_chunks(sentences))


def _exits(sentences, drafts, chunks=None) -> bool:
    try:
        _join(sentences, drafts, chunks)
        return False
    except SystemExit:
        return True


# --- chunk planner ------------------------------------------------------------
# The cut is re-derived at join time from the same function, so a planner that loses or repeats an
# id does not produce a bad plan — it produces a build that cannot be completed at all.
def test_plan_covers_every_id_exactly_once() -> None:
    sents = [_sent(i) for i in range(250)]
    chunks = build_clean.plan_chunks(sents, target=80)
    covered = [i for c in chunks for i in range(c["from"], c["to"] + 1)]
    assert covered == list(range(250))


def test_plan_ranges_are_contiguous_and_ordered() -> None:
    chunks = build_clean.plan_chunks([_sent(i) for i in range(500)], target=60)
    assert chunks[0]["from"] == 0 and chunks[-1]["to"] == 499
    for a, b in zip(chunks, chunks[1:]):
        assert b["from"] == a["to"] + 1


def test_plan_empty_transcript_is_no_chunks() -> None:
    assert build_clean.plan_chunks([], target=80) == []


def test_plan_short_transcript_is_one_chunk() -> None:
    assert build_clean.plan_chunks([_sent(i) for i in range(12)], 80) == [{"from": 0, "to": 11}]


def test_plan_breaks_on_the_longest_pause() -> None:
    # A 4 s silence after id 17, inside the slide window around a target of 20 (which is +-3
    # sentences). The cut must land there rather than on the arithmetic boundary at 19: a chunk
    # edge inside running speech hands the next agent an opening it cannot parse.
    sents = [_sent(i, start=i * 2.0, end=i * 2.0 + 1.5) for i in range(40)]
    for i in range(18, 40):
        sents[i]["start"] += 4.0
        sents[i]["end"] += 4.0
    chunks = build_clean.plan_chunks(sents, target=20)
    assert chunks[0]["to"] == 17


def test_plan_absorbs_a_stub_tail() -> None:
    # 84 sentences at target 80 would leave a 4-sentence chunk — a full spawn to clean one
    # paragraph. It is merged into its predecessor instead.
    chunks = build_clean.plan_chunks([_sent(i) for i in range(84)], target=80)
    assert len(chunks) == 1 and chunks[0] == {"from": 0, "to": 83}


def test_plan_survives_missing_timestamps() -> None:
    # A gap that cannot be computed is 0.0, never an exception: the planner must not be the thing
    # that fails on a transcript the rest of the pipeline accepts.
    sents = [{"id": i, "text": "x"} for i in range(40)]
    covered = [i for c in build_clean.plan_chunks(sents, 10) for i in range(c["from"], c["to"] + 1)]
    assert covered == list(range(40))


# --- join: what must be fatal -------------------------------------------------
def test_join_happy_path() -> None:
    sents = [_sent(0, "So, um, we tested it."), _sent(1, "It failed twice.")]
    recs, stats = _join(sents, {"0-1.json": [{"id": 0, "text": "We tested it."},
                                             {"id": 1, "text": "It failed twice."}]})
    assert [r["id"] for r in recs] == [0, 1]
    assert recs[0]["text"] == "We tested it."
    assert recs[0]["src"] == "So, um, we tested it."      # the pair stays on disk, auditable
    assert recs[0]["start"] == 0.0 and recs[0]["end"] == 1.5
    assert stats["n_empty"] == 0


def test_join_missing_id_is_fatal() -> None:
    # THE defect this route cannot ship: a line that silently vanished. An emptied line must be
    # spelled "" — see the next test — so an absent id is never ambiguous.
    assert _exits([_sent(0), _sent(1)], {"0-1.json": [{"id": 0, "text": "Kept."}]})


def test_join_empty_string_is_legal_and_counted() -> None:
    recs, stats = _join([_sent(0, "So. Yeah."), _sent(1, "Real content here.")],
                        {"0-1.json": [{"id": 0, "text": ""},
                                      {"id": 1, "text": "Real content here."}]})
    assert recs[0]["text"] == "" and stats["n_empty"] == 1
    assert len(recs) == 2                                  # the id survives in the document


def test_join_foreign_id_is_fatal() -> None:
    # Two agents writing one line: the id belongs to the next chunk's owner.
    assert _exits([_sent(0), _sent(1), _sent(2)],
                  {"0-1.json": [{"id": 0, "text": "a"}, {"id": 1, "text": "b"},
                                {"id": 2, "text": "c"}], "2-2.json": [{"id": 2, "text": "c"}]},
                  chunks=[{"from": 0, "to": 1}, {"from": 2, "to": 2}])


def test_join_duplicate_id_is_fatal() -> None:
    assert _exits([_sent(0), _sent(1)],
                  {"0-1.json": [{"id": 0, "text": "a"}, {"id": 0, "text": "b"},
                                {"id": 1, "text": "c"}]})


def test_join_null_text_is_fatal_never_laundered() -> None:
    # str() coercion would put the literal "None" into the transcript, and it reads as a word.
    assert _exits([_sent(0)], {"0-0.json": [{"id": 0, "text": None}]})


def test_join_missing_chunk_file_is_fatal() -> None:
    assert _exits([_sent(i) for i in range(4)], {})


def test_join_unparseable_chunk_is_fatal() -> None:
    with tempfile.TemporaryDirectory() as d:
        work = WorkDir(root=Path(d))
        work.sentences.write_text(json.dumps([_sent(0)]), encoding="utf-8")
        work.clean_dir.mkdir(parents=True, exist_ok=True)
        (work.clean_dir / "0-0.json").write_text("{not json", encoding="utf-8")
        try:
            build_clean.join(work, [{"from": 0, "to": 0}])
            raise AssertionError("expected SystemExit")
        except SystemExit:
            pass


def test_join_object_instead_of_list_is_fatal() -> None:
    # A plausible wrong shape: an OBJECT where this route's draft is a per-chunk LIST.
    assert _exits([_sent(0)], {"0-0.json": {"id": 0, "text": "a"}})


def test_join_id_in_no_chunk_is_fatal() -> None:
    # A stale plan against a repaired transcript: --repair-asr renumbered every id.
    assert _exits([_sent(i) for i in range(3)],
                  {"0-0.json": [{"id": 0, "text": "a"}]},
                  chunks=[{"from": 0, "to": 0}])


# --- join: the quality signals, none of them fatal ----------------------------
def test_ratio_measured_per_chunk_and_per_document() -> None:
    sents = [_sent(0, "x" * 100), _sent(1, "y" * 100)]
    _, stats = _join(sents, {"0-1.json": [{"id": 0, "text": "x" * 20},
                                          {"id": 1, "text": "y" * 20}]})
    assert stats["ratio"] < build_clean._RATIO_WARN_DOC
    assert stats["chunks"][0]["ratio"] < build_clean._RATIO_WARN_CHUNK
    build_clean.report(stats)                              # advisory only: must not raise


def test_dropped_number_is_reported() -> None:
    _, stats = _join([_sent(0, "It took 40 minutes and cost 12 dollars.")],
                     {"0-0.json": [{"id": 0, "text": "It took 40 minutes."}]})
    assert stats["missing_numbers"] == ["12"]


def test_dropped_entity_is_reported() -> None:
    _, stats = _join([_sent(0, "We compared Postgres against Redis today.")],
                     {"0-0.json": [{"id": 0, "text": "We compared Postgres today."}]})
    assert stats["missing_entities"] == ["Redis"]


def test_entity_detector_is_latin_only_by_design() -> None:
    # Not an oversight, a measurement (2026-08-14, OAu3jkX8dK4): on Russian technical speech the
    # Latin pattern found 155 unique real terms because the speaker says them in English, while a
    # Cyrillic extension added 23, half of them ASR debris. A dropped Cyrillic name is invisible
    # here on purpose — this test exists so nobody "fixes" that without re-measuring first.
    _, stats = _join([_sent(0, "Мы сравнили Постгрес и Редис сегодня.")],
                     {"0-0.json": [{"id": 0, "text": "Мы сравнили Постгрес сегодня."}]})
    assert stats["missing_entities"] == []


def test_sentence_initial_capital_is_not_an_entity() -> None:
    # Every sentence starts with a capital, so counting those would drown the real names.
    _, stats = _join([_sent(0, "Testing is useful."), _sent(1, "Really it is.")],
                     {"0-1.json": [{"id": 0, "text": "Testing is useful."},
                                   {"id": 1, "text": "Indeed it is."}]})
    assert stats["missing_entities"] == []


# --- language: detection, override, and the translation detector --------------
# Route E cleans English or Russian (2026-08-14). The language decides which filler list the
# sub-agents are given, so getting it wrong is not cosmetic: the cleaner would delete against the
# wrong vocabulary and nothing in the artifact would say so.
_RU = "Ну вот, мы это дважды протестировали, и оба раза упало."
_EN = "So we tested it twice and it failed twice."


def test_detect_lang_reads_each_language() -> None:
    assert build_clean.detect_lang([_sent(0, _RU)]) == "ru"
    assert build_clean.detect_lang([_sent(0, _EN)]) == "en"


def test_detect_lang_keeps_russian_technical_speech_russian() -> None:
    # THE case that sites the threshold: a Russian developer says the terms in English, so the
    # transcript carries real Latin text. The MIX here is what matters, and it is taken from the
    # measurement rather than invented — OAu3jkX8dK4 came out at 4.0% Latin among its alpha
    # characters over 1832 sentences. Individual sentences run far more Latin than that; the
    # detector reads the whole transcript, which is why this test is a transcript and not two
    # term-dense lines. A detector that called this "mixed" would refuse the very videos the route
    # was extended for.
    sents = [_sent(0, "Мы включили GPU Instancing и посмотрели на Addressables в Profiler."),
             _sent(1, "Дальше JSON парсится через Newtonsoft и уходит в ECS.")]
    sents += [_sent(i, "Дальше мы смотрим на то, сколько времени занимает отрисовка кадра "
                       "и почему она вообще столько занимает.") for i in range(2, 12)]
    assert build_clean.detect_lang(sents) == "ru"


def test_detect_lang_refuses_rather_than_guesses() -> None:
    # Half and half is not a language, and an empty or digits-only transcript has nothing to judge.
    assert build_clean.detect_lang([_sent(0, "Мы протестировали"), _sent(1, "we tested it")]) is None
    assert build_clean.detect_lang([_sent(0, "42 300 1000")]) is None
    assert build_clean.detect_lang([]) is None


def test_script_drift_flags_a_translation_and_ignores_cleaning() -> None:
    # A translated chunk passes every other check in this file — complete, correctly numbered, about
    # the right length — so this is the only detector that can see it.
    assert build_clean._script_drift(_RU, "So we tested it twice and it failed twice.") is True
    assert build_clean._script_drift(_RU, "Мы это дважды протестировали, и оба раза упало.") is False
    # Symmetric: a Russian session translating an English transcript is the same defect mirrored.
    assert build_clean._script_drift(_EN, "Мы протестировали это дважды.") is True


def test_join_reports_drift_per_chunk() -> None:
    _, stats = _join([_sent(0, _RU)], {"0-0.json": [{"id": 0, "text": "We tested it twice."}]})
    assert stats["chunks"][0]["drift"] is True
    build_clean.report(stats)                              # advisory, like every other signal here


# --- report(): each threshold, on it and past it -------------------------------
# Sited 2026-12-13 on 18 healthy videos (185 chunks); a value ON a threshold is healthy, the next
# step past it warns. Pinned through the printed output, because the output is the whole contract.
def _report(**over) -> str:
    stats = {"chunks": [{"name": "0-79.json", "ratio": 0.95, "drift": False}],
             "ratio": 0.95, "n_empty": 0, "n_sentences": 100,
             "missing_numbers": [], "missing_entities": []}
    stats.update(over)
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        build_clean.report(stats)
    return buf.getvalue()


def test_threshold_values() -> None:
    assert build_clean._RATIO_WARN_CHUNK == 0.75
    assert build_clean._RATIO_WARN_DOC == 0.80
    assert build_clean._EMPTY_WARN == 0.15


def test_healthy_run_prints_nothing() -> None:
    assert _report() == ""


def test_chunk_ratio_threshold_both_sides() -> None:
    on = _report(chunks=[{"name": "0-79.json", "ratio": 0.75, "drift": False}])
    past = _report(chunks=[{"name": "0-79.json", "ratio": 0.749, "drift": False}])
    assert on == ""
    assert "[warn] chunk 0-79.json kept" in past


def test_document_ratio_threshold_both_sides() -> None:
    assert _report(ratio=0.80) == ""
    assert "[warn] the document kept" in _report(ratio=0.799)


def test_emptied_share_threshold_both_sides() -> None:
    assert _report(n_empty=15, n_sentences=100) == ""
    assert "[warn] 16/100 lines" in _report(n_empty=16, n_sentences=100)


def test_missing_entities_are_a_reference_block_not_a_warning() -> None:
    # Recount 2026-12-13: 99 such terms over 18 videos, nearly all corrected spellings and no
    # confirmed loss. A [warn] that is always wrong trains the operator to skip every [warn].
    terms = ["Chroniker", "Plerex", "Friedman", "Kotan", "Jacoby", "Lazenby", "Keane"]
    out = _report(missing_entities=terms)
    assert "[warn]" not in out
    assert "source terms absent from the output (7" in out
    assert "Jacoby" in out and "Lazenby" not in out        # no more than _EXAMPLES of them
    assert out.rstrip().endswith("...")


# --- --stats ------------------------------------------------------------------
def _joined(d: str, texts: list[str], src: str = "x" * 100, chunk_files=()) -> Path:
    """A workdir as the join leaves it: clean.json, plus the named chunk files in clean/."""
    work = WorkDir(root=Path(d))
    recs = [{"id": i, "start": i * 2.0, "end": i * 2.0 + 1.5, "src": src, "text": t}
            for i, t in enumerate(texts)]
    work.clean_doc.write_text(json.dumps({"video_id": "vid", "sentences": recs}), encoding="utf-8")
    if chunk_files:
        work.clean_dir.mkdir(parents=True, exist_ok=True)
        for name in chunk_files:
            (work.clean_dir / name).write_text("[]", encoding="utf-8")
    return work.root


def test_stats_reads_the_cut_from_the_chunk_files() -> None:
    # 0-4 keeps 454/504 = 0.90, 5-9 keeps 404/504 = 0.80; the document keeps 859/1009 = 0.85.
    with tempfile.TemporaryDirectory() as d:
        root = _joined(d, ["x" * 90] * 5 + ["x" * 80] * 5, chunk_files=("0-4.json", "5-9.json"))
        code, out = _plan(root, ["--stats"])
    assert code == 0
    assert "2 chunks (2 chunk files in clean/)" in out
    assert "min 0.80  p10 0.80  median 0.85  max 0.90" in out
    assert "lowest       5-9 0.80, 0-4 0.90" in out
    assert "emptied      0/10 (0.00)" in out
    assert "document     0.85" in out


def test_stats_recuts_without_chunk_files_and_says_so() -> None:
    # One chunk at the default size; 3 x 100 + 3 separators over 4 x 100 + 3 = 0.75.
    with tempfile.TemporaryDirectory() as d:
        root = _joined(d, ["x" * 100] * 3 + [""])
        code, out = _plan(root, ["--stats"])
    assert code == 0
    assert f"1 chunks (re-cut by plan_chunks at {build_clean.DEFAULT_CHUNK} sentences: " \
           f"no chunk files in clean/)" in out
    assert "emptied      1/4 (0.25)" in out
    assert "document     0.75" in out


def test_stats_recuts_when_the_chunk_files_do_not_tile() -> None:
    # A stale file from another cut must not be measured as if it were this one.
    with tempfile.TemporaryDirectory() as d:
        root = _joined(d, ["x" * 90] * 10, chunk_files=("0-4.json", "3-9.json"))
        code, out = _plan(root, ["--stats"])
    assert code == 0 and "do not tile clean.json" in out


def test_stats_writes_nothing() -> None:
    with tempfile.TemporaryDirectory() as d:
        root = _joined(d, ["x" * 90] * 4)
        before = sorted(p.name for p in root.rglob("*"))
        _plan(root, ["--stats"])
        assert sorted(p.name for p in root.rglob("*")) == before


def test_stats_with_plan_is_refused() -> None:
    with tempfile.TemporaryDirectory() as d:
        root = _joined(d, ["x" * 90] * 4)
        code, out = _plan(root, ["--stats", "--plan"])
    assert code != 0 and out == ""


def test_stats_without_clean_json_fails() -> None:
    with tempfile.TemporaryDirectory() as d:
        try:
            build_clean.main([d, "--stats"])
            raise AssertionError("expected SystemExit")
        except SystemExit as e:
            assert e.code != 0 and str(e.code).startswith("[FAIL]")


def test_stats_with_unreadable_clean_json_fails() -> None:
    for body in ("{torn", json.dumps({"sentences": []}), json.dumps({"sentences": [{"id": 0}]})):
        with tempfile.TemporaryDirectory() as d:
            WorkDir(root=Path(d)).clean_doc.write_text(body, encoding="utf-8")
            code, _ = _plan(Path(d), ["--stats"])
            assert code == 1, body


def test_p10_is_nearest_rank() -> None:
    # ceil(0.1 * 30) = 3, the 3rd smallest; float arithmetic would ceil 3.0000000000000004 to 4.
    assert build_clean._nearest_rank([float(i) for i in range(30, 0, -1)], 10) == 3.0
    assert build_clean._nearest_rank([0.5, 0.9], 10) == 0.5
    assert build_clean._nearest_rank([0.7], 10) == 0.7


def _plan(workdir: Path, argv: list[str]) -> tuple[int, str]:
    """Run main() with stdout captured. redirect_stdout rather than pytest's capsys: this file must
    also run standalone (`python tests/test_build_clean.py`), where no fixture exists."""
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf):
            code = build_clean.main([str(workdir), *argv])
    except SystemExit as e:
        return (e.code if isinstance(e.code, int) else 1), buf.getvalue()
    return code, buf.getvalue()


def _workdir_with(sentences: list[dict], d: str) -> Path:
    work = WorkDir(root=Path(d))
    work.sentences.write_text(json.dumps(sentences, ensure_ascii=False), encoding="utf-8")
    return work.root


def test_plan_carries_the_detected_language() -> None:
    with tempfile.TemporaryDirectory() as d:
        root = _workdir_with([_sent(i, _RU) for i in range(5)], d)
        code, out = _plan(root, ["--plan"])
        assert code == 0 and json.loads(out)["lang"] == "ru"


def test_plan_refuses_an_undetectable_language() -> None:
    # Fatal HERE and only here: the plan is what drives the sub-agents, and a cleaner with no
    # language block falls back to its own idea of what a filler is.
    with tempfile.TemporaryDirectory() as d:
        root = _workdir_with([_sent(0, "Мы протестировали"), _sent(1, "we tested it")], d)
        code, _ = _plan(root, ["--plan"])
        assert code != 0


def test_lang_override_beats_detection() -> None:
    # The escape hatch the refusal above points at.
    with tempfile.TemporaryDirectory() as d:
        root = _workdir_with([_sent(0, "Мы протестировали"), _sent(1, "we tested it")], d)
        code, out = _plan(root, ["--plan", "--lang", "ru"])
        assert code == 0 and json.loads(out)["lang"] == "ru"


def test_language_does_not_move_the_chunk_cut() -> None:
    # Measured 2026-08-14: Russian sentences average 79 characters against an English median of 80,
    # so the 80-sentence chunk holds for both. If that ever stops being true it is the CHUNK that
    # changes, not the plan's shape — this pins the two languages to one cut.
    ru = build_clean.plan_chunks([_sent(i, _RU) for i in range(200)])
    en = build_clean.plan_chunks([_sent(i, _EN) for i in range(200)])
    assert ru == en


# --- the agents' range files ----------------------------------------------------
# --plan writes clean/<from>-<to>.src.json per chunk, and that file is ALL a cleaner reads. A range
# file that is stale, short of its own ids or missing its context hands an agent the wrong text,
# and nothing downstream can tell a line cleaned from the wrong source.
def _src_files(root: Path) -> dict[str, list[dict]]:
    return {p.name: json.loads(p.read_text(encoding="utf-8"))
            for p in sorted((root / "clean").glob("*.src.json"))}


def test_plan_writes_one_range_file_per_chunk() -> None:
    with tempfile.TemporaryDirectory() as d:
        root = _workdir_with([_sent(i) for i in range(30)], d)
        code, out = _plan(root, ["--plan", "--chunk", "10"])
        chunks = json.loads(out)["chunks"]
        files = _src_files(root)
        assert code == 0 and len(chunks) == 3
        assert sorted(files) == sorted(f"{c['from']}-{c['to']}.src.json" for c in chunks)
        ctx = build_clean._CONTEXT
        for i, c in enumerate(chunks):
            rows = files[f"{c['from']}-{c['to']}.src.json"]
            assert all(set(r) == {"id", "text", "own"} for r in rows)
            assert [r["id"] for r in rows if r["own"]] == list(range(c["from"], c["to"] + 1))
            before = [r["id"] for r in rows if not r["own"] and r["id"] < c["from"]]
            after = [r["id"] for r in rows if not r["own"] and r["id"] > c["to"]]
            # the first chunk has nothing before it, the last nothing after: cut by the edge
            assert before == ([] if i == 0 else list(range(c["from"] - ctx, c["from"])))
            assert after == ([] if i == len(chunks) - 1 else list(range(c["to"] + 1, c["to"] + 1 + ctx)))


def test_range_file_context_is_by_position_not_id() -> None:
    # ids that do not count from 0 or step by 1 still get their list neighbours as context
    sents = [_sent(i * 3 + 100) for i in range(20)]
    files = build_clean.chunk_inputs(sents, [{"from": 100, "to": 115}, {"from": 118, "to": 157}])
    second = files["118-157.src.json"]
    assert [r["id"] for r in second if not r["own"]] == [103, 106, 109, 112, 115]
    assert [r["id"] for r in second if r["own"]] == [s["id"] for s in sents[6:]]


def test_range_file_keeps_cyrillic_unescaped() -> None:
    with tempfile.TemporaryDirectory() as d:
        root = _workdir_with([_sent(i, _RU) for i in range(5)], d)
        _plan(root, ["--plan"])
        raw = (root / "clean" / "0-4.src.json").read_text(encoding="utf-8")
        assert "протестировали" in raw and "\\u" not in raw


def test_replan_rewrites_and_drops_another_cuts_range_files() -> None:
    with tempfile.TemporaryDirectory() as d:
        root = _workdir_with([_sent(i) for i in range(30)], d)
        _plan(root, ["--plan", "--chunk", "10"])
        old = set(_src_files(root))
        draft = root / "clean" / "0-9.json"                # an agent's result: never touched
        draft.write_text("[]", encoding="utf-8")

        _workdir_with([_sent(i, "Changed text.") for i in range(30)], d)
        _plan(root, ["--plan", "--chunk", "30"])
        files = _src_files(root)
        assert list(files) == ["0-29.src.json"] and not (old & set(files))
        assert all(r["text"] == "Changed text." for r in files["0-29.src.json"])
        assert draft.read_text(encoding="utf-8") == "[]"


def test_replan_after_a_transcript_change_rewrites_the_same_names() -> None:
    with tempfile.TemporaryDirectory() as d:
        root = _workdir_with([_sent(i) for i in range(12)], d)
        _plan(root, ["--plan"])
        _workdir_with([_sent(i, "Repaired.") for i in range(12)], d)
        _plan(root, ["--plan"])
        assert [r["text"] for r in _src_files(root)["0-11.src.json"]] == ["Repaired."] * 12


def test_language_refusal_writes_no_range_file() -> None:
    with tempfile.TemporaryDirectory() as d:
        root = _workdir_with([_sent(0, "Мы протестировали"), _sent(1, "we tested it")], d)
        code, _ = _plan(root, ["--plan"])
        assert code != 0 and not (root / "clean").exists()


def _age(path: Path, delta: float) -> None:
    """Move a file's mtime `delta` seconds off the transcript's: two writes in one test can share a
    timestamp, and the resume rule compares the two strictly."""
    t = (path.parent.parent / "sentences.json").stat().st_mtime + delta
    os.utime(path, (t, t))


def _recleaned_from_a_stale_range_file(d: str, draft_age: float) -> Path:
    """Plan an old transcript, decode it again with the same ids, then leave a draft cleaned from
    the OLD range file, `draft_age` seconds newer (positive) or older than the new transcript."""
    root = _workdir_with([_sent(i, f"Old line {i}.") for i in range(12)], d)
    _plan(root, ["--plan"])
    _workdir_with([_sent(i, f"New line {i}.") for i in range(12)], d)
    draft = root / "clean" / "0-11.json"
    draft.write_text(json.dumps([{"id": i, "text": f"Old line {i}."} for i in range(12)]),
                     encoding="utf-8")
    _age(draft, draft_age)
    return root


def test_replan_refuses_over_a_fresh_draft_cleaned_from_other_text() -> None:
    # The draft is newer than the transcript, so the resume filter keeps it; rewriting its range
    # file would make the join's text check pass a chunk cleaned from the old decode.
    with tempfile.TemporaryDirectory() as d:
        root = _recleaned_from_a_stale_range_file(d, +10)
        src = root / "clean" / "0-11.src.json"
        before = src.read_bytes()
        code, out = _plan(root, ["--plan"])
        assert code != 0 and out == "" and src.read_bytes() == before
        code, _ = _plan(root, ["--plan"])                  # still refused on a second try
        assert code != 0 and src.read_bytes() == before
        code, _ = _plan(root, [])                          # and the join refuses it too
        assert code != 0


def test_replan_refusal_writes_and_deletes_nothing() -> None:
    with tempfile.TemporaryDirectory() as d:
        root = _recleaned_from_a_stale_range_file(d, +10)
        other = root / "clean" / "90-99.src.json"          # another cut's file: kept on refusal
        other.write_text("[]", encoding="utf-8")
        code, _ = _plan(root, ["--plan"])
        assert code != 0 and other.exists()


def test_replan_rewrites_under_a_draft_older_than_the_transcript() -> None:
    # The ordinary path after a new decode: the resume filter re-cleans such a draft, so its range
    # file must carry the new text.
    with tempfile.TemporaryDirectory() as d:
        root = _recleaned_from_a_stale_range_file(d, -10)
        code, _ = _plan(root, ["--plan"])
        assert code == 0
        assert [r["text"] for r in _src_files(root)["0-11.src.json"]] == \
            [f"New line {i}." for i in range(12)]


def test_replan_over_a_fresh_draft_of_the_same_text_passes() -> None:
    with tempfile.TemporaryDirectory() as d:
        root = _workdir_with([_sent(i) for i in range(12)], d)
        _plan(root, ["--plan"])
        draft = root / "clean" / "0-11.json"
        draft.write_text("[]", encoding="utf-8")
        _age(draft, +10)
        code, _ = _plan(root, ["--plan"])
        assert code == 0


def test_replan_refuses_over_a_fresh_draft_whose_range_file_is_unreadable() -> None:
    # Nothing then says which text the draft was cleaned from.
    with tempfile.TemporaryDirectory() as d:
        root = _workdir_with([_sent(i) for i in range(12)], d)
        _plan(root, ["--plan"])
        (root / "clean" / "0-11.src.json").write_text("torn", encoding="utf-8")
        draft = root / "clean" / "0-11.json"
        draft.write_text("[]", encoding="utf-8")
        _age(draft, +10)
        code, _ = _plan(root, ["--plan"])
        assert code != 0


def test_replan_over_a_draft_with_no_range_file_writes_one() -> None:
    # A workdir cleaned before the range files existed: nothing to compare, so the plan proceeds.
    with tempfile.TemporaryDirectory() as d:
        root = _workdir_with([_sent(i) for i in range(12)], d)
        (root / "clean").mkdir()
        draft = root / "clean" / "0-11.json"
        draft.write_text("[]", encoding="utf-8")
        _age(draft, +10)
        code, _ = _plan(root, ["--plan"])
        assert code == 0 and "0-11.src.json" in _src_files(root)


def test_join_ignores_range_files_beside_the_drafts() -> None:
    # clean/ holds both the agents' inputs and their results; the join reads results by exact name
    sents = [_sent(i, f"Line {i}.") for i in range(4)]
    drafts = {"0-3.json": [{"id": i, "text": f"Clean {i}."} for i in range(4)]}
    alone = _join(sents, drafts)
    beside = _join(sents, {**drafts, **build_clean.chunk_inputs(sents, [{"from": 0, "to": 3}])})
    assert beside == alone and [r["text"] for r in beside[0]] == [f"Clean {i}." for i in range(4)]


def test_join_refuses_a_range_file_older_than_the_transcript() -> None:
    # A transcript decoded again with the same ids, and a chunk re-run from the old job list
    # without a new --plan: its agent cleaned the OLD text. The id contract cannot see that, so
    # the range file beside the draft is what says the draft answers another transcript.
    old = [_sent(i, f"Old line {i}.") for i in range(4)]
    new = [_sent(i, f"New line {i}.") for i in range(4)]
    drafts = {"0-3.json": [{"id": i, "text": f"Old line {i}."} for i in range(4)],
              **build_clean.chunk_inputs(old, [{"from": 0, "to": 3}])}
    assert _exits(new, drafts)
    assert not _exits(old, drafts)


def test_join_refuses_an_unreadable_range_file() -> None:
    sents = [_sent(i) for i in range(4)]
    drafts = {"0-3.json": [{"id": i, "text": "x"} for i in range(4)], "0-3.src.json": "torn"}
    assert _exits(sents, drafts)


# --- rendering ----------------------------------------------------------------
def test_paragraph_breaks_on_a_pause() -> None:
    recs = [{"id": 0, "start": 0.0, "end": 1.0, "src": "", "text": "First thought."},
            {"id": 1, "start": 1.2, "end": 2.0, "src": "", "text": "Still the same one."},
            {"id": 2, "start": 5.0, "end": 6.0, "src": "", "text": "A new one."}]
    paras = build_clean.paragraphs(recs)
    assert len(paras) == 2
    assert paras[0]["text"] == "First thought. Still the same one."
    assert paras[1]["start"] == 5.0


def test_paragraph_breaks_on_length_without_any_pause() -> None:
    # A speaker who never pauses would otherwise produce one unreadable block per chunk.
    recs = [{"id": i, "start": i * 1.0, "end": i * 1.0 + 0.95, "src": "",
             "text": "word " * 40} for i in range(10)]
    assert len(build_clean.paragraphs(recs)) > 1


def test_emptied_lines_are_dropped_from_the_prose() -> None:
    recs = [{"id": 0, "start": 0.0, "end": 1.0, "src": "So.", "text": ""},
            {"id": 1, "start": 1.1, "end": 2.0, "src": "Real.", "text": "Real content."}]
    paras = build_clean.paragraphs(recs)
    assert len(paras) == 1 and paras[0]["text"] == "Real content."
    assert paras[0]["start"] == 1.1                        # the paragraph starts at real speech


def test_stamp_format_crosses_the_hour() -> None:
    assert build_clean._stamp(0) == "[0:00]"
    assert build_clean._stamp(372) == "[6:12]"
    assert build_clean._stamp(3750) == "[1:02:30]"


def test_render_md_stamps_and_header() -> None:
    doc = {"video_id": "abc12345678", "title": "A Talk", "channel": "Some Channel",
           "upload_date": "20260731",
           "paragraphs": [{"start": 0.0, "text": "Opening words."},
                          {"start": 20.0, "text": "Still early."},
                          {"start": 600.0, "text": "Much later."}]}
    md = build_clean.render_md(doc)
    assert md.startswith("# A Talk")
    assert "2026-07-31" in md and "Some Channel" in md
    assert "[0:00]" in md and "[10:00]" in md
    assert "[0:20]" not in md                              # inside the stamp interval
    assert "Still early." in md


def test_render_md_without_metadata_falls_back_to_the_id() -> None:
    md = build_clean.render_md({"video_id": "abc12345678", "title": None, "channel": None,
                                "upload_date": None, "paragraphs": []})
    assert md.startswith("# abc12345678")
    assert "youtube.com/watch?v=abc12345678" in md


def test_bad_upload_date_is_never_guessed() -> None:
    assert build_clean._iso("2026-07-31") is None and build_clean._iso(None) is None
    assert build_clean._iso("20260731") == "2026-07-31"


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print(f"ok  {name}")
    print("all build_clean tests passed")
