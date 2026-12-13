"""Unit tests for scripts/stress_audit.py — which audit tokens reach the listening list.

Run: .venv-asr/Scripts/python.exe -X utf8 tests/test_stress_audit.py   (or via pytest)
No model and no ffmpeg: only `collect` runs, over a work dir built in a temp folder. Guards the
case recovery: the audit stores a token lowercased, and the resolver reads NASA and nasa apart.
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_ROOT))
sys.path.insert(0, str(_ROOT / "scripts"))

import stress_audit  # noqa: E402


def _collect(videos: dict[str, tuple[dict, list[str]]]) -> tuple[list[dict], dict]:
    """collect() over {video id: (audit tokens, text_ru per sentence id)}."""
    with tempfile.TemporaryDirectory() as d:
        work = Path(d)
        for vid, (tokens, texts) in videos.items():
            (work / vid).mkdir()
            (work / vid / "pronounce_audit.json").write_text(
                json.dumps({"video_id": vid, "tokens": tokens}), encoding="utf-8")
            (work / vid / "translation.json").write_text(
                json.dumps([{"id": i, "text_ru": t} for i, t in enumerate(texts)]),
                encoding="utf-8")
        rows, problems = stress_audit.collect(work)
    return rows, dict(problems)


def _tok(*ids: int) -> dict:
    return {"count": len(ids), "via": "fallback", "out": "", "ids": list(ids)}


def test_case_variants_with_one_reading_are_one_row_counted_in_the_text() -> None:
    rows, _ = _collect({"a": ({"model": _tok(0, 1)}, ["Model и model.", "Снова model."])})
    assert [(r["word"], r["reading"], r["freq"], r["videos"]) for r in rows] == \
        [("model", "м+одал", 3, 1)]


def test_an_all_caps_spelling_is_read_by_letters_and_left_out() -> None:
    rows, _ = _collect({"a": ({"nasa": _tok(0)}, ["Это NASA."])})
    assert rows == []


def test_frequency_and_videos_sum_over_the_corpus_and_order_the_rows() -> None:
    rows, _ = _collect({
        "a": ({"model": _tok(0), "public": _tok(0)}, ["Model и public."]),
        "b": ({"model": _tok(0)}, ["Тут model."]),
    })
    assert [(r["n"], r["word"], r["freq"], r["videos"]) for r in rows] == \
        [(1, "Model", 2, 2), (2, "public", 1, 1)]


def test_a_stale_audit_is_counted_not_fatal() -> None:
    rows, problems = _collect({"a": ({"model": _tok(5), "public": _tok(0)}, ["Без слова."])})
    assert rows == []
    assert problems == {"id not in translation": 1, "token not in its sentences": 2}


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print(f"ok  {name}")
    print("all stress_audit tests passed")
