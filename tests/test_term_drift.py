"""Unit tests for scripts/term_drift.py on a synthetic translation.json — no media, no work/.

Run: .venv-asr/Scripts/python.exe -X utf8 tests/test_term_drift.py   (or via pytest)

Contract. A file drifts on a term when the term occurs 3+ times in src_en and text_ru holds 2+
of its variants, counted only in the sentences that carry the term. Latin left in text_ru is a
variant of its own, and a [[written|spoken]] span counts as its written side.
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_ROOT))
sys.path.insert(0, str(_ROOT / "scripts"))

import term_drift  # noqa: E402

_MAP = {"terms": {"alignment": {"src": "alignments?", "variants": {
    "согласова-": ["согласова"], "выравнива-": ["выравн"]}}}}


def _term(tmp: Path) -> term_drift.Term:
    path = tmp / "map.json"
    path.write_text(json.dumps(_MAP, ensure_ascii=False), encoding="utf-8")
    return term_drift.load_terms(path)[0]


def _tally(rows: list[tuple[str, str]]) -> term_drift.Tally:
    translation = [{"id": i, "src_en": en, "text_ru": ru} for i, (en, ru) in enumerate(rows)]
    with tempfile.TemporaryDirectory() as tmp:
        return term_drift.tally(translation, _term(Path(tmp)))


def test_two_russian_variants_drift() -> None:
    t = _tally([("Alignment matters.", "Согласование важно."),
                ("Alignment again.", "Снова выравнивание."),
                ("More alignment.", "Ещё согласование.")])
    assert t.occ == 3
    assert sorted(t.variants()) == ["выравнива-", "согласова-"]
    assert t.seen["согласова-"] == [2, 0]
    assert t.drifts()


def test_one_variant_does_not_drift() -> None:
    t = _tally([("Alignment.", "Согласование."), ("Alignment.", "Согласование."),
                ("Alignment.", "Согласованию.")])
    assert t.variants() == ["согласова-"]
    assert not t.drifts()


def test_latin_left_in_text_ru_is_a_variant_of_its_own() -> None:
    t = _tally([("Alignment.", "Согласование."), ("Alignment.", "Согласование."),
                ("Alignment faking.", "Alignment faking.")])
    assert t.seen[term_drift.LATIN] == [1, 2]
    assert t.drifts()


def test_dual_markup_counts_its_written_side() -> None:
    # the spoken side holds a Russian variant; only the written Latin side may count
    t = _tally([("Alignment.", "Согласование."), ("Alignment.", "Согласование."),
                ("Alignment.", "[[alignment|выравнивание]] важно.")])
    assert term_drift.LATIN in t.variants()
    assert "выравнива-" not in t.variants()


def test_variant_outside_the_term_sentences_is_not_counted() -> None:
    t = _tally([("Alignment.", "Согласование."), ("Alignment.", "Согласование."),
                ("Alignment.", "Согласование."), ("Line up the text.", "Выравнивание текста.")])
    assert not t.drifts()


def test_sentence_without_a_mapped_variant_is_unmatched_not_a_variant() -> None:
    t = _tally([("Alignment.", "Согласование."), ("Alignment.", "Согласование."),
                ("Alignment.", "Это важно.")])
    assert t.seen[term_drift.UNMATCHED] == [1, 2]
    assert t.variants() == ["согласова-"]
    assert not t.drifts()


def test_variant_counts_once_per_occurrence_of_the_term() -> None:
    # the stem repeats beyond the term's one occurrence: one rendering, not three
    t = _tally([("Alignment.", "Согласование, согласовать, согласованный."),
                ("Two alignments and alignment.", "Согласование, согласование, согласование.")])
    assert t.seen["согласова-"] == [3, 0]


def test_fewer_than_three_occurrences_never_drift() -> None:
    t = _tally([("Alignment.", "Согласование."), ("Alignment.", "Выравнивание.")])
    assert not t.eligible() and not t.drifts()


def test_hyphenated_compound_is_not_the_term() -> None:
    t = _tally([("Pre-alignment and misalignment.", "Выравнивание.")])
    assert t.occ == 0


def test_channel_drift_between_files_only() -> None:
    a = _tally([("Alignment.", "Согласование.")] * 3)
    b = _tally([("Alignment.", "Выравнивание.")] * 3)
    videos = [term_drift.Video("a", "chunked", "ch", []), term_drift.Video("b", "chunked", "ch", [])]
    pooled = term_drift.channel_tallies(videos, {"a": a, "b": b})
    assert pooled["ch"][1].drifts() and term_drift._between(pooled["ch"])
    c = _tally([("Alignment.", "Согласование."), ("Alignment.", "Alignment."),
                ("Alignment.", "Согласование.")])
    pooled = term_drift.channel_tallies(videos, {"a": c, "b": b})
    assert pooled["ch"][1].drifts() and not term_drift._between(pooled["ch"])


def test_path_classes_and_exclusion() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        row = [{"id": 0, "src_en": "x", "text_ru": "y"}]
        for vid in ("chunked", "marker", "old", "empty"):
            (root / vid).mkdir()
            (root / vid / "translation.json").write_text(
                json.dumps([] if vid == "empty" else row), encoding="utf-8")
        (root / "chunked" / "translate").mkdir()
        (root / "chunked" / "translate" / "0-10.json").write_text("[]", encoding="utf-8")
        (root / "marker" / "translate.done").write_text("", encoding="utf-8")
        (root / "empty" / "translate.done").write_text("", encoding="utf-8")
        videos, n_files, excluded = term_drift.scan(root)
    assert n_files == 4
    assert {v.vid: v.cls for v in videos} == {"chunked": "chunked", "marker": "one-agent"}
    assert sum(excluded.values()) == 2
    assert any(k.startswith("no marker") for k in excluded)


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print(f"ok  {name}")
    print("all term-drift tests passed")
