"""Unit tests for scripts/narrate.py — what it refuses before the first synthesis call.

Run: .venv-asr/Scripts/python.exe -X utf8 tests/test_narrate.py   (or via pytest)
No model and no ffmpeg: the engine factory is stubbed, and the tests that reach `main` assert it
was never called. Guards the two inputs that used to cost the mp3: a sentence longer than the
engine takes (an exception in the middle of the synthesis loop) and a character the engine
deletes (an mp3 with the word missing under a clean log).
"""

from __future__ import annotations

import contextlib
import io
import sys
import tempfile
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_ROOT))
sys.path.insert(0, str(_ROOT / "scripts"))

import narrate  # noqa: E402

_WORDS = "модель проверяют на новых задачах и сравнивают ответы с работой людей "


def _sentence(n: int) -> str:
    """Exactly n characters of spoken-set text with no sentence end inside."""
    body = (_WORDS * (n // len(_WORDS) + 1))[:n]
    return body[:-1] + "а"


def _run_main(text: str) -> tuple[object, str, list]:
    """main() over `text` with the engine factory stubbed: (exit code or message, stdout,
    the factory's calls)."""
    built: list = []
    saved_argv, saved_build = sys.argv, narrate.build_engine
    narrate.build_engine = lambda cfg: built.append(cfg)
    out = io.StringIO()
    try:
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "talk.narration.txt"
            path.write_text(text, encoding="utf-8")
            sys.argv = ["narrate.py", str(path)]
            with contextlib.redirect_stdout(out):
                try:
                    code = narrate.main()
                except SystemExit as e:
                    code = e.code
    finally:
        sys.argv, narrate.build_engine = saved_argv, saved_build
    return code, out.getvalue(), built


# --- length ------------------------------------------------------------------------------------

def test_a_sentence_at_the_limit_is_spoken() -> None:
    assert narrate.unspeakable(_sentence(narrate.MAX_SENTENCE_CHARS)) is None


def test_a_sentence_over_the_limit_is_refused_and_told_to_split() -> None:
    why = narrate.unspeakable(_sentence(narrate.MAX_SENTENCE_CHARS + 1))
    assert why is not None
    assert "split" in why and str(narrate.MAX_SENTENCE_CHARS) in why


def test_the_limit_leaves_room_for_a_packed_chunk() -> None:
    # split_chunks packs sentences up to MAX_CHARS; a limit below it would refuse its own output.
    assert narrate.MAX_SENTENCE_CHARS >= narrate.MAX_CHARS


def test_an_overlong_sentence_reaches_the_check_as_one_chunk() -> None:
    long = _sentence(3000) + "."
    chunks = [c for c, _ in narrate.split_chunks(f"Короткое начало. {long} Короткий конец.")]
    assert long in chunks


def test_main_exits_on_an_overlong_sentence_before_the_engine_is_built() -> None:
    code, out, built = _run_main(f"Короткое начало. {_sentence(3000)}. Короткий конец.")
    assert built == []
    assert isinstance(code, str) and "1 chunk(s)" in code
    assert "[refused]" in out and "split" in out


# --- characters --------------------------------------------------------------------------------

def test_every_character_the_engine_deletes_is_named() -> None:
    for ch in "%№/«»\"()":
        why = narrate.unspeakable(f"Рост до сорока {ch} за год.")
        assert why is not None and ch in why, ch


def test_found_characters_are_listed_once_each_in_order() -> None:
    why = narrate.unspeakable("Сорок % роста (и ещё пять %) в приказе № семь.")
    assert why is not None
    assert why.count("%") == 1
    assert why.index("%") < why.index("(") < why.index(")") < why.index("№")


def test_latin_and_digits_are_named_too() -> None:
    assert "G" in (narrate.unspeakable("Это модель GPT.") or "")
    assert "7" in (narrate.unspeakable("Это было 7 мая.") or "")


def test_the_whole_spoken_set_passes() -> None:
    text = "Ёж и ёлка — это всё: да; нет… Кое-что – и М+ета, правда? Да!"
    assert narrate.unspeakable(text) is None


def test_a_rewrite_by_the_normalizer_is_still_refused() -> None:
    why = narrate.unspeakable("Два + два.")
    assert why is not None and "плюс" in why


def test_main_exits_on_a_deleted_character_before_the_engine_is_built() -> None:
    code, out, built = _run_main("Рост доходит до сорока % за год.\n\nВторой абзац без помех.")
    assert built == []
    assert isinstance(code, str) and "1 chunk(s)" in code
    assert "%" in out


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print(f"ok  {name}")
    print("all narrate tests passed")
