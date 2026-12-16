"""Translate stage: the SEAM, not a translator.

No model runs in-process. `work/<id>/translation.json` is produced outside the pipeline —
sub-agents write a draft and `scripts/build_translation.py` assembles the artifact under the
contract (README "Running", route B). This stage only gates on that artifact existing, so a
run that reaches it without one stops loudly instead of dubbing nothing.

What still lives here is the CONTRACT: `SYSTEM` (the translation rules) and `_is_bad` (the
per-line gate). `scripts/build_translation.py` imports `_is_bad`, so that half is enforced by the
code. `SYSTEM` is imported by nothing — route B's prompt is a static copy in
`.claude/workflows/translate-batch.js` — so it is the source of truth by convention only: the rule
also lives, hand-synced, in three more places that are edited together with it — rules 5-6 of the
route-B translate contract (`.claude/skills/overdub-sonnet-batch/references/translate-contract.md`)
and the prompt text of `.claude/workflows/translate-batch.js` and
`.claude/workflows/translate-chunks.js`.
"""

from __future__ import annotations

import json
import re
import sys
import time

from .. import timings
from ..normalize import normalize_for_tts
from ..pipeline import Context

SYSTEM = (
    "You are a professional dubbing translator. You translate English speech into natural, "
    "spoken Russian for a voice-over dub in which every speaker has their own voice.\n\n"
    "Rules:\n"
    "- Translate ONLY the one English sentence marked SENTENCE into Russian.\n"
    "- The speaker's GENDER (feminine, masculine or unknown) decides the grammar of what they "
    "say about themselves and of what is said to them. With unknown, prefer wording that marks "
    "no gender; where Russian forces a form, take it from the text, else use the masculine.\n"
    "- This is dubbing. The Russian must sound natural said aloud and stay CLOSE IN LENGTH to "
    "the English so it fits the same on-screen time slot. Do not pad and do not over-compress.\n"
    "- Use the CONTEXT block (earlier sentences and their Russian translations) only to keep "
    "terminology, names and pronouns consistent. Never translate the CONTEXT. Never continue "
    "past SENTENCE.\n"
    "- Preserve meaning, tone and register. Write common acronyms the way they are normally "
    "written in Russian.\n"
    "- Anything written differently from how it is said carries BOTH forms inline as "
    "[[written|spoken]]: the left side is what a reader SEES, the right side is what the "
    "narrator SAYS, in Cyrillic. This covers names of games, brands, platforms and companies "
    "as well as code identifiers and file names ([[Unity|Юнити]], [[Minecraft|Майнкрафт]]). "
    "Use the established Russian spelling where one exists; otherwise transliterate by how it "
    "SOUNDS, never letter by letter. Ordinary Russian words need no markup.\n"
    "- Numbers take the same shape: [[4080|четыре тысячи восемьдесят]], "
    "[[50%|пятьдесят процентов]]. Inflect the spoken side to fit the sentence. Mark the WHOLE "
    "token wherever a plain reading goes wrong, and keep a preposition outside the span: a range "
    "(на [[20–30%|двадцать–тридцать процентов]], [[$10–20|от десяти до двадцати долларов]], "
    "[[20–30°C|двадцать–тридцать градусов]]), a decade ([[90-х|девяностых]]), an abbreviation "
    "with dots ([[Ph.D.|пи-эйч-ди]]), a model number with a case ending "
    "([[Т-90-х|тэ-девяностых]]), and a dash between numbers that is not a range, where each "
    "number gets its own span ([[2077|две тысячи семьдесят седьмой]] — [[73|семьдесят три]] "
    "кадра). Outside the "
    "markup use no Latin and no digits. No nesting, and no | or bracket inside either side.\n"
    "- Output ONLY the Russian translation of SENTENCE — a single line. No quotes, no English, "
    "no labels, no notes, no explanations."
)

_CYR = re.compile(r"[А-Яа-яЁё]")
_ALPHA = re.compile(r"[A-Za-zА-Яа-яЁё]")
_LATIN_RUN = re.compile(r"[A-Za-z]+")
# A latin run that is NOT prose: part of a command, path, filename, flag or identifier. The
# evidence is the character NEXT TO the run, not the letters themselves — `task-master`, `prd.txt`,
# `scripts/prd`, `--with-subtasks`, `/update-doc`, `contact-session-1`, `qwen3`. Measured on the
# 2026-07-25 batch: 13 of 28 english_echo fires were this shape (the rest are set phrases the
# translator kept on purpose — advisory in runreport, not silenced here). Deliberately NOT a
# command whitelist: `npm`/`cd`/`tmux` change with the material, punctuation does not.
#
# The `.\S` in _TECH_AFTER is the whole reason these are two patterns and not one character class:
# a bare trailing '.' is a SENTENCE TERMINATOR, and treating it as path evidence would exempt the
# last word of every sentence — i.e. quietly blind english_echo to "Она free to play." A dot only
# counts when something non-space follows it, which is what a file extension looks like.
_TECH_BEFORE = re.compile(r"[-_/\\.:0-9]$")
_TECH_AFTER = re.compile(r"^(?:[-_/\\:0-9]|\.\S)")


def _latin_prose_chars(text: str) -> int:
    """Characters of LOWERCASE Latin that read as prose — the english_echo numerator.

    Case is filtered by the caller's rule (see _is_bad: ALL-CAPS are acronyms, Capitalised are
    proper names); this drops the third exemption, technical tokens, which no case rule can see."""
    total = 0
    for m in _LATIN_RUN.finditer(text):
        word = m.group(0)
        if not word.islower():
            continue
        if _TECH_BEFORE.search(text[max(0, m.start() - 1):m.start()]):
            continue
        if _TECH_AFTER.search(text[m.end():m.end() + 2]):
            continue
        total += len(word)
    return total
# A refusal is the model talking about ITSELF, so the Russian arms require the first-person
# clause that follows "как ИИ" in a real refusal ("как ИИ, я не могу…"). The bare
# "как (?:ии|модель|языковая)" this replaces matched ordinary prose — "как ИИ" is also plain
# "how AI", and on AI-subject content that is everywhere: all 6 refusal flags in the 12-video
# AI-Fluency batch were false, e.g. "по мере того, как ИИ продолжает развиваться".
# Same reason "языковая модель" alone is not a marker here: "работает как языковая модель" is
# a normal sentence in this domain.
_REFUSAL = re.compile(
    r"(?i)\b(i cannot|i can'?t|as an ai|i'?m sorry|i am sorry|"
    r"не могу перевести|"
    r"как (?:ии|модель ии|языковая модель)\s*,?\s+я\b)"
)


def _is_bad(text_ru: str, src_en: str, cfg, echo_text: str | None = None) -> str | None:
    """Return a reason string if the translation is unusable, else None.

    `echo_text` is the string english_echo measures, and only english_echo; it defaults to
    `text_ru`. Every other check reads `text_ru`.

    english_echo counts only ALL-LOWERCASE Latin runs: ALL-CAPS (GPU, RTX) read as acronyms and
    Capitalised runs (Minecraft, RuneScape) as proper names — neither is an untranslated echo.
    A genuine echo is running lowercase English and still scores >0.84 against a 0.30 limit.

    Those two exemptions predate the Cyrillic-only rule (2026-08-11) and are now TOLERANCE
    rather than policy: the prompt no longer permits any Latin, so an acronym or a brand left
    in the draft is a violation this gate deliberately still lets past. Consequence worth
    knowing before trusting a zero here — english_echo measures lowercase leakage only, so it
    is not a compliance check for rule 5.

    THIRD exemption since 2026-07-25 (_latin_prose_chars): lowercase runs that belong to a
    command, path, filename or flag. `task-master init`, `npm install -g task-master-ai` and
    `/update-doc initialize` are all-lowercase Latin by necessity — a translated CLI invocation is
    a wrong translation — and they scored up to 0.70 here. The case rules cannot see that class;
    the punctuation around the run can.

    FOURTH exemption since 2026-12-11 (owner decision): Latin inside well-formed
    [[written|spoken]] markup. The route-B helper passes the draft line with every span replaced
    by its spoken side as `echo_text`, so Latin the translator kept on purpose and marked
    (`[[git clone|гит клон]]`) no longer counts; the same Latin left unmarked still does. A broken
    span (unclosed `[[`, no `|`) is not markup and exempts nothing. Deliberately markup, not a
    word list: on the 2026-10-30 queue 22 lines failed here, and 6 of 6 sampled were correct
    translations (`hello world`, `git clone`, `Homo sapiens`).

    no_cyrillic is gated the same way: a names-only line ("Minecraft, Valheim, No Man's Sky")
    carries no Cyrillic of its own yet still voices through the pronounce chain — accept it
    when normalize_for_tts yields Cyrillic, rather than failing a line the dub can say. A
    lowercase
    English echo also transliterates to Cyrillic here but is caught by english_echo below; only
    pure punctuation/garbage stays Cyrillic-free after normalization.
    """
    if not text_ru:
        return "empty"
    if not _CYR.search(text_ru) and not _CYR.search(normalize_for_tts(text_ru)):
        return "no_cyrillic"
    echo_src = text_ru if echo_text is None else echo_text
    alpha = len(_ALPHA.findall(echo_src))
    echo = _latin_prose_chars(echo_src)
    if alpha and echo / alpha > cfg.latin_ratio_max:
        return "english_echo"
    if len(text_ru) > cfg.translate_max_len_ratio * max(len(src_en), 1):
        return "runaway"
    if _REFUSAL.search(text_ru):
        return "refusal"
    return None


def _load_sentences(ctx: Context) -> list | None:
    """sentences.json as a list, or None for missing / torn / not-a-list.

    The None is the whole point of the function: an ABSENT transcript is not an empty one. A
    video whose transcribe never ran must still hit the raise below — treating it as no-speech
    would ship it silently, which is the failure this stage exists to prevent."""
    try:
        doc = json.loads(ctx.work.sentences.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return doc if isinstance(doc, list) else None


class TranslateStage:
    name = "translate"

    def done(self, ctx: Context) -> bool:
        return ctx.work.translation.exists()

    def run(self, ctx: Context) -> None:
        """Reached only when `translation.json` is absent — and nothing here can produce it,
        with ONE exception: a transcript with no sentences in it.

        Raising is otherwise the whole point: without it the run would carry on and mux a video
        with no dub, which is the silent-failure class the project forbids. The fix is always to
        produce the artifact at the seam (route B), never to restart something here."""
        t0 = time.perf_counter()
        sentences = _load_sentences(ctx)
        if sentences == []:
            # NO SPEECH. whisper returned nothing for this video — a music clip, an instrumental,
            # silence. The empty translation is not a missing artifact, it is the CONSISTENT and
            # complete answer to an empty transcript, so writing it degrades instead of raising
            # (the 2026-07-28 line: missing degrades, INCONSISTENT raises). assemble then takes
            # its no_transcript exit, builds no dub, and mux ships the video — which is what makes
            # the queue converge: every URL in yields a container out.
            #
            # Written HERE rather than by the route-B helper on purpose. The pipeline is the only
            # producer every route shares, so a no-speech video needs no orchestrator cooperation
            # and no sub-agent — and nothing has to hand-write a completion artifact, which
            # queue-contract §3 forbids for good reason.
            ctx.work.translation.write_text("[]", encoding="utf-8")
            print(f"       [info] no speech in {ctx.work.root.name} — empty translation written; "
                  "the video will ship without a dub", file=sys.stderr)
            # This exit returns, so the pipeline records a `translate` wall for it, and no wave
            # ran whose helper would have written the work figure beside that wall.
            timings.record_stage_detail(ctx.work, "translate",
                                        work_sec=round(time.perf_counter() - t0, 3))
            return
        raise RuntimeError(
            f"{ctx.work.translation.name} is missing for {ctx.work.root.name} — translation is "
            "produced at the seam, not by the pipeline. Run route B step 2 for this video "
            '(sub-agent draft + scripts/build_translation.py), then resume. See README "Running".'
        )


