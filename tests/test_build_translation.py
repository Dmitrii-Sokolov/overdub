"""Unit tests for scripts/build_translation.py — the route-B translate-contract assembler.

Run: .venv-asr/Scripts/python.exe tests/test_build_translation.py   (or via pytest)
Filesystem only. Guards the contract the Sonnet sub-agent's {id,text_ru} draft is held to:
src_en/timings copied from sentences.json, text_tts derived by normalize_for_tts, _is_bad
gate, id-contiguity — so a malformed draft fails LOUD (exit) instead of reaching synthesize.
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

import build_translation  # noqa: E402
from overdub.config import Config  # noqa: E402
from overdub.workdir import WorkDir  # noqa: E402


def _build(sentences: list[dict], draft: list[dict]):
    """Write sentences + draft into a tmp workdir, run build(), return (records, total, n_fail)."""
    out, total, n_fail, _, _ = _build_full(sentences, draft)
    return out, total, n_fail


def _build_full(sentences: list[dict], draft: list[dict]):
    """As _build, but also returns the source-anomaly counts + rows:
    (records, total, n_fail, n_anom, n_scanned, anom_rows) — flattened to 5 + rows."""
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        work = WorkDir(root=tmp)
        work.sentences.write_text(json.dumps(sentences, ensure_ascii=False), encoding="utf-8")
        dp = tmp / "draft.json"
        dp.write_text(json.dumps(draft, ensure_ascii=False), encoding="utf-8")
        total, n_fail, n_anom, n_scanned, rows = build_translation.build(work, dp, Config())
        recs = json.loads(work.translation.read_text(encoding="utf-8"))
        return recs, total, n_fail, (n_anom, n_scanned), rows


def _sent(i, text, start=None, end=None):
    return {"id": i, "text": text, "start": i * 2.0 if start is None else start,
            "end": i * 2.0 + 1.5 if end is None else end}


def _exits(sentences, draft) -> bool:
    try:
        _build(sentences, draft)
        return False
    except SystemExit:
        return True


def test_happy_path_contract() -> None:
    out, total, n_fail = _build(
        [_sent(0, "Hello there."), _sent(1, "How are you?")],
        [{"id": 0, "text_ru": "Привет."}, {"id": 1, "text_ru": "Как дела?"}],
    )
    assert (total, n_fail) == (2, 0)
    r = out[0]
    assert set(r) >= {"id", "start", "end", "src_en", "text_ru", "text_tts", "status", "attempts"}
    assert r["status"] == "ok" and r["attempts"] == 1
    assert [o["id"] for o in out] == [0, 1]


def test_src_en_and_timings_copied_from_sentences() -> None:
    # the sub-agent supplies ONLY text_ru; src_en/start/end must come from sentences.json
    out, _, _ = _build(
        [_sent(0, "The quick brown fox.", start=3.25, end=5.5)],
        [{"id": 0, "text_ru": "Быстрая лиса."}],
    )
    assert out[0]["src_en"] == "The quick brown fox."
    assert out[0]["start"] == 3.25 and out[0]["end"] == 5.5


def test_speaker_copied_from_sentences_and_never_invented() -> None:
    # the speaker picks the dub voice: it comes from diarization, never from the translator
    sents = [_sent(0, "Hi."), _sent(1, "Hello.")]
    sents[0]["speaker"], sents[1]["speaker"] = 0, 1
    out, _, _ = _build(sents, [{"id": 0, "text_ru": "Привет.", "speaker": 7},
                               {"id": 1, "text_ru": "Здравствуй."}])
    assert [o["speaker"] for o in out] == [0, 1]
    out, _, _ = _build([_sent(0, "Hi.")], [{"id": 0, "text_ru": "Привет."}])
    assert "speaker" not in out[0]                     # undiarized: the record is as before


def test_text_tts_normalized_not_llm_spelled() -> None:
    # text_tts must be the Python normalizer's output, digits/Latin expanded — never text_ru verbatim
    out, _, _ = _build(
        [_sent(0, "The RTX 4080 is fast.")],
        [{"id": 0, "text_ru": "RTX 4080 быстрая."}],
    )
    tts = out[0]["text_tts"]
    assert tts != out[0]["text_ru"]
    assert "4080" not in tts and "RTX" not in tts   # expanded to Russian words


def test_english_echo_flagged_not_hidden() -> None:
    out, total, n_fail = _build(
        [_sent(0, "Привет."), _sent(1, "This was left untranslated.")],
        [{"id": 0, "text_ru": "Привет."}, {"id": 1, "text_ru": "this was left untranslated"}],
    )
    assert (total, n_fail) == (2, 1)
    assert out[0]["status"] == "ok"
    assert out[1]["status"] == "failed" and out[1]["flag"] == "english_echo"


def test_a_kept_command_is_not_an_english_echo() -> None:
    # All 28 english_echo fires in the 2026-07-25 batch were correct translator behaviour; 13 were
    # this shape. A CLI invocation translated into Russian words would be the actual defect, so
    # these must pass the gate — otherwise the report sends a human to listen to a correct unit.
    kept = [
        "Выполняем task-master init.",
        "Открываем терминал и выполняем npm install -g task-master-ai.",
        "Так что я выполню task-master parse-prd scripts/prd.txt.",
        "А когда всё готово, можно выполнить task-master list --with-subtasks.",
        "Сначала я выполняю /update-doc initialize.",
        "И сначала он попытается создать файл contact-session-1.md.",
        "Хотя она free-to-play.",
    ]
    out, total, n_fail = _build(
        # src_en as long as the translation, or the length gate fires "runaway" instead and the
        # test would pass/fail for the wrong reason
        [_sent(i, "x" * len(t)) for i, t in enumerate(kept)],
        [{"id": i, "text_ru": t} for i, t in enumerate(kept)],
    )
    assert (total, n_fail) == (len(kept), 0), [o.get("flag") for o in out]


def test_a_real_echo_still_fails_when_it_ends_a_sentence() -> None:
    # The exemption is punctuation-driven, so the trap is the trailing period: treating a sentence
    # terminator as path evidence would exempt the last word of EVERY sentence and quietly blind
    # the detector. These are the real failure mode — the source, handed back untranslated.
    for echo in ("this was left untranslated",
                 "she is free to play.",
                 "it just maps up your whole project."):
        out, _, n_fail = _build([_sent(0, "EN")], [{"id": 0, "text_ru": echo}])
        assert n_fail == 1 and out[0]["flag"] == "english_echo", echo


def test_marked_latin_is_not_an_english_echo() -> None:
    # Latin the translator kept on purpose and marked [[written|spoken]] is a correct translation
    # (the 2026-10-30 queue: 22 such english_echo fires, 6 of 6 sampled were right). The same
    # sentence with the Latin left unmarked must still fail — the markup alone decides.
    pairs = [
        ("Теперь выполни [[git clone|гит клон]].", "Теперь выполни git clone."),
        ("Сначала скажем [[hello world|хеллоу ворлд]].", "Сначала скажем hello world."),
    ]
    marked = [m for m, _ in pairs]
    plain = [p for _, p in pairs]
    lines = marked + plain
    out, total, n_fail = _build(
        # src_en as long as the written side, so "runaway" cannot fire instead
        [_sent(i, "x" * len(p)) for i, p in enumerate(plain + plain)],
        [{"id": i, "text_ru": t} for i, t in enumerate(lines)],
    )
    assert (total, n_fail) == (len(lines), len(plain)), [o.get("flag") for o in out]
    for i in range(len(pairs)):
        m, p = out[i], out[len(pairs) + i]
        assert m["text_ru"] == p["text_ru"] == plain[i]   # same subtitle text either way
        assert m["status"] == "ok" and "flag" not in m, m
        assert p["status"] == "failed" and p["flag"] == "english_echo", p


def test_broken_markup_does_not_exempt_latin() -> None:
    # An unclosed span or one without `|` is not markup: its Latin counts as before.
    for bad in ("Скажи [[hello world|хеллоу ворлд.", "Скажи [[hello world]]."):
        out, _, n_fail = _build([_sent(0, "x" * len(bad))], [{"id": 0, "text_ru": bad}])
        assert n_fail == 1 and out[0]["flag"] == "english_echo", bad


def test_missing_id_exits() -> None:
    # draft misses id 1 → LOUD exit, never a partial translation.json
    assert _exits(
        [_sent(0, "a"), _sent(1, "b")],
        [{"id": 0, "text_ru": "а"}],
    )


def test_extra_id_exits() -> None:
    # draft has an id not present in sentences.json → LOUD exit
    assert _exits(
        [_sent(0, "a")],
        [{"id": 0, "text_ru": "а"}, {"id": 5, "text_ru": "лишний"}],
    )


def test_empty_text_ru_flagged() -> None:
    out, _, n_fail = _build(
        [_sent(0, "Something.")],
        [{"id": 0, "text_ru": ""}],
    )
    assert n_fail == 1
    assert out[0]["status"] == "failed" and out[0]["flag"] == "empty"


def test_non_string_text_ru_exits() -> None:
    # a JSON null must be rejected LOUD — str() coercion would voice it literally
    # ("None" -> "нон") and it passes every _is_bad gate
    assert _exits(
        [_sent(0, "a")],
        [{"id": 0, "text_ru": None}],
    )


def test_pronounce_audit_written() -> None:
    # parity with TranslateStage.run: route B must keep the audit-only triage artifact
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        work = WorkDir(root=tmp)
        work.sentences.write_text(
            json.dumps([_sent(0, "It runs at 60 fps.")]), encoding="utf-8")
        dp = tmp / "draft.json"
        dp.write_text(json.dumps([{"id": 0, "text_ru": "Она выдаёт 60 fps."}],
                                 ensure_ascii=False), encoding="utf-8")
        build_translation.build(work, dp, Config())
        audit = json.loads(work.pronounce_audit.read_text(encoding="utf-8"))
        assert audit["video_id"] == work.root.name
        assert "fps" in audit["tokens"]


# --- source anomalies ---------------------------------------------------------
# The whole point of `src`: a good translator LAUNDERS source damage, so the draft must carry a
# positive "ok" claim per record and every src defect must degrade to a [warn] — never an exit.
# A hard failure here would leave translation.json unwritten and hand the video to the silent
# resume with nothing to dub from, i.e. a report gating a dub.
def test_src_ok_copied_without_note() -> None:
    out, _, _, (n_anom, n_scanned), rows = _build_full(
        [_sent(0, "Hello there."), _sent(1, "How are you?")],
        [{"id": 0, "text_ru": "Привет.", "src": "ok"},
         {"id": 1, "text_ru": "Как дела?", "src": "ok"}],
    )
    assert (n_anom, n_scanned) == (0, 2) and rows == []
    assert all(r["src"] == "ok" for r in out)
    assert all("src_note" not in r for r in out)      # note is meaningless on an ok record


def test_src_anomaly_and_note_preserved() -> None:
    out, _, _, (n_anom, n_scanned), rows = _build_full(
        [_sent(0, "Description goes beyond distinction.")],
        [{"id": 0, "text_ru": "Описание выходит за рамки различия.", "src": "truncated",
          "src_note": "ends mid-thought; id 1 reads as its continuation"}],
    )
    assert (n_anom, n_scanned) == (1, 1)
    assert out[0]["src"] == "truncated"
    assert out[0]["src_note"] == "ends mid-thought; id 1 reads as its continuation"
    # the seam row carries the EN source so the operator can act at step 2, not after synthesis
    assert rows[0][0] == 0 and rows[0][1] == "truncated"
    assert rows[0][3] == "Description goes beyond distinction."


def test_missing_src_is_unscanned_never_fatal() -> None:
    # An UNSCANNED record: no src key at all. Must not raise, must not exit, and must leave the
    # key off translation.json so `scanned` stays derivable — "not scanned" != "clean".
    out, total, _, (n_anom, n_scanned), _ = _build_full(
        [_sent(0, "a"), _sent(1, "b")],
        [{"id": 0, "text_ru": "а", "src": "ok"}, {"id": 1, "text_ru": "б"}],
    )
    assert (total, n_scanned, n_anom) == (2, 1, 0)     # short by exactly one
    assert out[0]["src"] == "ok" and "src" not in out[1]


def test_unknown_src_clamped_raw_value_preserved() -> None:
    # Clamp, never drop: an unknown kind must not vanish AND must not fail the build.
    out, _, _, (n_anom, _), _ = _build_full(
        [_sent(0, "a")],
        [{"id": 0, "text_ru": "а", "src": "weird", "src_note": "смотри сам"}],
    )
    assert n_anom == 1
    assert out[0]["src"] == "unknown"
    assert out[0]["src_note"].startswith("[raw src='weird']")


def test_anomaly_without_note_still_written() -> None:
    out, _, _, (n_anom, _), _ = _build_full(
        [_sent(0, "a")],
        [{"id": 0, "text_ru": "а", "src": "garbled"}],
    )
    assert n_anom == 1
    assert out[0]["src"] == "garbled" and out[0]["src_note"] == ""


def test_non_string_src_note_dropped() -> None:
    out, _, _, (n_anom, n_scanned), _ = _build_full(
        [_sent(0, "a")],
        [{"id": 0, "text_ru": "а", "src": "garbled", "src_note": 42}],
    )
    assert (n_anom, n_scanned) == (1, 1)
    assert out[0]["src"] == "garbled" and out[0]["src_note"] == ""


def test_long_src_note_truncated_visibly() -> None:
    out, _, _, _, _ = _build_full(
        [_sent(0, "a")],
        [{"id": 0, "text_ru": "а", "src": "garbled", "src_note": "x" * 300}],
    )
    assert out[0]["src_note"].endswith(" …[truncated]")   # visible, never a silent drop
    assert len(out[0]["src_note"]) < 300


def test_id_problem_still_exits_despite_src_leniency() -> None:
    # Regression guard: loosening the src handling must NOT loosen the id/text_ru exits. A wrong
    # id set produces a wrong DUB; a mislabeled report row only produces a wrong report.
    assert _exits([_sent(0, "a"), _sent(1, "b")],
                  [{"id": 0, "text_ru": "а", "src": "ok"}])
    assert _exits([_sent(0, "a")], [{"id": 0, "text_ru": None, "src": "ok"}])


# --- chunked path (--plan / --join), for transcripts one agent cannot cover -------------------


_BASE = 1_700_000_000.0        # an arbitrary epoch: the settle tests set every mtime explicitly


def _stamp(path: Path, at: float, text: str = "") -> Path:
    """Write `path` and set its mtime to _BASE + at — never rely on write order for a freshness
    check."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    os.utime(path, (_BASE + at, _BASE + at))
    return path


def _chunk_files(work: WorkDir, chunk_files: dict[str, list[dict]],
                 done: dict[str, float | None] | None = None) -> None:
    """Write translate/<name> chunk files at t=100, each with its .done marker at t=200 — a
    finished chunk. `done` overrides the marker time per file name; None leaves that marker out."""
    for name, recs in chunk_files.items():
        path = _stamp(work.translate_dir / name, 100, json.dumps(recs, ensure_ascii=False))
        at = (done or {}).get(name, 200)
        if at is not None:
            _stamp(path.with_suffix(".done"), at)


def _join(sentences: list[dict], chunk_files: dict[str, list[dict]], budget: int):
    """Write sentences + the given translate/<name> chunk files, run join_chunks(), return the
    assembled draft as a list. `chunk_files` is keyed by file name so a test can name a range the
    planner did NOT ask for (the stale-plan case). The tests below write `line <i>` sentences, six
    characters each, so a budget of 24 is four sentences to a chunk."""
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        work = WorkDir(root=tmp)
        work.sentences.write_text(json.dumps(sentences, ensure_ascii=False), encoding="utf-8")
        _chunk_files(work, chunk_files)
        plan = build_translation.plan_by_chars(sentences, budget)
        build_translation.join_chunks(work, plan)
        return json.loads((tmp / "translation.draft.json").read_text(encoding="utf-8"))


def _join_exits(sentences, chunk_files, budget) -> bool:
    try:
        _join(sentences, chunk_files, budget)
        return False
    except SystemExit:
        return True


def _ru(lo, hi):
    return [{"id": i, "text_ru": f"строка {i}", "src": "ok"} for i in range(lo, hi + 1)]


def _chars(sentences: list[dict], chunk: dict) -> int:
    return sum(len(s["text"]) for s in sentences if chunk["from"] <= s["id"] <= chunk["to"])


def test_plan_covers_every_id_exactly_once() -> None:
    sents = [_sent(i, f"line {i}") for i in range(10)]
    plan = build_translation.plan_by_chars(sents, 24)
    covered = [i for ch in plan for i in range(ch["from"], ch["to"] + 1)]
    assert covered == list(range(10))          # contiguous, no overlap, nothing dropped


def test_plan_cuts_a_23000_char_transcript_into_three_chunks_at_the_default_budget() -> None:
    # The size of the smallest video that died on the output limit with no draft: one chunk for
    # the whole of it, the cut by 400 sentences, is the same request that failed.
    sents = [_sent(i, "x" * (70, 130, 100)[i % 3]) for i in range(230)]
    assert sum(len(s["text"]) for s in sents) == 23_000
    plan = build_translation.plan_by_chars(sents)
    assert len(plan) == 3
    assert [i for ch in plan for i in range(ch["from"], ch["to"] + 1)] == list(range(230))
    assert all(_chars(sents, ch) <= 10_000 for ch in plan)
    # as full as the budget allows: no chunk could have taken the next one's first sentence
    assert all(_chars(sents, ch) + len(sents[ch["to"] + 1]["text"]) > 10_000 for ch in plan[:-1])


def test_plan_keeps_a_sentence_longer_than_the_budget_whole_and_alone() -> None:
    # A sentence is the translation unit and is never split: one longer than the budget is the
    # only chunk allowed over it, and it takes no neighbour along.
    sents = [_sent(0, "x" * 50), _sent(1, "x" * 15_000), _sent(2, "x" * 50)]
    assert build_translation.plan_by_chars(sents) == [
        {"from": 0, "to": 0}, {"from": 1, "to": 1}, {"from": 2, "to": 2}]


def test_plan_of_an_empty_transcript_is_empty() -> None:
    assert build_translation.plan_by_chars([]) == []


def test_join_concatenates_chunks_in_id_order() -> None:
    sents = [_sent(i, f"line {i}") for i in range(10)]
    plan = build_translation.plan_by_chars(sents, 24)
    files = {f"{ch['from']}-{ch['to']}.json": _ru(ch["from"], ch["to"]) for ch in plan}
    draft = _join(sents, files, 24)
    assert [r["id"] for r in draft] == list(range(10))
    assert draft[7]["text_ru"] == "строка 7"


def test_join_keeps_src_and_src_note() -> None:
    # The source-anomaly pass is per sentence and survives the extra hop, or the chunked route
    # silently loses the only detector for a semantic garble (DECISIONS 2026-07-19).
    sents = [_sent(i, f"line {i}") for i in range(4)]
    files = {"0-3.json": [{"id": 0, "text_ru": "а", "src": "ok"},
                          {"id": 1, "text_ru": "б", "src": "garbled", "src_note": "ASR noise"},
                          {"id": 2, "text_ru": "в", "src": "ok"},
                          {"id": 3, "text_ru": "г", "src": "ok"}]}
    draft = _join(sents, files, 400)
    assert draft[1]["src"] == "garbled" and draft[1]["src_note"] == "ASR noise"


def test_join_exits_on_missing_chunk_file() -> None:
    sents = [_sent(i, f"line {i}") for i in range(10)]
    plan = build_translation.plan_by_chars(sents, 24)
    files = {f"{ch['from']}-{ch['to']}.json": _ru(ch["from"], ch["to"]) for ch in plan[:-1]}
    assert _join_exits(sents, files, 24)        # the last agent never finished


def test_join_exits_on_id_missing_inside_a_chunk() -> None:
    # The failure the single-agent route showed twice: an agent that stopped early. A short chunk
    # must cost a re-run of THAT chunk, never a dub with silently dropped sentences.
    sents = [_sent(i, f"line {i}") for i in range(4)]
    assert _join_exits(sents, {"0-3.json": _ru(0, 2)}, 400)


def test_join_exits_on_id_outside_the_chunk_range() -> None:
    sents = [_sent(i, f"line {i}") for i in range(8)]
    plan = build_translation.plan_by_chars(sents, 24)
    files = {f"{ch['from']}-{ch['to']}.json": _ru(ch["from"], ch["to"]) for ch in plan}
    first = f"{plan[0]['from']}-{plan[0]['to']}.json"
    files[first] = files[first] + [{"id": 7, "text_ru": "чужая", "src": "ok"}]
    assert _join_exits(sents, files, 24)        # two agents writing one sentence


def test_join_exits_when_a_stale_plan_names_chunks_that_are_not_on_disk() -> None:
    # A --repair-asr pass renumbers every later id, so the cut moves and the files on disk are
    # named for ranges nobody asks for any more. That surfaces as a MISSING chunk file — which is
    # the same signal an agent that never finished gives, and the message names both causes.
    sents = [_sent(i, f"line {i}") for i in range(12)]
    assert _join_exits(sents, {"0-3.json": _ru(0, 3), "4-7.json": _ru(4, 7)}, 24)


# --- the settle gate: a draft is built only once its agent has marked it finished --------------
# Measured 2026-10-31: 2 of 7 chunked videos and 1 of 5 per-video drafts were rewritten 26-47 s
# after the build, and the superseded text reached the dub with no flag. Existence and id coverage
# cannot see that; the agent's last-action marker can.


def _main(tmp: Path, *argv: str) -> str | None:
    """Run main() on the workdir `tmp`, quietly. Returns the refusal message, or None if it built."""
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            build_translation.main([str(tmp), "--config", str(tmp / "absent.toml"), *argv])
    except SystemExit as e:
        assert isinstance(e.code, str) and e.code, "a refusal exits non-zero WITH its reason"
        return e.code
    return None


def _tree(tmp: Path) -> list[str]:
    return sorted(str(p.relative_to(tmp)) for p in tmp.rglob("*"))


def _per_video(tmp: Path, done_at: float | None) -> WorkDir:
    """A complete two-sentence draft written at t=100; translate.done at `done_at`, or absent."""
    work = WorkDir(root=tmp)
    work.sentences.write_text(json.dumps([_sent(0, "a"), _sent(1, "b")]), encoding="utf-8")
    _stamp(tmp / "translation.draft.json", 100, json.dumps(_ru(0, 1), ensure_ascii=False))
    if done_at is not None:
        _stamp(work.translate_done, done_at)
    return work


def test_main_refuses_a_complete_draft_with_no_done_marker_and_writes_nothing() -> None:
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        _per_video(tmp, done_at=None)
        before = _tree(tmp)
        why = _main(tmp)
        assert why is not None and "translate.done is missing" in why
        assert _tree(tmp) == before            # no translation.json, no audit, no timings


def test_main_refuses_a_done_marker_older_than_the_draft_and_writes_nothing() -> None:
    # The previous attempt's marker over a draft the next attempt is still writing — or a draft
    # its own agent touched again after declaring it finished.
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        _per_video(tmp, done_at=40)
        before = _tree(tmp)
        why = _main(tmp)
        assert why is not None and "translate.done is older than translation.draft.json" in why
        assert _tree(tmp) == before


def test_main_builds_a_draft_whose_done_marker_is_not_older() -> None:
    for done_at in (100, 160):                 # the same instant counts as finished
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            work = _per_video(tmp, done_at=done_at)
            assert _main(tmp) is None
            assert [r["id"] for r in json.loads(work.translation.read_text(encoding="utf-8"))] == [0, 1]


def _chunked(tmp: Path, done: dict[int, float | None]) -> tuple[WorkDir, list[str]]:
    """Ten sentences cut into chunks of four, every chunk file complete. `done` is _chunk_files'
    override, keyed by the chunk's position in the plan."""
    sents = [_sent(i, f"line {i}") for i in range(10)]
    work = WorkDir(root=tmp)
    work.sentences.write_text(json.dumps(sents), encoding="utf-8")
    plan = build_translation.plan_by_chars(sents, 24)
    names = [f"{ch['from']}-{ch['to']}.json" for ch in plan]
    assert len(names) >= 3
    _chunk_files(work, {n: _ru(ch["from"], ch["to"]) for n, ch in zip(names, plan)},
                 {names[i]: at for i, at in done.items()})
    return work, names


def test_join_refuses_and_names_every_chunk_without_a_fresh_done_marker() -> None:
    # One chunk with no marker, one with a previous attempt's: both named, the finished one not,
    # and no draft is written from the mix.
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        _, names = _chunked(tmp, {0: None, 2: 40})
        before = _tree(tmp)
        why = _main(tmp, "--join", "--chunk-chars", "24")
        assert why is not None and ".done" in why
        assert names[0] in why and names[2] in why and names[1] not in why
        assert "stale plan" not in why         # every file is there: nothing suggests a moved cut
        assert _tree(tmp) == before            # no translation.draft.json, no translation.json


def test_join_names_every_open_chunk_of_a_chain_in_flight_including_one_with_no_file() -> None:
    # Chunks are chained, so the ordinary state mid-wave is: one finished, one being written, the
    # next not started. The refusal must name BOTH open ones — stopping at the first chunk with no
    # file would hide the one still being written behind it, or the other way round.
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        work, names = _chunked(tmp, {1: None, 2: None})
        (work.translate_dir / names[2]).unlink()
        before = _tree(tmp)
        why = _main(tmp, "--join", "--chunk-chars", "24")
        assert why is not None
        assert f"{Path(names[1]).stem}.done is missing" in why      # written, not marked
        assert f"{names[2]} is missing" in why                      # not started
        assert names[0] not in why
        assert "stale plan" in why             # a missing FILE keeps its second explanation
        assert _tree(tmp) == before


def test_join_builds_from_finished_chunks_and_asks_for_no_translate_done() -> None:
    # The joined draft is written by the script, not by an agent: the chunk markers are the whole
    # gate on this path.
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        work, _ = _chunked(tmp, {})
        assert _main(tmp, "--join", "--chunk-chars", "24") is None
        assert not work.translate_done.exists()
        assert len(json.loads(work.translation.read_text(encoding="utf-8"))) == 10


def _stdout(tmp: Path, *argv: str) -> str:
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        build_translation.main([str(tmp), "--config", str(tmp / "absent.toml"), *argv])
    return out.getvalue()


def test_join_reads_the_chunk_files_plan_names_at_the_same_budget() -> None:
    # The chunk file names ARE the cut, and the planner and the join each compute it: the agents
    # write what --plan printed, and --join must look for exactly those names.
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        work = WorkDir(root=tmp)
        work.sentences.write_text(json.dumps([_sent(i, f"line {i}") for i in range(10)]),
                                  encoding="utf-8")
        plan = json.loads(_stdout(tmp, "--plan", "--chunk-chars", "24"))
        assert len(plan) == 3
        _chunk_files(work, {f"{ch['from']}-{ch['to']}.json": _ru(ch["from"], ch["to"])
                            for ch in plan})
        assert _main(tmp, "--join", "--chunk-chars", "12") is not None     # another budget
        assert _main(tmp, "--join", "--chunk-chars", "24") is None
        assert len(json.loads(work.translation.read_text(encoding="utf-8"))) == 10


def test_the_budget_flag_is_not_the_old_sentence_count_under_its_old_name() -> None:
    # `--chunk 100` used to mean a hundred sentences. Read as a budget it would cut one sentence
    # per chunk, so the old spelling is a usage error, and no abbreviation reaches the new flag.
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        _chunked(tmp, {})
        before = _tree(tmp)
        for argv in (["--plan", "--chunk", "100"], ["--join", "--chunk", "100"]):
            try:
                with contextlib.redirect_stderr(io.StringIO()):
                    build_translation.main([str(tmp), *argv])
            except SystemExit as e:
                assert e.code == 2, argv
            else:
                raise AssertionError(f"{argv} was accepted")
        assert _tree(tmp) == before


def test_join_refuses_a_folder_that_also_holds_another_cut() -> None:
    # A video cut by sentences once and by characters now: every chunk of the new cut is finished,
    # so nothing but the leftovers says two cuts met. A marker alone counts: the join reads names,
    # and a name outside the cut is a chunk some agent wrote for another plan.
    for leftover in (["0-9.json", "0-9.done"], ["0-4.json"], ["5-9.done"]):
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            work, names = _chunked(tmp, {})
            for name in leftover:
                _stamp(work.translate_dir / name, 100, "[]")
            before = _tree(tmp)
            why = _main(tmp, "--join", "--chunk-chars", "24")
            assert why is not None, leftover
            assert tmp.name in why and "--plan" in why           # which video, and what to re-run
            assert all(name in why for name in leftover)
            assert not any(name in why for name in names)        # the current cut is not accused
            assert _tree(tmp) == before                          # no draft, no translation.json


def test_join_names_the_other_cut_before_the_chunks_it_is_still_waiting_for() -> None:
    # The old cut is on disk and the new one is not translated yet: every chunk of the plan is
    # open as well, and "not finished" alone would send the operator to wait for agents that were
    # never the problem.
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        _, names = _chunked(tmp, {})
        why = _main(tmp, "--join", "--chunk-chars", "12")     # two sentences to a chunk
        assert why is not None and tmp.name in why and "--plan" in why
        assert names[0] in why and names[1] in why            # 0-3 and 4-7: in no cut by twos


def test_join_ignores_files_in_the_chunk_folder_that_are_not_chunks() -> None:
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        work, _ = _chunked(tmp, {})
        _stamp(work.translate_dir / "notes.txt", 100)
        assert _main(tmp, "--join", "--chunk-chars", "24") is None


def test_volume_prints_the_source_characters_the_budget_counts_and_touches_nothing() -> None:
    # The number the "straight to chunks" threshold is read against, so it is counted the way the
    # cut counts: ten `line <i>` sentences, six characters each.
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        _chunked(tmp, {})
        before = _tree(tmp)
        assert _stdout(tmp, "--volume") == "60\n"
        assert _tree(tmp) == before


def test_a_successful_build_ends_the_announced_retranslate_and_a_refusal_does_not() -> None:
    # translate.pending is the orchestrator's "being translated again" mark, and the drain holds
    # the video back while it exists. It goes when translation.json carries the new text — on
    # both build paths — and stays through every refusal, or a refused build would release the
    # old translation to the tail.
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        work = _per_video(tmp, done_at=None)
        _stamp(work.translate_pending, 50)
        assert _main(tmp) is not None and work.translate_pending.exists()
        _stamp(work.translate_done, 160)
        assert _main(tmp) is None and not work.translate_pending.exists()
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        work, names = _chunked(tmp, {1: None})
        _stamp(work.translate_pending, 50)
        join = ("--join", "--chunk-chars", "24")
        assert _main(tmp, *join) is not None and work.translate_pending.exists()
        _stamp((work.translate_dir / names[1]).with_suffix(".done"), 200)
        assert _main(tmp, *join) is None and not work.translate_pending.exists()


# --- announcing a re-translate (--respawn / --respawn-chunks) ----------------------------------
# The previous attempt's draft and its last-action marker read as a finished pair until the new
# agent's first write, so the announcement has two halves: the mark, and the markers of exactly
# the agents about to run.


def _translated_from_chunks(tmp: Path) -> tuple[WorkDir, list[str]]:
    """A video joined from finished chunks, which an earlier per-video attempt also left its two
    markers in. Returns the workdir and the chunk names without their suffix."""
    work, names = _chunked(tmp, {})
    _stamp(tmp / "translate.started", 90)
    _stamp(work.translate_done, 160)
    return work, [Path(n).stem for n in names]


def _changed(tmp: Path, before: list[str]) -> tuple[set[str], set[str]]:
    """(created, deleted) since `before`, as forward-slash names relative to the workdir."""
    def norm(tree):
        return {t.replace("\\", "/") for t in tree}
    return norm(_tree(tmp)) - norm(before), norm(before) - norm(_tree(tmp))


def test_respawn_marks_the_video_and_deletes_the_per_video_markers_only() -> None:
    # Sent whole to the per-video translator, a video once joined from chunks keeps its chunk
    # markers: the mark is what holds it, and the chunk files are not this agent's to vouch for.
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        _translated_from_chunks(tmp)
        before = _tree(tmp)
        assert _main(tmp, "--respawn") is None
        assert _changed(tmp, before) == ({"translate.pending"},
                                         {"translate.started", "translate.done"})


def test_respawn_chunks_deletes_the_markers_of_its_job_list_and_no_other() -> None:
    # One link of the chain is re-run. The chunks left out of the job list are finished, and their
    # markers are how the chain resumes; translate.started is the first chunk's and stays.
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        _, stems = _translated_from_chunks(tmp)
        before = _tree(tmp)
        assert _main(tmp, "--respawn-chunks", stems[1], "--chunk-chars", "24") is None
        assert _changed(tmp, before) == ({"translate.pending"},
                                         {f"translate/{stems[1]}.done", "translate.done"})


def test_respawn_on_a_workdir_with_no_marker_still_sets_the_mark() -> None:
    # Translated before the markers existed: there is nothing to delete, and the mark is the only
    # thing that can say "again".
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        _per_video(tmp, done_at=None)
        before = _tree(tmp)
        assert _main(tmp, "--respawn") is None
        assert _changed(tmp, before) == ({"translate.pending"}, set())


def test_respawn_chunks_refuses_a_name_outside_the_cut_and_an_empty_job_list() -> None:
    # A name the cut does not hold leaves the chunk that was meant with its old marker, which
    # reads as finished. An empty list must not fall through to the per-video form either.
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        _, stems = _translated_from_chunks(tmp)
        before = _tree(tmp)
        why = _main(tmp, "--respawn-chunks", stems[0], "0-99", "--chunk-chars", "24")
        assert why is not None and "0-99" in why and "Nothing written" in why
        assert _main(tmp, "--respawn-chunks", stems[0]) is not None    # planned at 24, asked at the default
        for usage in (["--respawn-chunks"], ["--respawn", "--respawn-chunks", stems[0]],
                      ["--respawn", "--join"]):
            try:
                with contextlib.redirect_stderr(io.StringIO()):
                    build_translation.main([str(tmp), *usage])
            except SystemExit as e:
                assert e.code == 2, usage
            else:
                raise AssertionError(f"{usage} was accepted")
        assert _tree(tmp) == before


# --- translate-wave wall clock (the seam's only timing) ----------------------------------------


def _wave(marker_at=None, draft_at=None, chunks_at=None, sentences_at=0.0):
    """Build a workdir with controlled mtimes and return wave_wall_s(). Offsets are seconds from
    an arbitrary epoch; None means "do not create that file"."""
    base = 1_700_000_000.0
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        work = WorkDir(root=tmp)
        work.sentences.write_text(json.dumps([_sent(0, "a")]), encoding="utf-8")
        os.utime(work.sentences, (base + sentences_at, base + sentences_at))
        if marker_at is not None:
            (tmp / "translate.started").write_text("", encoding="utf-8")
            os.utime(tmp / "translate.started", (base + marker_at, base + marker_at))
        if draft_at is not None:
            p = tmp / "translation.draft.json"
            p.write_text("[]", encoding="utf-8")
            os.utime(p, (base + draft_at, base + draft_at))
        paths = []
        for i, at in enumerate(chunks_at or []):
            work.translate_dir.mkdir(parents=True, exist_ok=True)
            p = work.translate_dir / f"{i}-{i}.json"
            p.write_text("[]", encoding="utf-8")
            os.utime(p, (base + at, base + at))
            paths.append(p)
        return build_translation.wave_wall_s(work, paths)


def test_wave_wall_measures_marker_to_draft() -> None:
    assert _wave(marker_at=10, draft_at=310) == 300.0


def test_wave_wall_none_without_a_marker() -> None:
    # queue-contract §7: a missing marker costs the timing and nothing else. None, never a guess —
    # a fabricated number here would be laundered into total_wall_s where nothing can contradict it.
    assert _wave(marker_at=None, draft_at=310) is None


def test_wave_wall_none_when_the_marker_is_not_older_than_the_output() -> None:
    assert _wave(marker_at=310, draft_at=10) is None


def test_wave_wall_none_when_the_marker_predates_the_transcript() -> None:
    # A repair rewrites sentences.json; a marker from before it belongs to a previous translate,
    # and measuring from it would bill this wave for the gap between two runs.
    assert _wave(marker_at=10, draft_at=310, sentences_at=100) is None


def test_wave_wall_prefers_chunk_mtimes_over_the_joined_draft() -> None:
    # On the chunked path --join writes the draft, so the draft's mtime is OUR clock, not the
    # agent's. The last CHUNK is the last thing an agent wrote.
    assert _wave(marker_at=10, draft_at=9999, chunks_at=[100, 250, 310]) == 300.0


# --- --ref: the video reference the translator spells names by ---------------------------------

def _ref(info: dict | None, name: str = "source.info.json") -> dict:
    with tempfile.TemporaryDirectory() as d:
        work = WorkDir(root=Path(d))
        if info is not None:
            (work.root / name).write_text(json.dumps(info, ensure_ascii=False), encoding="utf-8")
        return build_translation.video_reference(work)


def test_ref_takes_title_channel_and_description_without_links() -> None:
    ref = _ref({"title": "Talk | Lex Fridman Podcast #506", "channel": "Lex Fridman",
                "uploader": "someone else", "duration": 100,
                "description": "Daniel Kokotajlo is a researcher.\nTranscript: https://x.com/a-b\n"})
    assert ref == {"title": "Talk | Lex Fridman Podcast #506", "channel": "Lex Fridman",
                   "description": "Daniel Kokotajlo is a researcher.\nTranscript:"}, ref


def test_ref_falls_back_to_the_uploader_and_reads_the_mkv_sidecar() -> None:
    ref = _ref({"title": "T", "uploader": "Up"}, name="source.mkv.info.json")
    assert ref == {"title": "T", "channel": "Up"}, ref


def test_ref_is_empty_without_a_sidecar_or_its_fields() -> None:
    assert _ref(None) == {}
    assert _ref({"title": "  ", "channel": None, "description": 5, "duration": 3}) == {}
    # A description of links alone leaves nothing to read.
    assert _ref({"description": "https://a.example/x\n\nhttp://b.example"}) == {}


def test_ref_cuts_a_long_description_at_a_word() -> None:
    cap = build_translation.REF_DESC_CHARS
    words = ("Guest Name " * (cap // 5)).strip()
    desc = _ref({"description": words})["description"]
    assert len(desc) <= cap and desc.endswith("…"), (len(desc), desc[-20:])
    assert desc[:-1].rstrip().split(" ")[-1] in ("Guest", "Name")


def test_ref_cli_prints_one_object_keyed_by_the_video() -> None:
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d) / "abc12345678"
        tmp.mkdir()
        (tmp / "sentences.json").write_text("[]", encoding="utf-8")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            build_translation.main([str(tmp), "--ref"])
        # An entry even with nothing in it: the workflow tells a video with no metadata from one
        # whose reference was left out of the call by the key alone.
        assert json.loads(out.getvalue()) == {"abc12345678": {}}
        (tmp / "source.info.json").write_text('{"title": "Ünï"}', encoding="utf-8")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            build_translation.main([str(tmp), "--ref"])
        assert json.loads(out.getvalue()) == {"abc12345678": {"title": "Ünï"}}
        assert len(out.getvalue().strip().splitlines()) == 1

if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print(f"ok  {name}")
    print("all build_translation tests passed")
