"""Transcribe stage: ASR → word timestamps → sentences.json.

TWO ENGINES, ONE OUTPUT CONTRACT. `cfg.asr_engine` picks between Parakeet-TDT (the default since
2026-08-06, decoded by the `.venv-parakeet` worker — see `_run_parakeet`) and faster-whisper
large-v3 in-process. Everything below the word list is shared: both produce `list[W]` and the same
four passes turn it into sentences. The engine-specific notes in this docstring are whisper's, and
they stay because whisper stays — `asr_engine = "whisper"` is supported and verify uses it anyway.
Where Parakeet differs materially (no context feedback, an 80 ms timestamp grid, a VAD gate that
can legitimately yield an empty transcript) it is called out at the code that cares.


Word-level sentence resegmentation (design: transcribe-design workflow, see DECISIONS):
boundaries land ON a word by construction, so there is no fuzzy char→word remapping.
Whisper segment ends are carried as `seg_end`, a VAD/window artifact — NOT a pause (most
carry a 0.000 s gap to the next word). It is a pause prior ONLY together with real silence
(MIN_PAUSE_SEC, overlong-split branch 1), and a boundary signal after a period. Pure and
deterministic — no RNG.

Whisper runs with condition_on_previous_text=True (cfg.whisper_condition_on_previous) so it
PUNCTUATES from context: without it, long stretches came back as one 60-206 s terminator-free
block that the overlong-splitter had to bisect mid-phrase — the ROOT of the "period
mid-sentence" class (DECISIONS 2026-07-17). With it, real sentence boundaries carry real
periods and the overlong-splitter rarely fires. Measured safe (no repetition loop) on a music
video; flip the flag off for a source that makes whisper loop.

That flip is now automatic: TranscribeStage._guard measures the share of words flatten had to
stamp onto the MIN_WORD_DUR floor (floor_run_ratio — the signature of a collapsed alignment,
which is what the repetition loop leaves behind) and re-runs once with the flag off when it
exceeds cfg.transcribe_floor_run_max, keeping the retry only if it at least halves the ratio.
The guard is cause-based: downstream harm depends on the Russian text and on unit grouping,
neither of which exists yet at this stage.

Four passes: flatten (robustness) → sentence split (guarded) → duration-aware overlong
split (pause > clause > midpoint) → emit. The sentence is the unit of translation,
synthesis and timing sync downstream.
"""

from __future__ import annotations

import json
import re
import sys
import time
from dataclasses import dataclass, replace

from ..pipeline import Context

# ---- tunables (calibrate against Silero eugene comfortable length in QA) -----
MAX_SEC = 15.0          # audio-span cap before an overlong sentence is clause-split
MAX_CHARS = 240         # char cap before clause-split
HALLUC_RUN = 4          # >=N identical consecutive tokens => whisper hallucination
MIN_WORD_DUR = 0.02     # floor for a synthesized pseudo-word duration
MIN_SENT_CHARS = 15     # EN chars below which a sentence is "ultra-short" and merged into a
                        # neighbor. Calibrated on the retired F5 engine, which sized its duration
                        # canvas by text length and made tiny texts echo the reference tail (the
                        # id43 "Решениям." class). Checked on Silero v5_5_ru `eugene` by ear
                        # 2026-12-16: 4 of 42 shorts rendered alone broke, all one word of 3 EN
                        # chars or fewer; weighted by the lengths and texts of 1785 such shorts
                        # in the corpus, about 3-4% would break — under 1 in 5,
                        # so the value holds.
MERGE_GAP_MAX = 0.6     # never merge across a pause longer than this (seconds) — the gap
                        # becomes continuous synthesized speech, i.e. deliberate sync drift
MERGE_TOTAL_GAP_MAX = 1.5   # cap on the CUMULATIVE silence a chain of merges may absorb
                            # into one sentence (bounds worst-case drift of its tail words)
MIN_PAUSE_SEC = 0.20    # a seg_end is a REAL pause only if the next word starts this much
                        # later: whisper ends segments mid-phrase (73% of corpus seg_ends
                        # have a 0.000 s gap), so seg_end alone is a VAD artifact

TERMINATORS = ".!?…"
_OPEN = set("\"'“‘«([")
_WRAP = "\"'“”‘’«»()[]{}"

# Abbreviations ending in '.' that do NOT end a sentence (dot-stripped, lowercased).
_ABBREV = {
    "mr", "mrs", "ms", "dr", "prof", "sr", "jr", "st", "rev", "hon", "pres",
    "etc", "eg", "ie", "cf", "vs", "al", "viz", "approx", "ca", "dept",
    "no", "vol", "fig", "pp", "ed", "est", "inc", "ltd", "co", "corp",
    "gen", "col", "capt", "sgt", "lt", "cmdr", "adm", "maj", "sen", "gov",
    "ave", "blvd", "rd", "mt", "ft", "us", "uk", "un", "eu", "phd", "ba", "ma",
    "am", "pm", "jan", "feb", "mar", "apr", "jun", "jul", "aug", "sep", "sept",
    "oct", "nov", "dec",
}
# Words an overlong sentence may be cut BEFORE (branch 2). ONLY unambiguous clause openers:
# coordinating conjunctions + subordinators that cannot double as a determiner / preposition /
# pronoun. "that/which/who/as/if/when/where/before/after/since/while" are DELIBERATELY absent —
# once branch 1 is gap-gated this next-word test goes from ~11 to ~110 cuts, and cutting before
# those severs a verb from its object ("feel | that satisfaction") or a relative clause from its
# head, reproducing the id150 standalone-fragment cascade the whole cluster exists to kill.
_CUT_BEFORE = {
    "and", "but", "or", "nor", "so", "yet",
    "because", "although", "though", "whereas", "however", "therefore",
}
# Bare function words we avoid stranding at the LEFT end of an overlong-split fragment.
_STOP = {"the", "a", "an", "and", "or", "nor", "but", "so", "to", "of",
         "in", "for", "with", "at", "by", "as"}
_ALNUM = re.compile(r"[a-z0-9']+")


@dataclass
class W:
    text: str          # trimmed token (whisper's leading space removed)
    start: float
    end: float
    seg_end: bool      # True if last word of its whisper segment (a pause prior)
    speaker: "int | None" = None   # set by diarize on a multi-speaker video; None everywhere else


def _f(v, default: float) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def norm_text(text: str) -> str:
    """Letters and digits only, lowercased. Public because repair.readings_agree defines
    'the two readings are identical' with the SAME normalization _dehallucinate uses for
    token identity — two definitions of sameness in one codebase would drift."""
    return re.sub(r"\W", "", text.lower())


# ---- 1. robustness pre-pass: lazy generator → clean, monotonic word list -----
def flatten(segments) -> list[W]:
    flat: list[W] = []
    prev_end = 0.0
    for seg in segments:
        words = getattr(seg, "words", None)
        if not words:                                   # .words is None/empty
            txt = (getattr(seg, "text", "") or "").strip()
            if not txt:
                continue
            s = max(_f(getattr(seg, "start", None), prev_end), prev_end)
            e = max(_f(getattr(seg, "end", None), s), s + MIN_WORD_DUR)
            flat.append(W(txt, s, e, seg_end=True))
            prev_end = e
            continue
        n = len(words)
        for i, w in enumerate(words):
            tok = (getattr(w, "word", "") or "").strip()
            if not tok:                                 # empty/whitespace word
                continue
            s = max(_f(getattr(w, "start", None), prev_end), prev_end)  # clamp monotone
            e = max(_f(getattr(w, "end", None), s), s + MIN_WORD_DUR)   # never zero-length (would /0 in atempo)
            flat.append(W(tok, s, e, seg_end=(i == n - 1)))
            prev_end = e
    return _dehallucinate(flat)


def floor_run_ratio(flat: list[W]) -> tuple[float, int]:
    """(share of words sitting on the MIN_WORD_DUR floor in a chain, longest such run).

    Signature of a COLLAPSED whisper word alignment, not of fast speech: flatten's monotone
    clamp sets start=prev_end whenever whisper hands back a start at or before the previous
    word's end, and the floor then stretches the word to exactly MIN_WORD_DUR. One such word
    is ordinary (whisper stamps on a 20 ms grid); a CHAIN of them means whisper returned no
    usable timing for that stretch and flatten manufactured a plausible-looking one. Only
    chained hits count — an isolated grid-aligned short word is not evidence.

    Measured on the 12-video AI-Fluency batch: healthy sources ≤4.1%, the repetition-looping
    source 9.1%. The ratio separates; the longest run does NOT (a healthy 128-sentence video
    also reached 17), so the caller gates on the ratio and reports the run only as context.
    """
    if not flat:
        return 0.0, 0
    hits = longest = cur = 0
    for i, w in enumerate(flat):
        on_floor = abs((w.end - w.start) - MIN_WORD_DUR) < 1e-6
        chained = i > 0 and abs(w.start - flat[i - 1].end) < 1e-6
        if on_floor and chained:
            hits += 1
            cur += 1
            longest = max(longest, cur)
        else:
            cur = 0
    return hits / len(flat), longest


def _dehallucinate(flat: list[W]) -> list[W]:
    """Collapse a run of identical consecutive tokens into one, absorbing the run's
    time span. Long runs (>=HALLUC_RUN) are always whisper silence-loops. Short 2-3x
    runs collapse ONLY with a strong artifact signal — a near-zero-duration duplicate
    ("and and…89.36-89.36"), or byte-identical tokens carrying a terminator
    ("situations. situations.") — so legitimate "that that" / "go. Go" survive."""
    out: list[W] = []
    i, n = 0, len(flat)
    while i < n:
        j = i
        key = norm_text(flat[i].text)
        while key and j + 1 < n and norm_text(flat[j + 1].text) == key:
            j += 1
        run = flat[i:j + 1]
        collapse = False
        if key and len(run) >= HALLUC_RUN:
            collapse = True
        elif key and len(run) >= 2:
            near_zero = any((w.end - w.start) < MIN_WORD_DUR for w in run)
            identical = len({w.text for w in run}) == 1
            has_term = _core(flat[i].text)[-1:] in TERMINATORS
            collapse = near_zero or (identical and has_term)
        if collapse:
            out.append(W(flat[i].text, flat[i].start, flat[j].end, flat[j].seg_end))
        else:
            out.extend(run)
        i = j + 1
    return out


# ---- 1b. speaker names nobody said --------------------------------------------
# Where the speaker changes Parakeet sometimes writes the name of a host of some other podcast:
# the name is in the text and nobody in the video said it. The list is fixed, each token as
# norm_text leaves it; a name may carry a "Jr." tail ("Trevor Burrus, Jr.").
PHANTOM_NAMES = (("aaron", "powell"), ("aaron", "ross", "powell"), ("trevor", "burrus"))
PHANTOM_NAME_TAIL = "jr"
# What tells an insertion from speech is time. Measured 2026-12-08: 507 of 508 inserted names took
# under 0.15 s per word (median 0.04), while 1.0% of 9864 spoken pairs of capitalised words did.
PHANTOM_NAME_MAX_SEC_PER_WORD = 0.15


def _listed_name_len(flat: list[W], i: int) -> int:
    """How many words a listed name takes starting at flat[i], its tail included; 0 if none."""
    for name in PHANTOM_NAMES:
        n = len(name)
        if tuple(norm_text(w.text) for w in flat[i:i + n]) == name:
            tail = i + n < len(flat) and norm_text(flat[i + n].text) == PHANTOM_NAME_TAIL
            return n + tail
    return 0


def _ending_like(prev: W, name: list[W]) -> W:
    """`prev`, the word before a dropped name, ending what the name ended.

    The ASR sometimes puts the period between two speakers on the name ("...versus the Trevor
    Burrus. It's so..."), and the name's words can close a segment. With the name gone the word
    before it is the last one of that sentence, so it takes the terminator, unless it has its
    own, and the segment end. A comma is not a sentence end, and the period of "Jr." belongs to
    the abbreviation, so neither moves.

    A period ends nothing after a single letter or an abbreviation: "a." reads as an initial and
    "us." as "U.S.". Such a word takes three periods instead, the ellipsis as the decoders write
    it: before a capitalised word an ellipsis ends a sentence after any word."""
    text = prev.text
    last = name[-1]
    mark = _core(last.text)[-1:]
    if (mark and mark in TERMINATORS and norm_text(last.text) != PHANTOM_NAME_TAIL
            and _core(text)[-1:] not in TERMINATORS):
        text = text.rstrip(",;:")
        text += mark if _ends_sentence(replace(prev, text=text + mark), None) else "..."
    return replace(prev, text=text, seg_end=prev.seg_end or any(w.seg_end for w in name))


def drop_phantom_names(flat: list[W]) -> tuple[list[W], int]:
    """(the words without the inserted names, how many names were dropped).

    A listed name goes only when it is too short to have been spoken: the time from its first
    word's start to its last word's end, divided by its word count, is under
    PHANTOM_NAME_MAX_SEC_PER_WORD. The same name at a spoken pace stays. The measure is the
    average, not the longest word: an inserted name can hold one 0.16 s word.

    The sentence end a dropped name carried moves to the word before it, as an ellipsis where a
    period would read as part of that word.

    For Parakeet's words only. The limit was read off its timestamps, and whisper stamps every
    word of a collapsed alignment MIN_WORD_DUR long, so there a name somebody said is as short
    as an inserted one."""
    out: list[W] = []
    dropped = 0
    i = 0
    while i < len(flat):
        n = _listed_name_len(flat, i)
        # Rounded to the millisecond the timestamps are written in, so that a name at exactly
        # the limit is not decided by a float residue (100.3 - 100.0 is 0.2999...).
        if n and round(flat[i + n - 1].end - flat[i].start, 3) / n < PHANTOM_NAME_MAX_SEC_PER_WORD:
            dropped += 1
            if out:
                out[-1] = _ending_like(out[-1], flat[i:i + n])
            i += n
        else:
            out.append(flat[i])
            i += 1
    return out, dropped


def phantom_names_note(dropped: int) -> str:
    """The piece a stage's summary line carries when names were dropped; empty when none were."""
    return f", {dropped} phantom speaker name(s) removed" if dropped else ""


# ---- 2. sentence boundary decision (word-level, guarded) ---------------------
def _core(tok: str) -> str:
    return tok.strip().strip(_WRAP)


def _first_char(w: "W | None") -> str:
    if w is None:
        return ""
    c = _core(w.text)
    return c[0] if c else ""


def _ends_sentence(cur: W, nxt: "W | None") -> bool:
    core = _core(cur.text)
    if not core or core[-1] not in TERMINATORS:
        return False
    stripped = core.rstrip(TERMINATORS)
    next_char = _first_char(nxt)

    if core.endswith("…") or core.endswith("..."):      # ellipsis: split only if a new sentence starts
        return nxt is None or next_char.isupper() or next_char in _OPEN

    if core[-1] == ".":
        norm = stripped.replace(".", "").lower()
        if norm in _ABBREV:                             # Dr.  etc.  e.g.  U.S.
            return False
        if len(norm) == 1 and norm.isalpha():           # initial "J."
            return False
        if nxt is None:
            return True
        if next_char.isupper() or next_char.isdigit() or next_char in _OPEN:
            return True
        # whisper emitted a period AND ended its segment: a real boundary even though it
        # lowercased the next word ("...isn't just a tool. it's a technology...")
        return cur.seg_end

    return True                                         # '!' / '?' : strong terminators


# ---- 3. duration-aware overlong split (pause > clause > hard midpoint) --------
def _too_long(flat: list[W], lo: int, hi: int) -> bool:
    dur = flat[hi].end - flat[lo].start
    chars = sum(len(flat[k].text) + 1 for k in range(lo, hi + 1))
    return dur > MAX_SEC or chars > MAX_CHARS


def _bare(w: W) -> str:
    """First alnum token of a word, lowercased (e.g. 'The,' -> 'the'); '' if none."""
    m = _ALNUM.match(_core(w.text).lower())
    return m.group(0) if m else ""


def _gap_after(flat: list[W], k: int) -> float:
    return flat[k + 1].start - flat[k].end      # k < hi <= len-1 by caller construction


def _ok_cut(flat: list[W], k: int) -> bool:
    """Never end a fragment on a bare function word ('...games at' / '...see how the'), and
    never cut INSIDE a hyphenated compound whisper split into two tokens ('shake' | '-up')."""
    return _bare(flat[k]) not in _STOP and not flat[k + 1].text.lstrip().startswith("-")


def _leading_conj(w: W) -> bool:
    return _bare(w) in _CUT_BEFORE


def _split_overlong(flat: list[W], lo: int, hi: int) -> list[tuple[int, int]]:
    if hi - lo < 3 or not _too_long(flat, lo, hi):
        return [(lo, hi)]
    mid = flat[lo].start + (flat[hi].end - flat[lo].start) / 2.0

    def nearest(cands: list[int]) -> "int | None":
        return min(cands, key=lambda k: abs(flat[k].end - mid)) if cands else None

    interior = list(range(lo, hi))                      # cut AFTER word k (lo..hi-1)
    # (1) a REAL speaker pause: seg_end ALONE is a whisper VAD artifact (most land mid-phrase
    # with a 0.000 s gap — the id149/id188 ear bugs), so require measurable silence. No branch
    # may strand a bare function word on the left.
    cut = nearest([k for k in interior if flat[k].seg_end
                   and _gap_after(flat, k) >= MIN_PAUSE_SEC and _ok_cut(flat, k)])
    if cut is None:                                                  # (2) clause seam
        cut = nearest([k for k in interior
                       if (_core(flat[k].text)[-1:] in {",", ";", ":"}
                           or _leading_conj(flat[k + 1])) and _ok_cut(flat, k)])
    if cut is None:                                                  # (3) hard midpoint:
        # _ok_cut is a sort PREFERENCE here, never a filter — branch (3) must always cut
        cut = min(interior, key=lambda k: (not _ok_cut(flat, k), abs(flat[k].end - mid)))
    return _split_overlong(flat, lo, cut) + _split_overlong(flat, cut + 1, hi)


# ---- 3b. ultra-short sentence merge (short-text failure class) -----------------
def _chars(flat: list[W], a: int, b: int) -> int:
    return sum(len(flat[k].text) + 1 for k in range(a, b + 1)) - 1


def _merge_short(flat: list[W], spans: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """Merge ultra-short sentences (< MIN_SENT_CHARS) into an adjacent one. Neighbor with
    the smaller inter-sentence gap wins, tie → previous (short fragments usually append to
    the preceding thought); a merge never crosses MERGE_GAP_MAX, never violates _too_long
    (the overlong splitter's work must not be undone), and a CHAIN of merges never absorbs
    more than MERGE_TOTAL_GAP_MAX of internal silence in one sentence (absorbed gaps become
    continuous synthesized speech, i.e. cumulative sync drift). Isolated shorts across long
    pauses stay — the synthesize reseed-retry is their net. Fixpoint: a merged result that
    is still short is re-examined, so chains of fragments collapse fully."""
    spans = list(spans)
    absorbed = [0.0] * len(spans)                        # internal gap already swallowed per span
    i = 0
    while i < len(spans):
        a, b = spans[i]
        if _chars(flat, a, b) >= MIN_SENT_CHARS:
            i += 1
            continue
        gap_prev = flat[a].start - flat[spans[i - 1][1]].end if i > 0 else None
        gap_next = flat[spans[i + 1][0]].start - flat[b].end if i + 1 < len(spans) else None
        # a speaker change is a hard boundary: two people's lines merged are one voice reading both
        ok_prev = (gap_prev is not None and gap_prev <= MERGE_GAP_MAX
                   and flat[spans[i - 1][1]].speaker == flat[a].speaker
                   and absorbed[i - 1] + gap_prev + absorbed[i] <= MERGE_TOTAL_GAP_MAX
                   and not _too_long(flat, spans[i - 1][0], b))
        ok_next = (gap_next is not None and gap_next <= MERGE_GAP_MAX
                   and flat[spans[i + 1][0]].speaker == flat[b].speaker
                   and absorbed[i] + gap_next + absorbed[i + 1] <= MERGE_TOTAL_GAP_MAX
                   and not _too_long(flat, a, spans[i + 1][1]))
        if ok_prev and ok_next:                          # both fit: smaller gap, tie → prev
            ok_next = gap_next < gap_prev
            ok_prev = not ok_next
        if ok_prev:
            spans[i - 1] = (spans[i - 1][0], b)
            absorbed[i - 1] += gap_prev + absorbed[i]
            del spans[i], absorbed[i]
            i -= 1                                       # re-examine the merged result
        elif ok_next:
            spans[i] = (a, spans[i + 1][1])
            absorbed[i] += gap_next + absorbed[i + 1]
            del spans[i + 1], absorbed[i + 1]            # stay at i: re-examine
        else:
            i += 1
    return spans


# ---- 4. assemble sentence dicts ----------------------------------------------
def resegment(flat: list[W]) -> list[dict]:
    """Clean word list → list of sentence dicts. Pure, deterministic, no I/O."""
    if not flat:
        return []
    ranges: list[tuple[int, int]] = []
    start = 0
    for i, w in enumerate(flat):
        nxt = flat[i + 1] if i + 1 < len(flat) else None
        if _ends_sentence(w, nxt) or (nxt is not None and nxt.speaker != w.speaker):
            ranges.append((start, i))
            start = i + 1
    if start < len(flat):                               # unterminated tail
        ranges.append((start, len(flat) - 1))

    spans = [ab for lo, hi in ranges for ab in _split_overlong(flat, lo, hi)]
    spans = _merge_short(flat, spans)

    out: list[dict] = []
    for a, b in spans:
        text = " ".join(flat[k].text for k in range(a, b + 1)).strip()
        if not text:
            continue
        rec = {
            "id": len(out),                             # assigned last → always contiguous
            "text": text,
            "start": round(flat[a].start, 3),
            "end": round(flat[b].end, 3),
        }
        if flat[a].speaker is not None:                 # absent, not null, on a single speaker
            rec["speaker"] = flat[a].speaker
        out.append(rec)
    return out


def transcribe_words(model, audio_path, *, language: "str | None", beam_size: int,
                     condition_on_previous: bool) -> list[W]:
    """faster-whisper → clean, monotone word list. Body verbatim from the old run() closure.

    Module-level because it has a SECOND consumer: --repair-asr runs it over a clipped
    WINDOW of source.wav (DECISIONS 2026-07-19). Sharing one body is what keeps the repair
    and the stage from drifting apart in beam size, VAD or word_timestamps — a drift that
    would make a repaired sentence a different kind of artifact from its neighbours.

    `beam_size` is a parameter and VAD/word_timestamps are not, on purpose. The two consumers
    must not drift, so both are handed the SAME cfg.whisper_beam_size — a repair window decoded
    at beam 5 inside a transcript decoded at beam 1 would splice in a sentence that is a
    different kind of artifact from its neighbours, which is the exact drift this shared body
    exists to prevent. There is deliberately no `repair_beam_size` key: repair's whole contract
    is "delete, do not invent", i.e. its output must be indistinguishable IN KIND from the
    surrounding transcript, and a second beam key is a licence for it not to be. It is REQUIRED
    (no default) because a default would let one of the two call sites silently keep beam 5 while
    the other moved — green suite, wrong media.

    Timestamps are relative to the audio PASSED IN (flatten starts prev_end at 0.0), so a
    caller transcribing a clip must offset them itself. That is deliberately not done here:
    this function knows nothing about ctx, windows or _guard.

    `language=None` hands whisper its own detector. Both pipeline callers pass cfg.source_lang and
    always will — the third caller is --transcribe-file, whose input is a local file in no
    guaranteed language (transcribefile.py).
    """
    segments, _info = model.transcribe(
        str(audio_path),
        language=language, beam_size=beam_size,
        word_timestamps=True, vad_filter=True,
        vad_parameters=dict(min_silence_duration_ms=500),
        condition_on_previous_text=condition_on_previous,
    )
    return flatten(segments)                # consumes the lazy generator


def _stamped_key(ctx: Context) -> "str | None":
    """The asr_key recorded in this workdir's timings.json, or None when there is none.

    One reader for the three places that ask (done, _warn_mixed_rewrite, repair) so the stamp's
    location can never be spelled three ways. A non-string stamp reads as absent: a hand-edited
    timings.json must degrade to "no provenance", not crash a stage.
    """
    from .. import timings

    detail = timings.load_timings(ctx.work)[1].get("detail") or {}
    stamped = (detail.get("transcribe") or {}).get("asr_key")
    return stamped if isinstance(stamped, str) else None


class TranscribeStage:
    name = "transcribe"

    def done(self, ctx: Context) -> bool:
        """Bare artifact existence, PLUS a decode-provenance WARNING.

        Transcribe has no invalidation machinery, so an ASR config change on an existing workdir
        is a no-op — [skip] transcribe, and the operator believes a beam-1 run happened. The
        stamp makes that visible.

        It WARNS, it does not refuse (2026-07-22, after the refusing version shipped for an
        afternoon). Two measurements killed refusal: none of the 72 existing workdirs carries a
        stamp, so the check was inert exactly where the data lives, and `stamped is not None`
        meant it fired only on workdirs created after it — while a plain `--batch --force`, which
        rebuilds translation.json two stages later and was always correct, started failing the
        whole video. A guard that cannot protect the corpus and breaks working commands is worse
        than no guard. The pairing risk it was aimed at is real but rare and operator-driven; a
        loud line on the one command that can cause it is the proportionate answer.

        Pre-stamp workdirs have no asr_key and are accepted silently — the existing corpus.

        The comparison is on asr_key_core, so a cond-only difference is reported more quietly:
        it is the expected output of the per-source hatch (overdub.toml's 4szRHy_CT7s NOTE), of
        the alignment guard's own cond=False retry, and of a repair.
        """
        from ..asr import asr_key, asr_key_core

        if not ctx.work.sentences.exists():
            return False
        stamped = _stamped_key(ctx)
        want = asr_key(ctx.cfg)
        if stamped is not None and stamped != want:
            if asr_key_core(stamped) != asr_key_core(want):
                print(f"       [warn] transcribe: {ctx.work.root.name} was transcribed with ASR "
                      f"config [{stamped}] but the current config is [{want}] — this run SKIPS "
                      f"transcribe, so the transcript stays the old one. To actually re-decode, "
                      f"delete words.json + sentences.json + translation.json for this video.",
                      file=sys.stderr)
            else:
                print(f"       [info] transcribe: {ctx.work.root.name} was decoded as [{stamped}], "
                      f"config says [{want}] — condition_on_previous only (per-source hatch, the "
                      f"alignment guard, or a repair), transcript kept", file=sys.stderr)
        return True

    def _warn_mixed_rewrite(self, ctx: Context) -> None:
        """Warn when sentences.json is about to be rewritten under a new decode config while the
        translation.json built from the OLD one is still on disk.

        This is the one genuinely silent pairing: `--force --only transcribe` filters translate
        out, TranslateStage.done() is bare existence, and nothing downstream compares the two
        files — synthesize's congruence gate reads the manifest against translation.json, so a
        beam-1 transcript paired with a beam-5 translation is invisible for the rest of the run.

        It warns rather than refuses for the reason done() records: refusal also caught plain
        `--batch --force`, which rebuilds translation.json two stages later and was never wrong.
        Scoped to the artifact that makes the pairing silent — with no translation.json a forced
        re-transcribe is a legitimate move and prints nothing.
        """
        from ..asr import asr_key, asr_key_core

        if not ctx.work.translation.exists():
            return
        stamped = _stamped_key(ctx)
        want = asr_key(ctx.cfg)
        if stamped is not None and asr_key_core(stamped) != asr_key_core(want):
            print(f"       [warn] transcribe: rewriting {ctx.work.root.name} at [{want}] over a "
                  f"transcript decoded at [{stamped}] while its translation.json still exists. "
                  f"If translate does not re-run, this run ships a new transcript paired with the "
                  f"old translation and no later stage compares the two. Delete translation.json "
                  f"for this video to be sure (synthesize's congruence gate then re-renders the "
                  f"stale wavs by itself).", file=sys.stderr)

    def _guard(self, ctx: Context, asr, flat: list[W]) -> list[W]:
        """Re-run once with context feedback OFF when the word alignment looks collapsed.

        Whisper's repetition loop is fed by condition_on_previous_text, and it takes the word
        alignment down with it: the run comes back with a chain of floor-stamped words that
        flatten had to manufacture (see floor_run_ratio). Those fake timings are not cosmetic —
        a collapsed stretch leaves a slot far too short for its text, and assemble then has to
        make it fit with extreme atempo. Observed on 4szRHy_CT7s: one slot at 294 char/s,
        atempo x8.79.

        Cause-based on purpose. The HARM cannot be predicted here (it depends on the Russian
        text, which does not exist until translate, and on unit grouping absorbing free gaps —
        measured: a sentence at 178 char/s still finished at speed x1.37 because the gap after
        it swallowed the spill). So this guards the data defect, not its downstream effect.

        The retry is kept only if it at least HALVES the ratio: the flag is on for a reason
        (punctuation — DECISIONS 2026-07-17), so a marginal win does not justify losing it.
        """
        limit = ctx.cfg.transcribe_floor_run_max
        if limit <= 0 or not ctx.cfg.whisper_condition_on_previous:
            return flat
        ratio, longest = floor_run_ratio(flat)
        if ratio <= limit:
            return flat

        print(f"       [guard] word alignment looks collapsed: {ratio:.1%} of words on the "
              f"{MIN_WORD_DUR}s floor (longest chain {longest}, limit {limit:.1%}) — "
              f"re-running with condition_on_previous_text=False", file=sys.stderr)
        alt = asr(False)
        alt_ratio, alt_longest = floor_run_ratio(alt)
        if alt_ratio <= ratio / 2:
            print(f"       [guard] retry accepted: {ratio:.1%} → {alt_ratio:.1%} "
                  f"(longest chain {longest} → {alt_longest})", file=sys.stderr)
            return alt
        print(f"       [guard] retry REJECTED: {ratio:.1%} → {alt_ratio:.1%} is not a halving — "
              f"keeping the original. Timings in this video are suspect; check the run report "
              f"for speed offenders.", file=sys.stderr)
        return flat

    def _run_parakeet(self, ctx: Context, worker) -> tuple[list[W], dict, int]:
        """Decode through the .venv-parakeet worker. Returns (words, worker meta, the number of
        words the worker returned, before _dehallucinate).

        No `_guard` here, and that is not an omission: the guard re-runs whisper with context
        feedback off when the word alignment collapses, and BOTH halves of that are whisper-only.
        Parakeet has no context feedback to switch off, and it stamps on an 80 ms grid, so
        floor_run_ratio (share of words pinned to the 0.02 s MIN_WORD_DUR floor) is structurally
        0.0 on every one of the 145 videos measured 2026-08-06. A guard that cannot fire is worse
        than no guard: it reads as protection.

        The worker does its own defect handling instead — a VAD speech gate, and a re-read of any
        speech span it left uncovered — and reports both in its meta, which the caller records.
        """
        if ctx.cfg.parakeet_name_list:
            from ..parakeet import name_list

            raw, meta = worker.transcribe(ctx.work.source_audio,
                                          phrases=name_list(ctx.work.info()),
                                          alpha=ctx.cfg.parakeet_name_alpha)
        else:
            raw, meta = worker.transcribe(ctx.work.source_audio)
        flat = [W(w["text"], float(w["start"]), float(w["end"]), bool(w.get("seg_end", False)))
                for w in raw]
        # _dehallucinate STILL applies. It was written for whisper's silence loops, but Parakeet
        # produces the same shape on non-speech ("That's the seven three" x15, 2026-08-06) — the
        # engine changed, the defect class did not.
        return _dehallucinate(flat), meta, len(raw)

    def run(self, ctx: Context) -> None:
        from .. import timings
        from ..asr import asr_key

        cfg = ctx.cfg
        if cfg.asr_engine == "parakeet":
            self._warn_mixed_rewrite(ctx)
            # The session starts the worker on first use and returns once its models are loaded,
            # so the video that starts it pays the load; it is timed apart from the work and is
            # 0.0 for every later video of the sweep.
            t_load = time.perf_counter()
            worker = ctx.session.parakeet(cfg)
            load_s = time.perf_counter() - t_load
            t0 = time.perf_counter()
            flat, wmeta, worker_n_words = self._run_parakeet(ctx, worker)
            flat, names_dropped = drop_phantom_names(flat)
            ctx.work.words.write_text(
                json.dumps([{"text": w.text, "start": w.start, "end": w.end, "seg_end": w.seg_end}
                            for w in flat], ensure_ascii=False, indent=2), encoding="utf-8")
            sentences = resegment(flat)
            ctx.work.sentences.write_text(
                json.dumps(sentences, ensure_ascii=False, indent=2), encoding="utf-8")
            ctx.work.diar.unlink(missing_ok=True)   # its speaker cut no longer describes this file,
            ctx.work.transcript_view.unlink(missing_ok=True)   # nor does a view cut from old words
            work_s = time.perf_counter() - t0
            holes = wmeta.get("holes") or []
            unrecovered = wmeta.get("holes_unrecovered") or []
            timings.record_stage_detail(
                ctx.work, "transcribe", work_sec=round(work_s, 3), asr_passes=1,
                asr_key=asr_key(cfg), asr_repair_windows=len(holes),
                vad_speech_sec=wmeta.get("vad_speech_sec"),
                hole_sec=wmeta.get("hole_sec", 0.0),
                hole_words_recovered=wmeta.get("hole_words_recovered", 0),
                # The one number a human acts on: speech the SECOND read also failed to
                # transcribe. Recorded even when it is 0, so "this video was checked and is
                # clean" is distinguishable from "this video predates the check".
                holes_unrecovered=len(unrecovered),
                hole_sec_unrecovered=wmeta.get("hole_sec_unrecovered", 0.0),
                # ...and WHERE, because the count alone cannot be acted on: it says "open this
                # 20-minute video and listen" without saying where, and the spans are
                # unrecoverable afterwards — they are defined against the VAD's segments, which
                # live in the worker's venv and never reach the disk. Recovering them for the
                # 2026-08-06 batch took a second VAD pass over source.wav, which a work/ cleanup
                # would have made impossible.
                hole_spans_unrecovered=unrecovered,
                # Written at 0 as well, for the same reason as holes_unrecovered above.
                phantom_names_removed=names_dropped,
                # Written on every run, 0.0 included: the entry is merged into the file, so a run
                # that loaded nothing would otherwise keep the load of an earlier one that did.
                model_load_sec=round(load_s, 3),
                # Where the worker's time went: reading the wav and the VAD, the decode, the
                # second read of the holes.
                vad_sec=wmeta.get("vad_sec"),
                decode_sec=wmeta.get("decode_sec"),
                hole_reread_sec=wmeta.get("hole_reread_sec"),
                # Whether the words came out of a decode with the name list, and whether its tree
                # ran on triton (null without a list).
                name_list=bool(wmeta.get("name_list")),
                name_list_triton=wmeta.get("name_list_triton"),
                # The decoder's own count, before _dehallucinate and the phantom names; the words
                # that reach words.json are counted by run.json's asr.n_words.
                worker_n_words=worker_n_words)
            note = (f", {len(holes)} uncovered span(s) re-read (+"
                    f"{wmeta.get('hole_words_recovered', 0)} words)") if holes else ""
            note += phantom_names_note(names_dropped)
            print(f"       {len(flat)} words → {len(sentences)} sentences  "
                  f"({work_s:.1f}s work, {load_s:.1f}s model load{note})")
            if unrecovered:
                print(f"       [warn] {len(unrecovered)} span(s) of speech still have NO words "
                      f"after a second read ({wmeta.get('hole_sec_unrecovered', 0.0):.0f}s total, "
                      f"first at {unrecovered[0][0]:.0f}s) — this video needs an ear",
                      file=sys.stderr)
            if not flat:
                print(f"       [info] no speech detected — empty transcript "
                      f"(VAD gate, {wmeta.get('vad_blocks', 0)} speech blocks)")
            return

        # BEFORE the model load: the check costs one small JSON read and a forced rewrite over a
        # live translation.json is the one failure this stage can produce that nothing downstream
        # can see.
        self._warn_mixed_rewrite(ctx)
        # session-owned: one large-v3 load per stage SWEEP, not per video. The session
        # releases it when the sweep ends (pipeline.Session.clear) — for a single video
        # that is the end of this stage, exactly as the old local try/finally did.
        model = ctx.session.whisper(cfg, cfg.whisper_model, role="transcribe")
        # THE CLOCK STARTS HERE, after the model is in hand. The pipeline's own stage timer
        # (pipeline.run_pipeline) starts before this line and therefore charges the load — and
        # the warmup — to whichever video is first in the sweep, which is the run's true cost
        # but useless for comparing one video against another or one build against another.
        # asr.load_whisper warms the model, so no autotuning hides in the first decode either.
        t0 = time.perf_counter()
        passes = 0

        def asr(condition_on_previous: bool) -> list[W]:
            # counted, because _guard re-runs ASR when the alignment looks collapsed: those
            # videos cost roughly double, and without this the outlier has no explanation
            # six months later.
            nonlocal passes
            passes += 1
            return transcribe_words(model, ctx.work.source_audio, language=cfg.source_lang,
                                    beam_size=cfg.whisper_beam_size,
                                    condition_on_previous=condition_on_previous)

        flat = asr(cfg.whisper_condition_on_previous)
        kept = self._guard(ctx, asr, flat)
        # WHAT ACTUALLY DECODED, not the intent: _guard hands back its cond=False retry whenever
        # that retry halves the floor ratio, and a stamp recording the intent would let two
        # workdirs share one asr_key over materially different transcripts. Identity, because
        # "returned the retry object" is exactly what _guard's own tests already pin
        # (`chosen is clean` / `chosen is collapsed`, tests/test_transcribe_guard.py).
        cond_used = bool(cfg.whisper_condition_on_previous) if kept is flat else False
        flat = kept

        # raw words persisted so resegmentation can be re-tuned without re-running ASR
        ctx.work.words.write_text(
            json.dumps(
                [{"text": w.text, "start": w.start, "end": w.end, "seg_end": w.seg_end} for w in flat],
                ensure_ascii=False, indent=2,
            ),
            encoding="utf-8",
        )
        sentences = resegment(flat)
        ctx.work.sentences.write_text(
            json.dumps(sentences, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        ctx.work.diar.unlink(missing_ok=True)       # its speaker cut no longer describes this file,
        ctx.work.transcript_view.unlink(missing_ok=True)       # nor does a view cut from old words
        # after the artifacts are on disk: "from launch to exit" is the whole stage minus the
        # model, and resegmentation plus these two writes are part of what an optimization
        # would be trying to move.
        work_s = time.perf_counter() - t0
        # asr_key alongside the timings: it is the only on-disk record of WHICH decode config
        # produced this transcript, and done() reads it back to refuse a mixed-provenance workdir.
        timings.record_stage_detail(ctx.work, "transcribe", work_sec=round(work_s, 3),
                                      asr_passes=passes, asr_key=asr_key(cfg, cond=cond_used),
                                      asr_repair_windows=0,   # a fresh pass supersedes any
                                                              # earlier --repair-asr splice
                                      # ...and the count a Parakeet pass over this workdir left,
                                      # which would stand beside a transcript no name was removed
                                      # from. Null, not 0: nothing was checked here.
                                      phantom_names_removed=None,
                                      # The Parakeet worker's figures, nulled for the same reason:
                                      # no worker ran, and a Parakeet pass's numbers would stand
                                      # beside a whisper transcript.
                                      model_load_sec=None, vad_sec=None, decode_sec=None,
                                      hole_reread_sec=None, worker_n_words=None,
                                      name_list=None, name_list_triton=None)
        print(f"       {len(flat)} words → {len(sentences)} sentences  "
              f"({work_s:.1f}s excl. model load, {passes} ASR pass(es))")
