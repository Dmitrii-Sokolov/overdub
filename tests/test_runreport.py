"""Unit tests for overdub/runreport.py — the per-run observability aggregation.

Run: .venv-asr/Scripts/python.exe -X utf8 tests/test_runreport.py   (or via pytest)
Pure, no GPU, no network. Synthetic timings/report/translation/sentences/info artifacts are
written into a tmp work dir; the tests assert build_run_report's rollup. The load-bearing
invariant guarded here is UNIT-LEVEL dedup (report records fan out per sentence, sharing a
group_id) — speed/verify by_type must count UNITS, not member sentences — plus the video-sec
priority ladder, the rtf/breakdown math, translate by_type (unknown bucket), flags_total /
needs_triage, the both-inputs-absent → None contract, offender selection and the digest smoke.
The ffprobe branch is deliberately never depended on: every duration case avoids source media,
so the result is identical whether or not ffprobe is installed.
"""

from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_ROOT))
sys.path.insert(0, str(_ROOT / "scripts"))   # scripts/run_report.py — the digest renderer

import run_report  # noqa: E402
from overdub import queueview, runreport  # noqa: E402
from overdub.config import Config  # noqa: E402
from overdub.workdir import WorkDir  # noqa: E402

_CFG = Config()


def _mkwork(tmp, *, report=None, translation=None, timings=None, sentences=None, info=None):
    """Write the requested synthetic artifacts into a fresh work dir; return its WorkDir."""
    root = Path(tmp)
    (root / "segments").mkdir(parents=True, exist_ok=True)
    if report is not None:
        (root / "report.json").write_text(json.dumps(report), encoding="utf-8")
    if translation is not None:
        (root / "translation.json").write_text(json.dumps(translation), encoding="utf-8")
    if timings is not None:
        (root / "timings.json").write_text(json.dumps(timings), encoding="utf-8")
    if sentences is not None:
        (root / "sentences.json").write_text(json.dumps(sentences), encoding="utf-8")
    if info is not None:
        (root / "source.info.json").write_text(json.dumps(info), encoding="utf-8")
    return WorkDir(root)


def _unit(sid, gid, *, status="ok", verify_flag=None, combined=None, speed=None,
          assemble_flag=None, completeness_flags=None, translate_flag=None):
    """One report segment record (unit-level fields duplicated across members share group_id)."""
    return {
        "id": sid, "group_id": gid, "status": status, "verify_flag": verify_flag,
        "combined_factor": combined, "speed_factor": speed, "assemble_flag": assemble_flag,
        "completeness_flags": completeness_flags or [], "translate_flag": translate_flag,
    }


def _clean_report():
    """A report with NOTHING flagged — the baseline for testing that one new signal, and only it,
    decides needs_triage. `_two_unit_report()` carries a verify flag and cannot answer that."""
    segs = [_unit(i, i - i % 2, verify_flag=None, combined=1.0, speed=1.0) for i in range(4)]
    return {
        "segments": segs,
        "verify": {"model": "small", "n_units": 2, "n_segments": 4, "n_flagged": 0,
                   "n_retried": 0, "n_repaired": 0},
        "completeness": {"n_sentences": 4, "n_flagged": 0, "n_num_loss": 0, "n_neg_loss": 0,
                         "n_length": 0},
    }


def _two_unit_report(**verify_extra):
    """Report with 2 render units of 2 sentences each: unit A (ids 0,1 / group 0) flagged +
    fast (combined 2.0), unit B (ids 2,3 / group 2) clean + neutral (combined 1.0)."""
    segs = [
        _unit(0, 0, verify_flag="low_similarity", combined=2.0, speed=1.5),
        _unit(1, 0, verify_flag="low_similarity", combined=2.0, speed=1.5),
        _unit(2, 2, verify_flag=None, combined=1.0, speed=1.0),
        _unit(3, 2, verify_flag=None, combined=1.0, speed=1.0),
    ]
    rep = {
        "segments": segs,
        "verify": {"model": "small", "n_units": 2, "n_segments": 4, "n_flagged": 1,
                   "n_retried": 0, "n_repaired": 0},
        "completeness": {"n_sentences": 4, "n_flagged": 0, "n_num_loss": 0, "n_neg_loss": 0,
                         "n_length": 0},
        "assemble": {"duration_sec": 100.0, "n_sped": 1, "in_span_silence_sec": 5.0},
        "mux": {"dub_mix": "bed", "dub_gain_db": 3.0},
    }
    rep.update(verify_extra)
    return rep


# --- _percentile --------------------------------------------------------------
def test_percentile() -> None:
    assert runreport._percentile([5.0], 0.5) == 5.0                      # n==1
    assert runreport._percentile([1.0, 2.0, 3.0], 0.5) == 2.0           # median, odd
    assert runreport._percentile([1.0, 2.0, 3.0, 4.0], 0.5) == 2.5      # median, even
    # p95 of [1..10]: rank = 0.95*9 = 8.55 → 9.0 + 0.55*(10.0-9.0) = 9.55 (hand-computed)
    assert abs(runreport._percentile([float(i) for i in range(1, 11)], 0.95) - 9.55) < 1e-9


# --- build_run_report: unit dedup ---------------------------------------------
def test_build_unit_dedup_speed_and_verify() -> None:
    with tempfile.TemporaryDirectory() as d:
        work = _mkwork(d, report=_two_unit_report(),
                       translation=[{"id": i, "status": "ok"} for i in range(4)])
        run = runreport.build_run_report(work, _CFG)
        # verify by_type counts UNITS: one low_similarity unit, not two member sentences
        assert run["verify"]["by_type"]["low_similarity"] == 1
        # speed over UNIT leaders [2.0, 1.0]: median 1.5, max 2.0, exactly ONE unit >= 1.8
        assert run["speed"]["metric"] == "combined_factor"
        assert run["speed"]["median"] == 1.5
        assert run["speed"]["max"] == 2.0
        assert run["speed"]["n_over_1_8"] == 1
        # assemble / mux copied straight through
        assert run["assemble"]["duration_sec"] == 100.0
        assert run["mux"]["dub_mix"] == "bed"
        # run.json actually written and equals the returned dict
        assert json.loads((Path(d) / "run.json").read_text(encoding="utf-8")) == run


def test_verify_roundtrip_absent_stamp_reads_as_scanned() -> None:
    # Every report written before the switch existed had an unconditional round-trip. Defaulting
    # the missing stamp to False would relabel the whole corpus as never-checked.
    with tempfile.TemporaryDirectory() as d:
        work = _mkwork(d, report=_two_unit_report(),
                       translation=[{"id": i, "status": "ok"} for i in range(4)])
        run = runreport.build_run_report(work, _CFG)
        assert run["verify"]["roundtrip"] is True


def test_verify_roundtrip_false_is_carried_into_run_json() -> None:
    # With the round-trip off, n_flagged 0 means NOT SCANNED. The flag that says so has to survive
    # into run.json, because that is the only thing standing between "nothing listened" and a
    # report that reads as a clean audio check.
    with tempfile.TemporaryDirectory() as d:
        rep = _two_unit_report()
        rep["segments"] = [_unit(i, (i // 2) * 2, verify_flag=None) for i in range(4)]
        rep["verify"] = {"model": None, "roundtrip": False, "n_units": 2, "n_segments": 4,
                         "n_flagged": 0, "n_retried": 0, "n_repaired": 0}
        work = _mkwork(d, report=rep,
                       translation=[{"id": i, "status": "ok"} for i in range(4)])
        run = runreport.build_run_report(work, _CFG)
        assert run["verify"]["roundtrip"] is False
        assert run["verify"]["n_flagged"] == 0
        # and an unscanned run must not be dragged into triage by the absence of flags
        assert run["verify"]["by_type"]["low_similarity"] == 0


# --- translate by_type --------------------------------------------------------
def test_translate_by_type_unknown_bucket() -> None:
    with tempfile.TemporaryDirectory() as d:
        translation = [
            {"id": 0, "status": "ok"},
            {"id": 1, "status": "failed", "flag": "runaway"},
            {"id": 2, "status": "failed", "flag": "not_a_real_flag"},   # unknown flag → unknown
            {"id": 3, "status": "failed"},                              # missing flag → unknown
        ]
        work = _mkwork(d, translation=translation)
        run = runreport.build_run_report(work, _CFG)
        assert run["translate"]["n_sentences"] == 4
        assert run["translate"]["n_failed"] == 3
        assert run["translate"]["by_type"]["runaway"] == 1
        assert run["translate"]["by_type"]["unknown"] == 2


# --- video_sec priority -------------------------------------------------------
def test_video_sec_info_json_wins() -> None:
    with tempfile.TemporaryDirectory() as d:
        work = _mkwork(d, translation=[{"id": 0, "status": "ok"}],
                       info={"duration": 123.0, "title": "Demo"},
                       sentences=[{"id": 0, "end": 999.0}])    # loses to info_json
        run = runreport.build_run_report(work, _CFG)
        assert run["timings"]["video_sec"] == 123.0
        assert run["timings"]["video_sec_source"] == "info_json"
        assert run["title"] == "Demo"


def test_video_sec_falls_back_to_sentences() -> None:
    # No info_json, no source media in the tmp dir → ffprobe (if installed) finds nothing and
    # returns None → the sentences last-end bound wins. Deterministic w.r.t. ffprobe presence.
    with tempfile.TemporaryDirectory() as d:
        work = _mkwork(d, translation=[{"id": 0, "status": "ok"}],
                       sentences=[{"id": 0, "end": 12.0}, {"id": 1, "end": 42.0}])
        run = runreport.build_run_report(work, _CFG)
        assert run["timings"]["video_sec"] == 42.0
        assert run["timings"]["video_sec_source"] == "sentences"


def test_video_sec_none_when_nothing() -> None:
    with tempfile.TemporaryDirectory() as d:
        work = _mkwork(d, translation=[{"id": 0, "status": "ok"}])
        run = runreport.build_run_report(work, _CFG)
        assert run["timings"]["video_sec"] is None
        assert run["timings"]["video_sec_source"] == "none"
        assert run["timings"]["rtf"] is None


# --- rtf / breakdown math -----------------------------------------------------
def test_rtf_and_breakdown() -> None:
    with tempfile.TemporaryDirectory() as d:
        work = _mkwork(d, translation=[{"id": 0, "status": "ok"}],
                       timings={"stages": {"download": 10.0, "transcribe": 30.0}},
                       info={"duration": 80.0})
        run = runreport.build_run_report(work, _CFG)
        t = run["timings"]
        assert t["total_wall_s"] == 40.0
        assert t["rtf"] == 0.5                                   # 40 / 80
        assert t["breakdown_pct"] == {"download": 25.0, "transcribe": 75.0}


# --- load-excluded accounting (the wall clock stops being the only bill) ------
def test_work_accounting_subtracts_each_stages_own_overhead() -> None:
    # stages[x] - detail[x].work_sec is a stage's load/spawn cost. Summing THOSE and taking them
    # off the wall gives a figure comparable across videos and builds, which the raw wall clock
    # is not: stage-major lands every model load on whichever video happens to be first.
    with tempfile.TemporaryDirectory() as d:
        work = _mkwork(d, translation=[{"id": 0, "status": "ok"}],
                       timings={"stages": {"transcribe": 50.0, "synthesize": 40.0},
                                "detail": {"transcribe": {"work_sec": 44.0},
                                           "synthesize": {"work_sec": 12.0}}},
                       info={"duration": 100.0})
        t = runreport.build_run_report(work, _CFG)["timings"]
        assert t["total_wall_s"] == 90.0
        assert t["rtf"] == 0.9                                   # unchanged: the true cost
        assert t["overhead_s"] == {"transcribe": 6.0, "synthesize": 28.0}
        assert t["total_overhead_s"] == 34.0
        assert t["total_work_s"] == 56.0
        assert t["rtf_work"] == 0.56
        assert t["work_coverage"] == ["synthesize", "transcribe"]
        assert t["work_complete"] is True


def test_partial_detail_coverage_is_declared_not_hidden() -> None:
    # A stage with no detail entry contributes no overhead, so total_work_s is an UPPER BOUND.
    # work_complete is what keeps that from being read as the finished number.
    with tempfile.TemporaryDirectory() as d:
        work = _mkwork(d, translation=[{"id": 0, "status": "ok"}],
                       timings={"stages": {"download": 10.0, "transcribe": 50.0},
                                "detail": {"transcribe": {"work_sec": 44.0}}},
                       info={"duration": 100.0})
        t = runreport.build_run_report(work, _CFG)["timings"]
        assert t["work_coverage"] == ["transcribe"]
        assert t["work_complete"] is False
        assert t["total_work_s"] == 54.0            # download's 10 s of overhead is unknown


def test_work_complete_takes_a_work_figure_from_every_stage_of_a_full_run() -> None:
    # The whole pipeline plus the translate seam. One stage wall with no work_sec beside it is
    # enough to make total_work_s an upper bound again, whichever stage it is.
    names = ["download", "transcribe", "diarize", "translate", "synthesize", "verify",
             "assemble", "separate", "mux"]
    stages = {name: 10.0 for name in names}
    detail = {name: {"work_sec": 8.0} for name in names}
    with tempfile.TemporaryDirectory() as d:
        work = _mkwork(d, translation=[{"id": 0, "status": "ok"}],
                       timings={"stages": stages, "detail": detail}, info={"duration": 100.0})
        t = runreport.build_run_report(work, _CFG)["timings"]
        assert t["work_coverage"] == sorted(names)
        assert t["work_complete"] is True
        assert t["total_work_s"] == 72.0                         # 90 of wall, 2 s off each stage
    for missing in ("download", "verify", "assemble", "mux", "translate"):
        partial = {name: entry for name, entry in detail.items() if name != missing}
        with tempfile.TemporaryDirectory() as d:
            work = _mkwork(d, translation=[{"id": 0, "status": "ok"}],
                           timings={"stages": stages, "detail": partial},
                           info={"duration": 100.0})
            t = runreport.build_run_report(work, _CFG)["timings"]
            assert missing not in t["work_coverage"], missing
            assert t["work_complete"] is False, missing


def test_a_detail_that_outlives_its_stage_wall_is_dropped_not_clamped() -> None:
    # A work_sec ABOVE the stage wall means the two halves came from different sessions (detail
    # survives a run that re-recorded no wall for that stage). Clamping to zero would report the
    # stage as pure work; dropping it says the overhead is unknown, which is the truth.
    with tempfile.TemporaryDirectory() as d:
        work = _mkwork(d, translation=[{"id": 0, "status": "ok"}],
                       timings={"stages": {"transcribe": 5.0},
                                "detail": {"transcribe": {"work_sec": 44.0}}},
                       info={"duration": 100.0})
        t = runreport.build_run_report(work, _CFG)["timings"]
        assert t["overhead_s"] == {}
        assert t["total_work_s"] is None
        assert t["rtf_work"] is None
        assert t["work_complete"] is False


def test_a_run_json_without_detail_reports_exactly_what_it_always_did() -> None:
    # Every workdir on disk predates the detail entries. The wall-clock half must be untouched
    # and the new keys must degrade to null/empty rather than to a fabricated zero.
    with tempfile.TemporaryDirectory() as d:
        work = _mkwork(d, translation=[{"id": 0, "status": "ok"}],
                       timings={"stages": {"transcribe": 50.0}}, info={"duration": 100.0})
        t = runreport.build_run_report(work, _CFG)["timings"]
        assert t["rtf"] == 0.5
        assert t["detail"] == {} and t["overhead_s"] == {}
        assert t["total_work_s"] is None and t["rtf_work"] is None
        assert t["work_complete"] is False


def test_the_digest_prints_the_work_pair_only_when_it_exists() -> None:
    # A pre-detail run.json must render the line it always rendered — no "work None" text.
    base = {"video_id": "v", "timings": {"total_wall_s": 90.0, "rtf": 0.9,
                                         "video_sec_source": "info_json"}}
    assert "work" not in queueview.render_run_report(base, []).split("\n")[1]
    withwork = {"video_id": "v",
                "timings": {"total_wall_s": 90.0, "rtf": 0.9, "video_sec_source": "info_json",
                            "total_work_s": 56.0, "rtf_work": 0.56, "work_complete": False}}
    line = queueview.render_run_report(withwork, []).split("\n")[1]
    # `~` is the partial-coverage mark: a bare number would read as the finished figure
    assert "work 56.0s / RTF~ 0.56" in line
    complete = {**withwork, "timings": {**withwork["timings"], "work_complete": True}}
    assert "RTF 0.56" in queueview.render_run_report(complete, []).split("\n")[1]


def test_zero_wall_rtf_null_breakdown_empty() -> None:
    # No timings and no duration source → total_wall 0 → rtf null, breakdown {}.
    with tempfile.TemporaryDirectory() as d:
        work = _mkwork(d, translation=[{"id": 0, "status": "ok"}])
        run = runreport.build_run_report(work, _CFG)
        assert run["timings"]["total_wall_s"] == 0
        assert run["timings"]["rtf"] is None
        assert run["timings"]["breakdown_pct"] == {}


# --- flags_total / needs_triage -----------------------------------------------
def test_needs_triage_true() -> None:
    with tempfile.TemporaryDirectory() as d:
        work = _mkwork(d, report=_two_unit_report(),
                       translation=[{"id": i, "status": "ok"} for i in range(4)])
        run = runreport.build_run_report(work, _CFG)
        # 1 verify flag + 1 unit over 1.8, 0 translate/completeness/assemble flags
        assert run["flags_total"] == 1
        assert run["needs_triage"] is True


def test_needs_triage_false_clean_run() -> None:
    segs = [
        _unit(0, 0, verify_flag=None, combined=1.0, speed=1.0),
        _unit(1, 1, verify_flag=None, combined=1.2, speed=1.2),
    ]
    rep = {
        "segments": segs,
        "verify": {"n_units": 2, "n_segments": 2, "n_flagged": 0, "n_retried": 0, "n_repaired": 0},
        "completeness": {"n_sentences": 2, "n_flagged": 0, "n_num_loss": 0, "n_neg_loss": 0,
                         "n_length": 0},
        "assemble": {"duration_sec": 50.0, "n_sped": 0, "in_span_silence_sec": 1.0},
        "mux": {"dub_mix": "bed", "dub_gain_db": 0.0},
    }
    with tempfile.TemporaryDirectory() as d:
        work = _mkwork(d, report=rep,
                       translation=[{"id": 0, "status": "ok"}, {"id": 1, "status": "ok"}])
        run = runreport.build_run_report(work, _CFG)
        assert run["flags_total"] == 0
        assert run["speed"]["n_over_1_8"] == 0
        assert run["needs_triage"] is False


def test_source_side_completeness_is_advisory_not_a_listen_order() -> None:
    # REVERSED 2026-07-25 (was test_dup_adjacent_is_actionable). dup_adjacent and
    # rate_implausible both inspect the EN SOURCE — completeness.py's own docstring says so — so
    # they report a whisper defect, and no amount of listening to the dub fixes a sentence the
    # ASR duplicated. On a 24-video batch they were the top two contributors to a 23-of-24 triage
    # rate, i.e. the same "marks everything, says nothing" failure the entity_loss demotion — and
    # ultimately its deletion, 2026-08-01 — was aimed at.
    # They stay COUNTED (n_dup_adjacent, n_flagged, the offenders list); they stop deciding.
    for flag, key in (("dup_adjacent", "n_dup_adjacent"),
                      ("rate_implausible", "n_rate_implausible")):
        segs = [_unit(0, 0, verify_flag=None, combined=1.0, speed=1.0,
                      completeness_flags=[flag])]
        rep = {
            "segments": segs,
            "verify": {"n_units": 1, "n_segments": 1, "n_flagged": 0, "n_retried": 0,
                       "n_repaired": 0},
            "completeness": {"n_sentences": 1, "n_flagged": 1, "n_num_loss": 0, "n_neg_loss": 0,
                             "n_length": 0, key: 1},
            "assemble": {"duration_sec": 50.0, "n_sped": 0, "in_span_silence_sec": 1.0},
            "mux": {"dub_mix": "bed", "dub_gain_db": 0.0},
        }
        with tempfile.TemporaryDirectory() as d:
            work = _mkwork(d, report=rep, translation=[{"id": 0, "status": "ok"}])
            run = runreport.build_run_report(work, _CFG)
            assert run["completeness"][key] == 1                 # counted
            assert run["completeness"]["n_flagged"] == 1         # and printed
            assert run["completeness"]["n_actionable"] == 0      # but not a reason to open it
            assert run["completeness"]["n_advisory"] == 1
            assert run["needs_triage"] is False, flag


def _completeness_run(flag: str, key: str) -> dict:
    segs = [_unit(0, 0, verify_flag=None, combined=1.0, speed=1.0,
                  completeness_flags=[flag])]
    rep = {
        "segments": segs,
        "verify": {"n_units": 1, "n_segments": 1, "n_flagged": 0, "n_retried": 0,
                   "n_repaired": 0},
        "completeness": {"n_sentences": 1, "n_flagged": 1, "n_num_loss": 0, "n_neg_loss": 0,
                         "n_length": 0, key: 1},
        "assemble": {"duration_sec": 50.0, "n_sped": 0, "in_span_silence_sec": 1.0},
        "mux": {"dub_mix": "bed", "dub_gain_db": 0.0},
    }
    with tempfile.TemporaryDirectory() as d:
        work = _mkwork(d, report=rep, translation=[{"id": 0, "status": "ok"}])
        return runreport.build_run_report(work, _CFG)


def test_num_loss_is_advisory_and_still_counted() -> None:
    # DEMOTED 2026-10-27 (was test_num_loss_stays_actionable). Same argument as neg_loss below:
    # precision, not which side it reads. 25 random fires over 198 September-October runs, 0
    # real — numbers rendered as Russian words ("3D" → "трёхмерный") and ASR garbles the
    # translator corrected ("04 Mini" → "o4-mini"). It was the sole reason 79 of those 198 videos
    # were marked for triage. Counted for the same reason neg_loss is: re-promotion has to be
    # decidable off the series that demoted it.
    run = _completeness_run("num_loss", "n_num_loss")
    assert run["completeness"]["n_num_loss"] == 1
    assert run["completeness"]["n_flagged"] == 1
    assert run["completeness"]["n_actionable"] == 0
    assert run["completeness"]["n_advisory"] == 1
    assert run["needs_triage"] is False


def test_neg_loss_is_advisory_and_still_counted() -> None:
    # DEMOTED 2026-07-27 (was half of test_num_loss_and_neg_loss_stay_actionable). It compares RU
    # against EN like num_loss does, so the demotion is NOT about which side it reads — it is
    # precision: 24 inspected fires across three batches, 0 real, every one a negation carried
    # lexically ("Hell no" → "Чёрта с два", "not widely known" → "малоизвестных"). On the 5-video
    # batch of 2026-07-26 it was the SOLE actionable flag on 3 of the 4 videos sent to triage, and
    # the user then listened to that batch and found it fine. DECISIONS 2026-07-19 had carved it
    # out of the module's prefer-miss default by name at a stated price of "one false positive per
    # batch"; DECISIONS 2026-07-27 pays that debt with the number.
    #
    # COUNTED, not deleted, and this half is the point: re-promotion has to be decidable off the
    # same series, so a run where the count silently stops printing is worse than the noise was.
    run = _completeness_run("neg_loss", "n_neg_loss")
    assert run["completeness"]["n_neg_loss"] == 1                  # counted
    assert run["completeness"]["n_flagged"] == 1                   # and printed
    assert run["completeness"]["n_actionable"] == 0                # but not a reason to open it
    assert run["completeness"]["n_advisory"] == 1
    assert run["needs_triage"] is False


def test_the_pronounce_audit_reaches_the_rollup_and_the_digest() -> None:
    # The 2026-07-25 gap: 1587 invented pronunciations in one batch and not a single number on any
    # surface, because audit_events' output only ever went into its own file. Counts in, tokens
    # out (the file is beside run.json), and ADVISORY — inventing a reading is normal, the count
    # is what separates a normal video from one that needs dictionary work.
    audit = {"video_id": "v", "tokens": {
        "heroes": {"count": 50, "via": "fallback", "out": "херос", "ids": [1]},
        "builder": {"count": 3, "via": "fallback", "out": "буилдер", "ids": [2]},
        "mcp": {"count": 7, "via": "letters", "out": "эм-си-пи", "ids": [3]},
        # A reading looked up in CMUdict is not an invented one: it is counted apart, never in
        # the invented total. It stays in n_distinct and on the digest line — a name the
        # dictionary lists (Odin) must not vanish from the one surface the audit has.
        "button": {"count": 4, "via": "cmudict", "out": "б+атан", "ids": [4]},
        "odin": {"count": 2, "via": "cmudict", "out": "+оудан", "ids": [4]},
    }}
    with tempfile.TemporaryDirectory() as d:
        work = _mkwork(d, translation=[{"id": 0, "status": "ok"}])
        (Path(d) / "pronounce_audit.json").write_text(json.dumps(audit, ensure_ascii=False),
                                                      encoding="utf-8")
        run = runreport.build_run_report(work, _CFG)
        assert run["pronounce"] == {"n_distinct": 5, "n_fallback": 53, "n_letters": 7,
                                    "n_invented": 60, "n_cmudict": 6}
        assert run["flags_actionable"] == 0 and run["needs_triage"] is False   # advisory
        assert ("- pronounce: 60 invented readings (53 by rule, 7 letter-spelled), "
                "6 read from CMUdict over 5 distinct latin tokens") in \
            queueview.render_run_report(run, [])
        # a run.json written before n_cmudict existed still prints its line
        old = dict(run, pronounce={"n_distinct": 3, "n_fallback": 53, "n_letters": 7,
                                   "n_invented": 60})
        assert ("- pronounce: 60 invented readings (53 by rule, 7 letter-spelled) "
                "over 3 distinct latin tokens") in queueview.render_run_report(old, [])
    # No audit file → None, never 0: a workdir built before the artifact existed, and a torn
    # workdir, must not report a measured zero. The digest then prints no line at all.
    with tempfile.TemporaryDirectory() as d:
        work = _mkwork(d, translation=[{"id": 0, "status": "ok"}])
        run = runreport.build_run_report(work, _CFG)
        assert run["pronounce"]["n_invented"] is None
        assert "pronounce" not in queueview.render_run_report(run, [])


def test_english_echo_counts_but_does_not_order_a_listen() -> None:
    # 28 fires, 28 false, on one batch (see _ADVISORY_TRANSLATE). n_failed and by_type must keep
    # reporting it — a genuine echo is real and the digest line is how it surfaces — while
    # flags_actionable and needs_triage stop reacting to it.
    rep = {
        "segments": [_unit(0, 0, verify_flag=None, combined=1.0, speed=1.0,
                           status="failed", translate_flag="english_echo")],
        "verify": {"n_units": 1, "n_segments": 1, "n_flagged": 0, "n_retried": 0, "n_repaired": 0},
        "completeness": {"n_sentences": 1, "n_flagged": 0, "n_num_loss": 0, "n_neg_loss": 0,
                         "n_length": 0},
        "assemble": {"duration_sec": 50.0, "n_sped": 0, "in_span_silence_sec": 1.0},
        "mux": {"dub_mix": "bed", "dub_gain_db": 0.0},
    }
    with tempfile.TemporaryDirectory() as d:
        work = _mkwork(d, report=rep,
                       translation=[{"id": 0, "status": "failed", "flag": "english_echo"}])
        run = runreport.build_run_report(work, _CFG)
        assert run["translate"]["n_failed"] == 1                     # still counted
        assert run["translate"]["by_type"]["english_echo"] == 1      # still named
        assert run["flags_total"] == 1                               # still in the total
        assert run["flags_actionable"] == 0                          # but not actionable
        assert run["needs_triage"] is False
    # a DIFFERENT translate flag is untouched — the demotion is one name, not the category
    with tempfile.TemporaryDirectory() as d:
        work = _mkwork(d, report=rep,
                       translation=[{"id": 0, "status": "failed", "flag": "runaway"}])
        run = runreport.build_run_report(work, _CFG)
        assert run["flags_actionable"] == 1 and run["needs_triage"] is True


# --- both inputs absent -------------------------------------------------------
def test_returns_none_when_report_and_translation_absent() -> None:
    with tempfile.TemporaryDirectory() as d:
        work = _mkwork(d, timings={"stages": {"download": 5.0}})   # only timings present
        run = runreport.build_run_report(work, _CFG)
        assert run is None
        assert not (Path(d) / "run.json").exists()                  # wrote nothing


# --- summarize_offenders ------------------------------------------------------
def test_summarize_offenders_selection_and_join() -> None:
    segs = [
        _unit(0, 0, verify_flag=None, combined=1.0),                        # clean → skipped
        _unit(1, 1, status="failed", translate_flag="runaway", combined=1.0),
        _unit(2, 2, verify_flag="low_similarity", combined=1.1),
        _unit(3, 3, combined=2.1, speed=1.9,
              completeness_flags=["neg_loss"], assemble_flag="bad_slot"),
    ]
    translation = [
        {"id": 1, "src_en": "one two three", "text_ru": "раз два"},
        {"id": 3, "src_en": "a longer english source sentence here", "text_ru": "рус"},
    ]
    offenders = runreport.summarize_offenders({"segments": segs}, translation)
    ids = [o["id"] for o in offenders]
    assert ids == [1, 2, 3]                                     # id 0 clean, sorted ascending
    o1 = next(o for o in offenders if o["id"] == 1)
    assert o1["reasons"] == ["translate:runaway"]
    assert o1["src_en"] == "one two three"                     # joined from translation
    o3 = next(o for o in offenders if o["id"] == 3)
    assert "assemble:bad_slot" in o3["reasons"]
    assert "complete:neg_loss" in o3["reasons"]
    assert any(r.startswith("speed:2.1") for r in o3["reasons"])
    assert o3["speed"] == 2.1
    o2 = next(o for o in offenders if o["id"] == 2)
    assert o2["src_en"] is None                                # id 2 not in translation → null


# --- render_run_report smoke --------------------------------------------------
def test_render_run_report_smoke() -> None:
    with tempfile.TemporaryDirectory() as d:
        work = _mkwork(d, report=_two_unit_report(),
                       translation=[{"id": i, "status": "ok", "src_en": f"en {i}"}
                                    for i in range(4)])
        run = runreport.build_run_report(work, _CFG)
        report = json.loads((Path(d) / "report.json").read_text(encoding="utf-8"))
        offenders = runreport.summarize_offenders(report,
                                                  json.loads((Path(d) / "translation.json")
                                                             .read_text(encoding="utf-8")))
        out = queueview.render_run_report(run, offenders)
        assert isinstance(out, str) and out
        assert run["video_id"] in out
        assert "TRIAGE" in out                                  # this run needs triage


# --- a leftover summary.md is inert (the artifact's producers were deleted 2026-08-24) --------
def test_a_leftover_summary_md_changes_nothing() -> None:
    # Legacy workdirs still carry summary.md files; nothing reads them any more, so a build over
    # a workdir with one must be byte-identical to a build without.
    tr = [{"id": i, "status": "ok"} for i in range(4)]
    with tempfile.TemporaryDirectory() as d:
        work = _mkwork(d, report=_two_unit_report(), translation=tr)
        runreport.build_run_report(work, _CFG)
        without = (Path(d) / "run.json").read_text(encoding="utf-8")
        (Path(d) / "summary.md").write_text("Видео про GPU.", encoding="utf-8")
        run = runreport.build_run_report(work, _CFG)
        with_summary = (Path(d) / "run.json").read_text(encoding="utf-8")
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            assert run_report.main([str(work.root)]) == 0
    assert "summary" not in run
    assert with_summary == without                              # byte-identical on disk
    assert "- summary" not in buf.getvalue()                    # and the digest renders none


# --- by_type carries the full fixed vocab at 0 (load-bearing diff-without-None-guard) ---------
def test_by_type_carries_full_vocab_at_zero() -> None:
    # runreport's docstring makes it load-bearing that run.json always carries EVERY fixed-vocab
    # key at 0, so a consumer can diff two runs without None-guarding. Assert the full key sets —
    # a refactor to a defaultdict-of-seen-flags would satisfy the single-key checks but break this.
    with tempfile.TemporaryDirectory() as d:
        work = _mkwork(d, report=_two_unit_report(),
                       translation=[{"id": i, "status": "ok"} for i in range(4)])
        run = runreport.build_run_report(work, _CFG)
        assert set(run["translate"]["by_type"]) == set(runreport._TRANSLATE_FLAGS)
        assert set(run["verify"]["by_type"]) == set(runreport._VERIFY_FLAGS)


def test_verify_by_type_unknown_bucket() -> None:
    # a verify_flag outside the known vocab (future/older verify.py, hand edit) must land in the
    # "unknown" bucket, never silently vanish — symmetry with the translate path.
    segs = [_unit(0, 0, verify_flag="clipped_wav")]              # not in _VERIFY_FLAGS
    rep = {
        "segments": segs,
        "verify": {"n_units": 1, "n_segments": 1, "n_flagged": 1, "n_retried": 0, "n_repaired": 0},
        "completeness": {"n_sentences": 1, "n_flagged": 0, "n_num_loss": 0, "n_neg_loss": 0,
                         "n_length": 0},
    }
    with tempfile.TemporaryDirectory() as d:
        work = _mkwork(d, report=rep, translation=[{"id": 0, "status": "ok"}])
        run = runreport.build_run_report(work, _CFG)
        assert run["verify"]["by_type"]["unknown"] == 1
        assert sum(run["verify"]["by_type"].values()) == run["verify"]["n_flagged"]


# --- flags_total sums ALL four sources (completeness/assemble are 0 in the other tests) --------
def test_flags_total_counts_completeness_and_assemble() -> None:
    segs = [
        _unit(0, 0, verify_flag=None, combined=1.0, assemble_flag="bad_slot"),
        _unit(1, 1, verify_flag=None, combined=1.0),
    ]
    rep = {
        "segments": segs,
        "verify": {"n_units": 2, "n_segments": 2, "n_flagged": 0, "n_retried": 0, "n_repaired": 0},
        "completeness": {"n_sentences": 2, "n_flagged": 2, "n_num_loss": 1, "n_neg_loss": 1,
                         "n_length": 0},
        "assemble": {"duration_sec": 50.0, "n_sped": 0, "in_span_silence_sec": 1.0},
        "mux": {"dub_mix": "bed", "dub_gain_db": 0.0},
    }
    with tempfile.TemporaryDirectory() as d:
        work = _mkwork(d, report=rep,
                       translation=[{"id": 0, "status": "ok"}, {"id": 1, "status": "ok"}])
        run = runreport.build_run_report(work, _CFG)
        # verify 0 + completeness n_flagged 2 + assemble-flagged units 1 = 3
        assert run["flags_total"] == 3
        assert run["needs_triage"] is True


# --- speed is null (not a fabricated 1.0) when verify ran but assemble did not ------------------
def test_speed_null_when_unassembled() -> None:
    segs = [                                                    # combined/speed default to None
        _unit(0, 0, verify_flag="low_similarity"),
        _unit(1, 0, verify_flag="low_similarity"),
    ]
    rep = {                                                     # no assemble/mux: not run yet
        "segments": segs,
        "verify": {"n_units": 1, "n_segments": 2, "n_flagged": 1, "n_retried": 0, "n_repaired": 0},
        "completeness": {"n_sentences": 2, "n_flagged": 0, "n_num_loss": 0, "n_neg_loss": 0,
                         "n_length": 0},
    }
    with tempfile.TemporaryDirectory() as d:
        work = _mkwork(d, report=rep,
                       translation=[{"id": 0, "status": "ok"}, {"id": 1, "status": "ok"}])
        run = runreport.build_run_report(work, _CFG)
        assert run["speed"]["median"] is None and run["speed"]["p95"] is None
        assert run["speed"]["max"] is None
        assert run["speed"]["n_over_1_8"] == 0
        assert run["assemble"]["duration_sec"] is None          # un-run assemble stays null too


# --- n_over_1_8 trusts assemble's raw-float rollup over the rounded recompute -------------------
def test_n_over_prefers_assemble_rollup() -> None:
    # a unit whose 4-dp-rounded combined_factor is 1.8 but whose raw float was 1.79997: assemble
    # counted 0 over-1.8; run.json must trust that authoritative count, not recompute 1.
    segs = [_unit(0, 0, verify_flag=None, combined=1.8, speed=1.5)]
    rep = {
        "segments": segs,
        "verify": {"n_units": 1, "n_segments": 1, "n_flagged": 0, "n_retried": 0, "n_repaired": 0},
        "completeness": {"n_sentences": 1, "n_flagged": 0, "n_num_loss": 0, "n_neg_loss": 0,
                         "n_length": 0},
        "assemble": {"duration_sec": 50.0, "n_sped": 1, "in_span_silence_sec": 0.0,
                     "n_over_1_8_combined": 0},
        "mux": {"dub_mix": "bed", "dub_gain_db": 0.0},
    }
    with tempfile.TemporaryDirectory() as d:
        work = _mkwork(d, report=rep, translation=[{"id": 0, "status": "ok"}])
        run = runreport.build_run_report(work, _CFG)
        assert run["speed"]["max"] == 1.8                       # rounded value still surfaced
        assert run["speed"]["n_over_1_8"] == 0                  # count trusts assemble's rollup
        assert run["needs_triage"] is False


# --- ffprobe is the MIDDLE rung of the duration ladder (monkeypatched, keeps the suite pure) ----
def test_video_sec_ffprobe_rung() -> None:
    orig = runreport._ffprobe_duration
    runreport._ffprobe_duration = lambda work: 200.0            # simulate a successful probe
    try:
        with tempfile.TemporaryDirectory() as d:                # ffprobe beats sentences
            work = _mkwork(d, translation=[{"id": 0, "status": "ok"}],
                           sentences=[{"id": 0, "end": 42.0}])
            run = runreport.build_run_report(work, _CFG)
            assert run["timings"]["video_sec"] == 200.0
            assert run["timings"]["video_sec_source"] == "ffprobe"
        with tempfile.TemporaryDirectory() as d:                # info_json still beats ffprobe
            work = _mkwork(d, translation=[{"id": 0, "status": "ok"}],
                           info={"duration": 123.0}, sentences=[{"id": 0, "end": 42.0}])
            run = runreport.build_run_report(work, _CFG)
            assert run["timings"]["video_sec"] == 123.0
            assert run["timings"]["video_sec_source"] == "info_json"
    finally:
        runreport._ffprobe_duration = orig


def test_offender_rows_carry_the_speaker() -> None:
    segs = [_unit(0, 0, verify_flag="low_similarity", combined=1.0),
            _unit(1, 1, verify_flag="low_similarity", combined=1.0)]
    translation = [{"id": 0, "speaker": 0, "src_en": "a", "text_ru": "а"},
                   {"id": 1, "speaker": 1, "src_en": "b", "text_ru": "б"}]
    rep = {"segments": segs}
    assert [r["speaker"] for r in runreport.summarize_offenders(rep, translation)] == [0, 1]


def test_run_carries_the_speaker_count_and_every_merge() -> None:
    with tempfile.TemporaryDirectory() as d:
        work = _mkwork(d, report=_clean_report(),
                       translation=[{"id": i, "status": "ok"} for i in range(4)])
        assert runreport.build_run_report(work, _CFG)["diarize"] is None   # never diarized
        merge = ["w0:speaker_1", "w1:speaker_0", 0.94]
        work.diar.write_text(json.dumps({"speakers": 2, "speakers_info": [], "segments": [],
                                         "meta": {"merges": [merge]}}), encoding="utf-8")
        assert runreport.build_run_report(work, _CFG)["diarize"] == {"speakers": 2,
                                                                     "merges": [merge]}


# --- source anomalies (advisory, gates nothing) -----------------------------------------------
# The signal exists because a good translator BLEACHES source damage (DECISIONS 2026-07-19), so
# these guard the two things that make it observable at all: "ok" as a positive claim (scanned),
# and the anomaly read happening BEFORE the status-ok skip in the translation loop.
def _tr(sid, *, status="ok", src=None, note=None, src_en=None):
    rec = {"id": sid, "status": status, "src_en": src_en if src_en is not None else f"en {sid}"}
    if src is not None:
        rec["src"] = src
    if note is not None:
        rec["src_note"] = note
    return rec


def test_source_scanned_clean_carries_full_vocab() -> None:
    with tempfile.TemporaryDirectory() as d:
        work = _mkwork(d, report=_two_unit_report(),
                       translation=[_tr(i, src="ok") for i in range(4)])
        run = runreport.build_run_report(work, _CFG)
        s = run["source"]
        assert s["scanned"] is True and s["n_scanned"] == 4 and s["n_flagged"] == 0
        assert set(s["by_type"]) == set(runreport._SOURCE_KINDS)
        assert all(v == 0 for v in s["by_type"].values())
        assert s["items"] == []


def test_source_not_scanned_route_a() -> None:
    # A translation written without the anomaly pass carries no `src`. A consumer must tell "not scanned"
    # from "scanned and clean" — that is the whole reason `scanned` is a field and not inferred.
    with tempfile.TemporaryDirectory() as d:
        work = _mkwork(d, report=_two_unit_report(),
                       translation=[_tr(i) for i in range(4)])
        run = runreport.build_run_report(work, _CFG)
        s = run["source"]
        assert s["scanned"] is False and s["n_scanned"] == 0 and s["n_flagged"] == 0


def test_source_partial_scan_is_not_scanned() -> None:
    with tempfile.TemporaryDirectory() as d:
        work = _mkwork(d, report=_two_unit_report(),
                       translation=[_tr(0, src="ok"), _tr(1, src="ok"), _tr(2), _tr(3)])
        run = runreport.build_run_report(work, _CFG)
        assert run["source"]["scanned"] is False
        assert run["source"]["n_scanned"] == 2


def test_source_anomaly_counted_on_status_ok_record() -> None:
    # THE ordering regression test. A source anomaly is orthogonal to status: an anomalous English
    # sentence usually translates fine and carries status "ok". If the anomaly read ever moves
    # below the `status == "ok"` continue, the signal silently vanishes for the common case.
    with tempfile.TemporaryDirectory() as d:
        work = _mkwork(d, report=_two_unit_report(),
                       translation=[_tr(0, status="ok", src="truncated", note="ends mid-thought"),
                                    _tr(1, src="ok"), _tr(2, src="ok"), _tr(3, src="ok")])
        run = runreport.build_run_report(work, _CFG)
        s = run["source"]
        assert s["n_flagged"] == 1 and s["by_type"]["truncated"] == 1
        assert s["items"][0]["id"] == 0 and s["items"][0]["note"] == "ends mid-thought"
        assert s["items"][0]["src_en"] == "en 0"     # duplicated in: readable pre-synthesis


def test_source_unknown_kind_buckets() -> None:
    with tempfile.TemporaryDirectory() as d:
        work = _mkwork(d, report=_two_unit_report(),
                       translation=[_tr(0, src="weird"), _tr(1, src="ok"),
                                    _tr(2, src="ok"), _tr(3, src="ok")])
        run = runreport.build_run_report(work, _CFG)
        assert run["source"]["by_type"]["unknown"] == 1
        assert run["source"]["items"][0]["kind"] == "unknown"


def test_source_items_capped_at_limit() -> None:
    with tempfile.TemporaryDirectory() as d:
        work = _mkwork(d, report=_two_unit_report(),
                       translation=[_tr(i, src="garbled") for i in range(60)])
        run = runreport.build_run_report(work, _CFG)
        s = run["source"]
        assert s["n_flagged"] == 60                        # counted in full
        assert len(s["items"]) == runreport._SOURCE_LIMIT   # but run.json stays small/diffable
        ids = [it["id"] for it in s["items"]]
        assert ids == sorted(ids)


def test_legacy_report_with_entity_loss_still_reads() -> None:
    # entity_loss was deleted 2026-08-01, but every report.json written before that date still
    # carries n_entity_loss and per-sentence entity_loss flags. Those workdirs must keep
    # building a run report — and the dead flag must not sneak back in as ACTIONABLE just
    # because it is no longer in the advisory set.
    segs = [_unit(0, 0, verify_flag=None, combined=1.0, speed=1.0,
                  completeness_flags=["entity_loss"])]
    rep = {
        "segments": segs,
        "verify": {"n_units": 1, "n_segments": 1, "n_flagged": 0, "n_retried": 0, "n_repaired": 0},
        "completeness": {"n_sentences": 1, "n_flagged": 1, "n_num_loss": 0, "n_neg_loss": 0,
                         "n_entity_loss": 1, "n_length": 0},
        "assemble": {"duration_sec": 50.0, "n_sped": 0, "in_span_silence_sec": 1.0},
        "mux": {"dub_mix": "bed", "dub_gain_db": 0.0},
    }
    with tempfile.TemporaryDirectory() as d:
        work = _mkwork(d, report=rep, translation=[{"id": 0, "status": "ok"}])
        run = runreport.build_run_report(work, _CFG)
    assert run["needs_triage"] is False
    assert run["completeness"]["n_actionable"] == 0


def test_source_anomalies_are_advisory_not_actionable() -> None:
    # Advisory in v1: an LLM told to report source damage has NO measured precision yet, and
    # entity_loss (marked 11 of 12 videos) is the precedent. Counted in flags_total, printed
    # everywhere, but never a reason to open the video. Promotion is a one-line change, gated on
    # one batch's measured fire rate.
    segs = [_unit(0, 0, verify_flag=None, combined=1.0, speed=1.0)]
    rep = {
        "segments": segs,
        "verify": {"n_units": 1, "n_segments": 1, "n_flagged": 0, "n_retried": 0, "n_repaired": 0},
        "completeness": {"n_sentences": 1, "n_flagged": 0, "n_num_loss": 0, "n_neg_loss": 0,
                         "n_length": 0},
        "assemble": {"duration_sec": 50.0, "n_sped": 0, "in_span_silence_sec": 1.0},
        "mux": {"dub_mix": "bed", "dub_gain_db": 0.0},
    }
    with tempfile.TemporaryDirectory() as d:
        work = _mkwork(d, report=rep, translation=[_tr(0, src="garbled", note="unintelligible")])
        run = runreport.build_run_report(work, _CFG)
        assert run["flags_total"] == 1                  # counted
        assert run["flags_actionable"] == 0             # but not actionable
        assert run["needs_triage"] is False             # and the run stays [clean]
        out = queueview.render_run_report(run, [])
        assert "[clean]" in out
        assert "- source anomalies (1):" in out         # advisory never costs visibility


def test_render_run_report_no_source_key_prints_nothing() -> None:
    # A run.json predating this schema has no "source" key — same degrade-to-silent contract as
    # every other optional block here. --rebuild backfills it.
    run = {"video_id": "vid00000001", "needs_triage": False,
           "timings": {}, "asr": {}, "translate": {"n_sentences": 4, "n_failed": 0},
           "verify": {}, "completeness": {}, "speed": {}}
    out = queueview.render_run_report(run, [])
    assert "source anomalies" not in out


def test_render_run_report_not_scanned_line() -> None:
    run = {"video_id": "vid00000001", "needs_triage": False,
           "timings": {}, "asr": {}, "translate": {"n_sentences": 4, "n_failed": 0},
           "verify": {}, "completeness": {}, "speed": {},
           "source": {"scanned": False, "n_scanned": 0, "n_flagged": 0,
                      "by_type": {}, "items": []}}
    out = queueview.render_run_report(run, [])
    assert "- source anomalies: not scanned" in out


def test_summarize_offenders_unchanged_by_src() -> None:
    # Deliberate NON-change: the digest already prints a dedicated "- source anomalies" section,
    # so adding src: to offender rows would double-print the same ids two bullets apart.
    segs = [_unit(0, 0, verify_flag="low_similarity", combined=1.0)]
    without = runreport.summarize_offenders({"segments": segs}, [_tr(0)])
    with_src = runreport.summarize_offenders({"segments": segs},
                                             [_tr(0, src="garbled", note="unintelligible")])
    assert json.dumps(without, sort_keys=True) == json.dumps(with_src, sort_keys=True)


# --- shared report data layer: classify_workdir / collect_entries / batch_* ----
def _mkkind(root, vid, *, report=None, translation=None, sentences=None, info=None,
            run_json=None, mkv=False, wav=False):
    """Fabricate work/<vid> with exactly the named artifacts. Unlike _mkwork (one dir = the
    whole tmp root), collect_entries tests need several SIBLING dirs under one work root."""
    d = Path(root) / vid
    d.mkdir(parents=True, exist_ok=True)
    if report is not None:
        (d / "report.json").write_text(json.dumps(report), encoding="utf-8")
    if translation is not None:
        (d / "translation.json").write_text(json.dumps(translation), encoding="utf-8")
    if sentences is not None:
        (d / "sentences.json").write_text(json.dumps(sentences), encoding="utf-8")
    if info is not None:
        (d / "source.info.json").write_text(json.dumps(info), encoding="utf-8")
    if run_json is not None:
        (d / "run.json").write_text(json.dumps(run_json), encoding="utf-8")
    if mkv:
        (d / "source.mkv").write_bytes(b"\x00")
    if wav:
        (d / "source.wav").write_bytes(b"\x00")
    return d


def test_classify_workdir_matrix() -> None:
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        cases = {
            "run-rep": dict(report={"segments": []}),           # report.json alone is a run
            "run-tr": dict(translation=[]),                     # translation.json alone too
            "pending": dict(sentences=[{"id": 0, "end": 1.0}], mkv=True),
            "tronly": dict(sentences=[{"id": 0, "end": 1.0}]),
            "tronly0": dict(sentences=[]),                # EMPTY list parses -> still transcribed
            "fetched": dict(wav=True),
            "missing": dict(),
        }
        got = {vid: queueview.classify_workdir(WorkDir(_mkkind(root, vid, **files)))
               for vid, files in cases.items()}
        # torn sentences.json is NOT a transcript: with the audio present it stays "fetched"
        torn = _mkkind(root, "torn", wav=True)
        (torn / "sentences.json").write_text("{not json", encoding="utf-8")
        got["torn"] = queueview.classify_workdir(WorkDir(torn))
    assert got == {"run-rep": "run", "run-tr": "run", "pending": "pending",
                   "tronly": "transcribed", "tronly0": "transcribed",
                   "fetched": "fetched", "missing": "missing", "torn": "fetched"}


def test_classify_workdir_source_mkv_flips_transcribed_to_pending() -> None:
    # The discriminator itself: same transcript, the container's presence is the ONLY
    # difference between "transcript only" and "a parked full dub" (nothing deletes source.mkv
    # from a workdir that has neither a report nor a translation).
    with tempfile.TemporaryDirectory() as d:
        wd = _mkkind(Path(d), "vidFLIP00000", sentences=[{"id": 0, "end": 5.0}])
        work = WorkDir(wd)
        assert queueview.classify_workdir(work) == "transcribed"
        (wd / "source.mkv").write_bytes(b"\x00")
        assert queueview.classify_workdir(work) == "pending"


def test_collect_entries_queue_order_survives_a_missing_video() -> None:
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        _mkkind(root, "vidAAAAAAAAA", report=_two_unit_report(),
                translation=[{"id": i, "status": "ok"} for i in range(4)])
        _mkkind(root, "vidCCCCCCCCC", sentences=[{"id": 0, "end": 62.0}])
        # vidBBBBBBBBB has NO dir at all — the download never happened
        entries, skipped = queueview.collect_entries(
            ["vidAAAAAAAAA", "vidBBBBBBBBB", "vidCCCCCCCCC"], [], root, cfg=_CFG)
    assert [e["vid"] for e in entries] == ["vidAAAAAAAAA", "vidBBBBBBBBB", "vidCCCCCCCCC"]
    assert [e["n"] for e in entries] == [1, 2, 3]           # position preserved across the gap
    assert [e["kind"] for e in entries] == ["run", "missing", "transcribed"]
    assert all(e["from_queue"] for e in entries)
    assert skipped == []                        # a queue id is NEVER dropped, whatever its kind
    assert entries[0]["run"] is not None and entries[0]["run"]["video_id"] == "vidAAAAAAAAA"
    assert entries[0]["offenders"]                          # kind "run" carries triage rows
    assert entries[2]["n_sentences"] == 1 and entries[2]["duration_sec"] == 62.0


def test_collect_entries_argv_dedup_and_numbering_continue() -> None:
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        _mkkind(root, "vidAAAAAAAAA", report=_two_unit_report(),
                translation=[{"id": i, "status": "ok"} for i in range(4)])
        _mkkind(root, "vidDDDDDDDDD", sentences=[{"id": 0, "end": 30.0}])
        entries, skipped = queueview.collect_entries(
            ["vidAAAAAAAAA"], [root / "vidAAAAAAAAA", root / "vidDDDDDDDDD"], root, cfg=_CFG)
    # the argv duplicate of a queued id is absorbed (normcased-abs-path dedup, queue wins)
    assert [(e["vid"], e["n"], e["from_queue"]) for e in entries] == [
        ("vidAAAAAAAAA", 1, True), ("vidDDDDDDDDD", 2, False)]
    assert skipped == []


def test_collect_entries_argv_typo_and_fetched_go_to_skipped() -> None:
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        _mkkind(root, "vidEMPTY0000")                       # nothing at all — a typo'd path
        _mkkind(root, "vidFETCHED00", wav=True)             # audio only, never transcribed
        entries, skipped = queueview.collect_entries(
            None, [root / "vidEMPTY0000", root / "vidFETCHED00"], root, cfg=_CFG)
    assert entries == []
    assert skipped == ["vidEMPTY0000", "vidFETCHED00"]


def test_collect_entries_rebuild_forces_recompute() -> None:
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        wd = _mkkind(root, "vidAAAAAAAAA", report=_two_unit_report(),
                     translation=[{"id": i, "status": "ok"} for i in range(4)],
                     run_json={"video_id": "stale"})
        loaded, _ = queueview.collect_entries(None, [wd], root, cfg=_CFG)
        rebuilt, _ = queueview.collect_entries(None, [wd], root, cfg=_CFG, rebuild=True)
    assert loaded[0]["run"]["video_id"] == "stale"          # the fast path trusts run.json
    assert rebuilt[0]["run"]["video_id"] == "vidAAAAAAAAA"  # --rebuild recomputes from artifacts


def test_batch_row_golden_cells() -> None:
    # These exact strings are what the digest prints verbatim; golden-pinned from a fabricated
    # run.json so a formatting drift fails HERE, not in a morning report.
    run = {
        "video_id": "vid00000001", "title": "Talk", "needs_triage": True,
        "timings": {"total_wall_s": 123.4, "rtf": 0.256, "video_sec": 482.0},
        "asr": {"floor_ratio": 0.0342},
        "translate": {"n_failed": 2, "n_sentences": 40},
        "verify": {"n_flagged": 1},
        "completeness": {"n_flagged": 8, "n_actionable": 3, "n_advisory": 5},
        "source": {"scanned": True, "n_flagged": 4},
        "speed": {"max": 2.13, "n_over_1_8": 1},
        "flags_actionable": 6, "flags_total": 15,
    }
    row = queueview.batch_row(run)
    assert row["video_id"] == "vid00000001"
    assert row["title"] == "Talk"                           # RAW — truncation is per-medium
    assert row["needs_triage"] is True
    assert row["cells"] == [
        # wall is a DURATION since 2026-07-25 (one unit, one decimal), and `flags` leads the flag
        # group as actionable/total — the row's "how much is wrong here" answer, which previously
        # meant adding five columns by eye.
        # gap is "-" here, not "0s": this fixture carries no hole data, i.e. it came from an engine
        # that cannot report uncovered speech, and a zero would claim the video was checked.
        ("wall", "2.1m"), ("rtf", "0.256"), ("flags", "6/15"), ("floor", "3.4%"), ("gap", "-"),
        ("tr", "2"), ("vf", "1"), ("cp", "3"), ("adv", "5"), ("src", "4"),
        ("spd_max", "2.13"), ("n_over", "1"),
    ]


def test_unrecovered_speech_reaches_run_json_and_forces_triage() -> None:
    """The stage stamps hole data into timings.json and the report must carry it to needs_triage.

    This is the one Parakeet failure the rest of the report cannot see: the VAD heard speech, two
    independent decodes produced no words for it, and the finished MKV plays that stretch with no
    dub under it. Every other signal here reads the TEXT, which is exactly what is missing.

    Built on a CLEAN report on purpose — `_two_unit_report()` carries a verify flag of its own and
    would set needs_triage by itself, so the assertion would pass with the hole logic deleted.
    """
    with tempfile.TemporaryDirectory() as d:
        work = _mkwork(d, report=_clean_report(),
                       translation=[{"id": i, "status": "ok"} for i in range(4)],
                       timings={"stages": {"transcribe": 10.0},
                                "detail": {"transcribe": {
                                    "asr_key": "parakeet-tdt-0.6b-v3|vad=True",
                                    "asr_repair_windows": 2, "hole_sec": 55.0,
                                    "hole_words_recovered": 130,
                                    "holes_unrecovered": 1, "hole_sec_unrecovered": 41.0}}})
        run = runreport._build_run_report(work, Config())
    assert run["asr"]["holes"] == 2, run["asr"]
    assert run["asr"]["holes_unrecovered"] == 1, run["asr"]
    assert run["asr"]["hole_sec_unrecovered"] == 41.0, run["asr"]
    assert run["needs_triage"] is True, run


def test_unrecovered_spans_carry_their_timings_to_the_report() -> None:
    """The count says "listen to this video", the spans say WHERE — without them the flag names a
    20-minute video and no position in it, and the timings cannot be recovered later: they are
    defined against VAD segments that never reach the disk."""
    with tempfile.TemporaryDirectory() as d:
        work = _mkwork(d, report=_clean_report(),
                       translation=[{"id": i, "status": "ok"} for i in range(4)],
                       timings={"stages": {"transcribe": 10.0},
                                "detail": {"transcribe": {
                                    "asr_repair_windows": 2, "hole_sec": 55.0,
                                    "hole_words_recovered": 130,
                                    "holes_unrecovered": 2, "hole_sec_unrecovered": 20.1,
                                    "hole_spans_unrecovered": [[803.8, 818.7], [895.3, 900.5]]}}})
        run = runreport._build_run_report(work, Config())
    assert run["asr"]["hole_spans_unrecovered"] == [[803.8, 818.7], [895.3, 900.5]], run["asr"]
    block = queueview.render_run_report(run, [])
    # The timecode, not the raw seconds — 803.8 is a number you cannot scrub to. Rounded, like
    # every other timecode in the reports; the exact length rides beside it for the 0.5 s the
    # rounding can cost either edge.
    assert "13:24-13:39 (14.9s)" in block, block
    assert "14:55-15:00 (5.2s)" in block, block


def test_a_run_without_stamped_spans_says_so_instead_of_showing_none() -> None:
    """A Parakeet run from before the span stamp has the COUNT and not the timings. Rendering an
    empty span list would read as "checked, nothing uncovered" directly beside a count saying two
    stretches ship with no dub — the clean-looking-empty-report failure this project forbids."""
    with tempfile.TemporaryDirectory() as d:
        work = _mkwork(d, report=_clean_report(),
                       translation=[{"id": i, "status": "ok"} for i in range(4)],
                       timings={"stages": {"transcribe": 10.0},
                                "detail": {"transcribe": {
                                    "asr_repair_windows": 2, "hole_sec": 55.0,
                                    "hole_words_recovered": 130,
                                    "holes_unrecovered": 2, "hole_sec_unrecovered": 20.1}}})
        run = runreport._build_run_report(work, Config())
    assert "hole_spans_unrecovered" not in run["asr"], run["asr"]
    block = queueview.render_run_report(run, [])
    assert "timings not recorded" in block, block
    # ...and the line is all these 20.1 s earn: the flag goes by the sum, not by the count.
    assert run["needs_triage"] is False, run


def test_a_clean_video_prints_no_uncovered_speech_line() -> None:
    # The line is actionable and must stay rare — a "0 spans" line on every clean video is how a
    # signal becomes wallpaper.
    with tempfile.TemporaryDirectory() as d:
        work = _mkwork(d, report=_clean_report(),
                       translation=[{"id": i, "status": "ok"} for i in range(4)],
                       timings={"stages": {"transcribe": 10.0},
                                "detail": {"transcribe": {
                                    "asr_repair_windows": 1, "hole_sec": 41.0,
                                    "hole_words_recovered": 173,
                                    "holes_unrecovered": 0, "hole_sec_unrecovered": 0.0,
                                    "hole_spans_unrecovered": []}}})
        run = runreport._build_run_report(work, Config())
    assert "uncovered speech" not in queueview.render_run_report(run, [])


def test_a_repaired_hole_alone_does_not_force_triage() -> None:
    # Every hole measured on 2026-08-06 was recovered on the second read. If a successful repair
    # tripped the flag, the flag would fire on ordinary runs and stop meaning anything — the way
    # entity_loss did at 11 of 12 videos.
    with tempfile.TemporaryDirectory() as d:
        work = _mkwork(d, report=_clean_report(),
                       translation=[{"id": i, "status": "ok"} for i in range(4)],
                       timings={"stages": {"transcribe": 10.0},
                                "detail": {"transcribe": {
                                    "asr_repair_windows": 1, "hole_sec": 41.0,
                                    "hole_words_recovered": 173,
                                    "holes_unrecovered": 0, "hole_sec_unrecovered": 0.0}}})
        run = runreport._build_run_report(work, Config())
    assert run["asr"]["holes"] == 1 and run["asr"]["holes_unrecovered"] == 0
    assert run["needs_triage"] is False, run


def _holes_run(tmp, hole_sec: float) -> dict:
    """A clean dubbed video whose only signal is `hole_sec` of unrecovered speech in 3 spans."""
    work = _mkwork(tmp, report=_clean_report(),
                   translation=[{"id": i, "status": "ok"} for i in range(4)],
                   timings={"stages": {"transcribe": 10.0},
                            "detail": {"transcribe": {
                                "asr_repair_windows": 3, "hole_sec": hole_sec,
                                "hole_words_recovered": 0,
                                "holes_unrecovered": 3, "hole_sec_unrecovered": hole_sec}}})
    return runreport.build_run_report(work, _CFG)


def test_holes_send_a_video_to_triage_from_thirty_seconds_in_total() -> None:
    # The sum per video decides, not the count: a few seconds lost in a video hours long are
    # named by the digest's timecode line and need nobody to open the video.
    with tempfile.TemporaryDirectory() as d:
        under = _holes_run(d, 29.0)
    with tempfile.TemporaryDirectory() as d:
        at = _holes_run(d, 30.0)
    assert under["asr"]["holes_unrecovered"] == 3 and under["needs_triage"] is False, under
    assert at["needs_triage"] is True, at
    assert at["flags_actionable"] == 0 and at["degraded"] == []     # the holes alone decided


# --- needs_triage: a video with no speech ---------------------------------------
_NO_SPEECH_REASONS = ["no_transcript", "no_dub", "no_en_srt", "no_ru_srt"]


def _dubless_run(tmp, *, sentences=(), holes=(0, 0.0), info=None,
                 reason="no_transcript") -> dict:
    """build_run_report over a video that shipped with no dub and no subtitles: assemble
    stamped `reason`, mux left all three optional tracks out. `sentences=None` writes no
    sentences.json at all; the default is the empty transcript of a video with no speech.
    `info` adds sidecar keys and puts a source.mkv beside them, which is what makes the
    report read the frame size. `holes=None` is a transcribe pass that stamped no hole data."""
    extra = {} if sentences is None else {"sentences": list(sentences)}
    tdetail = ({"asr_key": "large-v3|float16|beam=5"} if holes is None
               else {"holes_unrecovered": holes[0], "hole_sec_unrecovered": holes[1]})
    work = _mkwork(tmp,
                   report={"assemble": {"degraded": reason, "wrote": []},
                           "mux": {"tracks": {"dub": False, "en_srt": False, "ru_srt": False}}},
                   translation=[],
                   timings={"stages": {"transcribe": 10.0}, "detail": {"transcribe": tdetail}},
                   info={"title": "Silent", "duration": 100.0, **(info or {})}, **extra)
    if info:
        work.source_video.write_bytes(b"not a real container")
    return runreport.build_run_report(work, _CFG)


def test_a_video_with_no_speech_is_not_sent_to_triage() -> None:
    # It ships without a dub by design. The reasons stay listed; only the flag is withheld.
    with tempfile.TemporaryDirectory() as d:
        run = _dubless_run(d)
    assert run["degraded"] == _NO_SPEECH_REASONS, run["degraded"]
    assert run["no_speech"] is True
    assert run["needs_triage"] is False, run


def test_no_speech_with_one_more_reason_still_goes_to_triage() -> None:
    with tempfile.TemporaryDirectory() as d:
        run = _dubless_run(d, info={"width": 640, "height": 360})
    assert run["degraded"] == _NO_SPEECH_REASONS + ["low_resolution_360p"], run["degraded"]
    assert run["no_speech"] is False and run["needs_triage"] is True, run


def test_an_empty_transcript_with_any_unrecovered_hole_still_goes_to_triage() -> None:
    # 4 s is far under the threshold a dubbed video is held to. Under an EMPTY transcript it is
    # speech the VAD heard and the ASR lost — the video was not shown to have no speech.
    with tempfile.TemporaryDirectory() as d:
        run = _dubless_run(d, holes=(1, 4.0))
    assert run["degraded"] == _NO_SPEECH_REASONS, run["degraded"]
    assert run["no_speech"] is False and run["needs_triage"] is True, run


def test_an_empty_transcript_from_an_engine_without_hole_data_is_no_speech() -> None:
    # Whisper reports no holes at all. Its empty transcript is the only evidence that engine
    # gives, and holding out for a hole count would keep every silent video of its in triage.
    with tempfile.TemporaryDirectory() as d:
        run = _dubless_run(d, holes=None)
    assert "holes_unrecovered" not in run["asr"], run["asr"]
    assert run["no_speech"] is True and run["needs_triage"] is False, run


def test_a_missing_transcript_is_not_a_video_with_no_speech() -> None:
    # assemble stamps the same `no_transcript` when sentences.json is absent. That says the
    # transcript is missing, not that the video is silent.
    with tempfile.TemporaryDirectory() as d:
        run = _dubless_run(d, sentences=None)
    assert run["degraded"] == _NO_SPEECH_REASONS, run["degraded"]
    assert run["no_speech"] is False and run["needs_triage"] is True, run


def test_a_dubless_video_that_has_a_transcript_is_not_a_video_with_no_speech() -> None:
    for reason, sentences in (("no_translation", [{"id": 0, "text": "Hi.", "start": 0.0,
                                                   "end": 1.0}]),
                              ("no_synthesis", [])):       # the reason alone must rule it out
        with tempfile.TemporaryDirectory() as d:
            run = _dubless_run(d, reason=reason, sentences=sentences)
        assert run["degraded"][0] == reason, run["degraded"]
        assert run["no_speech"] is False and run["needs_triage"] is True, reason


def test_a_dubbed_run_is_never_marked_as_no_speech() -> None:
    with tempfile.TemporaryDirectory() as d:
        work = _mkwork(d, report=_clean_report(),
                       translation=[{"id": i, "status": "ok"} for i in range(4)])
        run = runreport.build_run_report(work, _CFG)
    assert run["no_speech"] is False and run["needs_triage"] is False


def test_the_digest_keeps_a_video_with_no_speech_apart_from_triage_and_clean() -> None:
    with tempfile.TemporaryDirectory() as d:
        silent = _dubless_run(d)
    vid = silent["video_id"]
    runs = [silent,
            {"video_id": "vidTRIAGE00", "needs_triage": True, "no_speech": False},
            {"video_id": "vidCLEAN000", "needs_triage": False, "no_speech": False},
            {"video_id": "vidOLDRUN00", "needs_triage": False}]     # run.json without the key
    assert queueview.no_speech_line(runs) == f"без речи (1): {vid}"
    assert queueview.batch_totals(runs)["n_triage"] == 1    # the triage count leaves it out
    assert queueview.batch_row(silent)["no_speech"] is True
    assert queueview.render_run_report(silent, []).splitlines()[0].endswith("[no speech]")
    # and a batch where every video spoke gets no such line
    assert queueview.no_speech_line(runs[1:]) is None


def test_a_run_that_needs_triage_is_listed_there_and_not_as_no_speech() -> None:
    # A stale mark beside a raised flag: the video is opened, so it is counted once, as triage.
    run = {"video_id": "vid00000001", "needs_triage": True, "no_speech": True}
    assert queueview.no_speech(run) is False
    assert queueview.no_speech_line([run]) is None
    assert queueview.render_run_report(run, []).splitlines()[0].endswith("[TRIAGE]")


# --- --subs-only: no dub by design ------------------------------------------------
def _subs_only_run(tmp, *, tracks=None, info=None, report_extra=None, sentences=None) -> dict:
    """build_run_report over a --subs-only run: assemble stamped the mode, mux shipped both
    subtitle tracks and no dub."""
    report = {"assemble": {"subs_only": True, "wrote": ["en.srt", "ru.srt"]},
              "mux": {"tracks": tracks or {"dub": False, "en_srt": True, "ru_srt": True}},
              **(report_extra or {})}
    work = _mkwork(tmp, report=report,
                   translation=[{"id": i, "status": "ok"} for i in range(4)],
                   sentences=sentences if sentences is not None else [
                       {"id": i, "text": "Hi.", "start": i, "end": i + 1} for i in range(4)],
                   timings={"stages": {"transcribe": 10.0},
                            "detail": {"transcribe": {"holes_unrecovered": 0,
                                                      "hole_sec_unrecovered": 0.0}}},
                   info={"title": "Talk", "duration": 100.0, **(info or {})})
    if info:
        work.source_video.write_bytes(b"not a real container")
    return runreport.build_run_report(work, _CFG)


def test_a_subs_only_run_is_neither_degraded_nor_sent_to_triage() -> None:
    with tempfile.TemporaryDirectory() as d:
        run = _subs_only_run(d)
    assert run["subs_only"] is True
    assert run["degraded"] == [], run["degraded"]       # no no_dub, no no_synthesis
    assert run["needs_triage"] is False and run["no_speech"] is False, run


def test_a_subs_only_run_still_lists_and_triages_its_other_reasons() -> None:
    with tempfile.TemporaryDirectory() as d:
        run = _subs_only_run(d, info={"width": 640, "height": 360},
                             tracks={"dub": False, "en_srt": True, "ru_srt": False})
    assert run["degraded"] == ["no_ru_srt", "low_resolution_360p"], run["degraded"]
    assert run["needs_triage"] is True and run["subs_only"] is True


def test_a_subs_only_run_ignores_speed_and_assemble_flags_of_an_earlier_dub() -> None:
    # report.json keeps the per-unit records of an assemble that built a dub before; this export
    # carries no dub, so those offenders must not send it to triage.
    stale = _clean_report()
    stale["segments"][0].update(combined_factor=2.5, assemble_flag="missing_audio")
    with tempfile.TemporaryDirectory() as d:
        run = _subs_only_run(d, report_extra={"segments": stale["segments"]})
    assert run["speed"]["n_over_1_8"] == 0 and run["needs_triage"] is False, run


def test_a_subs_only_run_ignores_the_verify_record_of_an_earlier_dub() -> None:
    # verify judged the audio of a dub this export does not carry, and no verify ran for it
    stale = _clean_report()
    stale["segments"][0].update(verify_flag="low_similarity", duration_flag="long")
    stale["verify"].update(n_flagged=1, roundtrip=True, duration_checked=True)
    with tempfile.TemporaryDirectory() as d:
        run = _subs_only_run(d, report_extra={"segments": stale["segments"],
                                              "verify": stale["verify"]})
    assert run["verify"]["n_flagged"] == 0 and run["verify"]["roundtrip"] is False, run["verify"]
    assert run["duration"]["n_flagged"] is None, run["duration"]       # unchecked, not clean
    assert not any(run["duration"]["by_type"].values()), run["duration"]
    assert run["flags_actionable"] == 0 and run["needs_triage"] is False, run


def test_the_offenders_of_a_subs_only_run_leave_out_an_earlier_dubs_units() -> None:
    row = {"id": 0, "verify_flag": "low_similarity", "assemble_flag": "overflow",
           "duration_flag": "short", "combined_factor": 2.1, "completeness_flags": ["num_loss"]}
    rep = {"assemble": {"subs_only": True}, "mux": {"tracks": {"dub": False}}, "segments": [row]}
    assert [o["reasons"] for o in runreport.summarize_offenders(rep)] == [["complete:num_loss"]]
    rep["mux"]["tracks"]["dub"] = True                     # the export carries that dub again
    assert runreport.summarize_offenders(rep)[0]["reasons"] == [
        "verify:low_similarity", "assemble:overflow", "duration:short", "complete:num_loss",
        "speed:2.10"]


def test_a_subs_only_assemble_whose_mux_then_shipped_a_dub_is_not_subs_only() -> None:
    # an ordinary `--only mux` over the dub_ru.wav a subtitle-only run left behind: the export
    # carries a dub under the subtitle-only assemble stamp, and the report follows the export
    with tempfile.TemporaryDirectory() as d:
        run = _subs_only_run(d, tracks={"dub": True, "en_srt": True, "ru_srt": True})
    assert run["subs_only"] is False and run["degraded"] == [], run
    assert not queueview.render_run_report(run, []).splitlines()[0].endswith(
        "[subtitles only, no dub]")


def test_a_dubbed_or_degraded_run_is_not_subs_only() -> None:
    with tempfile.TemporaryDirectory() as d:
        dubbed = runreport.build_run_report(
            _mkwork(d, report=_clean_report(),
                    translation=[{"id": i, "status": "ok"} for i in range(4)]), _CFG)
    with tempfile.TemporaryDirectory() as d:
        degraded = _dubless_run(d, reason="no_synthesis", sentences=[])
    assert dubbed["subs_only"] is False and degraded["subs_only"] is False
    assert "no_dub" in degraded["degraded"] and degraded["needs_triage"] is True


def test_the_digest_shows_a_subs_only_video_as_its_own_state() -> None:
    with tempfile.TemporaryDirectory() as d:
        run = _subs_only_run(d)
    vid = run["video_id"]
    runs = [run, {"video_id": "vidCLEAN000", "needs_triage": False},
            {"video_id": "vidTRIAGE00", "needs_triage": True, "subs_only": True}]
    assert queueview.subs_only_line(runs) == f"только субтитры (2): {vid}, vidTRIAGE00"
    assert queueview.subs_only_line(runs[1:2]) is None
    assert queueview.batch_row(run)["subs_only"] is True
    head = queueview.render_run_report(run, []).splitlines()[0]
    assert head.endswith("[subtitles only, no dub]"), head
    assert queueview.render_run_report(runs[2], []).splitlines()[0].endswith(
        "[TRIAGE, subtitles only, no dub]")


def test_run_report_prints_the_subs_only_state() -> None:
    with tempfile.TemporaryDirectory() as d:
        _subs_only_run(d)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            assert run_report.main([d]) == 0
    out = buf.getvalue()
    assert "[subtitles only, no dub]" in out and "только субтитры (1):" in out, out
    assert "[clean]" not in out


def test_a_whisper_workdir_has_no_hole_keys_at_all() -> None:
    # Absence must stay distinguishable from zero: a whisper (or pre-2026-08-06) workdir was never
    # checked for uncovered speech, and reporting 0 would claim it was.
    with tempfile.TemporaryDirectory() as d:
        work = _mkwork(d, report=_two_unit_report(),
                       translation=[{"id": i, "status": "ok"} for i in range(4)],
                       timings={"stages": {"transcribe": 10.0},
                                "detail": {"transcribe": {"asr_key": "large-v3|float16|beam=5",
                                                          "asr_passes": 1}}})
        run = runreport._build_run_report(work, Config())
    assert "holes_unrecovered" not in run["asr"], run["asr"]
    assert dict(queueview.batch_row(run)["cells"])["gap"] == "-"


def test_a_parakeet_row_reports_the_gap_and_blanks_the_floor() -> None:
    # The two engines' health columns are mutually exclusive, and the trap is floor_ratio: it is
    # honestly 0.0 on an 80 ms grid, which reads as "alignment healthy" when it means "this
    # detector does not apply here". A row with hole data must print floor as n/a and say the gap.
    run = {
        "video_id": "vid00000001", "title": "Talk", "needs_triage": True,
        "timings": {"total_wall_s": 60.0, "rtf": 0.1},
        "asr": {"floor_ratio": 0.0, "holes": 2, "hole_words_recovered": 40,
                "holes_unrecovered": 1, "hole_sec_unrecovered": 41.0},
        "flags_actionable": 1, "flags_total": 1,
    }
    cells = dict(queueview.batch_row(run)["cells"])
    assert cells["floor"] == "n/a", cells
    assert cells["gap"] == "41s", cells


def test_batch_row_floor_na_src_dash_and_blank_wall() -> None:
    # A partial / unscanned run: no words.json (floor n/a), src not scanned ("-", which must
    # never read as a clean 0), no timings (wall_s prints empty, rtf prints None — today's
    # exact strings, pinned).
    row = queueview.batch_row({"video_id": "v", "asr": {"floor_ratio": None},
                               "source": {"scanned": False, "n_flagged": 0}, "speed": {}})
    cells = dict(row["cells"])
    assert cells["floor"] == "n/a"
    assert cells["src"] == "-"
    # no timings at all → format_dur's unknown dash, NOT "0.0s": a run that never timed a stage
    # must not read as one that finished instantly (the same rule clock/secs follow)
    assert cells["wall"] == "—"
    assert cells["flags"] == "0/0"
    assert cells["rtf"] == "None"
    assert cells["spd_max"] == "None"
    assert cells["n_over"] == "0"
    assert row["needs_triage"] is False


def test_batch_row_cp_falls_back_to_n_flagged_on_a_pre_schema_run() -> None:
    # A run.json written before the actionable/advisory split carried only completeness.n_flagged.
    # batch_row's cp cell must fall back to it (adv to 0) through the SAME chain
    # render_run_report's flags line uses — otherwise, on an old run, the digest's flags line said
    # 3 while the batch table said 0. Assert both the cell and the digest line agree on the
    # pre-schema number.
    run = {"video_id": "vid00000001", "needs_triage": True,
           "completeness": {"n_flagged": 3},           # pre-schema: no n_actionable / n_advisory
           "asr": {"floor_ratio": None},
           "source": {"scanned": False, "n_flagged": 0}, "speed": {}}
    cells = dict(queueview.batch_row(run)["cells"])
    assert cells["cp"] == "3"                           # fell back to n_flagged, not defaulted to 0
    assert cells["adv"] == "0"
    # and render_run_report's flags line reads the SAME 3 through its own fallback chain
    assert "completeness 3 (+0 advisory)" in queueview.render_run_report(run, [])


def test_batch_totals() -> None:
    runs = [
        {"timings": {"total_wall_s": 100.0, "video_sec": 300.0}, "needs_triage": True},
        {"timings": {"total_wall_s": 50.0, "video_sec": None}, "needs_triage": False},
    ]
    tot = queueview.batch_totals(runs)
    assert tot == {"total_wall": 150.0, "wall_dur": "2.5m", "throughput": "×2.00",
                   "n_triage": 1, "stages": []}
    assert queueview.batch_totals([])["throughput"] == "n/a"    # zero wall — nothing to divide


def test_format_dur_is_one_unit_with_a_decimal() -> None:
    # Two defects, one rule (operator report + rule 2026-07-25): three surfaces printed
    # "11778.0s" for a night's work, and the first fix printed "3h 16m" — two numbers the reader
    # has to add, and a shape that cannot be compared down a column. ONE unit, one decimal.
    assert queueview.format_dur(11778.0) == "3.3h"
    assert queueview.format_dur(2820) == "47.0m"                # under an hour → minutes
    assert queueview.format_dur(18.4) == "18.4s"                # under a minute → seconds
    assert queueview.format_dur(3600) == "1.0h"                 # boundary belongs to the bigger unit
    assert queueview.format_dur(60) == "1.0m"
    assert queueview.format_dur(0) == "0.0s"                    # a measured zero is a number
    for bad in (None, "600", True, -1):
        # unknown must never render as a measured value
        assert queueview.format_dur(bad) == "—"


def test_the_totals_line_names_what_the_number_is() -> None:
    # "wall" was wrong for what it holds: pipeline work built from per-video stage walls, with
    # route B's Sonnet translate wave outside it. A reader who takes it as the batch's elapsed
    # time concludes the night was 2 h shorter than it was. Pinned off the script's own stdout,
    # so the label cannot drift from a copy of it kept here.
    with tempfile.TemporaryDirectory() as d:
        work = _mkwork(d, translation=[{"id": 0, "status": "ok"}],
                       timings={"stages": {"synthesize": 11778.0}}, info={"duration": 26136.0})
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            assert run_report.main([str(work.root)]) == 0
    line = next(ln for ln in buf.getvalue().splitlines() if ln.startswith("totals:"))
    assert line.startswith("totals: pipeline work 3.3h (11778.0s of stage walls"), line
    assert "translate excluded, mux as clock time; not batch elapsed" in line, line
    assert "wall 11778.0s" not in line


def test_batch_totals_carries_the_stage_split() -> None:
    # "which stage do I optimise" is a BATCH question, and per-video breakdown_pct cannot answer
    # it — one long video dominates its own row and says nothing about the night (operator request
    # 2026-07-25). Descending, seconds AND share, summing to ~100%.
    runs = [
        {"timings": {"total_wall_s": 100.0, "video_sec": 200.0,
                     "stages": {"synthesize": 60.0, "transcribe": 30.0, "mux": 10.0}}},
        {"timings": {"total_wall_s": 100.0, "video_sec": 200.0,
                     "stages": {"synthesize": 40.0, "transcribe": 50.0, "download": 10.0}}},
    ]
    tot = queueview.batch_totals(runs)
    assert tot["stages"] == [("synthesize", 100.0, 50.0), ("transcribe", 80.0, 40.0),
                             ("mux", 10.0, 5.0), ("download", 10.0, 5.0)]
    assert sum(pct for _n, _s, pct in tot["stages"]) == 100.0
    # a stage present in only ONE video still appears (mux/download above) — a stage that ran
    # rarely is exactly what a share-only view hides
    assert {n for n, _s, _p in tot["stages"]} == {"synthesize", "transcribe", "mux", "download"}


def test_batch_totals_leave_the_parallel_translate_spans_out() -> None:
    # translate walls are sub-agent spans that ran side by side; summed over a batch they printed
    # "translate 1.5h 52.7%" for a wave that took a fraction of that (2026-10-29)
    runs = [
        {"timings": {"total_wall_s": 300.0, "video_sec": 600.0,
                     "stages": {"translate": 200.0, "synthesize": 60.0, "mux": 40.0}}},
        {"timings": {"total_wall_s": 250.0, "video_sec": 600.0,
                     "stages": {"translate": 200.0, "synthesize": 50.0}}},
    ]
    tot = queueview.batch_totals(runs)
    assert tot["total_wall"] == 150.0
    assert tot["throughput"] == "×8.00"
    assert tot["stages"] == [("synthesize", 110.0, 73.3), ("mux", 40.0, 26.7)]


def _mux_run(wall, video_sec, mux, span=None):
    t = {"total_wall_s": wall, "video_sec": video_sec,
         "stages": {"synthesize": wall - mux, "mux": mux}}
    if span is not None:
        t["spans"] = {"mux": {"started": f"2026-11-07T10:{span[0]}+00:00",
                              "finished": f"2026-11-07T10:{span[1]}+00:00"}}
    return {"timings": t}


def test_batch_totals_count_concurrent_mux_as_clock_time() -> None:
    # Concurrent muxes (mux_concurrency > 1, drain's background mux) each measure their own wall
    # under contention; summing them made a batch that got faster read slower. Two overlapping
    # muxes (00:00-01:40 and 00:40-02:00) cover 120 s of clock, a disjoint one adds its 30 s.
    runs = [
        _mux_run(400.0, 1000.0, 100.0, ("00:00.000", "01:40.000")),
        _mux_run(380.0, 1000.0, 80.0, ("00:40.000", "02:00.000")),
        _mux_run(330.0, 1000.0, 30.0, ("05:00.000", "05:30.000")),
    ]
    tot = queueview.batch_totals(runs)
    assert dict((n, s) for n, s, _p in tot["stages"])["mux"] == 150.0     # not 210
    assert tot["total_wall"] == 300.0 + 300.0 + 300.0 + 150.0
    assert tot["throughput"] == f"×{3000.0 / 1050.0:.2f}"
    assert sum(pct for _n, _s, pct in tot["stages"]) == 100.0


def test_a_mux_wall_without_a_span_keeps_its_summed_figure() -> None:
    # run.json from before the spans were copied in, or a torn stamp: no clock to place it on,
    # so the wall is added as before — an upper bound, never a silent drop to zero.
    runs = [
        _mux_run(400.0, 1000.0, 100.0, ("00:00.000", "01:40.000")),
        _mux_run(380.0, 1000.0, 80.0, ("00:40.000", "02:00.000")),
        _mux_run(330.0, 1000.0, 30.0),
        _mux_run(310.0, 1000.0, 10.0, ("not a time", "02:00.000")),
    ]
    tot = queueview.batch_totals(runs)
    assert dict((n, s) for n, s, _p in tot["stages"])["mux"] == 120.0 + 30.0 + 10.0


def test_run_json_carries_the_stage_spans() -> None:
    # batch_totals sees run.json only; without the spans there it can place no mux on a clock
    span = {"enqueued": "a", "started": "2026-11-07T10:00:00.000+00:00",
            "finished": "2026-11-07T10:01:00.000+00:00", "run_id": "r"}
    with tempfile.TemporaryDirectory() as d:
        work = _mkwork(d, translation=[{"id": 0, "status": "ok"}],
                       timings={"stages": {"mux": 60.0}, "spans": {"mux": span}})
        assert runreport.build_run_report(work, _CFG)["timings"]["spans"] == {"mux": span}
    with tempfile.TemporaryDirectory() as d:
        work = _mkwork(d, translation=[{"id": 0, "status": "ok"}],
                       timings={"stages": {"mux": 60.0}})
        assert runreport.build_run_report(work, _CFG)["timings"]["spans"] == {}


def test_the_per_video_digest_lists_every_stage_not_the_top_three() -> None:
    # Four of seven stages used to be invisible ("top: a%, b%, c%"), and a share with no seconds
    # beside it cannot be compared across videos of different lengths.
    run = {"video_id": "v", "needs_triage": False,
           "timings": {"total_wall_s": 200.0, "rtf": 0.4, "video_sec_source": "info_json",
                       "stages": {"synthesize": 100.0, "transcribe": 50.0, "verify": 30.0,
                                  "mux": 15.0, "assemble": 5.0},
                       "breakdown_pct": {"synthesize": 50.0, "transcribe": 25.0, "verify": 15.0,
                                         "mux": 7.5, "assemble": 2.5}},
           "asr": {"floor_ratio": 0.01, "floor_longest_run": 3}}
    line = next(ln for ln in queueview.render_run_report(run, []).splitlines()
                if ln.startswith("- stages:"))
    assert line == ("- stages: synthesize 1.7m 50.0% · transcribe 50.0s 25.0% · verify 30.0s 15.0%"
                    " · mux 15.0s 7.5% · assemble 5.0s 2.5%")
    assert "top:" not in queueview.render_run_report(run, [])


def test_batch_columns_is_the_single_header_source() -> None:
    # The header the digest prints IS " | ".join of BATCH_COLUMNS labels — one constant, no
    # second list to drift. Both the literal and the script's stdout are pinned.
    header = " | ".join(label for _key, label in queueview.BATCH_COLUMNS)
    assert header == ("video | title | wall | rtf | flags | floor | gap | tr | vf | cp | adv | "
                      "src | spd_max | >1.8 | triage")
    with tempfile.TemporaryDirectory() as d:
        work = _mkwork(d, report=_two_unit_report(),
                       translation=[{"id": i, "status": "ok"} for i in range(4)])
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            assert run_report.main([str(work.root)]) == 0
    assert header in buf.getvalue()


def test_run_report_main_renders_a_transcribed_block() -> None:
    # A transcript-only dir used to print "run the pipeline first" — an instruction to dub a video the operator only asked to transcribe.
    with tempfile.TemporaryDirectory() as d:
        work = _mkwork(d, sentences=[{"id": 0, "end": 3.0}, {"id": 1, "end": 9.0}],
                       info={"title": "Transcribed Talk", "duration": 2530.0})
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            assert run_report.main([str(work.root)]) == 0
    out = buf.getvalue()
    assert "[transcribed — transcript only, no dub]" in out
    assert "- 2 sentences · 42 min" in out
    assert "run the pipeline first" not in out
    assert "── batch" not in out                            # and no fabricated batch row


def test_run_report_main_renders_a_pending_block() -> None:
    # A promoted video parked between download and translate (route B step 1) — previously
    # indistinguishable from a typo'd path in this digest. Duration falls back to sentence
    # ends (9 s → "<1 min", never a literal "None").
    with tempfile.TemporaryDirectory() as d:
        work = _mkwork(d, sentences=[{"id": 0, "end": 3.0}, {"id": 1, "end": 9.0}])
        (Path(d) / "source.mkv").write_bytes(b"\x00")
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            assert run_report.main([str(work.root)]) == 0
    out = buf.getvalue()
    assert "[promoted — downloaded in full, translate has not started]" in out
    assert "- 2 sentences · <1 min" in out
    assert "run the pipeline first" not in out


# --- duration_flag (OVD-43) ------------------------------------------------------
def _duration_report(flags, checked=True):
    """The clean report with one duration_flag per UNIT (fanned out to both member sentences)."""
    rep = _clean_report()
    for rec in rep["segments"]:
        rec["duration_flag"] = flags[rec["group_id"] // 2]
    rep["verify"]["duration_checked"] = checked
    return rep


def test_a_duration_flag_counts_units_and_sets_needs_triage() -> None:
    with tempfile.TemporaryDirectory() as d:
        work = _mkwork(d, report=_duration_report(["long", None]),
                       translation=[{"id": i, "status": "ok"} for i in range(4)])
        run = runreport.build_run_report(work, _CFG)
    # one UNIT, although two member sentences carry the flag
    assert run["duration"] == {"n_flagged": 1, "by_type": {"short": 0, "long": 1, "unknown": 0}}
    assert run["flags_total"] == 1 and run["flags_actionable"] == 1
    assert run["needs_triage"] is True


def test_both_sides_count_and_a_clean_check_reads_zero() -> None:
    with tempfile.TemporaryDirectory() as d:
        work = _mkwork(d, report=_duration_report(["short", "long"]),
                       translation=[{"id": i, "status": "ok"} for i in range(4)])
        assert runreport.build_run_report(work, _CFG)["duration"]["n_flagged"] == 2
    with tempfile.TemporaryDirectory() as d:
        work = _mkwork(d, report=_duration_report([None, None]),
                       translation=[{"id": i, "status": "ok"} for i in range(4)])
        run = runreport.build_run_report(work, _CFG)
    assert run["duration"]["n_flagged"] == 0
    assert run["flags_total"] == 0 and run["needs_triage"] is False


def test_a_report_from_before_the_check_reads_unchecked_not_zero() -> None:
    # verify stamps duration_checked False for a manifest synthesized before the check, and a
    # report older than the stamp has no key at all: neither is a measured zero.
    for rep in (_duration_report([None, None], checked=False), _clean_report()):
        with tempfile.TemporaryDirectory() as d:
            work = _mkwork(d, report=rep,
                           translation=[{"id": i, "status": "ok"} for i in range(4)])
            run = runreport.build_run_report(work, _CFG)
        assert run["duration"]["n_flagged"] is None
        assert run["flags_total"] == 0 and run["needs_triage"] is False
        assert "duration unchecked" in queueview.render_run_report(run, [])


def test_the_digest_names_the_duration_flag_on_the_video_and_the_unit() -> None:
    with tempfile.TemporaryDirectory() as d:
        work = _mkwork(d, report=_duration_report(["short", None]),
                       translation=[{"id": i, "status": "ok", "src_en": f"s{i}"}
                                    for i in range(4)])
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            assert run_report.main([str(work.root)]) == 0
    out = buf.getvalue()
    assert "[TRIAGE]" in out
    assert "· duration 1 ·" in out
    assert "  - 0 — duration:short — s0" in out
    assert "  - 1 — duration:short — s1" in out


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print(f"ok  {name}")
    print("all runreport tests passed")
