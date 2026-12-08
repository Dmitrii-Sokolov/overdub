"""Unit tests for overdub.normalize — no live LLM, pure functions.

Run: .venv-asr/Scripts/python.exe tests/test_normalize.py   (or via pytest)
Invariants: EN->RU snapshots, idempotency, Cyrillic-only output, verify-coupling no-op.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from overdub.normalize import normalize_for_compare, normalize_for_tts  # noqa: E402

_ASCII_ALNUM = re.compile(r"[0-9A-Za-z]")

SNAPSHOTS = {
    "GPU": "джи-пи-ю",
    "AI": "эй-ай",
    "API": "эй-пи-ай",
    "x2": "в два раза",
    "2x": "в два раза",
    "24/7": "круглосуточно",
    "50%": "пятьдесят процентов",
    "12 GB": "двенадцать гигабайт",
    "500 ms": "пятьсот миллисекунд",
    "2 ms": "две миллисекунды",          # feminine unit fixup: два -> две
    "RTX 4080": "эр-ти-икс четыре тысячи восемьдесят",
    "2021": "две тысячи двадцать один",
    "$5": "пять долларов",
    "1 доллар": "один доллар",
    # NxM must NOT read as a multiplier ("в 1080 раз"): 0b splits AFTER pass 1, so the
    # multiplier's own digit guards reject the glued shape (Latin goldens live in
    # test_pronounce.py — this row pins the normalize-level pass ordering)
    "1920x1080": "одна тысяча девятьсот двадцать экс одна тысяча восемьдесят",
}

IDEMPOTENT_INPUTS = [
    "The RTX 4080 has 12 GB of VRAM and is 2x faster, up to 50%.",
    "Модель qwen3:14b занимает 9 GB видеопамяти.",
    "Это обычное русское предложение без цифр.",
    "GPU, CPU и 24/7 нагрузка при 90°C.",
    "",
    "Цена $100 или €90 за 3.5 часа.",
    "Бюджет $1,999, объём 10 000 записей, до 1,000,000 строк.",
    "Разгон 3.5-4.5 GHz, рост 10-20% и ось х при 90° севернее.",
    "Зайдите на claude.ai, откройте skill.md и web3.js, поле transform.position.",
    "В 90-х, в 1990-е и в 2000-х, в 90х годах было 10х быстрее.",
]


def test_snapshots():
    for src, expected in SNAPSHOTS.items():
        got = normalize_for_tts(src)
        assert got == expected, f"{src!r} -> {got!r}, expected {expected!r}"


def test_no_ascii_alnum_in_output():
    for src in list(SNAPSHOTS) + IDEMPOTENT_INPUTS:
        got = normalize_for_tts(src)
        assert not _ASCII_ALNUM.search(got), f"{src!r} left ascii alnum: {got!r}"


def test_idempotent():
    for src in IDEMPOTENT_INPUTS + list(SNAPSHOTS):
        once = normalize_for_tts(src)
        twice = normalize_for_tts(once)
        assert once == twice, f"not idempotent: {src!r}\n once={once!r}\n twice={twice!r}"


def test_verify_coupling_is_noop():
    # text_tts = normalize_for_tts(text_ru); the verify no-op guarantee is that re-normalizing
    # text_tts changes nothing, so both sides of the comparison pass through identical code.
    for text_ru in ["У RTX 4080 12 ГБ видеопамяти.", "Это в 2 раза быстрее.", "Обычный текст."]:
        text_tts = normalize_for_tts(text_ru)
        assert normalize_for_tts(text_tts) == text_tts
        assert normalize_for_compare(text_tts) == normalize_for_compare(text_tts)


def test_compare_strips_case_punct_yo():
    a = normalize_for_compare("Ёлка, ёж!")
    b = normalize_for_compare("елка еж")
    assert a == b, f"{a!r} != {b!r}"


def test_plural_agreement():
    assert normalize_for_tts("1 GB") == "один гигабайт"
    assert normalize_for_tts("3 GB") == "три гигабайта"
    assert normalize_for_tts("5 GB") == "пять гигабайт"


def test_thousands_separators_keep_magnitude():
    # verify is BLIND to magnitude bugs (both sides share the normalizer) -> test directly
    assert normalize_for_tts("$1,999") == "одна тысяча девятьсот девяносто девять долларов"
    assert normalize_for_tts("10 000") == "десять тысяч"
    assert normalize_for_tts("1,000,000") == "один миллион"
    assert normalize_for_tts("стоит $2 999.") == "стоит две тысячи девятьсот девяносто девять долларов."
    # a grouped number must NOT be misread as a decimal (no "целых")
    assert "целых" not in normalize_for_tts("$1,999")
    # a real decimal comma survives the grouping collapse
    assert normalize_for_tts("ускорение 3,5 раза") == "ускорение три целых пять раза"


def test_decimal_range_not_shredded():
    assert normalize_for_tts("10-20") == "от десять до двадцать"
    assert normalize_for_tts("3.5-4.5") == "от три целых пять до четыре целых пять"
    # the old bug produced "три.от пять до четыре.пять" — guard against regression
    assert "." not in normalize_for_tts("3.5-4.5")


def test_cyrillic_not_mangled():
    # Cyrillic 'х' is not a multiplier; the digit is still spelled, the 'х' is preserved
    assert normalize_for_tts("по оси х 5") == "по оси х пять"
    # Celsius letter must not eat the leading letter of the next Russian word
    assert normalize_for_tts("было 90° севернее") == "было девяносто градусов севернее"
    assert normalize_for_tts("при 90°C воды") == "при девяносто градусов цельсия воды"


def test_dot_inside_latin_token_is_spoken():
    # a dot left between two letters reads as a sentence end: a pause and a falling tone mid-phrase
    glued_dot = re.compile(r"[^\W\d_]\.[^\W\d_]")
    cases = {
        "claude.ai": "клод точка эй-ай",          # the acronym reading, not the lowercase "ей"
        "anthropic.com": "антропик точка ком",
        "importai.substack.com": "импортей точка субстак точка ком",
        "steam.io": "стим точка ай-о",
        "claude.json": "клод точка джейсон",
        "web3.js": "веб три точка джей-эс",       # a digit inside the token keeps the dot spoken
        "Зайдите на claude.ai.": "Зайдите на клод точка эй-ай.",
    }
    for src, expected in cases.items():
        got = normalize_for_tts(src)
        assert got == expected, f"{src!r} -> {got!r}, expected {expected!r}"
    # every other part reads exactly as the same word standing alone
    for src in ["skill.md", "transform.position", "i.uv.x"]:
        got = normalize_for_tts(src)
        parts = " точка ".join(normalize_for_tts(p) for p in src.split("."))
        assert got == parts, f"{src!r} -> {got!r}, expected {parts!r}"
    for src in list(cases) + ["skill.md", "transform.position", "CLAUDE.md и Three.js"]:
        got = normalize_for_tts(src)
        assert not glued_dot.search(got), f"{src!r} kept a dot between letters: {got!r}"


def test_dot_rule_leaves_numbers_and_initials_alone():
    assert normalize_for_tts("3.5") == "три целых пять"
    assert normalize_for_tts("v1.2") == "ви один целых два"
    # a token of single letters is an abbreviation, not a domain or a field access
    assert normalize_for_tts("в 9 a.m.") == "в девять эй.эм."
    assert "точка" not in normalize_for_tts("U.S.")


def test_unit_after_range_reads_as_after_one_number():
    single = normalize_for_tts("4.5 GHz")
    assert single == "четыре целых пять гигагерца"
    assert normalize_for_tts("3.5-4.5 GHz") == "от три целых пять до " + single
    assert normalize_for_tts("10-20 GB") == "от десять до двадцать гигабайт"
    assert normalize_for_tts("5-10 fps") == "от пять до десять кадров в секунду"


def test_percent_range():
    for src in ["10-20%", "10–20%"]:
        got = normalize_for_tts(src)
        assert got == "от десять до двадцать процентов", f"{src!r} -> {got!r}"
    assert normalize_for_tts("рост 10-21%.") == "рост от десять до двадцать один процент."
    # a currency sign in front keeps the range rule off: it would strand the sign in the output
    assert "$" not in normalize_for_tts("$10-20")
    # a dash set off by spaces is punctuation here: "the eleventh has 34%", not "from 11 to 34%"
    assert (normalize_for_tts("у модели 11 — 34%, у другой — 17%")
            == "у модели одиннадцать — тридцать четыре процента, у другой — семнадцать процентов")


def test_decades():
    cases = {
        "90-х": "девяностых",
        "90-е": "девяностые",
        "1990-х": "тысяча девятьсот девяностых",
        "1950-е годы": "тысяча девятьсот пятидесятые годы",
        "2010-х": "две тысячи десятых",
        "2000-х": "двухтысячных",
        "с 40-х по 60-е": "с сороковых по шестидесятые",
        "в 90х годах": "в девяностых годах",
        "90е годы": "девяностые годы",
    }
    for src, expected in cases.items():
        got = normalize_for_tts(src)
        assert got == expected, f"{src!r} -> {got!r}, expected {expected!r}"


def test_decade_rule_leaves_other_shapes_alone():
    # no hyphen and no "год..." after it: the letter is not a decade ending
    assert normalize_for_tts("10х быстрее") == "десятьх быстрее"
    assert "девяностых" not in normalize_for_tts("в 90х раз")
    # not a round decade: an ordinal ("51-е место"), read as before
    assert normalize_for_tts("51-е место") == "пятьдесят один-е место"
    assert normalize_for_tts("300-е место") == "триста-е место"
    # a longer case ending is another word form
    assert "девяностых" not in normalize_for_tts("90-ми")


def test_range_of_decades_reads_both_ends_as_decades():
    cases = {
        "в 80-90-х годах": "в восьмидесятых-девяностых годах",
        "1980-90-х": "тысяча девятьсот восьмидесятых-девяностых",
        "1980-1990-х": "тысяча девятьсот восьмидесятых-тысяча девятьсот девяностых",
        "50–60-е годы": "пятидесятые-шестидесятые годы",
        "в 80-90х годах": "в восьмидесятых-девяностых годах",
    }
    for src, expected in cases.items():
        got = normalize_for_tts(src)
        assert got == expected, f"{src!r} -> {got!r}, expected {expected!r}"
    # only a decade in front joins the range: 85 is not one, and reads as a number
    assert normalize_for_tts("85-90-х") == "восемьдесят пять-девяностых"


def test_model_number_with_a_case_ending_is_not_a_decade():
    # a four-digit decade is a year; a GPU model keeps the reading it had without the rule
    cases = {
        "обе 3080-х карты": "обе три тысячи восемьдесят-х карты",
        "RTX 3080-х": "эр-ти-икс три тысячи восемьдесят-х",
        "4090-е": "четыре тысячи девяносто-е",
        "GTX 1080-х": "джи-ти-икс одна тысяча восемьдесят-х",
        "RTX 2080-х": "эр-ти-икс две тысячи восемьдесят-х",
    }
    for src, expected in cases.items():
        got = normalize_for_tts(src)
        assert got == expected, f"{src!r} -> {got!r}, expected {expected!r}"
    # the years on both edges of the window still read as decades
    assert normalize_for_tts("1710-х") == "тысяча семьсот десятых"
    assert normalize_for_tts("2050-х") == "две тысячи пятидесятых"


def test_number_glued_to_a_letter_is_not_a_decade():
    # a model name ("Galaxy S20", "A50") keeps the reading it had without the rule, and the
    # letter stays a word of its own
    cases = {
        "S20-е": "эс двадцать-е",
        "на A50-х": "на эй пятьдесят-х",
        "S20-х годов": "эс двадцать-х годов",
        "S20х годах": "эс двадцатьх годах",
        "Т90-х": "Тдевяносто-х",                      # a Cyrillic letter glues the same way
        # the number a dash joins to the model is not half a decade range either
        "S10-20-х": "эс от десять до двадцать-х",
    }
    for src, expected in cases.items():
        got = normalize_for_tts(src)
        assert got == expected, f"{src!r} -> {got!r}, expected {expected!r}"
    assert normalize_for_tts("на Galaxy S20-е").endswith(" эс двадцать-е")
    # a model name in front of a decade, set off by a space or a word, does not switch it off
    assert normalize_for_tts("PS5 20-х годов") == "пи-эс пять двадцатых годов"
    assert normalize_for_tts("MP3-плеер 90-х") == "эм-пи три-плеер девяностых"


def _run() -> int:
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    failed = 0
    for t in tests:
        try:
            t()
            print(f"  ok   {t.__name__}")
        except AssertionError as e:
            failed += 1
            print(f"  FAIL {t.__name__}: {e}")
    print(f"\n{len(tests) - failed}/{len(tests)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(_run())
