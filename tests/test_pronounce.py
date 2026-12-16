"""Unit tests for overdub.pronounce — direct goldens for every expansion class.

Run: .venv-asr/Scripts/python.exe tests/test_pronounce.py   (or via pytest)

DIRECT-TEST RULE: every PHRASES/WORDS entry and every fallback rule is tested here
directly; the verify round-trip can NOT catch them — both sides share this code, so a
wrong expansion self-agrees and passes unflagged.
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from overdub.normalize import normalize_for_compare, normalize_for_tts  # noqa: E402
from overdub.pronounce import (  # noqa: E402
    _ACRONYMS, _LETTER_NAMES, PHRASES, WORDS, _cmudict_reading, _from_phonemes, _load_cmudict,
    _resolve, audit_events, audit_summary, resolve_token, transliterate_en)

_ASCII_ALNUM = re.compile(r"[0-9A-Za-z]")
# Values are Cyrillic, spaces and hyphens — plus an optional Silero stress mark, which is only
# ever valid IMMEDIATELY BEFORE a vowel. Deliberately narrow: "+" anywhere else is silently
# stripped by the model's own symbol filter, so a misplaced mark would be a dictionary entry
# that looks stressed and is not. At most one mark per word (checked separately below).
_VALUE_RE = re.compile(r"^(?:[а-яё \-]|\+(?=[аеёиоуыэюя]))+$")
_VOWELS = re.compile(r"[аеёиоуыэюя]")

# through normalize_for_tts, exact match
GOLDEN = {
    # id150 ear case + apostrophe variants (phrase pass)
    "No Man's Sky": "ноу мэнс скай",
    "no man's sky": "ноу мэнс скай",
    "No Man’s Sky": "ноу мэнс скай",
    "No Man's Sky's": "ноу мэнс скай",   # possessive tail consumed — no stranded apostrophe
    "Marvel Rivals": "марвел райвалс",
    "Dark Souls": "дарк соулс",
    "Super Smash Bros": "супер смэш брос",
    # corpus games / platforms
    "Minecraft": "майнкрафт", "Valheim": "валхейм",
    "Xbox": "иксбокс", "Xbox Live": "иксбокс лайв", "Xbox One": "иксбокс уан",
    "YouTube": "ютуб", "Halo": "хейло", "Halo 3": "хейло три",
    "Call of Duty": "кол оф дьюти",
    "PvP": "пи-ви-пи", "PVP": "пи-ви-пи", "PvE": "пи-ви-и",
    "MOBA": "моба",
    "Claude": "клод", "Clawed Code": "клод код",
    # Reddit carries a manual stress: Silero's automatic guess reads "редд+ит" (probed
    # 2026-07-25). The GOLDEN is the TTS side, so the mark is expected here; the compare side
    # strips it (test_stress_mark_is_invisible_to_verify).
    "Reddit": "р+еддит", "Discord": "дискорд", "Twitch": "твитч",
    "Fortnite": "фортнайт", "Titanfall": "титанфолл",
    # of / world / half / galactic / elden are WORDS pins: the CMUdict phonemes give
    # ав / верлд / хэф / гал+эктик / +элдан
    "Deep Rock Galactic": "дип рок галактик", "Destiny": "дестини",
    "It Takes Two": "ит тейкс ту", "Overcooked": "оверкукт",
    "Space Marine": "спейс марин", "Bumble": "бамбл", "Slack": "слэк", "Steam": "стим",
    "Skyrim": "скайрим", "Fallout": "фоллаут", "Cyberpunk": "киберпанк",
    "Elden Ring": "элден ринг",
    "Warcraft": "варкрафт", "World of Warcraft": "ворлд оф варкрафт",
    # counter is read from the phonemes: the same letters, plus the dictionary's stress
    "Half-Life": "халф-лайф", "Counter-Strike": "к+аунтер-страйк",
    # tech
    "Windows": "виндовс", "Windows 11": "виндовс одиннадцать",
    "Google": "гугл", "GitHub": "гитхаб", "Python": "пайтон", "Linux": "линукс",
    "NVIDIA": "энвидиа", "Intel": "интел", "Unity": "юнити", "Unreal": "анриал",
    "Microsoft": "майкрософт", "Apple": "эппл", "Netflix": "нетфликс", "iPhone": "айфон",
    # 2026-07-25 dictionary additions — the pronounce_audit series of a 24-video batch. Goldens
    # here rather than only in the WORDS table because the batch PROVED the fallback ships these
    # wrong (херос / фасебук / тмукс / шадкн / фабл / эуро), and the round-trip verify cannot
    # catch a self-consistent wrong expansion.
    "Heroes": "хироуз", "Heroes 4": "хироуз четыре",
    "Facebook": "фейсбук", "readme": "ридми", "tmux": "тимакс",
    "shadcn": "шадсиэн", "Fable": "фейбл", "euro": "евро",
    # quoted-English function words: "In the other waters" — a closed class, so a list ends it
    "the": "зэ", "and": "энд", "other": "азер",
    # fillers / composed tokens
    "uh": "э-э", "um": "эм",
    "PS5": "пи-эс пять", "qwen3": "квен три", "F5-TTS": "эф пять-ти-ти-эс",
    "r/gamerpals": "ар/гамерпалс",
    # arch tokens are PHRASES entries — the pass-1 multiplier must never see them
    "x86": "икс восемьдесят шесть", "x64": "икс шестьдесят четыре",
    "такие как Minecraft, Valheim, uh, No Man's Sky":
        "такие как майнкрафт, валхейм, э-э, ноу мэнс скай",
}

# acronym case-gate: It/Ok must never match IT/OK; trailing-s plurals resolve through
# the singular (RU acronym reading is number-neutral); unknown all-caps plural stems are
# letter-spelled — never the rule fallback (NPCs -> нпкс was the id150 class reborn)
CASE_GUARDS = {
    "It": "ит", "it": "ит", "IT": "ай-ти",
    "Ok": "ок", "ok": "ок", "OK": "окей",
    "GPU": "джи-пи-ю", "GPUs": "джи-пи-ю", "APIs": "эй-пи-ай",
    "LLMs": "эл-эл-эм", "CPUs": "си-пи-ю",
    "NPCs": "эн-пи-си", "RPGs": "ар-пи-джи",
}

# via transliterate_en directly — snapshots against silent rule drift
FALLBACK_PINNED = {
    "clawed": "клод", "streams": "стримс", "deep": "дип", "takes": "тейкс",
    "sky": "скай", "destiny": "дестини", "space": "спейс", "fortnite": "фортнайт",
    "valheim": "валхейм", "overcooked": "оверкукт", "experience": "экспериенс",
    "gamerpals": "гамерпалс", "somewhat": "сомеуат", "galactic": "галактик",
    "rock": "рок", "counter": "каунтер", "strike": "страйк", "call": "кол",
    "half": "халф", "life": "лайф", "elden": "элден", "ring": "ринг",
    "world": "ворлд", "of": "оф", "twitch": "твитч", "google": "гугл",
    "claude": "клод", "stalker": "сталкер", "bros": "брос", "smash": "смаш",
    "quake": "квейк", "night": "найт", "know": "ноу", "the": "те",
    "DeathLoop": "дитлуп",
    # one pin per otherwise-unexercised rule — a rule with no pin is silent-drift material
    "agent": "эйджент",      # ^a(?=ge) — the base map gave аджент on 24 hits in one batch
    "builder": "билдер",     # ^bui — gave буилдер
    "build": "билд",
    "nation": "нейшн",       # a(?=tion) + tion
    "eight": "ейт",          # eigh
    "wrap": "рап",           # ^wr
    "hype": "хайп",          # y-magic-e
    "road": "роуд",          # oa
    "down": "даун",          # mid-word ow
    "rain": "рейн",          # ai
    "day": "дей",            # ay
    "they": "тей",           # ey
    "new": "нью",            # ew(?!h)
    "boy": "бой",            # oy
    "coin": "койн",          # oi
    "movie": "мови",         # ie$
    "chat": "чат",           # ch
    "phone": "фоун",         # ph
    "started": "стартед",    # (?<=[td])ed$
    "spaces": "спейсес",     # (?<=[csxz])es$
    "crypto": "крипто",      # mid-word y
    "gaming": "гейминг",     # magic-e -ing tail (established loan, not а)
    "gamer": "геймер",       # magic-e -er tail
    "league": "лиг",         # gue$ — no stray final vowel (was лигуе)
    "unique": "уник",        # que$
    # documented-miss tier: recognizable-but-wrong, each the reason a dict entry exists
    "code": "коуд",          # dict-pinned to код: magic-e gives оу
    "two": "тво",            # dict-pinned to ту: w is not silent in the rules
    "youtube": "йаутюб",     # dict-pinned to ютуб: ou -> ау mid-word
    "marine": "марайн",      # dict-pinned to марин: magic-e fires on borrowed French
    "duty": "дути",          # dict-pinned to дьюти: no soft-consonant rule
    "windows": "виндоус",    # dict-pinned to виндовс: ow(?=s$) -> оу
    "github": "джитуб",      # dict-pinned to гитхаб: g(?=i) palatalizes, th eats the seam
    "minecraft": "минекрафт",  # dict-pinned to майнкрафт: mine-e is not word-final
}

# via _resolve — words CMUdict lists are read from their phonemes. The first nine are the
# measured spelling failures (буи, фиелдс, упдейт, эксекют, алчеми, алигнмент, буттон,
# чанджс, брикинг); the rest pin the neighbouring-phoneme cases and the remaining phonemes,
# so every row of the ARPAbet table has a direct golden.
PHONEME_PINNED = {
    "buy": "бай", "fields": "филдз", "update": "апд+ейт", "execute": "+эксакют",
    "alchemy": "+элками", "alignment": "ал+айнмант", "button": "б+атан",
    "changes": "ч+ейнджаз", "breaking": "бр+ейкинг",
    "rock": "рок",           # AA -> о
    "start": "старт",        # AA before R -> а
    "finger": "ф+ингер",     # NG before G -> н, no doubled г
    "user": "+юзер",         # Y + у -> ю
    "young": "янг",          # Y + а -> я
    "york": "йорк",          # Y + о -> йо
    "early": "+эрли",        # word-initial е -> э
    "create": "кри+эйт",     # е after a vowel -> э
    "player": "пл+ейер",     # е after й stays е
    "thread": "тред",        # TH -> т
    # the phonemes no word above contains: AW HH, OY, UH, DH W, ZH V, SH
    "however": "хау+эвер", "choice": "чойс", "good": "гуд", "with": "виз",
    "vision": "в+ижан", "shell": "шел",
    "baseball": "бейсбол",   # two primary stresses (B EY1 S B AO1 L) -> no mark
    "STALKER": "ст+окер",    # all-caps past the letter-name cap is still a word
    "man's": "мэнз",         # the possessive is its own entry
}
SPELLING_TRACES = ("буи", "фиелдс", "эксекют", "алчеми")

# absent from CMUdict: these resolve exactly as they would with no dictionary file at all
NOT_IN_CMUDICT = {
    "mcp": ("letters", "эм-си-пи"),
    "tmux": ("word", "тимакс"),
    "shadcn": ("word", "шадсиэн"),
    "anthropic": ("fallback", "антропик"),
    "vercel": ("fallback", "версел"),
    "hmm": ("letters", "эйч-эм-эм"),   # listed as HH M: no vowel to read, so not a hit
}

# the plural of an acronym written in lowercase: (via, reading) of the rules, although
# CMUdict lists every one of these (айдиз, писиз, айз, +иоус, тивиз)
ACRONYM_PLURALS = {
    "ids": ("fallback", "идс"), "Ids": ("fallback", "идс"),
    "pcs": ("letters", "пи-си-эс"), "ais": ("fallback", "ейс"),
    "ios": ("fallback", "иос"), "tvs": ("letters", "ти-ви-эс"),
}

# a capital past the first letter: the lowercase of each IS a CMUdict entry
INNER_CAPITAL = {"iOS": "иос", "McDonald": "мкдоналд", "eBay": "эбей", "iPad": "ипад"}

# one spelling, several CMUdict readings: the first listing gave рак+орд / ред / лед, and an
# all-caps token never reached the dictionary at all (LEAD -> эл-и-эй-ди)
HOMOGRAPHS = {"record": "рекорд", "read": "рид", "lead": "лид"}

# the owner's ear verdict of 2026-12-16 on the most frequent stressed CMUdict readings; every
# one resolved through CMUdict before it was pinned, all-caps forms of up to six letters
# through letter names
EAR_STRESSES = {
    "engine": "+энджан", "quantum": "кв+онтам", "survivors": "серв+айверз",
    "selection": "сал+екшан", "manus": "м+ейнис", "position": "паз+ишан",
    "direction": "дер+екшан", "battle": "б+этал", "fusion": "ф+южан", "gemini": "дж+еманай",
    "center": "с+ентер", "vertices": "в+ертисиз", "bevel": "б+евал", "system": "с+истам",
    "subdivisions": "с+абдивижанз", "native": "н+ейтив", "between": "битв+ин",
    "plasma": "пл+эзма", "darkest": "д+аркаст", "collision": "кал+ижан",
    # the reading itself changed: б+едрок, ф+оутон, ст+удиоу, ф+энтаси, +эндройд before
    "bedrock": "бедрок", "photon": "ф+отон", "studio": "ст+удио", "fantasy": "ф+энтази",
    "android": "андр+оид",
}

# the possessive of a WORDS entry whose reading ends in a vowel or a non-sibilant consonant is
# the pinned reading + "с"; CMUdict lists the first three as words of their own (г+угалз,
# майкроусофтс, +эпалз), a second reading of one name
POSSESSIVES = {
    "Google": "гуглс", "Microsoft": "майкрософтс", "Apple": "эпплс",
    "NVIDIA": "энвидиас",    # all-caps: was letter-spelled as a plural-caps stem
    "Reddit": "р+еддитс",    # the stress mark of the pinned reading survives
    "record": "рекордс",
}

# a pinned reading that already ends in a sibilant takes no possessive tail: "виндовсс"
# doubled the last consonant
SIBILANT_POSSESSIVES = {
    "Windows": "виндовс", "Linux": "линукс", "Netflix": "нетфликс", "Xbox": "иксбокс",
}

# every Latin token that occurs in the four corpus translation.json files (text_ru)
CORPUS_TOKENS = [
    "PvP", "Xbox", "Claude", "Halo", "YouTube", "Call", "Clawed", "Code", "Discord",
    "Duty", "Live", "Man's", "No", "of", "PvE", "Reddit", "Sky", "Titanfall", "Bumble",
    "Deep", "Destiny", "experience", "Fortnite", "Galactic", "gamerpals", "It", "live",
    "Marine", "Marvel", "Minecraft", "MOBA", "Overcooked", "PS", "pvp", "r", "Rivals",
    "Rock", "somewhat", "Space", "streams", "Takes", "Twitch", "Two", "uh", "Valheim",
    "H", "I", "Slack",
]

EDGE_TOKENS = ["Man's", "F5-TTS", "qwen3", "PS5", "DeathLoop", "STALKER", "r"]

# NON-corpus adversarial tokens: acronym plurals and vowel-less leaks that once bypassed
# every guard (NPCs -> нпкс, brb -> брб) — _resolve must letter-spell all of these
ADVERSARIAL_TOKENS = ["LLMs", "PCs", "TVs", "SSDs", "NPCs", "RPGs", "brb", "hmm", "tbh", "mp3"]


def test_golden():
    for src, expected in GOLDEN.items():
        got = normalize_for_tts(src)
        assert got == expected, f"{src!r} -> {got!r}, expected {expected!r}"


def test_case_guards():
    for src, expected in CASE_GUARDS.items():
        got = normalize_for_tts(src)
        assert got == expected, f"{src!r} -> {got!r}, expected {expected!r}"


def test_fallback_pinned():
    for src, expected in FALLBACK_PINNED.items():
        got = transliterate_en(src)
        assert got == expected, f"{src!r} -> {got!r}, expected {expected!r}"


def test_cmudict_words_are_read_from_phonemes():
    for src, expected in PHONEME_PINNED.items():
        via, got = _resolve(src)
        assert via == "cmudict", f"{src!r} resolved via {via!r}"
        assert got == expected, f"{src!r} -> {got!r}, expected {expected!r}"
        assert not any(t in got.replace("+", "") for t in SPELLING_TRACES), f"{src!r} -> {got!r}"
    assert "к" in _resolve("alchemy")[1] and "ч" not in _resolve("alchemy")[1]


def test_words_outside_cmudict_keep_their_old_route():
    for src, (via, spoken) in NOT_IN_CMUDICT.items():
        assert _cmudict_reading(src) is None, f"{src!r} unexpectedly read from CMUdict"
        assert _resolve(src) == (via, spoken), f"{src!r} -> {_resolve(src)!r}"
    for src in ("anthropic", "vercel"):
        assert _resolve(src)[1] == transliterate_en(src)


def test_an_acronym_in_lowercase_is_never_read_from_cmudict():
    # CMUdict lists "ok" as OW1 K EY1: taken, it would give Ok a reading (оукей) that is
    # neither the acronym's (окей) nor the case-gated word's (ок). Holds for the whole table,
    # and for the plural of every entry — "ids" is listed too (айдиз), and is still id + s.
    for acr in _ACRONYMS:
        for tok in (acr.lower(), acr.capitalize(), acr.lower() + "s", acr.capitalize() + "s"):
            assert _resolve(tok)[0] != "cmudict", f"{tok!r} -> {_resolve(tok)!r}"
    assert _cmudict_reading("ok") == "оукей"      # the entries exist; the resolver skips them
    assert _cmudict_reading("ids") == "айдиз"
    for tok, expected in ACRONYM_PLURALS.items():
        assert _resolve(tok) == expected, f"{tok!r} -> {_resolve(tok)!r}"


def test_a_capital_inside_a_token_keeps_it_away_from_cmudict():
    # "ios", "mcdonald", "ebay", "ipad" are all dictionary entries; the tokens are names
    # assembled from parts, and the rules split them at the capital as they always did.
    for tok, spoken in INNER_CAPITAL.items():
        assert _cmudict_reading(tok.lower()) is not None, f"{tok!r}: no entry, nothing tested"
        assert _resolve(tok) == ("fallback", spoken), f"{tok!r} -> {_resolve(tok)!r}"
        assert spoken == transliterate_en(tok)
    # one leading capital, or capitals throughout, is still an ordinary word
    assert _resolve("Button") == ("cmudict", "б+атан")
    assert _resolve("STALKER")[0] == "cmudict"


def test_a_homograph_has_one_pinned_reading_in_any_case():
    for word, spoken in HOMOGRAPHS.items():
        for tok in (word, word.capitalize(), word.upper()):
            assert _resolve(tok) == ("word", spoken), f"{tok!r} -> {_resolve(tok)!r}"
            assert resolve_token(tok) == spoken
            assert resolve_token(tok + "s") == spoken + "с", f"{tok}s -> {resolve_token(tok + 's')!r}"
        assert resolve_token(word.upper() + "S") == spoken + "с"
    assert normalize_for_tts("Record, read и lead.") == "рекорд, рид и лид."


def test_a_stress_fixed_by_ear_is_pinned_in_any_case():
    for word, spoken in EAR_STRESSES.items():
        for tok in (word, word.capitalize(), word.upper()):
            assert _resolve(tok) == ("word", spoken), f"{tok!r} -> {_resolve(tok)!r}"
        sibilant_end = word in ("survivors", "vertices", "subdivisions", "manus")
        tail = "" if sibilant_end else "с"
        assert resolve_token(word + "'s") == spoken + tail
    assert resolve_token("engines") == "+энджанс"
    assert normalize_for_tts("Studio и Android.") == "ст+удио и андр+оид."


def test_the_possessive_of_a_pinned_word_keeps_the_pinned_reading():
    for word, spoken in POSSESSIVES.items():
        for tok in (word, word.lower(), word.upper()):
            for tail in ("'s", "’s", "'S"):
                assert _resolve(tok + tail) == ("word", spoken), \
                    f"{tok + tail!r} -> {_resolve(tok + tail)!r}"
        assert not resolve_token(word).endswith(("с", "з", "ш", "ж", "ч", "щ", "ц"))
        assert resolve_token(word + "'s") == resolve_token(word) + "с"
    # one name, one reading inside one phrase — exact, because "гугл" is inside "гуглс"
    assert normalize_for_tts("У Google и у Google's продукта.") == "У гугл и у гуглс продукта."
    assert normalize_for_tts("У Google и у Google’s продукта.") == "У гугл и у гуглс продукта."
    # a word outside WORDS keeps its own route
    assert _resolve("man's") == ("cmudict", "мэнз")
    assert _resolve("IT's") == ("acronym", "ай-ти")


def test_the_possessive_of_a_pinned_word_on_a_sibilant_takes_no_tail():
    for word, spoken in SIBILANT_POSSESSIVES.items():
        assert resolve_token(word) == spoken
        for tok in (word, word.lower(), word.upper()):
            for tail in ("'s", "’s", "'S"):
                assert _resolve(tok + tail) == ("word", spoken), \
                    f"{tok + tail!r} -> {_resolve(tok + tail)!r}"
    assert normalize_for_tts("Windows's ядро и Linux's.") == "виндовс ядро и линукс."


def test_stress_mark_sits_on_the_vowel_cmudict_stresses():
    # alignment is AH0 L AY1 N M AH0 N T: the mark belongs to the SECOND vowel, "ай".
    # execute is EH1 K S AH0 K Y UW2 T: the first vowel, and the secondary stress gets none.
    assert _load_cmudict()["alignment"] == "AH0 L AY1 N M AH0 N T"
    assert _resolve("alignment")[1] == "ал+айнмант"
    assert _load_cmudict()["execute"] == "EH1 K S AH0 K Y UW2 T"
    assert _resolve("execute")[1] == "+эксакют"
    # one vowel: nothing to choose, no mark
    assert "+" not in _resolve("buy")[1] and "+" not in _resolve("fields")[1]


def test_every_cmudict_reading_is_speakable():
    # Over the WHOLE dictionary, not a sample: Silero's symbol filter silently drops a "+" that
    # is not directly before a vowel, and a reading without a vowel is the скй class. An entry
    # that cannot be read must come back as None so the token falls through to the rules.
    for word, phones in _load_cmudict().items():
        got = _from_phonemes(phones)
        if got is None:
            continue
        assert _VALUE_RE.fullmatch(got) and " " not in got and "-" not in got, f"{word!r} -> {got!r}"
        assert _VOWELS.search(got) and got.count("+") <= 1, f"{word!r} -> {got!r}"


def test_importing_the_module_does_not_read_the_dictionary():
    # A fresh interpreter, because any earlier test in this process may have loaded it already.
    # Dictionary and acronym hits must not load it either — only a token that reaches CMUdict.
    code = ("import overdub.normalize as n, overdub.pronounce as p\n"
            "assert p._cmudict_cache is None, 'read at import'\n"
            "n.normalize_for_tts('Reddit, GPU и 5 fps')\n"
            "assert p._cmudict_cache is None, 'read for a dictionary hit'\n"
            "n.normalize_for_tts('button')\n"
            "assert p._cmudict_cache, 'not read when needed'\n")
    done = subprocess.run([sys.executable, "-X", "utf8", "-c", code], capture_output=True,
                          text=True, encoding="utf-8",
                          cwd=Path(__file__).resolve().parents[1])
    assert done.returncode == 0, done.stderr


def test_audit_tells_a_looked_up_reading_from_an_invented_one():
    text = "Нажми button в vercel через mcp и Reddit."
    assert audit_events(text) == [("button", "cmudict", "б+атан"),
                                  ("vercel", "fallback", "версел"),
                                  ("mcp", "letters", "эм-си-пи")]      # Reddit: WORDS, no event
    tokens = audit_summary("v", [{"id": 0, "text_ru": text}, {"id": 1, "text_ru": "button"}])["tokens"]
    assert list(tokens) == ["vercel", "mcp", "button"]                 # invented readings first
    assert tokens["button"] == {"count": 2, "via": "cmudict", "out": "б+атан", "ids": [0, 1]}


def test_audit_reads_a_dotted_token_as_the_normalizer_does():
    # inside a dotted token .io and .ok are acronym readings, not readings invented from the
    # spelling; an audit that resolved them alone would report "ио" and "ок", which never ship
    assert audit_events("Откройте claude.io и res.ok") == [("res", "cmudict", "рейз")]
    assert normalize_for_tts("claude.io и res.ok") == "клод точка ай-о и рейз точка окей"


def test_stress_mark_is_invisible_to_verify():
    """A stress mark must change synthesis and NOTHING else.

    The round-trip compares an ASR hypothesis (never contains "+") against the normalized
    reference, and the punctuation pass turns non-word chars into SPACES — so without an
    explicit strip, "р+еддит" would compare as two tokens and a CORRECT reading would score
    as a defect. This is the one failure mode of dictionary stress marks, and it is silent."""
    assert "+" not in normalize_for_compare("На Reddit это обсуждали.")
    assert normalize_for_compare("На Reddit это обсуждали.") == \
           normalize_for_compare("На реддит это обсуждали.")
    # and the TTS side still carries it, or the mark would be pointless
    assert "+" in normalize_for_tts("На Reddit это обсуждали.")
    # the same holds for a mark that comes from CMUdict, word-initial included
    assert normalize_for_compare("Нажми button и execute.") == "нажми батан и эксакют"


def test_data_invariants():
    for table in (PHRASES, WORDS, _ACRONYMS, _LETTER_NAMES):
        for k, v in table.items():
            assert v and _VALUE_RE.fullmatch(v), f"bad value {k!r} -> {v!r}"
            for word in v.split():                 # one stress per word: two marks is not a
                assert word.count("+") <= 1, f"multiple stress marks in {k!r} -> {v!r}"
    for k in PHRASES:
        assert k == k.lower() and "," not in k and "  " not in k, f"bad phrase key {k!r}"
    for k in WORDS:
        assert k == k.lower(), f"WORDS key not lowercase: {k!r}"
    shadowed = set(WORDS) & {k.lower() for k in _ACRONYMS}
    assert not shadowed, f"WORDS must not shadow the acronym case-gate: {shadowed}"


def test_corpus_tokens_pronounceable():
    # structural anti-скй: over the corpus inventory AND adversarial non-corpus leaks,
    # no output word >= 2 chars may be vowel-less (2-char clusters like мп count too)
    for tok in CORPUS_TOKENS + ADVERSARIAL_TOKENS:
        out = normalize_for_tts(tok)
        for w in re.findall(r"[а-яё]+", out.lower()):
            assert len(w) < 2 or _VOWELS.search(w), f"{tok!r} -> {out!r}: vowel-less {w!r}"


def test_no_ascii_and_idempotent():
    for src in list(GOLDEN) + list(CASE_GUARDS) + CORPUS_TOKENS + EDGE_TOKENS + ADVERSARIAL_TOKENS:
        once = normalize_for_tts(src)
        assert not _ASCII_ALNUM.search(once), f"{src!r} left ascii alnum: {once!r}"
        assert normalize_for_tts(once) == once, f"not idempotent: {src!r} -> {once!r}"


def test_compare_convergence():
    # why verify keeps working when whisper emits the Latin brand verbatim:
    # both sides converge through the same dictionary/rules
    assert (normalize_for_compare("Xbox Live или PS5")
            == normalize_for_compare("иксбокс лайв или пи-эс пять"))
    assert normalize_for_compare("No Man's Sky") == normalize_for_compare("ноу мэнс скай")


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
