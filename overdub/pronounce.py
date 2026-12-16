"""Latin / proper-noun pronunciation: phrase dict + word dict + CMUdict phonemes + rule
transliteration.

Pure and deterministic. The tables are module-level data compiled at import; the one piece
of I/O is data/cmudict.dict, read once, on the first token that gets past the dictionaries
and letter names — importing this module never opens it. normalize.py
wires this in as pass 0a (phrases, then the dots inside dotted tokens), pass 0b
(letter<->digit seams) and the pass-6 token
resolver; normalize_for_compare calls normalize_for_tts, so the verify stage and the
synthesize reseed loop inherit IDENTICAL resolution on both sides automatically.

Resolution chain (first hit wins): PHRASES -> WORDS -> plural or possessive tail of a
WORDS entry -> _ACRONYMS
(case-gated, trailing-S plurals resolve through the singular) -> letter names (single /
unknown all-caps / all-caps plural stems) -> CMUdict (the word's phonemes, not its
spelling) -> transliterate_en (rules, for what CMUdict does not list: brands, neologisms;
vowel-less rule output is letter-spelled instead — the net that keeps the скй class out).

SAFETY-CRITICAL: verify normalizes both sides with this same data, so a wrong dictionary
expansion self-agrees and passes unflagged (corpus proof: broken-translit sims sat at
0.93-0.97, only id189 ever flagged); every PHRASES/WORDS entry, every phoneme of the
CMUdict table and every fallback rule is gated ONLY by the direct goldens in
tests/test_pronounce.py — the round-trip cannot catch them.

Accepted irregularity: the rule fallback targets *pronounceable and recognizable*, not
correct — минекрафт/тво/йаутюб-class misses are dictionary work. The vowel-less cluster
(sky -> скй, the id150 ear class) IS structurally excluded: acronym plurals (GPUs/LLMs)
resolve through the singular, unknown all-caps plural stems (NPCs) are letter-spelled,
and any rule output without a Cyrillic vowel (brb/hmm) is letter-spelled instead
(tested, incl. adversarial non-corpus tokens). Ceiling ~55 rules; anything needing
context beyond "position + neighbor" goes to the dict.
"""

from __future__ import annotations

import re
from pathlib import Path

# --- multiword names, replaced on RAW text (pass 0a) ---------------------------
# Policy: a phrase earns a slot ONLY when word-by-word resolution (WORDS + rules) cannot
# produce the target. Composable titles (call of duty, xbox live, it takes two, deep rock
# galactic, half-life, counter-strike, world of warcraft, ...) are pinned by goldens
# instead. Keys: lowercase, single-spaced, "'" for apostrophes (digits allowed — pass 0a
# runs before every numeric pass).
PHRASES = {
    "no man's sky": "ноу мэнс скай",        # id150 ear case; composition impossible (no->но, mans->манс)
    "marvel rivals": "марвел райвалс",      # rivals not rule-reachable (ривалс)
    "dark souls": "дарк соулс",             # souls not rule-reachable (саулс)
    "super smash bros": "супер смэш брос",  # corpus id19; смэш not rule-reachable (смаш)
    # arch tokens: pass 1 would misread the glued x-digit shape as a multiplier ("в 86 раз")
    "x86": "икс восемьдесят шесть",
    "x64": "икс шестьдесят четыре",
}

# a possessive tail after the phrase is consumed and DROPPED ("No Man's Sky's" must not
# strand an apostrophe in text_tts); the trailing boundary also rejects 'x-suffix shapes
_PHRASE_RE = re.compile(
    "(?<![A-Za-z0-9])(?:" + "|".join(
        re.escape(k).replace("'", "['’]")
        for k in sorted(PHRASES, key=len, reverse=True)       # longest-match-first
    ) + ")(?:['’]s)?(?!['’]?[A-Za-z0-9])",
    re.IGNORECASE,
)


def _phrase_sub(m: re.Match) -> str:
    key = m.group(0).lower().replace("’", "'")
    if key not in PHRASES and key.endswith("'s"):
        key = key[:-2]                                        # consumed possessive tail
    return PHRASES[key]


def replace_phrases(text: str) -> str:
    return _PHRASE_RE.sub(_phrase_sub, text)


# --- single-word dictionary ----------------------------------------------------
# Keys lowercase single words, values lowercase Cyrillic. No key may shadow an _ACRONYMS
# case-gate (no it/id/os/ai/pc/tv/ok/io). Leaked open-class English (somewhat, experience,
# gamerpals, ...) is NOT dictionary material — the rule fallback owns the unbounded tail.
# Soft cap ~150 entries; growth beyond that means the fallback needs fixing, not the dict.
# Entries marked (=) also match the rules — insurance pins against silent rule drift.
WORDS = {
    # corpus games / platforms (established RU usage)
    "youtube": "ютуб", "xbox": "иксбокс", "halo": "хейло", "minecraft": "майнкрафт",
    "valheim": "валхейм",    # (=)
    "fortnite": "фортнайт",  # (=)
    "titanfall": "титанфолл", "destiny": "дестини",  # destiny (=)
    "overcooked": "оверкукт",  # (=)
    "runescape": "рунескейп",   # camelCase "RuneScape" rules to рюнскейп (magic-e on Rune);
                                # the translate prompt now mandates exactly that casing
    "skyrim": "скайрим", "fallout": "фоллаут", "cyberpunk": "киберпанк",
    "warcraft": "варкрафт",  # (=)
    "steam": "стим",    # (=)
    "twitch": "твитч",  # (=)
    "discord": "дискорд",  # (=)
    "reddit": "р+еддит",   # (=) manual stress: Silero's automatic one reads "редд+ит" (probed
                           # 2026-07-25 — marked and auto renders differ; on "кроссинг" they
                           # agree, so the mark is only worth spending where auto is wrong)
    "bumble": "бамбл", "slack": "слэк", "netflix": "нетфликс",  # netflix (=)
    # title parts / high-frequency leaks
    "live": "лайв",  # (=)
    "sky": "скай",   # (=)
    "duty": "дьюти", "code": "код", "space": "спейс",  # space (=)
    "marine": "марин", "two": "ту", "one": "уан",
    "stream": "стрим",  # (=)
    "moba": "моба", "pvp": "пи-ви-пи", "pve": "пи-ви-и",
    "uh": "э-э", "um": "эм",           # EN hesitation -> RU filler, keeps slot timing
    # tech
    "claude": "клод",  # (=)
    "windows": "виндовс", "google": "гугл",  # google (=)
    "github": "гитхаб",                # rules give джитуб (g before i palatalizes)
    "python": "пайтон", "linux": "линукс",  # linux (=)
    "nvidia": "энвидиа",               # spoken form; dict-first beats 6-cap letter-spelling
    "intel": "интел",  # (=)
    "unity": "юнити", "unreal": "анриал", "microsoft": "майкрософт",
    "apple": "эппл", "iphone": "айфон",
    # 2026-07-25, from the pronounce_audit series of a 24-video batch (1587 fallback events, 653
    # distinct tokens). ONLY proper nouns and closed-class function words are here — the rule
    # fallback still owns the open-class tail, per the WORDS contract above. Each line names what
    # the fallback said, because that is the evidence the entry exists.
    "heroes": "хироуз",       # rules: херос — the Heroes of Might and Magic series, 50 hits
    "facebook": "фейсбук",    # rules: фасебук
    "readme": "ридми",        # rules: ридм (and ар-и-эй-ди-эм-и when written README)
    "tmux": "тимакс",         # rules: тмукс
    "shadcn": "шадсиэн",      # rules: шадкн — the component library, spoken as shad-c-n
    "fable": "фейбл",         # rules: фабл — the Claude model and the game
    "euro": "евро",           # rules: эуро
    # Function words: they reach TTS only when a whole English title/phrase is quoted verbatim
    # ("executable code actions", "In the other waters") — a closed class, so a fixed list ends
    # it, unlike the open-class words around them.
    "the": "зэ",              # rules: те
    "and": "энд",             # rules: анд
    "to": "ту",               # rules: то
    "other": "азер",          # rules: отер
    # Parts of titles Russian already has a fixed reading for, where CMUdict's American
    # phonemes give another one. Each line names what the phonemes said.
    "of": "оф",               # AH1 V -> ав; "колл оф дьюти", "ворлд оф варкрафт"
    "world": "ворлд",         # W ER1 L D -> верлд
    "half": "халф",           # HH AE1 F -> хэф; "халф-лайф"
    "galactic": "галактик",   # G AH0 L AE1 K T IH0 K -> гал+эктик; "дип рок галактик"
    "elden": "элден",         # EH1 L D AH0 N -> +элдан; "элден ринг"
    # Homographs: one spelling CMUdict lists under several readings. The resolver takes the
    # first and has no sentence to choose by, so open-class or not, the reading is fixed
    # here — to the one Russian speech already borrowed. Each line names the first listing.
    "record": "рекорд",       # R AH0 K AO1 R D, the verb -> рак+орд
    "read": "рид",            # R EH1 D, the past tense -> ред
    "lead": "лид",            # L EH1 D, the metal -> лед
    # Stresses fixed by ear: the hundred most frequent words CMUdict reads with a "+", heard by
    # the owner on 2026-12-16, each as our reading and then with the "+" stripped (Silero
    # placing the stress itself). These are open-class words, which the contract above keeps
    # out; they are here because the ear verdict is per word and nothing else can carry it.
    # Most lines are CMUdict's own reading, pinned because the "+" is load-bearing: without it
    # Silero stresses or voices the word wrongly, the reddit case. A pin also gives the plural
    # and the possessive the same reading.
    "engine": "+энджан",            # auto: wrong second vowel
    "quantum": "кв+онтам",
    "survivors": "серв+айверз",
    "selection": "сал+екшан",       # auto: wrong first vowel
    "manus": "м+ейнис",             # auto: wrong second vowel
    "position": "паз+ишан",
    "direction": "дер+екшан",
    "battle": "б+этал",
    "fusion": "ф+южан",
    "gemini": "дж+еманай",          # auto: very bad
    "center": "с+ентер",
    "vertices": "в+ертисиз",
    "bevel": "б+евал",
    "system": "с+истам",
    "subdivisions": "с+абдивижанз",
    "native": "н+ейтив",
    "between": "битв+ин",
    "plasma": "пл+эзма",
    "darkest": "д+аркаст",
    "collision": "кал+ижан",
    # where our reading itself was wrong; each line names what CMUdict gave
    "bedrock": "бедрок",            # б+едрок; Silero's own stress was the right one
    "photon": "ф+отон",             # ф+оутон, an extra vowel
    "studio": "ст+удио",            # ст+удиоу, an extra vowel
    "fantasy": "ф+энтази",          # ф+энтаси, the last consonant
    "android": "андр+оид",          # +эндройд, and Silero's stress was no better; the RU name
}

# --- acronyms / letter names (moved from normalize.py; the old plural keys GPUS/APIS
# are gone — _resolve strips a trailing S and reads the singular, for ALL acronyms) ------
_ACRONYMS = {
    "GPU": "джи-пи-ю", "CPU": "си-пи-ю", "RTX": "эр-ти-икс",
    "GTX": "джи-ти-икс", "VRAM": "ви-рам", "RAM": "рам", "ROM": "ром", "SSD": "эс-эс-ди",
    "HDD": "эйч-ди-ди", "USB": "ю-эс-би", "AI": "эй-ай", "API": "эй-пи-ай",
    "LLM": "эл-эл-эм", "ML": "эм-эл", "OS": "оу-эс", "PC": "пи-си", "TV": "ти-ви",
    "URL": "ю-ар-эл", "HTTP": "эйч-ти-ти-пи", "HTTPS": "эйч-ти-ти-пи-эс", "HTML": "эйч-ти-эм-эл",
    "CSS": "си-эс-эс", "SQL": "эс-кью-эл", "JSON": "джейсон", "PDF": "пи-ди-эф",
    "ID": "ай-ди", "IO": "ай-о", "OK": "окей", "FAQ": "эф-эй-кью", "CEO": "си-и-о", "IT": "ай-ти",
}
_LETTER_NAMES = {
    "A": "эй", "B": "би", "C": "си", "D": "ди", "E": "и", "F": "эф", "G": "джи", "H": "эйч",
    "I": "ай", "J": "джей", "K": "кей", "L": "эл", "M": "эм", "N": "эн", "O": "оу", "P": "пи",
    "Q": "кью", "R": "ар", "S": "эс", "T": "ти", "U": "ю", "V": "ви", "W": "дабл-ю",
    "X": "экс", "Y": "уай", "Z": "зет",
}

# pass-6 token shape (possessives stay ONE token: Man's) and the letter<->digit seam
# splitter (PS5 / mp3 / 4K); normalize.py imports both — the import direction is
# strictly normalize -> pronounce
TOKEN_RE = re.compile(r"[A-Za-z]+(?:['’][A-Za-z]+)*")
ALNUM_BOUNDARY = re.compile(r"(?<=[0-9])(?=[A-Za-z])|(?<=[A-Za-z])(?=[0-9])")

# --- a dot inside a token: domains, file names, field access --------------------
# claude.ai / skill.md / transform.position. Left in place, the dot reaches the engine between
# two words with no space and is read as a sentence end: a pause and a falling tone mid-phrase.
# Every part starts with a letter, so a decimal (3.5, v1.2) is never one; a digit may follow
# (web3.js). A sentence-final dot has no letter after it and stays punctuation.
_DOTTED_RE = re.compile(r"[A-Za-z][A-Za-z0-9]*(?:\.[A-Za-z][A-Za-z0-9]*)+")


def _dotted_sub(m: re.Match) -> str:
    parts = m.group(0).split(".")
    if all(len(p) == 1 for p in parts):       # a.m / U.S: an abbreviation, nobody says its dots
        return m.group(0)
    # Domains and identifiers are lowercase by convention, so the case gate that keeps the
    # word "it" from reading as IT does not apply inside one: .ai, .io and .json are acronyms.
    return " точка ".join(_ACRONYMS.get(p.upper(), p) for p in parts)


def speak_dots(text: str) -> str:
    """Replace the dots inside dotted tokens with the word; parts that are not acronyms are
    left as written for the token resolver."""
    return _DOTTED_RE.sub(_dotted_sub, text)


# --- rule fallback: ordered left-to-right practical-transcription scanner ------
# At each cursor position the FIRST matching rule wins and the cursor advances by the
# match length; lookarounds see the ORIGINAL ASCII word; "^" matches only at part start
# (re.match(word, i) semantics). Guards: "V+" needs a vowel [aeiouy] before the cursor,
# "V-" needs none of [aeiou] before it ("red"/"the" are not inflected forms).
_CME = "[bcdfgklmnpstvz]"        # consonants that keep magic-e vowels long
_CONS = "[bcdfghjklmnpqrstvwxz]"
_ETAIL = "(e|es|ed|er|ers|ing)$"  # magic-e tails incl. derived forms: gamer, gaming
_RULES: list[tuple[re.Pattern[str], str, str | None]] = [
    (re.compile(p), out, guard) for p, out, guard in [
        # multigraphs / silent starts / no-stray-vowel endings
        ("a(?=tion)", "ей", None),                            # nation -> нейшн, not нашн
        # Two positional rules from the 2026-07-25 audit. Both are word-INITIAL, which is what
        # keeps them out of the "needs context" class the module ceiling excludes: the magic-e rule
        # below already handles the bare stems (age -> ейдж), but only word-finally, so every
        # derived form fell through to the base map (agent -> аджент, 24 hits; builder -> буилдер).
        ("^a(?=ge)", "эй", None),                             # agent -> эйджент, agency -> эйдженси
        ("^bui", "би", None),                                 # builder -> билдер, build -> билд
        ("tion", "шн", None), ("eigh", "ей", None), ("igh", "ай", None), ("tch", "тч", None),
        ("^kn", "н", None), ("^wr", "р", None),
        ("gue$", "г", "V+"), ("que$", "к", "V+"),             # league -> лиг, unique -> уник
        # magic-e long vowels: takes -> тейкс, fortnite -> фортнайт, gamer -> геймер
        (f"a(?={_CME}{_ETAIL})", "ей", None), (f"i(?={_CME}{_ETAIL})", "ай", None),
        (f"o(?={_CME}{_ETAIL})", "оу", None), (f"u(?={_CME}{_ETAIL})", "ю", None),
        (f"y(?={_CME}{_ETAIL})", "ай", None),
        (f"all(?=$|{_CONS})", "ол", None),                    # call -> кол (gallery unaffected)
        # vowel digraphs
        ("ee", "и", None), ("ea", "и", None), ("oo", "у", None), ("oa", "оу", None),
        ("ou", "ау", None), ("ow(?=s?$)", "оу", None), ("ow", "ау", None),
        ("ai", "ей", None), ("ay", "ей", None), ("ei", "ей", None), ("ey", "ей", None),
        ("ew(?!h)", "ью", None),                              # new -> нью; somewhat stays off ью
        ("oy", "ой", None), ("oi", "ой", None), ("au", "о", None), ("aw", "о", None),
        ("ie$", "и", None),           # word-final only (movie/cookie); experience keeps и+е
        # consonant digraphs
        ("sh", "ш", None), ("ch", "ч", None), ("ck", "к", None), ("ph", "ф", None),
        ("th", "т", None), ("wh", "у", None), ("qu", "кв", None),
        # inflection tails
        ("(?<=[pkfsx])ed$", "т", "V+"), ("(?<=[td])ed$", "ед", "V+"), ("ed$", "д", "V+"),
        ("(?<=[csxz])es$", "ес", "V+"), ("es$", "с", "V+"),
        (f"(?<={_CONS})e$", "", "V+"),                        # silent final e: google -> гугл
        # context singles
        ("c(?=[eiy])", "с", None), ("c", "к", None),
        ("g(?=[eiy])", "дж", None), ("g", "г", None),
        ("y(?=[aeiou])", "й", None),
        ("y$", "ай", "V-"),                                   # the anti-скй rule: sky -> скай
        ("y$", "и", None), ("y", "и", None),
        ("^e", "э", None),
        # base map (totality: every remaining ASCII letter has a Cyrillic output)
        ("a", "а", None), ("b", "б", None), ("d", "д", None), ("e", "е", None),
        ("f", "ф", None), ("h", "х", None), ("i", "и", None), ("j", "дж", None),
        ("k", "к", None), ("l", "л", None), ("m", "м", None), ("n", "н", None),
        ("o", "о", None), ("p", "п", None), ("q", "к", None), ("r", "р", None),
        ("s", "с", None), ("t", "т", None), ("u", "у", None), ("v", "в", None),
        ("w", "в", None), ("x", "кс", None), ("z", "з", None),
    ]
]
_HAS_VY = re.compile(r"[aeiouy]")
_HAS_V = re.compile(r"[aeiou]")
_CAMEL = re.compile(r"(?<=[a-z])(?=[A-Z])")


def _scan(word: str) -> str:
    out: list[str] = []
    i = 0
    while i < len(word):
        for pat, rep, guard in _RULES:
            m = pat.match(word, i)
            if m is None:
                continue
            if guard == "V+" and not _HAS_VY.search(word, 0, i):
                continue
            if guard == "V-" and _HAS_V.search(word, 0, i):
                continue
            out.append(rep)
            i = m.end()
            break
        # no else: the base map is total over a-z, the inner for always breaks
    return "".join(out)


def transliterate_en(word: str) -> str:
    """Rule fallback: practical EN->RU transcription of one token. camelCase parts are
    transliterated separately (each with its own word-final context) and joined with no
    separator (DeathLoop -> дитлуп); apostrophes are dropped (Man's -> манс)."""
    word = word.replace("'", "").replace("’", "")
    return "".join(_scan(p.lower()) for p in _CAMEL.sub(" ", word).split(" ") if p)


_CYR_VOWEL = re.compile(r"[аеёиоуыэюя]")

# --- CMUdict: reading a word from its phonemes ---------------------------------
# The letter rules guess from spelling what the dictionary knows: buy is B AY1, not "буи";
# the ch of alchemy is K. Each ARPAbet phoneme has one Cyrillic output, and the few that
# depend on a NEIGHBOURING PHONEME are handled in _from_phonemes — never on the spelling.
_ARPA_CONSONANTS = {
    "B": "б", "CH": "ч", "D": "д", "F": "ф", "G": "г", "HH": "х", "JH": "дж", "K": "к",
    "L": "л", "M": "м", "N": "н", "NG": "нг", "P": "п", "R": "р", "S": "с", "SH": "ш",
    "T": "т", "V": "в", "W": "в", "Z": "з", "ZH": "ж",
    "TH": "т", "DH": "з",      # thread -> тред; other -> азер, the reading WORDS already uses
}
# AH is both the stressed vowel of "but" and the schwa. "а" serves both: an unstressed
# Russian "а" is itself reduced to a schwa, and the stress mark tells Silero which one is not.
_ARPA_VOWELS = {
    "AA": "о", "AE": "э", "AH": "а", "AO": "о", "AW": "ау", "AY": "ай", "EH": "е",
    "ER": "ер", "EY": "ей", "IH": "и", "IY": "и", "OW": "оу", "OY": "ой", "UH": "у", "UW": "у",
}
# Y merges into the vowel after it the way Russian spells it: user -> юзер, young -> янг,
# yes -> ес (a word-initial "е" is already read "йе"). Other vowels take a plain "й".
_IOTATED = {"у": "ю", "а": "я", "е": "е"}

_CMUDICT_PATH = Path(__file__).resolve().parent.parent / "data" / "cmudict.dict"
_cmudict_cache: dict[str, str] | None = None


def _load_cmudict() -> dict[str, str]:
    """word -> its phonemes as CMUdict writes them ("B AH1 T AH0 N"), split at lookup.

    Alternate pronunciations ("word(2)") are skipped: the first listing is the common
    reading, and choosing between variants needs the sentence, which a token resolver
    does not have."""
    global _cmudict_cache
    if _cmudict_cache is not None:
        return _cmudict_cache
    out: dict[str, str] = {}
    try:
        with _CMUDICT_PATH.open(encoding="utf-8", errors="replace") as fh:
            for line in fh:
                head, _, rest = line.partition(" ")
                if head.endswith(")"):                       # "word(2)" alternate
                    continue
                phones = rest.partition("#")[0].strip()      # "# place, danish" tail comment
                if phones:
                    out[head] = phones
    except OSError:                                          # data file absent -> the rules
        pass                                                 # read every word, never a crash
    _cmudict_cache = out
    return out


def _from_phonemes(phones: str) -> str | None:
    """Cyrillic reading of one CMUdict entry, or None when it has no vowel to pronounce.

    A word of two or more vowels gets Silero's "+" before the vowel CMUdict stresses (digit
    1). English stress wins where Russian usage puts it elsewhere (owner decision
    2026-07-25): one predictable rule plus dictionary exceptions, not a per-word judgement.
    No mark when there is nothing to choose (one vowel) or the entry does not choose (several
    primary stresses: "baseball" is B EY1 S B AO1 L) — a mark on the wrong syllable is worse
    than Silero's own guess."""
    seq = phones.split()
    mark_stress = (sum(p[-1].isdigit() for p in seq) > 1
                   and sum(p[-1] == "1" for p in seq) == 1)
    out: list[str] = []
    glide = False                                            # a Y waiting for its vowel
    for i, ph in enumerate(seq):
        nxt = seq[i + 1] if i + 1 < len(seq) else ""
        if ph == "Y":
            glide = True
            continue
        if not ph[-1].isdigit():
            cons = _ARPA_CONSONANTS.get(ph)
            if cons is None:
                return None
            if glide:
                out.append("й")
                glide = False
            # finger is F IH1 NG G ER0: the G is its own phoneme, "нг" + "г" would double it
            out.append("н" if ph == "NG" and nxt in ("G", "K") else cons)
            continue
        base = ph[:-1]
        cyr = _ARPA_VOWELS.get(base)
        if cyr is None:
            return None
        if base == "AA" and nxt == "R":
            # American English merged the vowels of "rock" and "father" into AA; Russian
            # borrowings keep them apart (рок, старт). Before R it is the "а" one.
            cyr = "а"
        # Russian reads a word-initial or post-vowel "е" as "йе", so EH / ER / EY open with
        # "э" there: execute -> эксакют, create -> криэйт
        if cyr[0] == "е" and not glide and (not out or _CYR_VOWEL.match(out[-1][-1])):
            cyr = "э" + cyr[1:]
        pre = ""
        if glide:
            if cyr[0] in _IOTATED:
                cyr = _IOTATED[cyr[0]] + cyr[1:]
            else:
                pre = "й"
            glide = False
        if mark_stress and ph[-1] == "1":
            pre += "+"
        out.append(pre + cyr)
    if glide:
        out.append("й")
    spoken = "".join(out)
    return spoken if _CYR_VOWEL.search(spoken) else None


def _cmudict_reading(low: str) -> str | None:
    """Reading for a lowercase token, or None when CMUdict does not list it."""
    phones = _load_cmudict().get(low.replace("’", "'"))
    return _from_phonemes(phones) if phones else None


_SIBILANTS = ("с", "з", "ш", "ж", "ч", "щ", "ц")


def _resolve(tok: str) -> tuple[str, str]:
    """(via, spoken) for one pass-6 token; precedence is the module contract."""
    low = tok.lower()
    if low in WORDS:                                          # also catches NVIDIA/MOBA/PVP
        return "word", WORDS[low]
    if low.endswith("s") and low[:-1] in WORDS:               # plural tail: iphones -> айфонс
        return "word", WORDS[low[:-1]] + "с"
    # possessive tail: Google's -> гуглс. CMUdict lists "google's" as a word of its own
    # (г+угалз), which would give one name two readings inside one phrase. A reading that
    # already ends in a sibilant takes no tail (Windows's -> виндовс, not виндовсс), as the
    # possessives of PHRASES do.
    if low[-2:] in ("'s", "’s") and low[:-2] in WORDS:
        spoken = WORDS[low[:-2]]
        return "word", spoken if spoken.endswith(_SIBILANTS) else spoken + "с"
    up = tok.upper().replace("'", "").replace("’", "")        # IT'S -> ITS for letter branches
    # plural-caps shape (GPUs/NPCs); stem >= 2 letters so "As"/"Is" stay ordinary words
    plural_caps = len(tok) > 2 and tok[:-1].isupper() and tok[-1] in "sS"
    if tok.isupper() or plural_caps:                          # case-gated: It/Ok never match
        if up in _ACRONYMS:                                   # exact first: HTTPS is not HTTP+s
            return "acronym", _ACRONYMS[up]
        if up.endswith("S") and up[:-1] in _ACRONYMS:         # GPUs/LLMs: RU acronym reading
            return "acronym", _ACRONYMS[up[:-1]]              # is number-neutral, no plural mark
    if len(up) == 1:                                          # single letter, ANY case: r -> ар
        return "letters", _LETTER_NAMES[up]
    if tok.isupper() and len(up) <= 6:                        # unknown all-caps run -> letter names
        return "letters", "-".join(_LETTER_NAMES[c] for c in up)
    if plural_caps and len(up) - 1 <= 6:                      # NPCs -> эн-пи-си (stem, number-neutral)
        return "letters", "-".join(_LETTER_NAMES[c] for c in up[:-1])
    # CMUdict reads a token written as an ordinary word, all-caps past the letter-name cap
    # included (STALKER). Two shapes stay with the rules, whatever the dictionary lists:
    # - an acronym's letters in another case, and its plural (ok, Ok, ids, pcs): CMUdict
    #   has "ok" as the spelled-out OW1 K EY1 -> оукей, a third reading next to the
    #   acronym's own (окей) and the lowercase word's (ок). The same skip keeps ordinary
    #   words that share an acronym's letters (it, ram, its) on the rules.
    # - a capital past the first letter (iOS, McDonald): a name assembled from parts, which
    #   matches a dictionary entry only by its letters — "ios" is listed, and is not iOS.
    acronym_letters = up in _ACRONYMS or (up.endswith("S") and up[:-1] in _ACRONYMS)
    inner_capital = not tok.isupper() and tok[1:] != tok[1:].lower()
    spoken = None if acronym_letters or inner_capital else _cmudict_reading(low)
    if spoken is not None:
        return "cmudict", spoken
    spoken = transliterate_en(tok)
    if not _CYR_VOWEL.search(spoken):                         # vowel-less cluster (brb -> брб):
        return "letters", "-".join(_LETTER_NAMES[c] for c in up)  # the скй ear class must not ship
    return "fallback", spoken


def resolve_token(tok: str) -> str:
    return _resolve(tok)[1]


AUDIT_VIAS = ("fallback", "letters", "cmudict")


def audit_events(text: str) -> list[tuple[str, str, str]]:
    """(token_lower, via, spoken) for every token the hand-written dictionaries do not
    hold — via in AUDIT_VIAS; phrase/word/acronym hits are by-design noise. "letters" and
    "fallback" are readings the pipeline INVENTED from the spelling; "cmudict" is one it
    looked up, kept apart so the invented count does not swallow it. AUDIT-ONLY (translate
    writes pronounce_audit.json from this; the run report reads back counts, never
    readings): congruence with normalize's numeric passes is not required."""
    t = ALNUM_BOUNDARY.sub(" ", speak_dots(replace_phrases(text)))
    events: list[tuple[str, str, str]] = []
    for m in TOKEN_RE.finditer(t):
        via, spoken = _resolve(m.group(0))
        if via in AUDIT_VIAS:
            events.append((m.group(0).lower(), via, spoken))
    return events


def audit_summary(video_id: str, records: list[dict]) -> dict:
    """Aggregate audit_events over translation records into the pronounce_audit.json shape:
    entries in AUDIT_VIAS order (the invented readings first), alphabetical within each.
    Pure dict-building —
    the single source of the shape for both the translate stage and tools/renorm_workdir."""
    tokens: dict[str, dict] = {}
    for r in records:
        for low, via, spoken in audit_events(r["text_ru"]):
            e = tokens.setdefault(low, {"count": 0, "via": via, "out": spoken, "ids": []})
            e["count"] += 1
            if r["id"] not in e["ids"]:
                e["ids"].append(r["id"])
    return {"video_id": video_id,
            "tokens": dict(sorted(tokens.items(),
                                  key=lambda kv: (AUDIT_VIAS.index(kv[1]["via"]), kv[0])))}
