"""Assemble work/<id>/translation.json from a Sonnet sub-agent's minimal draft (route B).

README "Running" route B: the sub-agent translates and writes only the fragile, judgement
part -- {id, text_ru} per sentence. THIS script owns the deterministic, error-prone rest so
the translate-seam contract never rides on an LLM's discipline:

  - src_en / start / end   copied from sentences.json (join on id), and `speaker` when the
                           video was diarized into more than one speaker
  - text_ru / text_tts     the draft's ONE string carries both forms inline as
                           [[written|spoken]]; written_form() resolves the subtitle side and
                           spoken_form() the synthesis side, which then goes through
                           overdub.normalize.normalize_for_tts -- the SAME function the verify
                           stage applies, so the ASR round-trip is exact by construction. The
                           markup does not weaken the "never let the LLM spell text_tts" rule
                           (DECISIONS): text_tts is still DERIVED here, from a richer input,
                           and normalize_for_tts still nets whatever went unmarked.
  - status / flag          overdub.stages.translate._is_bad(...) gate -- the same reasons the
                           gate flags (empty / no_cyrillic / english_echo / runaway / refusal),
                           all on the written side except english_echo, which reads the line
                           with every span on its spoken side, so marked Latin is not an echo
  - id-contiguity          enforced (exit, never a silent drop) exactly like TranslateStage.run
  - pronounce_audit.json   pronounce.audit_summary(...) -- the audit-only operator-triage
                           artifact the pipeline expects; without it route B silently loses
                           the only detector for the out-of-dict Latin-name silent-loss class
                           (DECISIONS 2026-07-17 item F)

The ONE judgement field beyond text_ru the sub-agent also owns is `src` -- its reading of the
ENGLISH source (the source-anomaly pass). A good translator is a defect BLEACHER: DECISIONS 2026-07-19,
RyvXxApfHkk id11's ASR garbage came back as plausible Russian on the first pass and vanished
from everything downstream, and rate_implausible / dup_adjacent are blind BY CONSTRUCTION to a
semantic garble that carries no timing anomaly and no repeated span. This script copies `src`
onto translation.json, clamps an unknown kind instead of dropping it, and COUNTS how many
records carried one at all -- so a skipped anomaly pass reports as "not scanned" rather than as
a clean-looking empty report. Every src defect is a [warn], NEVER an exit: a hard failure here
would leave translation.json unwritten, which stops the resume dead at TranslateStage.run -- i.e.
the report would have decided whether the video gets dubbed at all, and a report must never do
that.

The structural checks above see the SHAPE of a draft, never its meaning, and on 2026-10-28 two
shipped dubs carried another video's lines through every one of them: their translators split the
draft into batch files in the scratchpad every agent of the wave shares, under the same names, and
merged batches another agent had written over theirs. Three meaning checks run before
translation.json is written:

  - the echo: each draft record carries `en`, the first words of the English it translates, and
    the build compares them with sentences.json at the record's id. A line written for another
    sentence does not start like its own English, whatever id the batch gave it. Every mismatch
    is warned with its id; _ECHO_RUN_BAD of them within _ECHO_RUN lines in a row -- the shape of a
    foreign batch or a shift -- or _ECHO_SHARE_PCT percent of the video -- foreign lines mixed in
    -- REFUSE, naming every mismatched id: the build writes nothing and leaves translate.pending.
    --allow-echo-mismatch bypasses that refusal and no other. A draft with no `en` at all, one written before the echo existed, builds with a
    warning that it was not checked.
  - the completeness share: the percentage of the video's lines that overdub.completeness.check()
    flags length_short (the verify stage's own rule, on the written text_ru), printed on every
    build. From 5% it is a [warn]; from 15% the build REFUSES, writes nothing and leaves
    translate.pending in place, so the video stays held back until it is translated again.
    Unlike a src defect this is not a report on the source but a verdict on the translation
    itself, the same kind as a missing id: a dub built from it speaks the wrong text.
    --allow-incomplete bypasses this refusal and no other, and says so.
  - the cross-folder check: lines of 30+ characters the video shares with another workdir under
    cfg.work_root (shared_with_siblings). It names the folder and the count from 10% of the
    video's lines and never refuses -- the video the lines came from shares them just as much.

Reusing the pipeline's own (partly private) helpers is deliberate: route B replaces only the
LLM call, so every downstream invariant stays byte-identical to what the stage itself enforces.
If _is_bad or normalize_for_tts change, this script inherits the change for free.

Run with the .venv-asr python from the repo root:

    .venv-asr\\Scripts\\python.exe -X utf8 scripts\\build_translation.py work\\<id>

CHUNKED variant, for a transcript one sub-agent cannot cover in a single window:

    ... build_translation.py work\\<id> --plan          # the cut, as JSON, for the workflow
    ... build_translation.py work\\<id> --join          # chunk drafts -> draft -> translation.json

The cut goes by a budget of source characters per chunk (--chunk-chars), the same value on every
call that names chunks. The same count over the whole transcript is the video's volume, which the
orchestrator reads to decide whether a video goes to one agent at all:

    ... build_translation.py work\\<id> --volume        # the number alone

Same seam, same contract, one extra hop: each agent writes work/<id>/translate/<from>-<to>.json
in the ordinary draft record shape, --join concatenates them into translation.draft.json and the
build below proceeds unchanged. On THIS path the chunk files are the evidence a human checks and
translation.draft.json is derived from them (queue-contract §5) -- the reverse of the one-agent
path, where the draft is what the agent itself wrote.

A draft is built only once its agent has FINISHED it. Existence and id coverage do not show that:
the agent rewrites the file in batches and sometimes once more after reading it back. So each
agent touches an empty marker as its last action -- work/<id>/translate.done for the one-agent
draft, work/<id>/translate/<from>-<to>.done per chunk -- and this script refuses, writing nothing,
when a marker is missing or older than the file it vouches for.

A successful build also removes work/<id>/translate.pending, the orchestrator's "this video is
being translated again" mark: the drain and the pipeline hold a video back while it is there.

The same script SETS that mark. Run it for every video about to be handed to a translator again,
before the agents are spawned and before any drain is started:

    ... build_translation.py work\\<id> --respawn                        # the per-video translator
    ... build_translation.py work\\<id> --respawn-chunks 0-371 372-810   # these chunk jobs

Either form creates translate.pending and deletes the markers a previous attempt left for the
agents about to run -- and only those, so a half-finished chunk chain still resumes on the markers
of the chunks left out of the list.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

# scripts/ is sys.path[0] when run as a file -- put the repo root first so `import overdub` resolves
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from overdub import completeness, pronounce              # noqa: E402
from overdub.config import Config                       # noqa: E402
from overdub.normalize import (                          # noqa: E402
    normalize_for_tts, spoken_form, written_form)
from overdub.timings import (                            # noqa: E402
    iso_from_epoch, record_stage_detail, record_stage_span, record_stage_timing)
from overdub.stages.translate import _is_bad            # noqa: E402
from overdub.workdir import WorkDir, unsettled           # noqa: E402

# Source characters per chunk: the sum of len(text) over the chunk's sentences. Characters, not
# sentences, because what an agent runs out of is the volume it has to write back, and a sentence
# count cannot see that: on 2026-09-14 four videos of 212-375 sentences (23 039-32 732 characters)
# died on the 64000-token output limit with no draft, and a cut by 400 sentences handed each of
# them back whole. 10 000 is the one size with a recorded full success -- those four, re-cut by
# hand into chunks of 8 000-11 000 characters, 12 chunks of 12 (owner decision 2026-12-08).
DEFAULT_CHUNK_CHARS = 10_000

# The video reference (--ref): how much of the uploader's description reaches the translator,
# links removed first. The orchestrator types the reference into the workflow call, so every
# character is generation it pays per video. 600 covers the opening paragraph that introduces
# the host and the guests on the podcast channels read on 2026-12-18 (eight Lex Fridman episodes:
# the names stand in its first sentence); over the 1015 sidecars in work/ that day the median
# description was 924 characters and the longest 4959.
REF_DESC_CHARS = 600
_URL = re.compile(r"https?://\S+")

# Closed source-anomaly vocabulary. Mirrored in runreport._SOURCE_KINDS, which adds
# the "unknown" bucket this file clamps into -- keep the two in sync, one is the writer and the
# other the reader. See references/translate-contract.md for what each kind means.
_SRC_KINDS = ("ok", "garbled", "truncated", "dup_neighbour", "enum_repeat",
              "context_contradiction")
_SRC_NOTE_MAX = 200          # visible cap: truncation is marked, never silent
_DUAL_COUNT = re.compile(r"\[\[[^\[\]|]*\|[^\[\]|]*\]\]")
# Latin or a digit that reached the SPOKEN side unmarked. Advisory only: normalize_for_tts
# still voices it, so this counts how often the translator left the reading to the rule
# fallback -- the class that invents pronunciations -- not how often the dub broke.
_UNMARKED = re.compile(r"[A-Za-z0-9]")
# A chunk draft or its last-action marker in work/<id>/translate/, whatever cut named it.
_CHUNK_FILE = re.compile(r"\d+-\d+\.(json|done)")

# The completeness share: the percentage of a video's lines completeness.check() flags
# length_short. Both bounds inclusive (owner decision 2026-12-13). The two drafts that carried
# another video's lines on 2026-10-28 stand at 22.7% and 18.8%; of the other 890 translated videos
# on 2026-12-13 none reached 5%.
_SHORT_WARN_PCT = 5
_SHORT_REFUSE_PCT = 15
# The cross-folder check: a line this long, found in another workdir under the same work_root,
# counts as shared; a video that shares this percentage of its lines with one folder is named.
# Shorter lines ("Да.", "Спасибо.") are said in every video and prove nothing.
_SHARED_MIN_CHARS = 30
_SHARED_WARN_PCT = 10
# The echo: every draft record carries `en`, the first three words of the English it translates,
# and the build compares them with sentences.json at the record's id. A line written for another
# sentence -- another video's, or one shifted off its id -- does not start like its own English.
# The id cannot show that: a batch written for another video carries ids too.
#
# A line matches when its echo's words, up to _ECHO_NEED of them, are found in order at the START
# of its English: within its first words, as many as the echo has plus _ECHO_LEAD -- case and
# punctuation aside, spoken shortenings spelled out (_SPELLED). So an honest echo that dropped a
# filler or two ("Um, so"), or wrote "going to" for "gonna", still matches, and a common opening
# pair ("So the", "I think") does not make another sentence's echo match: its third word must too.
# A longer echo -- a translator who copied more than three words, or the whole sentence -- must
# hold _ECHO_HOLD_PCT percent of its words: the window grows with the echo, and three words in order
# ("i", "the", "that") are found at the start of almost any English that long.
#
# The build refuses on a RUN -- _ECHO_RUN_BAD mismatches inside some _ECHO_RUN consecutive lines,
# the shape of a batch taken from another video (200 consecutive lines on 2026-10-28) or of a
# shift, which moves every line after it -- and on a SHARE: _ECHO_SHARE_PCT percent of the lines
# checked, foreign lines mixed in among the video's own. Neither ever on fewer than
# _ECHO_FLOOR mismatches. An honest translator's miscopies fall here and there and only warn.
# --allow-echo-mismatch builds anyway, with a [warn].
_ECHO_NEED = 3
_ECHO_LEAD = 3
_ECHO_HOLD_PCT = 60
_ECHO_RUN = 10
_ECHO_RUN_BAD = 7
_ECHO_SHARE_PCT = 20
_ECHO_FLOOR = 3
_WORD = re.compile(r"\w+")
_APOSTROPHE = re.compile(r"[’`ʼ‘]")
# Spoken shortenings written out, on both sides alike, so "I'm gonna" and "I am going to" read
# the same: an honest echo that spells them out must not count as another sentence's. The forms
# typed with no apostrophe are spelled out too where they are not words of their own ("Im",
# "dont"; not "its", "well", "were").
_SPELLED = [(re.compile(p), r) for p, r in (
    (r"\bcan't\b", "can not"), (r"\bwon't\b", "will not"), (r"\bcannot\b", "can not"),
    (r"\blet's\b", "let us"), (r"n't\b", " not"), (r"'m\b", " am"), (r"'re\b", " are"), (r"'s\b", " is"),
    (r"'ve\b", " have"), (r"'ll\b", " will"), (r"'d\b", " would"), (r"\bgonna\b", "going to"),
    (r"\bwanna\b", "want to"), (r"\bgotta\b", "got to"), (r"\bkinda\b", "kind of"),
    (r"(^|\s)'cause\b", r"\1because"), (r"'", ""),
    (r"\bim\b", "i am"), (r"\bcant\b", "can not"),
    (r"\b(do|does|did|is|are|was|were|has|have|had|could|would|should|must|need)nt\b", r"\1 not"),
    (r"\b(you|they)re\b", r"\1 are"), (r"\b(i|you|we|they)ve\b", r"\1 have"),
    (r"\b(that|there|what|here)s\b", r"\1 is"))]


def _words(text: str) -> list[str]:
    """Words as the echo is compared: case folded, shortenings spelled out (_SPELLED), every
    other apostrophe and all punctuation aside."""
    text = _APOSTROPHE.sub("'", text.casefold())
    for pat, rep in _SPELLED:
        text = pat.sub(rep, text)
    return _WORD.findall(text)


def _echo_matches(echo: str, src_en: str) -> bool | None:
    """Does `echo` start like `src_en`? None when the English has no word to compare.

    The longest run of the echo's words found in order (a common subsequence) within the first
    len(echo words) + _ECHO_LEAD words of the English must hold _ECHO_NEED words, or every word
    the echo or the English has when either is shorter: three words copied as they stand may hold
    fewer once a bare symbol is dropped ("With 10 %"). An echo of more words must also hold
    _ECHO_HOLD_PCT percent of them, rounded up, which no English shorter than that can give. Up to
    five words that share is three words at most, so a short echo is held as before unless it has
    more words than the whole English."""
    want = _words(src_en)
    if not want:
        return None
    got = _words(echo)
    if not got:
        return False
    head = want[:len(got) + _ECHO_LEAD]
    row = [0] * (len(head) + 1)                          # LCS, one row at a time
    for w in got:
        prev = 0
        for j, h in enumerate(head, 1):
            prev, row[j] = row[j], (prev + 1 if w == h else max(row[j], row[j - 1]))
    hold = -(-_ECHO_HOLD_PCT * len(got) // 100)                # ceil
    return row[-1] >= max(min(_ECHO_NEED, len(got), len(want)), hold)


def _echo_refusal(bad: list[bool]) -> str | None:
    """Why the echoes refuse the build, or None. `bad` holds one flag per checked line, in order.

    A run: _ECHO_RUN_BAD mismatches inside some _ECHO_RUN consecutive lines (a video shorter than
    that is one window, held to the same share); or a share: _ECHO_SHARE_PCT percent of all the
    lines. Neither on fewer than _ECHO_FLOOR mismatches: one or two miscopied echoes in a tiny
    video, or in a draft where only those records carry `en`, warn."""
    n, n_bad = len(bad), sum(bad)
    if n_bad < _ECHO_FLOOR:
        return None
    width = min(_ECHO_RUN, n)
    need = max(_ECHO_FLOOR, -(-_ECHO_RUN_BAD * width // _ECHO_RUN))   # ceil of the same share
    if any(sum(bad[s:s + width]) >= need for s in range(n - width + 1)):
        return f"{need}+ of {width} lines in a row"
    if n_bad * 100 >= _ECHO_SHARE_PCT * n:
        return f"{100 * n_bad / n:.0f}% of the {n} lines checked, at least {_ECHO_SHARE_PCT}%"
    return None


def _id_ranges(ids: list[int]) -> str:
    """[3, 4, 5, 9, 12, 13] -> '3-5, 9, 12-13'."""
    out: list[str] = []
    for i in ids:
        if out and i == last + 1:
            out[-1] = f"{out[-1].split('-')[0]}-{i}"
        else:
            out.append(str(i))
        last = i
    return ", ".join(out)


def _load_draft(path: Path) -> dict[int, tuple[str, str | None, str, str | None]]:
    """Draft the sub-agent wrote: JSON list [{id, text_ru, en, src, src_note?}, ...]
    -> {id: (text_ru, src|None, src_note, en|None)}. src is None when the record carried none
    (an UNSCANNED record -- counted, warned, never fatal: see build()); en is None when the
    record carries no echo (a draft from before it -- warned, never fatal)."""
    # Named per message because the chunked path loads SIX of these per video: "record 12" with no
    # file in front of it addresses nothing an operator can re-run.
    who = f"draft {path.name}"
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, list):
        sys.exit(f"[FAIL] {who} is not a JSON list")
    out: dict[int, tuple[str, str | None, str, str | None]] = {}
    for i, rec in enumerate(raw):
        try:
            sid = int(rec["id"])
            text_ru = rec["text_ru"]
        except (TypeError, KeyError, ValueError) as e:
            sys.exit(f"[FAIL] {who} record {i} missing id/text_ru ({e}): {rec!r}")
        if not isinstance(text_ru, str):
            # str() coercion would voice a JSON null literally ("None" -> "нон") and it
            # passes every _is_bad gate -- reject the type, don't launder it
            sys.exit(f"[FAIL] {who} record {i}: text_ru is not a string: {rec!r}")
        if sid in out:
            sys.exit(f"[FAIL] {who} has duplicate id {sid}")
        # src / src_note are REPORT fields -- a wrong id set produces a wrong DUB (hence the
        # exits above), a mislabeled report row produces a slightly-wrong report. Warn, degrade.
        src = rec.get("src") if isinstance(rec, dict) else None
        note = rec.get("src_note") if isinstance(rec, dict) else None
        if src is not None and not isinstance(src, str):
            print(f"[warn] {who} record {i}: src is not a string ({src!r}) -> unscanned")
            src = None
        if not isinstance(note, str):
            if note is not None:
                print(f"[warn] {who} record {i}: src_note is not a string -> dropped")
            note = ""
        echo = rec.get("en")
        if echo is not None and not isinstance(echo, str):
            print(f"[warn] {who} record {i}: en is not a string ({echo!r}) -> not checked")
            echo = None
        out[sid] = (text_ru, src, note.strip(), echo)
    return out


def wave_window(work: WorkDir, chunk_paths: list[Path] | None = None) -> "tuple[float, float] | None":
    """(start, end) POSIX timestamps of the Sonnet translate wave for this video, or None if
    unmeasurable.

    NOTHING ELSE RECORDS THIS. The LLM call left the host at the translate seam, so the wave is not
    a pipeline stage: `translate` appeared in the `stages` map of ZERO of 252 timings.json on
    2026-08-05, and the only other copy of the number is the `duration_ms` of a `Workflow`
    notification, which is per WAVE (not per video) and dies with the session. So every throughput
    figure the project publishes silently excludes the seam — measured the same day, a digest
    reading ×3.73 against an actual ×1.31.

    Both ends come off the filesystem because neither side can stamp a clock: the sub-agent is
    forbidden to report its own runtime (queue-contract §7 — it touches a marker and the filesystem
    stamps it), and a workflow script cannot call Date.now() at all (it would break resume).

      start = translate.started, touched by the agent as its FIRST action
      end   = the last thing an agent wrote: the draft, or the newest chunk file on the chunked
              path (there --join writes the draft itself, so the draft's mtime is OUR clock, not
              the agent's)

    Returns None rather than a guess in every case it cannot stand behind — a missing marker costs
    a timing and nothing else (§7), and a wrong number here would be laundered into total_wall_s
    and RTF, where nothing downstream could ever contradict it.
    """
    marker = work.root / "translate.started"
    if not marker.exists():
        return None
    ends = [p for p in (chunk_paths or []) if p.exists()]
    if not ends:
        draft = work.root / "translation.draft.json"
        if not draft.exists():
            return None
        ends = [draft]
    start = marker.stat().st_mtime
    end = max(p.stat().st_mtime for p in ends)
    if end <= start:
        return None                                      # stale marker from an earlier attempt
    # A marker older than the transcript belongs to a PREVIOUS translate of a since-repaired
    # sentences.json: measuring from it would bill this wave for the gap between two runs.
    if work.sentences.exists() and start < work.sentences.stat().st_mtime:
        return None
    return start, end


def wave_wall_s(work: WorkDir, chunk_paths: list[Path] | None = None) -> float | None:
    """Seconds of wall clock in the translate wave, or None — wave_window's two ends subtracted."""
    win = wave_window(work, chunk_paths)
    return None if win is None else round(win[1] - win[0], 3)


def source_chars(sentences: list[dict]) -> int:
    """Characters of source text in these sentences: the one measure the chunk budget and the
    video's volume (--volume) are both counted in."""
    return sum(len(s["text"]) for s in sentences)


def plan_by_chars(sentences: list[dict], budget: int = DEFAULT_CHUNK_CHARS) -> list[dict]:
    """Cut the transcript into {from, to} id ranges, each as long as `budget` source characters
    allow.

    Ranges are inclusive on both ends, in order, and cover every sentence exactly once. No chunk
    is longer than the budget except one holding a single sentence that is longer by itself: a
    sentence is the translation unit and is never split. The last chunk is whatever is left,
    however short -- merging it into its neighbour would put that one over the budget.

    Pure and deterministic, which the chunked path rests on: --plan, --join and --respawn-chunks
    each compute the cut, and the chunk file names are derived from it.
    """
    chunks: list[dict] = []
    start = size = 0
    for i, s in enumerate(sentences):
        chars = source_chars([s])
        if i > start and size + chars > budget:
            chunks.append({"from": sentences[start]["id"], "to": sentences[i - 1]["id"]})
            start, size = i, 0
        size += chars
    if sentences:
        chunks.append({"from": sentences[start]["id"], "to": sentences[-1]["id"]})
    return chunks


def join_chunks(work: WorkDir, chunks: list[dict]) -> tuple[Path, list[tuple[str, int]]]:
    """Concatenate work/<id>/translate/<from>-<to>.json into translation.draft.json.

    Verifies coverage the same way route E's join does, and for the same reason: a planner bug and
    an agent that stopped early are indistinguishable once the records are in one list. Each chunk
    must carry EXACTLY its own declared range -- a missing id costs a dub, an id outside the range
    means two agents wrote one sentence and the later one silently wins.

    Every chunk of the plan must also carry a fresh <from>-<to>.done marker (workdir.unsettled):
    a chunk file exists from its agent's first batch, and one that already covers its range can
    still be rewritten. The whole plan is checked in one pass before anything is read, and a
    chunk with no file yet counts as unfinished like any other -- chunks are chained, so "the next
    one has not started" is the ordinary state of a wave in flight. The refusal therefore names
    every chunk still open, and the draft is never written from a mix of finished and unfinished
    chunks.

    Nor from a mix of cuts: a chunk file or marker in translate/ whose name is not in `chunks` was
    written for another plan -- by sentence count, or at another budget -- and refuses the join
    before anything else is looked at, the video named. A name the two cuts share passes: it is
    the same id range of the same transcript.

    Returns (draft_path, rows) where rows are (chunk name, record count) for the operator print.
    """
    sentences = json.loads(work.sentences.read_text(encoding="utf-8"))
    if not isinstance(sentences, list) or not sentences:
        sys.exit(f"[FAIL] {work.sentences} is not a non-empty sentence list")
    sent_ids = {s["id"] for s in sentences}

    paths = [work.translate_dir / f"{ch['from']}-{ch['to']}.json" for ch in chunks]
    # Checked before the markers: with another cut on disk the chunks of this one are usually
    # open too, and "not finished" would send the operator to wait for agents instead.
    cut = {p.stem for p in paths}
    foreign = sorted(p.name for p in work.translate_dir.glob("*")
                     if _CHUNK_FILE.fullmatch(p.name) and p.stem not in cut)
    if foreign:
        sys.exit(f"[FAIL] {work.root.name}: translate/ holds {len(foreign)} chunk file(s) or "
                 f"marker(s) of another cut: {', '.join(foreign[:20])}"
                 f"{' ...' if len(foreign) > 20 else ''} -- names that are not in the cut "
                 f"--plan prints for this video at this --chunk-chars. They were written for a "
                 f"plan made by sentence count or at another --chunk-chars, and a translation is "
                 f"never joined from a mix of cuts. If this --join was given another "
                 f"--chunk-chars than its --plan, repeat it with that value; otherwise delete "
                 f"the named files, run --plan and translate the chunks of that cut that are "
                 f"not on disk yet. Nothing written.")
    open_chunks = [(p, why) for p in paths
                   if (why := unsettled(p, p.with_suffix(".done"))) is not None]
    if open_chunks:
        # A chunk FILE that is missing is also the shape a STALE plan takes: a --repair-asr pass
        # renumbers every later id, so the cut moves and the chunk files on disk are named for
        # ranges nobody now asks for.
        stale = ("" if all(p.exists() for p, _ in open_chunks) else
                 " A chunk with no file at all is also what a stale plan looks like: if a "
                 "--repair-asr pass renumbered the ids, re-run --plan and translate the new cut.")
        sys.exit(f"[FAIL] {len(open_chunks)} of {len(paths)} chunk(s) are not finished: "
                 f"{', '.join(f'{p.name} ({why})' for p, why in open_chunks)} -- a sub-agent "
                 f"touches its chunk's .done as its last action, so these are not started, still "
                 f"being written, or marked by a previous attempt; wait for them, or re-run those "
                 f"chunks alone (the others are on disk).{stale} Nothing written.")

    merged: dict[int, tuple[str, str | None, str, str | None]] = {}
    rows: list[tuple[str, int]] = []
    for ch, path in zip(chunks, paths):
        name = path.name
        part = _load_draft(path)
        expected = [i for i in sent_ids if ch["from"] <= i <= ch["to"]]
        missing = sorted(i for i in expected if i not in part)
        if missing:
            sys.exit(f"[FAIL] chunk {name} is missing {len(missing)} sentence(s): ids "
                     f"{missing[:20]}{' ...' if len(missing) > 20 else ''} -- re-run this chunk")
        extra = sorted(i for i in part if i not in set(expected))
        if extra:
            sys.exit(f"[FAIL] chunk {name} carries {len(extra)} id(s) outside its own range "
                     f"{ch['from']}..{ch['to']}: {extra[:20]} -- two agents would be writing one "
                     f"sentence; re-run this chunk")
        merged.update(part)
        rows.append((name, len(expected)))

    # No "is every sentence in some chunk" check here, deliberately: plan_by_chars covers 0..n-1 by
    # construction (tests/test_build_translation.py asserts it), each chunk is verified against its
    # own declared range just above, and build() below re-checks the assembled draft against
    # sentences.json anyway. A fourth net over the same hole is code that cannot run.
    # The echo goes through with the line: build() compares it with sentences.json, and a chunk
    # joined without it would only be warned as unchecked.
    draft = []
    for sid in sorted(merged):
        text_ru, src, note, echo = merged[sid]
        rec: dict = {"id": sid, "text_ru": text_ru}
        if echo is not None:
            rec["en"] = echo
        if src is not None:
            rec["src"] = src
        if note:
            rec["src_note"] = note
        draft.append(rec)

    path = work.root / "translation.draft.json"
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(draft, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)                                # atomic: never a torn draft
    return path, rows


def announce_respawn(work: WorkDir, chunk_names: list[str] | None = None) -> list[str]:
    """Mark this video as being translated again and delete the markers of the agents about to
    run. Returns the workdir-relative names it deleted.

    `chunk_names` is None for the per-video translator, else the <from>-<to> names in the job list
    of the chunk call.

    The mark goes first: a crash between the two halves then leaves a video that is held back,
    never one that reads as finished. The deletions are the other half of the same announcement.
    Until the new agent's first write lands, a previous attempt's draft and its last-action marker
    are still a finished pair, and a build or a join would take the old text for the new.

      per-video  translate.started, translate.done. The chunk markers stay: a video once joined
                 from chunks keeps them, and the mark is what holds it.
      chunks     <from>-<to>.done of the named chunks, and translate.done of an earlier per-video
                 attempt. Every other chunk marker stays -- a chunk left out of the job list is
                 finished, and its marker is how the chain resumes. translate.started stays too:
                 only the first chunk of a chain touches it, so a re-run of a later link has
                 nothing to replace it with.
    """
    work.translate_pending.touch()
    if chunk_names is None:
        stale = [work.root / "translate.started", work.translate_done]
    else:
        stale = [*(work.translate_dir / f"{name}.done" for name in chunk_names),
                 work.translate_done]
    removed: list[str] = []
    for path in stale:
        if path.exists():
            path.unlink()
            removed.append(path.relative_to(work.root).as_posix())
    return removed


def video_reference(work: WorkDir) -> dict[str, str]:
    """The reference the translator spells names by: the video's title, its channel (the uploader
    when the sidecar names no channel) and the opening of its description, links removed and cut
    at a word to REF_DESC_CHARS. Each field is left out when the sidecar gives no text for it, so
    a video with no sidecar gets {}."""
    info = work.info() or {}

    def text(key: str) -> str:
        value = info.get(key)
        return value.strip() if isinstance(value, str) else ""

    desc = "\n".join(line.rstrip() for line in _URL.sub("", text("description")).splitlines())
    desc = re.sub(r"\n{3,}", "\n\n", desc).strip()
    if len(desc) > REF_DESC_CHARS:
        head = desc[:REF_DESC_CHARS - 1]
        cut = max(head.rfind(" "), head.rfind("\n"))
        desc = (head[:cut] if cut > 0 else head).rstrip() + "…"
    ref = {"title": text("title"), "channel": text("channel") or text("uploader"),
           "description": desc}
    return {k: v for k, v in ref.items() if v}


def _shared_key(text: str) -> str:
    """A line as the cross-folder check compares it: spacing collapsed, case folded."""
    return " ".join(text.split()).casefold()


def _folder_lines(folder: Path) -> set[str]:
    """Keys of the lines in a workdir's translation.json and translation.draft.json that are long
    enough to count. A draft's markup is resolved to its written side, as translation.json holds
    it. A file that is absent, half-written or not a list of records adds nothing: this check only
    warns, so nothing it reads may stop a build."""
    keys: set[str] = set()
    for name in ("translation.json", "translation.draft.json"):
        try:
            recs = json.loads((folder / name).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(recs, list):
            continue
        for rec in recs:
            text = rec.get("text_ru") if isinstance(rec, dict) else None
            if isinstance(text, str) and len(text) >= _SHARED_MIN_CHARS:
                # a thousand folders are read on every build: resolve markup only where it is
                key = _shared_key(written_form(text) if "[[" in text else text)
                if len(key) >= _SHARED_MIN_CHARS:
                    keys.add(key)
    return keys


def shared_with_siblings(work: WorkDir, lines: list[str], work_root: Path
                         ) -> list[tuple[str, int]]:
    """(folder name, lines shared) for every other workdir under `work_root` that holds at least
    _SHARED_WARN_PCT percent of this video's `lines` -- the written text_ru, one per sentence.

    A line counts when it has _SHARED_MIN_CHARS characters or more and the other folder's
    translation.json or translation.draft.json holds the same line, spacing and case aside. The
    percentage is of ALL the video's lines. Only the siblings inside work_root are read: a workdir
    built from anywhere else compares nothing, and the video's own files are never compared.

    A warning and never a refusal: the video the lines were taken FROM shares them just as much --
    on 2026-10-28 the source shared 206 and 405 lines with the two drafts that copied it -- and so
    do the deliberate copies kept outside work_root. Nothing on disk tells which side copied."""
    try:
        root, base = work.root.resolve(), Path(work_root).resolve()
        if root.parent != base:
            return []
        siblings = sorted(p for p in base.iterdir() if p.is_dir() and p.name != root.name)
    except OSError:
        return []
    ours = [k for k in map(_shared_key, lines) if len(k) >= _SHARED_MIN_CHARS]
    if not ours:
        return []                                        # nothing to look for: read no file
    hits: list[tuple[str, int]] = []
    for folder in siblings:
        theirs = _folder_lines(folder)
        n = sum(k in theirs for k in ours)
        if n and n * 100 >= _SHARED_WARN_PCT * len(lines):
            hits.append((folder.name, n))
    return hits


def build(work: WorkDir, draft_path: Path, cfg: Config, allow_incomplete: bool = False,
          allow_echo_mismatch: bool = False
          ) -> tuple[int, int, int, int, list[tuple[int, str, str, str]]]:
    """Write work/<id>/translation.json from the draft.

    Refuses, writing nothing, when the lines' `en` does not start their own English on a run or a
    share of the lines (_echo_refusal) -- unless `allow_echo_mismatch` -- and when _SHORT_REFUSE_PCT percent of the
    lines or more are length_short -- unless `allow_incomplete`. Each flag bypasses its own refusal
    and no other.

    Returns (total, flagged, source_anomalies, scanned, anomaly_rows) -- the rows are
    (id, kind, note, src_en) so main() can print each anomaly WITH its English source at the
    seam, hours before synthesize, where --repair-asr is still cheap."""
    sentences = json.loads(work.sentences.read_text(encoding="utf-8"))
    draft = _load_draft(draft_path)

    sent_ids = [s["id"] for s in sentences]
    missing = [i for i in sent_ids if i not in draft]
    if missing:
        sys.exit(f"[FAIL] draft is missing {len(missing)} sentence(s): ids "
                 f"{missing[:20]}{' ...' if len(missing) > 20 else ''}")
    extra = [i for i in draft if i not in set(sent_ids)]
    if extra:
        sys.exit(f"[FAIL] draft has {len(extra)} id(s) not in sentences.json: {extra[:20]}")

    out: list[dict] = []
    n_fail = 0
    n_scanned = n_anom = 0
    n_dual = n_unmarked = 0
    n_short = 0
    n_wordy = 0
    echoed: list[tuple[int, bool]] = []                  # (id, mismatched) of every checked line
    audit_src: list[dict] = []
    anom_rows: list[tuple[int, str, str, str]] = []
    for s in sentences:                                  # sentence order is the source of truth
        sid = s["id"]
        src_en = s["text"]
        raw_ru, src, note, echo = draft[sid]
        if _words(src_en):
            n_wordy += 1
            if echo is not None:
                echoed.append((sid, not _echo_matches(echo, src_en)))
        # The draft carries BOTH forms inline; translation.json carries neither markup nor a
        # choice — text_ru is the written side, text_tts the spoken one. Resolving here rather
        # than downstream is what keeps every consumer unchanged: assemble still reads text_ru
        # for the SRT, verify still reads text_tts, and neither has to know markup exists.
        raw_ru = raw_ru.strip()
        text_ru = written_form(raw_ru)
        spoken = spoken_form(raw_ru)
        # The pipeline's own gate, on the subtitle side — except english_echo, which measures the
        # line with each well-formed span replaced by its spoken side (before normalization), so
        # Latin the translator marked on purpose does not count and unmarked Latin still does.
        reason = _is_bad(text_ru, src_en, cfg, echo_text=spoken)
        rec = {
            "id": sid, "start": s["start"], "end": s["end"], "src_en": src_en,
            "text_ru": text_ru, "text_tts": normalize_for_tts(spoken),
            "status": "ok" if reason is None else "failed", "attempts": 1,
        }
        if s.get("speaker") is not None:                 # diarized: whose voice reads it
            rec["speaker"] = s["speaker"]
        # The audit must see the string that BECOMES the dub, not the one the subtitle shows.
        # audit_summary reads a record's text_ru, and since 2026-08-11 that field is the WRITTEN
        # side, where Latin is legitimate and never reaches the pronounce chain at all. Auditing
        # it would report every marked name as an invented reading (measured: 75 of them on
        # L0nBN6ME7VQ, none real) while going blind to the unmarked tokens that ARE guessed --
        # noise up, signal down, on the only detector this silent-loss class has.
        audit_src.append({"id": sid, "text_ru": spoken})
        n_dual += len(_DUAL_COUNT.findall(raw_ru))
        if _UNMARKED.search(spoken):
            n_unmarked += 1                              # normalize_for_tts still nets these
        # The verify stage's own rule, on the same written side it reads, so the share below
        # counts exactly what verify would flag line by line.
        n_short += "length_short" in completeness.check(src_en, text_ru, cfg)["flags"]
        if reason is not None:
            # flagged, never hidden; a flagged line never blocks the build on its own -- only the
            # length_short share of the whole video does
            rec["flag"] = reason
            n_fail += 1
        if src is not None:
            n_scanned += 1
            if src not in _SRC_KINDS:
                # clamp, never drop: an unknown kind must not vanish, and must not fail the
                # build either -- a report never gates a dub (the source-anomaly pass is
                # informational, DECISIONS 2026-07-20 D2).
                print(f"[warn] id {sid}: unknown src {src!r} -> unknown")
                note = f"[raw src={src!r}] {note}".strip()
                src = "unknown"
            # `src` is copied for EVERY scanned record, "ok" included: this file is written by
            # Python, not by an LLM, so the copy costs zero output tokens and ~1% of the record's
            # bytes, and it is what makes run.json's `scanned` derivable from translation.json
            # alone, forever, surviving --rebuild. The token argument applies to the DRAFT.
            rec["src"] = src
            if src != "ok":
                if not note:
                    print(f"[warn] id {sid}: src={src!r} with no src_note")
                rec["src_note"] = (note[:_SRC_NOTE_MAX].rstrip() + " …[truncated]"
                                   if len(note) > _SRC_NOTE_MAX else note)
                anom_rows.append((sid, src, rec["src_note"], src_en))
                n_anom += 1
        out.append(rec)

    ids = [o["id"] for o in out]
    if ids != list(range(len(sentences))):               # never-drop invariant (mirrors TranslateStage)
        sys.exit(f"[FAIL] translation ids not contiguous (never-drop invariant): {ids}")

    if not echoed and n_wordy:
        print("[warn] no record carries 'en' -- this draft was not checked against "
              "sentences.json (a draft from before the echo, or a translator that skipped it)")
    elif len(echoed) < n_wordy:
        print(f"[warn] only {len(echoed)}/{n_wordy} records carry 'en' -- the rest were not "
              f"checked against sentences.json")
    echo_bad = [sid for sid, bad in echoed if bad]
    echo_why = _echo_refusal([bad for _, bad in echoed])
    if echo_bad and echo_why is None:
        print(f"[warn] {len(echo_bad)}/{len(out)} line(s) carry an 'en' that does not start their "
              f"own English, ids {_id_ranges(echo_bad)} -- read them against sentences.json; "
              f"{_ECHO_RUN_BAD} such lines within {_ECHO_RUN} in a row, or {_ECHO_SHARE_PCT}% of "
              f"the video, refuse the build")
    if echo_why is not None and allow_echo_mismatch:
        print(f"[warn] echo check bypassed: {len(echo_bad)}/{len(out)} lines, ids "
              f"{_id_ranges(echo_bad)}, {echo_why}")

    shared = shared_with_siblings(work, [o["text_ru"] for o in out], cfg.work_root)
    if shared:
        print(f"[warn] lines shared with another workdir: "
              f"{', '.join(f'{name} {n}/{len(out)}' for name, n in shared)} -- lines of "
              f"{_SHARED_MIN_CHARS}+ characters found as they are (case and spacing aside) in "
              f"that folder's translation.json or translation.draft.json. A draft taken from "
              f"another folder looks like this, and so does the folder it was taken from: read "
              f"both against their English")
    # Integer comparison: the bounds are inclusive, and 0.15 * 20 is not 3 in floating point.
    share = f"{100 * n_short / len(out) if out else 0:.1f}% of lines ({n_short}/{len(out)})"
    refuse = bool(out) and n_short * 100 >= _SHORT_REFUSE_PCT * len(out)
    warn = bool(out) and n_short * 100 >= _SHORT_WARN_PCT * len(out)
    if allow_incomplete:
        print("[warn] completeness check bypassed")
    print(f"[{'warn' if warn else 'ok'}] length_short: {share}"
          + (f" -- from {_SHORT_WARN_PCT}% read those lines against their English; from "
             f"{_SHORT_REFUSE_PCT}% the build refuses" if warn else ""))
    if echo_why is not None and not allow_echo_mismatch:
        # One line: drain.py reports the last line of a failed build, and this is the reason. It
        # names EVERY mismatched id, so a chunked video re-runs all the chunks that need it at once.
        sys.exit(f"[FAIL] {work.root.name}: {len(echo_bad)}/{len(out)} lines carry an 'en' that "
                 f"does not start their own English, on {echo_why}; ids {_id_ranges(echo_bad)} "
                 f"-- lines written for other sentences: "
                 f"another video's, or shifted off their ids. translation.json not written, "
                 f"translate.pending left as it was: translate the video again (on the chunked "
                 f"path, the chunks holding those ids), or build it anyway with "
                 f"--allow-echo-mismatch after reading them against their English")
    if refuse and not allow_incomplete:
        # One line: drain.py reports the last line of a failed build, and this is the reason.
        sys.exit(f"[FAIL] {work.root.name}: length_short on {share}, at least "
                 f"{_SHORT_REFUSE_PCT}% -- the Russian of that many lines is under "
                 f"{cfg.completeness_len_ratio_min} of the length of its English, the shape of a "
                 f"draft that is not this video's translation, is retold, or was taken from "
                 f"another folder. translation.json not written, translate.pending left as it "
                 f"was: translate the video again, or build it anyway with --allow-incomplete")

    tmp = work.translation.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, work.translation)                    # atomic: never a torn translation.json

    # pronounce audit -- same audit-only artifact as TranslateStage.run (written, never
    # read back): operator triage of what the pipeline invented for Latin tokens
    audit = pronounce.audit_summary(work.root.name, audit_src)
    atmp = work.pronounce_audit.with_suffix(".json.tmp")
    atmp.write_text(json.dumps(audit, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(atmp, work.pronounce_audit)
    if n_dual or n_unmarked:
        print(f"[ok] dual-form: {n_dual} marked span(s); {n_unmarked}/{len(out)} line(s) still "
              f"carry unmarked latin/digits (voiced by the rule fallback)")
    elif len(out):
        print(f"[warn] not one [[written|spoken]] span in {len(out)} lines -- the translator "
              "ignored contract rules 5-6, so every name and number is left to the fallback")
    return len(out), n_fail, n_anom, n_scanned, anom_rows


def main(argv: list[str] | None = None) -> None:
    # No abbreviations: --chunk, which used to count sentences, would otherwise be read as
    # --chunk-chars, and `--chunk 100` would cut a chunk per sentence instead of failing.
    p = argparse.ArgumentParser(
        prog="build_translation", allow_abbrev=False,
        description="Assemble translation.json from a {id,text_ru} draft (route B / Sonnet).")
    p.add_argument("workdir", type=Path, help="per-video work dir, e.g. work/<id>")
    p.add_argument("--draft", type=Path, default=None,
                   help="draft JSON [{id,text_ru}] (default: <workdir>/translation.draft.json)")
    p.add_argument("--config", type=Path, default=Path("overdub.toml"),
                   help="TOML config for _is_bad thresholds; built-in defaults if absent")
    p.add_argument("--plan", action="store_true",
                   help="print the chunk cut as JSON and stop (chunked path, long transcripts)")
    p.add_argument("--join", action="store_true",
                   help="assemble the draft from <workdir>/translate/*.json first, then build")
    p.add_argument("--volume", action="store_true",
                   help="print the transcript's volume in source characters, the number alone, "
                        "and stop")
    p.add_argument("--chunk-chars", type=int, default=DEFAULT_CHUNK_CHARS, metavar="N",
                   help=f"source characters per chunk (default {DEFAULT_CHUNK_CHARS}). The SAME "
                        f"value must be used for --plan, --join and --respawn-chunks, or the chunk "
                        f"file names will not match.")
    p.add_argument("--respawn", action="store_true",
                   help="announce a re-translate by the per-video translator and stop: create "
                        "translate.pending, delete translate.started and translate.done")
    p.add_argument("--respawn-chunks", nargs="+", metavar="FROM-TO",
                   help="announce a re-translate of these chunks -- the job list of the chunk "
                        "call -- and stop: create translate.pending, delete each named chunk's "
                        ".done and translate.done. Needs the --chunk-chars the cut was planned "
                        "with.")
    p.add_argument("--ref", action="store_true",
                   help="print the video reference for the translator prompt -- title, channel, "
                        "the description's opening -- as one JSON line {<id>: {...}}, {} when "
                        "the sidecar gives none, and stop")
    p.add_argument("--allow-incomplete", action="store_true",
                   help=f"build even when {_SHORT_REFUSE_PCT}%% of the lines or more are "
                        f"length_short; bypasses that refusal and no other")
    p.add_argument("--allow-echo-mismatch", action="store_true",
                   help="build even when the records' en does not start their own English on a "
                        "run of lines; for a draft a human has read against its English. Bypasses "
                        "that refusal and no other")
    args = p.parse_args(argv)
    if args.ref and (args.respawn or args.respawn_chunks or args.plan or args.join or args.draft
                     or args.volume):
        p.error("--ref prints the video reference and builds nothing: it does not combine with "
                "another mode")
    if args.respawn or args.respawn_chunks:
        # Two spellings on purpose: with one flag taking an optional list, an EMPTY job list would
        # read as the per-video form, leave every chunk marker in place and let the join take the
        # previous attempt's chunks. Here an empty list is a usage error.
        if args.respawn and args.respawn_chunks:
            p.error("--respawn is the per-video translator, --respawn-chunks the chunk jobs: "
                    "give one of them")
        if args.plan or args.join or args.draft or args.volume:
            p.error("--respawn and --respawn-chunks announce a re-translate and build nothing: "
                    "they do not combine with --plan, --join, --draft or --volume")

    work = WorkDir(args.workdir)
    if args.ref:
        ref = video_reference(work)
        print(json.dumps({work.root.name: ref} if ref else {}, ensure_ascii=False))
        return
    if not work.sentences.exists():
        sys.exit(f"[FAIL] {work.sentences} not found -- run transcribe first")

    sentences = json.loads(work.sentences.read_text(encoding="utf-8"))
    if args.respawn or args.respawn_chunks:
        if args.respawn_chunks:
            # A name outside the cut is a chunk the join will never read, so its agent's work is
            # lost -- and the chunk that WAS meant keeps its old marker and reads as finished.
            cut = [f"{c['from']}-{c['to']}"
                   for c in plan_by_chars(sentences, args.chunk_chars)]
            unknown = [n for n in args.respawn_chunks if n not in cut]
            if unknown:
                sys.exit(f"[FAIL] not in this video's cut at --chunk-chars {args.chunk_chars}: "
                         f"{', '.join(unknown)} -- the cut is {', '.join(cut)}; pass the names "
                         f"--plan printed, with the --chunk-chars it was run with. Nothing "
                         f"written.")
        removed = announce_respawn(work, args.respawn_chunks)
        print(f"[ok] {work.root.name}: {work.translate_pending.name} set, "
              f"removed {', '.join(removed) if removed else 'no stale marker'}")
        return
    if args.volume:
        print(source_chars(sentences))
        return
    if args.plan:
        # Printed as one JSON line so the orchestrator can hand it to the workflow verbatim
        # instead of retyping ranges -- the same handoff route E's --plan uses.
        print(json.dumps(plan_by_chars(sentences, args.chunk_chars), ensure_ascii=False))
        return

    chunk_paths: list[Path] = []
    if args.join:
        if args.draft:
            sys.exit("[FAIL] --join builds the draft from the chunk files; --draft contradicts it")
        plan = plan_by_chars(sentences, args.chunk_chars)
        draft_path, rows = join_chunks(work, plan)
        chunk_paths = [work.translate_dir / f"{c['from']}-{c['to']}.json" for c in plan]
        print(f"[ok] joined {len(rows)} chunk(s) -> {draft_path}")
        for name, n in rows:
            print(f"  chunk {name}  {n} sentences")
    else:
        draft_path = args.draft or (work.root / "translation.draft.json")
    if not draft_path.exists():
        sys.exit(f"[FAIL] draft not found: {draft_path}")
    if not args.join:
        # --join is exempt: it wrote this draft itself a moment ago, from chunks whose own markers
        # it has just checked, so there is no agent left whose last write could still be coming.
        why = unsettled(draft_path, work.translate_done)
        if why is not None:
            sys.exit(f"[FAIL] draft not finished: {why} -- the translator touches "
                     f"{work.translate_done.name} as its last action, so it is still writing, died "
                     f"before the end, or the marker is a previous attempt's (a draft joined from "
                     f"chunk files is built with --join instead). Nothing written.")

    total, n_fail, n_anom, n_scanned, anom_rows = build(work, draft_path,
                                                        Config.load(args.config),
                                                        args.allow_incomplete,
                                                        args.allow_echo_mismatch)
    # translation.json now holds the new text, so the re-translate the orchestrator announced is
    # over. Removed here and nowhere else: every refusal above leaves the mark in place, and the
    # video stays held back until a build goes through.
    work.translate_pending.unlink(missing_ok=True)
    # The seam surface: step 2 runs HOURS before synthesize, so an anomaly named here is one a
    # human can still act on cheaply (--repair-asr <ids>, then re-run step 2 for that video).
    if n_scanned == 0:
        print("[warn] no record carried a 'src' field -- the source-anomaly pass did not run "
              "(see references/translate-contract.md); reported as scanned=false")
    elif n_scanned < total:
        print(f"[warn] only {n_scanned}/{total} records carried 'src' -- partial source scan")
    # The seam's own wall clock, recorded into the SAME map the pipeline's stages use, so the
    # digest's stage split and total_wall_s stop pretending translation is free. From here on a
    # run's total INCLUDES the seam and is not comparable with one from before 2026-08-05.
    win = wave_window(work, chunk_paths)
    if win is None:
        print("[warn] translate wave not timed (no usable translate.started) -- the seam is "
              "missing from this video's total_wall_s and stage split")
    else:
        wall = round(win[1] - win[0], 3)
        record_stage_timing(work, "translate", wall)
        # The whole wave is work — it grows with the transcript, and no part of it is a load the
        # seam could tell apart — so the same figure goes in and the stage's overhead reads 0.
        record_stage_detail(work, "translate", work_sec=wall)
        # Both stamps are the marker: the agent touches it as its FIRST action, so whatever it
        # spent queueing behind the concurrency cap happened before any clock this seam can read.
        # The wave is the one span whose enqueued is a floor rather than the real decision point.
        record_stage_span(work, "translate", enqueued=iso_from_epoch(win[0]),
                          started=iso_from_epoch(win[0]), finished=iso_from_epoch(win[1]),
                          clock="translate.started/draft mtime")
        print(f"[ok] translate wave {wall:.0f}s -> timings.json")

    print(f"[ok] {total} sentences -> {work.translation} "
          f"({n_fail} flagged, {n_anom} source anomalies, {n_scanned}/{total} src-scanned)")
    for sid, kind, note, src_en in anom_rows:
        print(f"  src {sid} [{kind}] {note}")
        print(f"      EN: {src_en[:100]}")


if __name__ == "__main__":
    main()
