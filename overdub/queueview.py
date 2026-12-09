"""The shared report data layer: queue → ordered entries → batch-table cells → digest text.

Split out of runreport.py on 2026-07-22 along the section boundary that was already marked
there. The two halves answer different questions and have different consumers:

  - `runreport` reads ONE workdir's artifacts and rolls them up (run.json, triage rows). Its
    caller is the pipeline, per video, during a run.
  - this module resolves a QUEUE — many workdirs, in the operator's order — into what the two
    report surfaces render. Its callers are `scripts/run_report.py` and
    `scripts/queue_report.py`, after a run, never during one.

The dependency is one-way and must stay that way: this imports runreport, runreport imports
nothing from here. A back-import would put the queue walk inside the per-video rollup, which is
the shape the split exists to prevent.

WHY THIS LAYER EXISTS AT ALL (the queue-page merge, 2026-07-21). Both surfaces used to walk the
same queue over the same workdirs separately and had drifted doing it: n_flagged vs
n_actionable, diverged column sets, two different run.json-less special cases. Everything here
is the ONE shared answer to "what is in the queue, what state is each workdir in, and what are
the batch-table strings". Renderers keep only per-medium concerns — truncation, colour, markup.

Pure stdlib plus runreport and WorkDir; no model, no GPU, no network.
"""

from __future__ import annotations

import datetime
import os
import re
from pathlib import Path

from .runreport import (
    _load_json,
    build_run_report,
    flagged_units,
    summarize_offenders,
)
from .workdir import _YT_ID, WorkDir

_PLAYLIST_RE = re.compile(r"^#\s*playlist:\s*(?P<rest>.+)$", re.IGNORECASE)


def queue_playlist(path: Path) -> dict | None:
    """`# playlist: <title> | <url>` header → {title, url}. Either half may be omitted.

    A COMMENT rather than a CLI argument or a sidecar: the queue's provenance belongs with the
    queue, so rebuilding the report needs no remembered flag and no network. The parser already
    skips '#' lines, so every queue written before this existed keeps working, and one written
    with the header stays valid input to the pipeline itself.

    Only the FIRST match is used — a second header would be an edit someone forgot to finish,
    and picking one silently is better than concatenating two conflicting provenances."""
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        m = _PLAYLIST_RE.match(line.strip())
        if not m:
            continue
        rest = m.group("rest").strip()
        title, _, url = rest.partition("|")
        title, url = title.strip(), url.strip()
        if not url and title.startswith(("http://", "https://")):
            title, url = "", title          # url-only header
        if not (title or url):
            return None
        return {"title": title or url, "url": url or None}
    return None


def queue_ids(path: Path) -> list[str]:
    """Queue order, preserved, deduped. The ONE parse every report surface shares (utf-8-sig
    strips a PowerShell BOM, '#' comments and blanks skipped). A line the regex misses is
    DROPPED here silently -- the skill's S1 gate is where an unmatched URL has to fail loud."""
    ids: list[str] = []
    seen: set[str] = set()
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        m = _YT_ID.search(line)
        if m and m.group(1) not in seen:
            seen.add(m.group(1))
            ids.append(m.group(1))
    return ids


def classify_workdir(work) -> str:
    """The report shape a workdir has earned: "run" | "pending" | "transcribed" | "fetched" |
    "missing".

    One classifier for every report surface — the text digest and the triage HTML used to make
    this call separately and drifted (the "third divergence" the queue-page merge names).

      - "run":     report.json OR translation.json exists — the same two files build_run_report
                   gates on, so "run" means exactly "build_run_report would try to roll this up".
                   (A present-but-torn file still classifies "run"; the build then degrades to
                   None and the renderer keeps its honest skipped note.) A workdir cleaned after
                   mux lands here too: both files survive the cleanup.
      - "pending": sentences.json parses to a list AND source.mkv exists — a promoted video
                   parked between download and translate (route B step 1 parks the WHOLE batch
                   like this until Sonnet writes translation.json; a workdir between --repair-asr
                   and its re-run has the same shape). Until this kind existed the state was
                   invisible on the triage page — a known gap.
      - "transcribed": sentences.json parses to a list AND no source.mkv — --transcribe-only ran
                   and stopped there (route E's input state). An EMPTY list is still
                   "transcribed": it parses, so transcribe ran and produced nothing, and
                   "0 sentences" is a louder report than a dropped row.
      - "fetched": source.wav exists — downloaded but never transcribed (or sentences.json is
                   unreadable, a defect to surface, not a transcript).
      - "missing": everything else — a typo'd path or an empty dir.

    source.mkv is the transcribed/pending discriminator, and the only fact on disk that settles
    it: the audio-only fetch writes no container (DownloadStage._fetch_audio — the video-ready
    gate depends on it staying absent), and invalidate_downstream keeps it as a named survivor.
    The one thing that deletes it is the cleanup after a mux that shipped the dub
    (WorkDir.clean_after_mux), and that cannot reach this check: such a workdir has report.json
    and translation.json and is a "run" two lines earlier, while a mux without a dub cleans
    nothing. So below the "run" line its presence still records that the FULL download ran —
    the workdir is a parked dub, and reporting it as transcript-only would present a video that
    needs RE-RUNNING as one that is merely undubbed."""
    if work.report.exists() or work.translation.exists():
        return "run"
    sents = _load_json(work.sentences)
    if isinstance(sents, list):
        return "pending" if work.source_video.exists() else "transcribed"
    if work.source_audio.exists():
        return "fetched"
    return "missing"


def cleaned_after_mux(work, report) -> bool:
    """Whether the unit wavs of this workdir were deleted by the mux that shipped its dub, so that
    a flagged unit can be heard only inside output.mkv. `report` is the parsed report.json.

    Read off the mux stamp's `cleaned`, and only beside an output.mkv: the stamp describes the
    mux that wrote that container, and without the container there is nowhere to listen."""
    stamp = report.get("mux") if isinstance(report, dict) else None
    return isinstance(stamp, dict) and stamp.get("cleaned") is True and work.output.exists()


def collect_entries(queue, workdirs, work_root, *, limit=500, rebuild=False, cfg=None):
    """Resolve a queue + argv workdirs into ordered report entries — the ONE walk both report
    surfaces share. Returns (entries, skipped_names).

    Order: queue ids first (1-based position `n`, preserved even for a video that never
    downloaded — on a queue report, position IS information), then argv workdirs not already
    covered, `n` continuing. Dedup by normcased absolute path, first mention wins.

    Drop policy: a from_queue entry is NEVER dropped whatever its kind — silently shortening the
    deliverable to the videos that happened to work is the exact failure this layer exists to
    prevent (queue_report's rule). An argv workdir of kind "missing"/"fetched" has nothing to
    render and goes to skipped_names instead ("skipped" semantics: a typo'd path
    is printed and honest, never a fabricated card).

    Per entry: kind/n/vid/work/from_queue always; `run` + `units`/`offenders` for kind "run",
    and `cleaned` (cleaned_after_mux; False for every other kind);
    `n_sentences` + `duration_sec` for transcribed/pending kinds (info.json duration, fallback
    max sentence end; deliberately NO ffprobe reach here, that stays build_run_report's
    fallback).

    `rebuild=True` forces build_run_report over the run.json load. Threaded here as a flag
    rather than handled by the caller because the only caller-side alternative is deleting
    run.json before calling — a read-only reporter must not destroy state to express a CLI
    flag. `cfg` is forwarded to build_run_report (which accepts it for signature parity and
    does not read it today; keeping the pass-through avoids both a config import here and a
    silent break if it ever does)."""
    entries: list[dict] = []
    skipped: list[str] = []
    seen: set[str] = set()

    ordered: list[tuple[Path, bool]] = [(Path(work_root) / vid, True) for vid in (queue or [])]
    ordered += [(Path(d), False) for d in (workdirs or [])]

    for path, from_queue in ordered:
        key = os.path.normcase(os.path.abspath(str(path)))
        if key in seen:
            continue
        seen.add(key)
        work = WorkDir(path)
        kind = classify_workdir(work)
        if not from_queue and kind in ("missing", "fetched"):
            skipped.append(path.name)
            continue
        entry = {
            "kind": kind, "n": len(entries) + 1, "vid": path.name, "work": work,
            "from_queue": from_queue, "run": None, "units": [], "offenders": [],
            "cleaned": False,
        }
        if kind == "run":
            run = None if rebuild else _load_json(work.root / "run.json")
            if run is None:
                # NOT pure — build_run_report unlinks a stale run.json when report.json and
                # translation.json are both unreadable, and may reach for ffprobe. Call it ONCE
                # and keep the result; never call it twice.
                run = build_run_report(work, cfg)
            entry["run"] = run
            if run is not None:
                report = _load_json(work.report)
                translation = _load_json(work.translation)
                entry["units"] = flagged_units(report, translation, limit) if report else []
                entry["offenders"] = summarize_offenders(report, translation) if report else []
                entry["cleaned"] = cleaned_after_mux(work, report)
        # For the other kinds build_run_report is deliberately NOT called: classify already
        # knows it would return None, and a collector that deletes files (the stale-run.json
        # unlink) as a side effect of READING a report is a trap. The batch sweep owns the
        # self-clear.
        if kind in ("transcribed", "pending"):
            sents = _load_json(work.sentences)
            sents = sents if isinstance(sents, list) else []
            entry["n_sentences"] = len(sents)
            dur = (work.info() or {}).get("duration")
            if not isinstance(dur, (int, float)) or isinstance(dur, bool) or dur <= 0:
                ends = [s.get("end") for s in sents
                        if isinstance(s, dict) and isinstance(s.get("end"), (int, float))]
                dur = max(ends) if ends else None
            entry["duration_sec"] = dur
        entries.append(entry)
    return entries, skipped


# The batch digest table: ONE ordered (key, label) source of truth for both renderers
# (the queue-page merge — the two batch tables had drifted to different column sets showing
# different completeness numbers for the same run). The label row is exactly what the text
# digest prints.
BATCH_COLUMNS = (
    ("video", "video"), ("title", "title"), ("wall", "wall"), ("rtf", "rtf"),
    # `flags` leads the flag group as act/total: the operator's first question about a row is "how
    # much is wrong with this one", and answering it used to mean adding five columns by eye
    # (operator report 2026-07-25). The five stay — they say WHAT is wrong, which the sum cannot.
    ("flags", "flags"),
    # `gap` is seconds of speech the ASR left with no words after a second read — the Parakeet
    # failure mode that no other column can show, because nothing else in the report knows the
    # video had speech there. It sits beside `floor` on purpose: the two are the same question
    # ("did the transcriber lose the audio") asked of the two engines, and exactly one of them is
    # meaningful per run.
    ("floor", "floor"), ("gap", "gap"), ("tr", "tr"), ("vf", "vf"), ("cp", "cp"), ("adv", "adv"),
    ("src", "src"), ("spd_max", "spd_max"), ("n_over", ">1.8"), ("triage", "triage"),
)


def no_speech(run) -> bool:
    """A video shown to have no speech and with nothing else to open it for: a state of its own
    on every surface, neither "triage" nor "clean" — it shipped without a dub and there is
    nothing to listen to. A run.json from before the key existed reads False."""
    return bool(run.get("no_speech")) and not run.get("needs_triage")


def no_speech_line(runs) -> str | None:
    """The batch summary's line for the videos without speech, or None when there are none:
    their count and ids, apart from the triage list."""
    ids = [str(r.get("video_id")) for r in runs if no_speech(r)]
    return f"без речи ({len(ids)}): {', '.join(ids)}" if ids else None


def batch_row(run) -> dict:
    """One batch-table row from a run.json dict: {video_id, title, needs_triage, no_speech,
    cells}.

    `cells` is the ten DATA columns (wall_s .. n_over) as (key, text) pairs, formatted here
    once — these exact strings are the cross-surface contract, printed verbatim by both the
    text digest and the HTML table so the two surfaces can never again disagree about the same
    run. Title and triage are returned RAW instead: their rendering is per-medium (the digest
    truncates the title to 24 chars and prints yes/no; the HTML escapes, links and colours),
    and a pre-rendered string would force one medium's choice on the other."""
    t = run.get("timings", {}) or {}
    sp = run.get("speed", {}) or {}
    asr = run.get("asr", {}) or {}
    fr = asr.get("floor_ratio")
    # A run stamped with hole data came from Parakeet, and floor_ratio is NOT MEANINGFUL there:
    # it counts words pinned to the 0.02 s floor, and an 80 ms timestamp grid never puts one
    # there. Printing the honest 0.0% would read as "alignment healthy" when the truth is "this
    # detector does not apply to this engine" — the exact confusion the column exists to prevent.
    engine_has_holes = "holes_unrecovered" in asr
    src = run.get("source", {}) or {}
    cp = run.get("completeness", {}) or {}
    cells = [
        # a duration, not a raw second count — same rule as the totals line (format_dur)
        ("wall", format_dur(t.get("total_wall_s"))),
        ("rtf", str(t.get("rtf"))),
        # actionable/total. Both numbers, because either alone misleads: "2" hides that 21 other
        # things fired, "21" reads as a disaster when 19 are advisory names the operator has
        # already been told to ignore.
        ("flags", f"{run.get('flags_actionable', 0)}/{run.get('flags_total', 0)}"),
        ("floor", "n/a" if engine_has_holes else (f"{fr:.1%}" if fr is not None else "n/a")),
        # Blank, not "0s", when the engine cannot produce this: a zero would claim the video was
        # checked for uncovered speech and came back clean.
        ("gap", (f"{asr.get('hole_sec_unrecovered', 0.0):.0f}s"
                 if engine_has_holes else "-")),
        ("tr", str((run.get("translate", {}) or {}).get("n_failed", 0))),
        ("vf", str((run.get("verify", {}) or {}).get("n_flagged", 0))),
        # cp = ACTIONABLE completeness flags; adv = advisory-only ones (length_short,
        # dup_adjacent, rate_implausible, neg_loss), counted but never a reason to open the
        # video — see the advisory set in
        # runreport. PRE-SCHEMA FALLBACK CONTRACT: a run.json written before the
        # actionable/advisory split carried only n_flagged, so cp falls back to it (adv to 0).
        # This MUST be the same chain render_run_report's flags line uses (n_actionable →
        # n_flagged) — otherwise, on an old run.json, the digest's flags line and these
        # table/card cells report different numbers for the same completeness (the cross-surface
        # divergence the merge exists to kill).
        ("cp", str(cp.get("n_actionable", cp.get("n_flagged", 0)))),
        ("adv", str(cp.get("n_advisory", 0))),
        # src: advisory source-anomaly count. "-" means NOT SCANNED (a translation written
        # without the source-anomaly pass, or a pre-schema run.json) -- never conflate that with
        # a scanned-and-clean "0". --rebuild backfills.
        ("src", str(src.get("n_flagged", 0)) if src.get("scanned") else "-"),
        ("spd_max", str(sp.get("max"))),
        ("n_over", str(sp.get("n_over_1_8", 0))),
    ]
    return {"video_id": str(run.get("video_id")), "title": run.get("title"),
            "needs_triage": bool(run.get("needs_triage")), "no_speech": no_speech(run),
            "cells": cells}


# Longest MIN_WORD_DUR chain at/above which the digest names an alignment collapse. A REPORTING
# threshold, not a pipeline gate (transcribe._guard owns that, on the ratio): 40 sits above every
# healthy video measured on the 2026-07-25 batch (max 30) and below both collapsed ones (45, 82).
_FLOOR_CHAIN_HINT = 40


def _span_clock(sec: float) -> str:
    """H:MM:SS / M:SS for a POSITION inside the video — a timecode you scrub to, never a
    quantity (that is format_dur's job, and mixing the two is what its docstring forbids).

    Local and unguarded on purpose: unlike queue_report.clock and cli's, this one only ever
    formats a VAD span boundary, which is a measured float by construction — there is no unknown
    case to render, so it needs no '—' contract of its own to keep in sync with theirs."""
    t = int(round(sec))
    h, m, s = t // 3600, (t // 60) % 60, t % 60
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def format_dur(sec, *, ru: bool = False) -> str:
    """Seconds → the LARGEST fitting unit with one decimal: "3.3h" / «3.3 ч», "47.3m", "18.4s".

    ONE unit, never two (operator rule 2026-07-25): "3h 16m" made the reader parse two numbers
    and then add them, and mixed forms across a report cannot be compared at a glance — a column
    of "3.3h / 0.8h / 12.4m" sorts by eye, "3h 16m / 47m / 12m" does not. Exists at all because
    11778.0s was the only form three batch footers had for a night's work.

    Returns "—" for a non-number: a measured zero prints "0.0s", an unknown never gets to look
    like one (same contract as queue_report.clock, which stays H:MM:SS — a video's RUNTIME is a
    timecode you scrub to, not a quantity you compare)."""
    if not isinstance(sec, (int, float)) or isinstance(sec, bool) or sec < 0:
        return "—"
    h_u, m_u, s_u = (" ч", " мин", " с") if ru else ("h", "m", "s")
    if sec >= 3600:
        return f"{sec / 3600:.1f}{h_u}"
    if sec >= 60:
        return f"{sec / 60:.1f}{m_u}"
    return f"{sec:.1f}{s_u}"


def _mux_interval(timings) -> tuple[float, float] | None:
    """This run's mux span as (started, finished) POSIX seconds, or None when run.json carries no
    span that parses — absent, torn, or written before run.json copied the spans in."""
    spans = timings.get("spans")
    span = spans.get("mux") if isinstance(spans, dict) else None
    if not isinstance(span, dict):
        return None
    try:
        a = datetime.datetime.fromisoformat(span["started"]).timestamp()
        b = datetime.datetime.fromisoformat(span["finished"]).timestamp()
    except (KeyError, TypeError, ValueError):
        return None
    return (a, b) if b >= a else None


def _union_sec(intervals) -> float:
    """Seconds covered by at least one interval: overlapping intervals count once."""
    total, reach = 0.0, None
    for a, b in sorted(intervals):
        if reach is None or a > reach:
            total += b - a
            reach = b
        elif b > reach:
            total += b - reach
            reach = b
    return total


def batch_totals(runs) -> dict:
    """Batch footer numbers: {total_wall, wall_dur, throughput, n_triage, stages} — run_report's
    totals math moved verbatim. throughput is video-seconds per wall-second ("×1.54" style);
    "n/a" on zero wall (an all-resumed batch where no stage ran leaves nothing to divide by).

    `wall_dur` is the same number as a readable duration, because every surface printing
    `total_wall` printed raw seconds. NAMING, read before reusing it: this is PIPELINE WORK built
    from per-video stage walls, NOT the elapsed time of the batch. Process starts, the gaps
    between invocations and the translate wave (left out, below) are all outside it, so it is
    smaller than the night it came from — the 2026-07-25 batch gave 3.3h inside a ~5.2 h night.
    Every caller must label it as pipeline work, and this must never be added to a wall clock.

    `stages` is [(name, sec, pct), ...] descending — the batch-level stage split, which is the
    number an optimisation decision actually needs. Per-video `breakdown_pct` already existed but
    answered a different question: one 26-minute video's shares say nothing about where a night
    went. Empty list when no stage timing survived.

    The translate stage is left out of both the sum and the split. Its per-video wall is a
    Sonnet sub-agent's span, and those spans run in parallel: summed over a batch they add up to
    hours the night never had (1.5h "translate" over 4 videos, 2026-10-29). The per-video digest
    line keeps it — one video's own span is a real number.

    Mux is counted as CLOCK TIME, not summed: the union of the per-video `spans["mux"]`
    started→finished intervals. Several muxes run at once (`mux_concurrency` > 1, and
    scripts/drain.py's background muxes), each wall is measured under that contention, and their
    sum grows with the overlap — a batch that got faster would read slower. The union removes
    mux-over-mux overlap only: drain's mux also runs beside the next video's other stages, and
    that time is still counted in both. A run with a mux wall but no span that parses keeps
    adding its wall, which is the old summed figure and an upper bound. `--rebuild` copies the
    spans into an older run.json, but only where its timings.json recorded them — stage spans
    exist since 2026-08-06."""
    total_wall = 0.0
    per_stage: dict[str, float] = {}
    mux_spans: list[tuple[float, float]] = []
    mux_unspanned = 0.0
    for r in runs:
        t = r.get("timings", {}) or {}
        total_wall += t.get("total_wall_s", 0) or 0
        for name, val in (t.get("stages", {}) or {}).items():
            if not isinstance(val, (int, float)) or isinstance(val, bool):
                continue
            if name == "translate":
                total_wall -= val
            elif name == "mux":
                total_wall -= val
                per_stage.setdefault("mux", 0.0)           # keeps its place in a tie, as before
                span = _mux_interval(t)
                if span is None:
                    mux_unspanned += float(val)
                else:
                    mux_spans.append(span)
            else:
                per_stage[name] = per_stage.get(name, 0.0) + float(val)
    if "mux" in per_stage:
        per_stage["mux"] = _union_sec(mux_spans) + mux_unspanned
        total_wall += per_stage["mux"]
    total_wall = round(total_wall, 1)
    sum_video = sum(((r.get("timings", {}) or {}).get("video_sec") or 0) for r in runs)
    thru = f"×{sum_video / total_wall:.2f}" if total_wall > 0 else "n/a"
    n_triage = sum(1 for r in runs if r.get("needs_triage"))
    stages = [(n, round(v, 1), round(100 * v / total_wall, 1) if total_wall else 0.0)
              for n, v in sorted(per_stage.items(), key=lambda kv: -kv[1])]
    return {"total_wall": total_wall, "wall_dur": format_dur(total_wall),
            "throughput": thru, "n_triage": n_triage, "stages": stages}


def render_run_report(run, offenders):
    """Compact ENGLISH Markdown block for ONE video (the codebase artifact norm is English; the
    Russian human narrative is the skill agent's job). Header + timings line + flags line, plus
    an offenders bullet list only when non-empty. Pure, no I/O."""
    vid = run.get("video_id")
    title = run.get("title")
    marker = ("TRIAGE" if run.get("needs_triage")
              else "no speech" if no_speech(run) else "clean")
    head = f"### {vid}" + (f" — {title}" if title else "") + f"  [{marker}]"

    t = run.get("timings", {}) or {}
    src = t.get("video_sec_source")
    rtf = t.get("rtf")
    rtf_part = f"RTF {rtf} ({src})" if rtf is not None else f"RTF n/a ({src})"
    # The load-excluded pair, printed ONLY when it exists — a run.json predating the detail
    # entries has neither key and prints exactly what it always did. `~` marks partial coverage:
    # some stage wall has no work_sec beside it, so the figure is an upper bound, and a bare
    # number would read as the finished one. The coverage list itself stays in run.json rather
    # than the digest line, which is already at its width.
    work_part = ""
    if t.get("rtf_work") is not None:
        mark = "" if t.get("work_complete") else "~"
        work_part = f" · work {t.get('total_work_s')}s / RTF{mark} {t['rtf_work']}"
    timings_line = (f"- timings: {format_dur(t.get('total_wall_s', 0))} "
                    f"({t.get('total_wall_s', 0)}s) · {rtf_part}{work_part}")
    # EVERY stage with its own duration, descending — not the old "top: a%, b%, c%". Three shares
    # out of seven cannot answer "what do I optimise": the tail was invisible, and a percentage
    # with no seconds beside it cannot be compared across videos of different lengths (operator
    # report 2026-07-25). breakdown_pct is preferred over recomputing so this line and run.json
    # can never disagree; the seconds come from stages, the same dict breakdown_pct was built from.
    pct = t.get("breakdown_pct", {}) or {}
    st = t.get("stages", {}) or {}
    ordered = sorted(pct.items(), key=lambda kv: -kv[1])
    stages_line = ("- stages: " + " · ".join(
        f"{name} {format_dur(st.get(name))} {share}%" for name, share in ordered)) if ordered \
        else None

    a = run.get("asr", {}) or {}
    fr = a.get("floor_ratio")
    # The chain, not the ratio, is what a long collapse shows up in — and until now BOTH numbers
    # printed bare, so a video whose timings whisper invented in one stretch read like any other.
    # Measured 2026-07-25 across 24 videos: chains ran 4..30 on the healthy ones, 45 and 82 on the
    # two whose worst units then needed atempo ×2.3 and ×5.4 (invented timings → impossible slots).
    # ADVISORY ONLY, deliberately: transcribe._guard gates on the RATIO because floor_run_ratio's
    # own docstring measured the chain as non-separating (a healthy video reached 17), and
    # cfg.transcribe_floor_run_max is a calibrated number with a DECISIONS record — this line adds
    # a hint for the operator, it does not re-gate anything. The named action is real: seeding for
    # `--repair-asr auto` keys on dup_adjacent / rate_implausible, which fire in exactly the
    # stretch a floor chain marks.
    hint = ""
    if isinstance(a.get("floor_longest_run"), int) and a["floor_longest_run"] >= _FLOOR_CHAIN_HINT:
        hint = "  ← alignment collapse suspected; try --repair-asr auto on this video"
    asr_line = (f"- asr: {a.get('n_words', 0)} words · floor {fr:.2%} "
                f"(longest chain {a.get('floor_longest_run')}){hint}"
                if fr is not None else "- asr: no words.json")

    # Uncovered speech, printed only when a span survived the second read. This is the ONE
    # actionable ASR line — a long enough total sets needs_triage by itself — and until the
    # timings reached here it named no position, so acting on it meant scrubbing a 20-minute video
    # by ear. `gap` in the batch table carries the total; this carries where to listen.
    n_unrec = a.get("holes_unrecovered") or 0
    spans = a.get("hole_spans_unrecovered")
    gap_line = None
    if n_unrec:
        head_txt = (f"- uncovered speech ({n_unrec}, "
                    f"{format_dur(a.get('hole_sec_unrecovered') or 0)} with no dub under it): ")
        gap_line = head_txt + (
            " · ".join(f"{_span_clock(s)}-{_span_clock(e)} ({e - s:.1f}s)" for s, e in spans)
            if spans else "timings not recorded (this run predates the span stamp)")

    # What the MIX did about those spans. Printed only when the swap actually happened: 0.0 (a
    # non-bed mode) and None (a mux predating it) both mean the bed plays there, which the line
    # above already reports as speech with no dub under it. Claiming a passthrough that did not
    # happen would be the worse error — the operator would stop expecting to hear the failure.
    mx = run.get("mux", {}) or {}
    pass_line = (f"- original audio: {mx.get('orig_passthrough_spans')} span(s) / "
                 f"{format_dur(mx.get('orig_passthrough_sec'))} of uncovered speech play the "
                 f"ENGLISH original instead of the bed"
                 if mx.get("orig_passthrough_sec") else None)

    tr = run.get("translate", {}) or {}
    v = run.get("verify", {}) or {}
    c = run.get("completeness", {}) or {}
    sp = run.get("speed", {}) or {}
    flags_line = (
        f"- flags: translate {tr.get('n_failed', 0)}/{tr.get('n_sentences', 0)}"
        # "verify 0" and "verify off" are different claims: one says the audio was heard and was
        # fine, the other that nothing listened. Printing the count for an unscanned run is the
        # clean-looking-empty-report failure this project forbids.
        f" · verify {v.get('n_flagged', 0) if v.get('roundtrip', True) else 'off'}"
        f" · completeness {c.get('n_actionable', c.get('n_flagged', 0))}"
        f" (+{c.get('n_advisory', 0)} advisory)"
        f" · speed med {sp.get('median')}/p95 {sp.get('p95')}/max {sp.get('max')}"
        f" (n>1.8 {sp.get('n_over_1_8', 0)})")

    # The pronunciation audit, printed only when it has numbers (a pre-schema run.json and any
    # workdir built before the artifact existed both carry None — see the pronounce block in
    # runreport). It is ADVISORY and deliberately not in flags_actionable: every one is a token the
    # pipeline had to invent a Russian reading for, most of them fine. The COUNT is the point —
    # 1587 invented readings in a 24-video batch reached no surface at all before 2026-07-25, so
    # nothing could tell a normal video (28 events) from the one that needs dictionary work (203).
    # A reading taken from CMUdict is not invented, but it is still a reading nobody wrote by
    # hand — a NAME the dictionary happens to list (Odin) lands there, so its count is printed
    # beside the invented ones. A run.json older than that count prints the line without it.
    pr = run.get("pronounce", {}) or {}
    cmu_part = (f", {pr.get('n_cmudict')} read from CMUdict"
                if pr.get("n_cmudict") is not None else "")
    pron_line = (f"- pronounce: {pr.get('n_invented')} invented readings "
                 f"({pr.get('n_fallback')} by rule, {pr.get('n_letters')} letter-spelled)"
                 f"{cmu_part} over {pr.get('n_distinct')} distinct latin tokens"
                 if pr.get("n_invented") is not None else None)

    # Slot fill — the one number the speed line above CANNOT carry: speed_factor is floored at
    # 1.0, so an under-filled dub reads "clean" there by construction (8zJlKmgMT44 reported
    # median 1.0 / p95 1.0 while ~23% of its dub was silence). Printed only when the assemble
    # block has it; a run.json predating 2026-07-25 carries None, which is UNKNOWN, not 1.0.
    # Reads in BOTH directions on purpose: the same corpus holds videos at 1.02-1.15, where the
    # slot is too SHORT and atempo is doing the work.
    asm = run.get("assemble", {}) or {}
    stretched = asm.get("n_stretched")
    fill_line = (f"- fill: med {asm.get('fill_median')} raw/slot"
                 f" · slot silence {format_dur(asm.get('slot_silence_sec') or 0)}"
                 + (f" · stretched {stretched} (min ×{asm.get('min_stretch_factor')})"
                    if stretched else "")
                 if asm.get("fill_median") is not None else None)

    lines = [head, timings_line]
    if stages_line:
        lines.append(stages_line)
    lines.append(asr_line)
    if gap_line:
        lines.append(gap_line)
    if pass_line:
        lines.append(pass_line)
    lines.append(flags_line)
    if fill_line:
        lines.append(fill_line)
    if pron_line:
        lines.append(pron_line)
    # Source anomalies, rendered whenever non-empty INDEPENDENT of the
    # [clean]/[TRIAGE] marker — they are advisory, and advisory must never cost visibility.
    # Machine bullets stay together, so this sits after the flags line and before the prose.
    # A run.json predating this schema has no "source" key at all → nothing prints, exactly like
    # every other block here (hence the `"source" in run` guard on the not-scanned line: absent
    # is UNKNOWN, not unscanned); --rebuild backfills it. A run.json that HAS the block always
    # gets one of the two lines, so an unscanned translation reads "not scanned" rather than
    # silently clean.
    s = run.get("source", {}) or {}
    n_sent = (run.get("translate", {}) or {}).get("n_sentences")
    if s.get("n_flagged"):
        lines.append(f"- source anomalies ({s['n_flagged']}):")
        for it in (s.get("items") or []):
            note = (it.get("note") or "").strip().replace("\n", " ")
            en = (it.get("src_en") or "").strip().replace("\n", " ")[:60]
            lines.append(f"  - {it.get('id')} [{it.get('kind')}] {note}")
            lines.append(f"    EN: {en}")
    elif "source" in run and isinstance(n_sent, int) and n_sent and not s.get("scanned"):
        lines.append("- source anomalies: not scanned (the src pass did not run)")
    if offenders:
        lines.append(f"- offenders ({len(offenders)}):")
        for o in offenders:
            snippet = (o.get("src_en") or "").strip().replace("\n", " ")[:60]
            reasons = ", ".join(o.get("reasons", []))
            lines.append(f"  - {o.get('id')} — {reasons} — {snippet}")
    return "\n".join(lines)
