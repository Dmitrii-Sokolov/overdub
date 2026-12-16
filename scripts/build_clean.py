"""Route E: cut a transcript into chunks, then join the sub-agents' cleaned chunks back into
work/<id>/clean.json + clean.md.

Same division of labour as build_translation.py, for the same reason: the
sub-agent writes ONLY the fragile part -- the cleaned text of its own id range -- and this script
owns every deterministic decision, so the deliverable never rides on an LLM's discipline.

  --plan   prints the chunk cut as JSON and writes each chunk's input file,
           clean/<from>-<to>.src.json: the chunk's own sentences ({id, text, own: true}) between
           _CONTEXT sentences of context on each side ({..., own: false}), cut short at the
           document's edges. That file is all a cleaner agent reads -- never the whole
           sentences.json, which on a long video is far past what one Read returns. The files are
           rewritten on every run and .src.json files of another cut are deleted, with two
           refusals that write and delete nothing: an undetected language, and a chunk whose own
           text changed under a draft newer than sentences.json -- a draft cleaned from another
           decode that a resumed wave would keep; the plan names the drafts to delete. The orchestrator passes the cut to the workflow verbatim and never
           invents one: chunk boundaries decide what each agent can see, and a boundary chosen by
           hand (or by a model) is the one input nothing downstream can check.
  default  joins clean/<from>-<to>.json on id, enforces coverage, runs the loss detectors and
           renders the Markdown.
  --stats  prints, for a video already joined, the chunk-ratio distribution (min, p10 by nearest
           rank, median, max), the lowest chunks with their id ranges, the share of emptied lines
           and the document ratio. Reads clean.json and the chunk file names in clean/ (or re-cuts
           with plan_chunks when they are absent, and says so); writes nothing. The thresholds below
           only speak when crossed, so this is how a healthy run says how far it sits from them.

WHY THE LOSS DETECTORS EXIST AT ALL, and why they are cheap here. This route is the one place in
the repo where output and input are the SAME language and the SAME sentence order, so a lost line
is detectable by construction: every sentence id must come back, and what came back must still
contain the source's numbers. The translate seam cannot check names (the prompt PERMITS Russifying
them -- exactly why completeness.entity_loss was deleted on 2026-08-01, see DECISIONS). Same-language
cleaning was expected to keep a name a name, and it does not: the cleaner CORRECTS the ASR's
spelling. Recount 2026-12-13: 99 terms absent from the output over 18 videos, nearly all of them
corrections (Chroniker->Kronecker, Plerex->Playrix) and not one confirmed loss. So the entity check
is a reference list printed as [info], never a [warn]. Neither check travels back to
completeness.py, which compares across languages -- do not port these detectors there.

THE ENTITY DETECTOR IS LATIN-ONLY ON PURPOSE, INCLUDING ON RUSSIAN. Measured 2026-08-14 on
OAu3jkX8dK4 (a Russian talk on Unity, 1832 sentences): the shipped regex found 456 hits / 155
unique terms -- Addressables, Atlas, Auditor, Android -- because a Russian technical speaker says
the terms in English. A Cyrillic extension of the same pattern added 26 hits / 23 unique, of which
roughly half were ASR debris ("Гарбач", "Гиперхаге"). Widening it would fill the list with debris,
so it stays as it is and simply does not fire on Russian proper nouns.

WHAT IS FATAL AND WHAT IS NOT follows the repo rule (a MISSING artifact degrades, an INCONSISTENT
one raises, DECISIONS 2026-07-28):
  FATAL   a chunk file that is absent, unparseable, missing ids, carrying foreign ids, or holding
          a duplicate id; a range file (.src.json) whose own text is not the transcript's. Each
          means the join cannot be trusted, and a transcript silently short a paragraph, or
          cleaned from another decode of the audio, is precisely the defect this route cannot ship.
  WARN    every QUALITY signal -- short output, dropped numbers, a high share of emptied lines, a
          changed script. These are judgement calls a human triages against the video; refusing to
          build over one would discard real agent work to enforce a preference.
  INFO    source terms absent from the output -- a reference list, see above.

AN EMPTY STRING IS A DECISION, A MISSING ID IS A BUG. A line that is pure filler ("So. Yeah.")
legitimately cleans to "" and is dropped from the Markdown while keeping its id in clean.json.
That is why the contract asks for every id back rather than for "the ids worth keeping": the two
failure modes look identical in a text file and could not be told apart afterwards.

Run with the .venv-asr python from the repo root:

    .venv-asr\\Scripts\\python.exe -X utf8 scripts\\build_clean.py work\\<id> --plan
    .venv-asr\\Scripts\\python.exe -X utf8 scripts\\build_clean.py work\\<id>
    .venv-asr\\Scripts\\python.exe -X utf8 scripts\\build_clean.py work\\<id> --stats
"""

from __future__ import annotations

import argparse
import json
import re
import statistics
import sys
from pathlib import Path

# scripts/ is sys.path[0] when run as a file -- put the repo root first so `import overdub` resolves
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from overdub.transcript_md import body_lines, paragraphs, stamp as _stamp   # noqa: E402
from overdub.workdir import WorkDir, replace_retry              # noqa: E402

# --- chunking -----------------------------------------------------------------
# Sentences per chunk. Chosen from the OUTPUT side, which is what actually constrains this task: a
# cleaning agent rewrites roughly as much as it reads, so ~80 transcript sentences land near 7k
# characters of output -- well inside the range where a model stays faithful, and far from the
# length where it starts summarising instead of cleaning. Smaller chunks would be safer still and
# cost proportionally more spawns.
DEFAULT_CHUNK = 80
# How far the cut may slide from the target to land on a pause. A boundary inside a running
# sentence gives the next agent an opening it cannot parse, and gives the previous one a dangling
# tail -- both come back as clumsy prose no detector here can see.
_SLIDE = 0.15
# A trailing stub shorter than this fraction of the target is merged into the previous chunk
# instead of being spawned: a 4-sentence agent costs a full spawn to clean one paragraph.
_MIN_TAIL = 0.5
# Sentences of read-only context on each side of a chunk in its .src.json: enough to resolve a
# sentence that opens mid-thought, too few to tempt the agent into cleaning them. A fixed count, not
# a share of --chunk: what a boundary sentence needs does not grow with the chunk.
_CONTEXT = 5


def plan_chunks(sentences: list[dict], target: int = DEFAULT_CHUNK) -> list[dict]:
    """Cut 0..n-1 into {from, to} ranges of about `target` sentences, breaking on the longest pause.

    Deterministic and pure: the same transcript always yields the same cut, which is what makes a
    re-run resumable per chunk. Ranges are INCLUSIVE on both ends and cover every id exactly once
    -- the assembler re-checks that rather than trusting it, because a planner bug and an agent
    that skipped a line are indistinguishable downstream.
    """
    n = len(sentences)
    if n == 0:
        return []
    target = max(1, target)
    slide = int(target * _SLIDE)
    chunks: list[dict] = []
    start = 0
    while start < n:
        end = min(start + target, n) - 1                  # inclusive, the un-slid default
        if end < n - 1 and slide:
            lo = max(start, end - slide)
            hi = min(n - 2, end + slide)                  # n-2: the cut sits BETWEEN i and i+1
            if lo <= hi:
                # widest silence in the window: the gap from this sentence's end to the next's start
                end = max(range(lo, hi + 1), key=lambda i: _gap_after(sentences, i))
        if n - 1 - end < target * _MIN_TAIL:              # absorb a stub tail rather than spawn for it
            end = n - 1
        chunks.append({"from": sentences[start]["id"], "to": sentences[end]["id"]})
        start = end + 1
    return chunks


def chunk_inputs(sentences: list[dict], chunks: list[dict]) -> dict[str, list[dict]]:
    """{"<from>-<to>.src.json": [{id, text, own}]} -- each agent's whole view of the transcript.

    Context is taken by POSITION in the list, not by id arithmetic, so a transcript whose ids do
    not count from 0 still gets its neighbours, and it is cut short at either end of the document.
    """
    pos = {s["id"]: i for i, s in enumerate(sentences)}
    out: dict[str, list[dict]] = {}
    for ch in chunks:
        a, b = pos[ch["from"]], pos[ch["to"]]
        lo, hi = max(0, a - _CONTEXT), min(len(sentences), b + 1 + _CONTEXT)
        out[f"{ch['from']}-{ch['to']}.src.json"] = [
            {"id": s["id"], "text": s["text"], "own": a <= i <= b}
            for i, s in enumerate(sentences[lo:hi], start=lo)]
    return out


def write_chunk_inputs(work: WorkDir, sentences: list[dict], chunks: list[dict]) -> None:
    """Write every chunk's .src.json and delete those of any other cut, so an agent can never be
    handed a range file left behind by an earlier transcript or a different --chunk.

    Exits, writing and deleting nothing, when a range file would be rewritten under a draft that
    was cleaned from other text and that a resumed wave would keep -- see _kept_stale_drafts.
    """
    files = chunk_inputs(sentences, chunks)
    kept = _kept_stale_drafts(work, files)
    if kept:
        sys.exit(f"[FAIL] {work.root.name}: chunk(s) {', '.join(kept)} were cleaned from text "
                 f"sentences.json no longer holds, and their drafts are newer than it, so a resumed "
                 f"wave would keep them -- delete those drafts from {work.clean_dir}, then re-run "
                 f"--plan; nothing was written")
    work.clean_dir.mkdir(parents=True, exist_ok=True)
    for name, rows in files.items():
        # indent=2: one short line per field. On one line a chunk is thousands of characters wide,
        # and a reader that cuts long lines would lose the very sentences the file exists to show.
        _write(work.clean_dir / name, json.dumps(rows, ensure_ascii=False, indent=2))
    for stale in work.clean_dir.glob("*.src.json"):
        if stale.name not in files:
            stale.unlink()


def _kept_stale_drafts(work: WorkDir, files: dict[str, list[dict]]) -> list[str]:
    """Drafts ("<from>-<to>.json") a new range file would silently vouch for.

    A draft was cleaned from the range file beside it. If that file's own text differs from what
    the plan is about to write, the draft answers another decode of the audio. A resumed wave
    re-cleans a draft no newer than sentences.json, so rewriting under that one is safe; a draft
    NEWER than the transcript is kept as done work, and once its range file holds the new text the
    join's text check passes it too. Only that case refuses. A range file that is absent (a workdir
    cleaned before these files existed) cannot be compared and passes; an unreadable one cannot say
    what the draft was cleaned from and refuses.
    """
    t_sentences = work.sentences.stat().st_mtime
    out = []
    for name, rows in files.items():
        draft = work.clean_dir / name.replace(".src.json", ".json")
        src = work.clean_dir / name
        if not (draft.exists() and src.exists() and draft.stat().st_mtime > t_sentences):
            continue
        if _own_text(src) != {r["id"]: r["text"] for r in rows if r["own"]}:
            out.append(draft.name)
    return out


def _own_text(path: Path) -> dict | None:
    """{id: text} of a range file's own rows, or None when it is missing or not a list."""
    rows = _load_json(path)
    if not isinstance(rows, list):
        return None
    return {r.get("id"): r.get("text") for r in rows if isinstance(r, dict) and r.get("own")}


def _gap_after(sentences: list[dict], i: int) -> float:
    """Silence between sentence i and i+1, or 0.0 when either timestamp is unusable."""
    try:
        gap = float(sentences[i + 1]["start"]) - float(sentences[i]["end"])
    except (IndexError, KeyError, TypeError, ValueError):
        return 0.0
    return max(gap, 0.0)


# --- language -----------------------------------------------------------------
# Route E cleans ENGLISH or RUSSIAN, a closed list (user decision 2026-08-14). It is detected from
# the transcript rather than read from cfg.source_lang, and that is not a shortcut: source_lang means
# "the language the dubbing pipeline EXPECTS", is "en" by hard constraint, and would force English
# onto a Russian video -- the same reasoning that made --transcribe-file ask the ASR instead
# (overdub/transcribefile.py). Detecting per video also lets one queue hold both.
_CYR_RE = re.compile(r"[а-яёА-ЯЁ]")
_LAT_RE = re.compile(r"[a-zA-Z]")
# Measured 2026-08-14 (Parakeet on both sides): a Russian technical talk sits at 96.0% Cyrillic among
# its alpha characters -- the other 4% is the English terms the speaker says in English -- while the
# English corpus on disk carries no Cyrillic at all. The wide band between these thresholds is where
# a transcript is neither, and the planner REFUSES there instead of guessing: an agent handed the
# wrong language block cleans against the wrong filler list, and nothing in the artifact says so.
#
# THE THRESHOLDS ARE ASYMMETRIC ON PURPOSE, and 0.70 is not a rounding of 0.5. Russian technical
# speech carries Latin script BY DEFAULT (the terms), so the Russian side needs room -- but only as
# much as the measurement asks for: 0.70 sits 26 points below the one Russian video on disk, and a
# transcript that is 30% Latin is no longer "Russian with terms", it is bilingual, which has no
# single filler list and is exactly what should be refused. English speech carries no Cyrillic at
# all in the corpus, so its side needs no such room.
_LANG_RU_MIN = 0.70
_LANG_EN_MAX = 0.05
LANGS = ("en", "ru")


def _cyr_share(text: str) -> float | None:
    """Cyrillic share of the alpha characters, or None when there are none to judge."""
    cyr, lat = len(_CYR_RE.findall(text)), len(_LAT_RE.findall(text))
    return cyr / (cyr + lat) if cyr + lat else None


def detect_lang(sentences: list[dict]) -> str | None:
    """'en' | 'ru' | None. None means "do not guess" and every caller treats it as such."""
    share = _cyr_share(" ".join(s.get("text", "") for s in sentences if isinstance(s, dict)))
    if share is None:
        return None
    if share >= _LANG_RU_MIN:
        return "ru"
    return "en" if share <= _LANG_EN_MAX else None


# --- loss detectors (same language in, same language out) ---------------------
_DIGITS_RE = re.compile(r"\d+")
# A capitalised token that is NOT sentence-initial: names, products, acronyms. The position filter
# is the whole precision of this detector -- every sentence starts with a capital, so counting
# those would drown the real entities in ordinary words.
_ENTITY_RE = re.compile(r"(?<![.!?]\s)(?<!^)\b([A-Z][A-Za-z0-9'’&.+-]{2,})\b", re.MULTILINE)
# Length ratios below which the pass stopped cleaning and started summarising. Sited 2026-12-13 on
# 18 videos / 185 chunks: the chunk ratio ran 0.84 minimum, 0.91 p10, 0.96 median, and the document
# ratio 0.91-1.00, so each floor sits 0.09-0.11 under the lowest healthy value. That sample held NO
# summarised chunk, so only the healthy side is measured -- nobody knows where a real summary lands.
_RATIO_WARN_CHUNK = 0.75
_RATIO_WARN_DOC = 0.80
# Share of lines cleaned to nothing that stops reading as filler removal. Same sample: the highest
# share on any video was 0.06.
_EMPTY_WARN = 0.15
# How far the Cyrillic share may move between source and cleaned text before the chunk reads as
# translated rather than cleaned (_script_drift). Wide because the two states it separates are not
# adjacent: honest cleaning moves it by a couple of points, a translation by ~0.9.
_DRIFT_MAX = 0.30
# How many examples a warning prints. Enough to recognise the defect, short of pasting the chunk.
_EXAMPLES = 5


def _missing_tokens(pattern: re.Pattern, src: str, out: str) -> list[str]:
    """Tokens matched in `src` that are absent from `out`, deduped, source order preserved."""
    have = out.casefold()
    return [t for t in dict.fromkeys(pattern.findall(src)) if t.casefold() not in have]


def _script_drift(src: str, out: str) -> bool:
    """True when a chunk came back in a different SCRIPT than it went in.

    This is the shape a TRANSLATION takes here, and it is the failure route E has to watch for now
    that both languages are live: the prompt forbids translating, an agent that ignores it produces
    fluent, complete, correctly-id'd text, and every other detector passes it. Ratio does not fire
    (a translation is about as long as its source), the id contract does not fire (nothing is
    missing), and the entity check is Latin-only, so a Russian chunk rendered into English scores
    BETTER on it.

    Script share is the cheap discriminator: cleaning removes filler in the source's own script, so
    it moves the share by a couple of points at most -- measured 2026-08-14, the 685 "вот" in
    OAu3jkX8dK4 are ~2k characters out of 146k -- while a translation inverts it. Symmetric on
    purpose: a Russian session translating an English transcript is the same defect mirrored.
    """
    a, b = _cyr_share(src), _cyr_share(out)
    return a is not None and b is not None and abs(a - b) >= _DRIFT_MAX


def _load_chunk(path: Path) -> dict[int, str]:
    """One agent's chunk file: [{id, text}] -> {id: text}. Exits on any shape it cannot trust."""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except OSError:
        sys.exit(f"[FAIL] chunk {path.name} is missing -- its sub-agent did not finish; re-run "
                 f"that chunk alone (the others are on disk)")
    except ValueError as e:
        sys.exit(f"[FAIL] chunk {path.name} is not readable JSON ({e}) -- re-run that chunk")
    if not isinstance(raw, list):
        sys.exit(f"[FAIL] chunk {path.name} is a {type(raw).__name__}, expected a JSON list of "
                 f"{{id, text}} objects")
    out: dict[int, str] = {}
    for i, rec in enumerate(raw):
        if not isinstance(rec, dict):
            sys.exit(f"[FAIL] chunk {path.name} record {i} is {type(rec).__name__}, expected an "
                     f"object with 'id' and 'text'")
        try:
            sid = int(rec["id"])
        except (KeyError, TypeError, ValueError):
            sys.exit(f"[FAIL] chunk {path.name} record {i} has no usable 'id': {rec!r}")
        text = rec.get("text")
        if not isinstance(text, str):
            # An emptied line is legitimate and must be spelled "" -- a null would be laundered
            # into the literal "None" by str() and shipped as transcript text.
            sys.exit(f"[FAIL] chunk {path.name} id {sid}: 'text' is {type(text).__name__}, "
                     f"expected a string (use \"\" to drop a line)")
        if sid in out:
            sys.exit(f"[FAIL] chunk {path.name} has duplicate id {sid}")
        out[sid] = text.strip()
    return out


def _check_range_file(path: Path, own: dict[int, str]) -> None:
    """Exit when the chunk's .src.json disagrees with the transcript it is joined against.

    The draft was cleaned from that file, so a range file holding other text means the draft does
    too -- a transcript decoded again with the same ids, then a chunk re-run without a new --plan.
    Ids and coverage still check out in that case; only the text tells. An absent file passes: a
    workdir cleaned before the range files existed has none.
    """
    if not path.exists():
        return
    if _own_text(path) != own:
        sys.exit(f"[FAIL] range file {path.name} does not match {path.parent.parent.name}'s "
                 f"sentences.json -- the transcript changed after --plan, so this chunk was "
                 f"cleaned from other text; delete this chunk's draft, re-run --plan, then this "
                 f"chunk")


def join(work: WorkDir, chunks: list[dict]) -> tuple[list[dict], dict]:
    """Read every chunk file, verify id coverage, return (records, stats).

    Records carry the SOURCE beside the cleaned text (`src`), which costs a few percent of the
    file and buys the only thing that makes this route auditable later: the pair is on disk, so
    what the cleaning pass changed stays checkable long after the agents are gone.
    """
    sentences = json.loads(work.sentences.read_text(encoding="utf-8"))
    if not isinstance(sentences, list) or not sentences:
        sys.exit(f"[FAIL] {work.sentences} is not a non-empty sentence list")

    cleaned: dict[int, str] = {}
    owner: dict[int, str] = {}
    chunk_rows: list[dict] = []                          # {name, src, out} -- the texts, not just
                                                         # their lengths: the script check needs them
    for ch in chunks:
        name = f"{ch['from']}-{ch['to']}.json"
        part = _load_chunk(work.clean_dir / name)
        expected = [s["id"] for s in sentences if ch["from"] <= s["id"] <= ch["to"]]
        missing = [i for i in expected if i not in part]
        if missing:
            sys.exit(f"[FAIL] chunk {name} is missing {len(missing)} sentence(s): ids "
                     f"{missing[:20]}{' ...' if len(missing) > 20 else ''} -- an emptied line must "
                     f"come back as \"\", never as an absent id; re-run this chunk")
        extra = [i for i in part if i not in set(expected)]
        if extra:
            sys.exit(f"[FAIL] chunk {name} carries {len(extra)} id(s) outside its own range "
                     f"{ch['from']}..{ch['to']}: {extra[:20]} -- two agents would be writing one "
                     f"line; re-run this chunk")
        _check_range_file(work.clean_dir / f"{ch['from']}-{ch['to']}.src.json",
                          {s["id"]: s["text"] for s in sentences if ch["from"] <= s["id"] <= ch["to"]})
        ids = set(expected)
        chunk_rows.append({"name": name,
                           "src": " ".join(s["text"] for s in sentences if s["id"] in ids),
                           "out": " ".join(part[i] for i in expected)})
        for i in expected:
            cleaned[i] = part[i]
            owner[i] = name

    uncovered = [s["id"] for s in sentences if s["id"] not in cleaned]
    if uncovered:
        # The planner and the chunk files disagree about the transcript: usually a stale plan
        # against a repaired sentences.json, which renumbered everything.
        sys.exit(f"[FAIL] {len(uncovered)} sentence(s) are in no chunk at all: ids "
                 f"{uncovered[:20]}{' ...' if len(uncovered) > 20 else ''} -- re-run --plan and "
                 f"the missing chunks (a --repair-asr pass renumbers every id)")

    records = [{"id": s["id"], "start": s["start"], "end": s["end"],
                "src": s["text"], "text": cleaned[s["id"]]} for s in sentences]
    src_all = " ".join(r["src"] for r in records)
    out_all = " ".join(r["text"] for r in records)
    stats = {
        "n_sentences": len(records),
        "n_empty": sum(1 for r in records if not r["text"]),
        "src_chars": len(src_all),
        "out_chars": len(out_all),
        "ratio": round(len(out_all) / max(len(src_all), 1), 3),
        "missing_numbers": _missing_tokens(_DIGITS_RE, src_all, out_all),
        "missing_entities": _missing_tokens(_ENTITY_RE, src_all, out_all),
        "chunks": [{"name": c["name"],
                    "ratio": round(len(c["out"]) / max(len(c["src"]), 1), 3),
                    "drift": _script_drift(c["src"], c["out"])} for c in chunk_rows],
        "owner": owner,
    }
    return records, stats


def report(stats: dict) -> None:
    """Print the quality signals. Every one of them is advisory -- see the module docstring."""
    for ch in stats["chunks"]:
        if ch.get("drift"):
            # First, and worded harder than the others: this one is not a judgement call. Cleaning
            # never changes script, so the chunk was translated and the text on the page is not the
            # text in the audio.
            print(f"[warn] chunk {ch['name']} came back in a DIFFERENT SCRIPT than its source -- "
                  f"that is a translation, not a cleaning pass; re-run this chunk alone")
        if ch["ratio"] < _RATIO_WARN_CHUNK:
            print(f"[warn] chunk {ch['name']} kept {ch['ratio']:.0%} of its source -- that is "
                  f"summarising, not cleaning; re-run this chunk alone")
    if stats["ratio"] < _RATIO_WARN_DOC:
        print(f"[warn] the document kept {stats['ratio']:.0%} of the transcript -- check it "
              f"against the video before publishing")
    empty_share = stats["n_empty"] / max(stats["n_sentences"], 1)
    if empty_share > _EMPTY_WARN:
        print(f"[warn] {stats['n_empty']}/{stats['n_sentences']} lines ({empty_share:.0%}) were "
              f"emptied -- filler removal does not reach that share; check a chunk by hand")
    if stats["missing_numbers"]:
        n = stats["missing_numbers"]
        print(f"[warn] {len(n)} number(s) in the transcript are absent from the clean text: "
              f"{', '.join(n[:_EXAMPLES])}{' ...' if len(n) > _EXAMPLES else ''}")
    if stats["missing_entities"]:
        e = stats["missing_entities"]
        # A reference list, not a warning. Recount 2026-12-13: 99 terms over 18 videos, nearly
        # every one a spelling the agent CORRECTED (Chroniker->Kronecker, Plerex->Playrix) and not
        # one confirmed loss -- a [warn] that is always wrong teaches the operator to skip [warn].
        print(f"[info] source terms absent from the output ({len(e)}, reference only -- a "
              f"corrected spelling lands here too): "
              f"{', '.join(e[:_EXAMPLES])}{' ...' if len(e) > _EXAMPLES else ''}")


# --- --stats: the distribution behind the thresholds ---------------------------
# report() prints only what crosses a threshold, so a healthy run prints nothing and says nothing
# about how far it sits from one. --stats prints the distribution itself, read from clean.json.
_CHUNK_FILE_RE = re.compile(r"(\d+)-(\d+)\.json")
_LOWEST = 3


def _nearest_rank(values: list[float], pct: int) -> float:
    """The pct-th percentile by nearest rank: the ceil(pct/100 * n)-th smallest value.
    Integer arithmetic, because 0.1 * 30 is 3.0000000000000004 in floats and ceils to the 4th."""
    ordered = sorted(values)
    return ordered[max(1, -(-len(ordered) * pct // 100)) - 1]


def _stats_cut(work: WorkDir, records: list[dict], target: int) -> tuple[list[dict], str]:
    """The chunk ranges to measure, and where they came from. The chunk files' own names when
    they tile clean.json's ids exactly; otherwise plan_chunks again -- which is the cut the join
    used only if the same --chunk was given to both, so the output says which one it is."""
    ranges = sorted((int(m[1]), int(m[2])) for p in work.clean_dir.glob("*.json")
                    if (m := _CHUNK_FILE_RE.fullmatch(p.name)))
    if ranges and [i for a, b in ranges for i in range(a, b + 1)] == [r["id"] for r in records]:
        return [{"from": a, "to": b} for a, b in ranges], f"{len(ranges)} chunk files in clean/"
    why = ("the chunk files in clean/ do not tile clean.json" if ranges
           else "no chunk files in clean/")
    return plan_chunks(records, target), f"re-cut by plan_chunks at {target} sentences: {why}"


def chunk_stats(records: list[dict], chunks: list[dict]) -> dict:
    """Chunk-ratio distribution, the lowest chunks, the emptied share and the document ratio --
    with the same arithmetic join() uses, so a number here is the number report() judged."""
    def ratio(rs: list[dict]) -> float:
        return (len(" ".join(r["text"] for r in rs))
                / max(len(" ".join(r["src"] for r in rs)), 1))

    rows = [{"range": f"{c['from']}-{c['to']}",
             "ratio": ratio([r for r in records if c["from"] <= r["id"] <= c["to"]])}
            for c in chunks]
    values = [r["ratio"] for r in rows]
    return {"n_chunks": len(rows),
            "min": min(values), "p10": _nearest_rank(values, 10),
            "median": statistics.median(values), "max": max(values),
            "lowest": sorted(rows, key=lambda r: r["ratio"])[:_LOWEST],
            "n_empty": sum(1 for r in records if not r["text"]),
            "n_sentences": len(records),
            "doc_ratio": ratio(records)}


def print_stats(work: WorkDir, target: int) -> int:
    """--stats: print the distribution for one video. Writes nothing."""
    doc = _load_json(work.clean_doc)
    records = doc.get("sentences") if isinstance(doc, dict) else None
    if (not isinstance(records, list) or not records
            or not all(isinstance(r, dict) and isinstance(r.get("id"), int)
                       and isinstance(r.get("src"), str) and isinstance(r.get("text"), str)
                       for r in records)):
        sys.exit(f"[FAIL] {work.clean_doc} is missing or unreadable -- join this video first")
    chunks, source = _stats_cut(work, records, target)
    s = chunk_stats(records, chunks)
    print(f"[stats] {work.root.name}  {s['n_chunks']} chunks ({source})")
    print(f"  chunk ratio  min {s['min']:.2f}  p10 {s['p10']:.2f}  median {s['median']:.2f}  "
          f"max {s['max']:.2f}")
    print("  lowest       " + ", ".join(f"{r['range']} {r['ratio']:.2f}" for r in s["lowest"]))
    print(f"  emptied      {s['n_empty']}/{s['n_sentences']} "
          f"({s['n_empty'] / s['n_sentences']:.2f})")
    print(f"  document     {s['doc_ratio']:.2f}")
    return 0


# --- rendering ----------------------------------------------------------------
def render_md(doc: dict) -> str:
    """clean.json -> the deliverable. Metadata header, then timecoded paragraphs.

    Everything here is DERIVED: nothing in this file was
    written by an agent, so the Markdown and the JSON can never tell different stories.
    """
    head = [f"# {doc['title']}"] if doc.get("title") else ["# " + doc["video_id"]]
    meta = [v for v in (doc.get("channel"),
                        _iso(doc.get("upload_date")),
                        f"https://www.youtube.com/watch?v={doc['video_id']}") if v]
    head += ["", " · ".join(meta), ""]

    return "\n".join(head + body_lines(doc["paragraphs"]))


def _iso(yyyymmdd: str | None) -> str | None:
    """20260731 -> 2026-07-31. None for anything else -- a date is never guessed."""
    if isinstance(yyyymmdd, str) and re.fullmatch(r"\d{8}", yyyymmdd):
        return f"{yyyymmdd[:4]}-{yyyymmdd[4:6]}-{yyyymmdd[6:]}"
    return None


def _load_json(path: Path):
    """Tolerant read: None on missing/torn -- the contract every optional-artifact reader here
    uses (runreport._load_json)."""
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _write(path: Path, text: str) -> None:
    """tmp + replace: a torn write would leave a half-transcript that still looks like a file."""
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    replace_retry(tmp, path)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(
        prog="build_clean",
        description="Route E: plan the chunk cut, or join the cleaned chunks into "
                    "clean.json + clean.md.")
    p.add_argument("workdir", type=Path, metavar="work/<id>")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--plan", action="store_true",
                      help="print the chunk cut as JSON -- the workflow's `jobs` argument -- write "
                           "each chunk's input file clean/<from>-<to>.src.json (its own sentences "
                           "plus context, the only thing its agent reads), delete the .src.json "
                           "files of any other cut, and exit. Refuses, writing nothing, when a "
                           "chunk's draft is newer than sentences.json but its text changed. Never hand-write a cut: the assembler "
                           "re-derives the same one and fails on any id it cannot account for.")
    mode.add_argument("--stats", action="store_true",
                      help="print the chunk-ratio distribution (min, p10, median, max), the lowest "
                           "chunks, the emptied share and the document ratio of a joined "
                           "clean.json, and exit. Writes nothing.")
    p.add_argument("--chunk", type=int, default=DEFAULT_CHUNK, metavar="N",
                   help=f"sentences per chunk (default {DEFAULT_CHUNK}). The same value must be "
                        f"used for --plan and for the join, or the chunk file names will not match.")
    p.add_argument("--lang", choices=LANGS,
                   help="override the detected transcript language. Needed only when the detector "
                        "refuses (a transcript that is neither clearly English nor clearly "
                        "Russian); it does not change the chunk cut, only which cleaning rules the "
                        "sub-agents are given.")
    args = p.parse_args(argv)
    if not args.workdir.is_dir():
        p.error(f"work dir not found: {args.workdir}")

    work = WorkDir(args.workdir)
    if args.stats:
        return print_stats(work, args.chunk)
    sentences = _load_json(work.sentences)
    if not isinstance(sentences, list) or not sentences:
        sys.exit(f"[FAIL] {work.sentences} is missing or unreadable -- this workdir has no "
                 f"transcript; run the E1 command first")
    chunks = plan_chunks(sentences, args.chunk)
    lang = args.lang or detect_lang(sentences)

    if args.plan:
        # An unknown language is FATAL here and only here. The plan is what the sub-agents are
        # driven from, and a cleaner with no language block would fall back to its own judgement
        # about what a filler is -- the one decision this route never delegates to a model.
        if lang is None:
            sys.exit(f"[FAIL] {work.sentences} is neither clearly English nor clearly Russian "
                     f"(route E cleans those two) -- if you know what it is, re-run with "
                     f"--lang en|ru; otherwise this transcript is not for this route")
        write_chunk_inputs(work, sentences, chunks)
        print(json.dumps({"video_id": work.root.name, "n_sentences": len(sentences),
                          "lang": lang, "chunks": chunks}, ensure_ascii=False))
        return 0

    records, stats = join(work, chunks)
    info = work.info() or {}
    doc = {
        "video_id": work.root.name,
        # DEGRADES rather than raises, unlike --plan above: by join time the agents have already
        # run, and refusing here would discard finished work over a signal that only decides which
        # advisory checks are worth printing (a MISSING artifact degrades, DECISIONS 2026-07-28).
        "lang": lang,
        "title": info.get("title") if isinstance(info.get("title"), str) else None,
        "channel": next((info[k] for k in ("channel", "uploader")
                         if isinstance(info.get(k), str) and info[k].strip()), None),
        "upload_date": info.get("upload_date"),
        "n_sentences": stats["n_sentences"],
        "n_empty": stats["n_empty"],
        "ratio": stats["ratio"],
        "sentences": records,
        "paragraphs": paragraphs(records),
    }
    _write(work.clean_doc, json.dumps(doc, ensure_ascii=False, indent=2))
    _write(work.clean_md, render_md(doc))

    report(stats)
    print(f"[clean] {work.clean_md}  {lang or 'lang?'}  {stats['n_sentences']} sentences -> "
          f"{len(doc['paragraphs'])} paragraphs  {stats['out_chars']} chars "
          f"({stats['ratio']:.0%} of source, {stats['n_empty']} emptied)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
