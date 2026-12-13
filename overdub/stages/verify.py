"""Verify stage: whisper-small round-trip of every render unit on raw (unsped) audio.

Units come FROM THE MANIFEST (the record of what was actually rendered; legacy per-sentence
manifests adapt as singleton units), but the reference text is joined from the CURRENT
translation.json member sentences — never from the manifest — so a stale unit wav rendered
from an older translation self-flags as low_similarity instead of silently passing against
the artifact under test (the stale-translation safety net).

One ASR round-trip per unit (asr.roundtrip_similarity — shared with synthesize's reseed
loop), fanned out to a report record per SENTENCE id (never-drop): members carry group_id
(= the unit's first id) and the unit's similarity/flag; the hypothesis lands on the leader
only. verify never re-synthesizes — it is the pure, independent judge.

done(): the report marker must exist AND its stamped synth_key must match the manifest's —
a resynthesis under a new key auto-invalidates verification (self-healing re-verify) instead
of silently shipping a stale report over new wavs.
"""

from __future__ import annotations

import hashlib
import json
import sys
import time

import soundfile as sf

from .. import completeness, report, timings
from ..asr import roundtrip_similarity
from ..normalize import normalize_for_compare
from ..pipeline import Context
from ..tts import duration_bounds_apply
from .mux import rebuild_command, shipped_stamp
from .synthesize import unit_sim_threshold, units_of


def duration_key(units: list[dict]) -> str:
    """Fingerprint of the manifest's duration verdicts, absence included. units_key leaves them
    out, so a synthesize pass that only (re)stamps duration_flag on reused units keeps it — this
    is what makes verify copy the new verdicts instead of skipping."""
    return hashlib.sha1(json.dumps(
        [("duration_flag" in u, u.get("duration_flag")) for u in units]).encode()).hexdigest()[:12]


def _frames(wav) -> int:
    try:
        return sf.info(str(wav)).frames
    except Exception:
        return 0


def completeness_pass(rep: dict, segs: list, cfg) -> dict:
    """The completeness check over every sentence, written into `rep`; returns the rollup it
    stored as rep["completeness"]. Runs in verify, and in the --subs-only assemble, which ships
    the same text in ru.srt with no verify stage to check it.

    A pure src_en<->text_ru text comparison (no audio, no model, no unit grouping). One
    cross-sentence pass (duplicate_adjacent) runs before the loop on the EN source: src_en is
    copied verbatim from sentences.json by both translate routes (translate.py /
    build_translation.py, which also key their resume on that equality), so the ASR-defect check
    reads the source text without a second file read. Non-blocking triage flags only; never gates
    the pipeline. Written UNCONDITIONALLY per sentence (None/[] when clean) so a re-run after a
    translation fix overwrites stale flags."""
    n_num = n_neg = n_len = n_dup = n_rate = n_comp_flag = 0
    src_texts = [s.get("src_en") or "" for s in segs]
    dups = completeness.duplicate_adjacent(src_texts)
    rates = completeness.implausible_rate(
        src_texts, [(s.get("end") or 0) - (s.get("start") or 0) for s in segs])
    for s in segs:
        c = completeness.check(s.get("src_en") or "", s.get("text_ru") or "", cfg)
        fl = c["flags"]
        twin = dups.get(s["id"])
        if twin is not None:
            fl.append("dup_adjacent")
        cps = rates.get(s["id"])
        if cps is not None:
            fl.append("rate_implausible")
        report.upsert(
            rep, s["id"],
            completeness_flags=fl,
            completeness_len_ratio=c["length_ratio"],
            completeness_missing_numbers=(c["missing_numbers"] or None),
            completeness_negation_lost=(True if c["negation_lost"] else None),
            completeness_duplicate_of=twin,
            completeness_chars_per_sec=cps,
        )
        if fl:
            n_comp_flag += 1
        n_num += "num_loss" in fl
        n_neg += "neg_loss" in fl
        n_len += "length_short" in fl
        n_dup += "dup_adjacent" in fl
        n_rate += "rate_implausible" in fl
    rep["completeness"] = {"len_ratio_min": cfg.completeness_len_ratio_min,
                           "n_sentences": len(segs), "n_flagged": n_comp_flag,
                           "n_num_loss": n_num, "n_neg_loss": n_neg,
                           "n_length": n_len,
                           "n_dup_adjacent": n_dup, "n_rate_implausible": n_rate}
    return rep["completeness"]


def completeness_line(comp: dict) -> str:
    """The stage-log line for a completeness_pass rollup."""
    return (f"       {comp['n_sentences']} sentences completeness-checked "
            f"({comp['n_flagged']} flagged: num {comp['n_num_loss']}, neg {comp['n_neg_loss']}, "
            f"len {comp['n_length']}, dup {comp['n_dup_adjacent']}, "
            f"rate {comp['n_rate_implausible']})")


class VerifyStage:
    name = "verify"

    def done(self, ctx: Context) -> bool:
        p = ctx.work.report
        if not p.exists():
            return False
        try:
            rep = json.loads(p.read_text(encoding="utf-8"))
            marker = rep.get("verify")
            if not marker:
                return False
            man = json.loads(ctx.work.seg_manifest.read_text(encoding="utf-8"))
            # absent stamp counts as mismatch: a legacy report must re-verify ONCE (writing
            # the stamp), or the transition itself becomes the silent-staleness hole.
            # units_key catches a SAME-synth_key resynthesis only where a unit's ids, text_tts,
            # sample count or voice changed — it does not hash the audio, so a render of the
            # same text to the same length keeps it and only --force re-verifies that.
            if (marker.get("synth_key") != man.get("synth_key")
                    or marker.get("units_key") != man.get("units_key")):
                print("       [info] verify: manifest synth/units key changed — re-verifying",
                      file=sys.stderr)
                return False
            # A report from before the stamp re-verifies once, by the same rule as above.
            if marker.get("duration_key") != duration_key(units_of(man)):
                print("       [info] verify: unit duration flags changed — re-verifying",
                      file=sys.stderr)
                return False
            return True
        except Exception:
            return False                                   # torn report/manifest → re-run

    def run(self, ctx: Context) -> None:
        cfg = ctx.cfg
        t0 = time.perf_counter()
        segs = json.loads(ctx.work.translation.read_text(encoding="utf-8"))
        if [s["id"] for s in segs] != list(range(len(segs))):
            raise RuntimeError("translation ids not contiguous (verify never-drop)")
        if not ctx.work.seg_manifest.exists():
            if shipped_stamp(ctx.work).get("cleaned") is True:
                # synthesize alone is no answer here: the unit wavs live from synthesize to mux,
                # and the mux of a rebuild deletes them again, so verify runs only inside one.
                # --force is named because done() above passes a rebuild whose units carry the
                # keys of the ones this report already judged, which is what the same text
                # rendered again produces.
                raise RuntimeError(
                    f"segments/manifest.json missing — the workdir was cleaned after mux: the "
                    f"unit wavs verify reads were deleted when {ctx.work.output.name} shipped "
                    f"the dub, and they exist again only between synthesize and mux of a "
                    f"rebuild. Run verify as part of one: `{rebuild_command(ctx.url)}` (with "
                    f"--force added when verify has to judge again units that come out the same "
                    f"as the ones it last judged: without it that rebuild skips verify)")
            raise RuntimeError("segments/manifest.json missing — run synthesize before verify")
        man = json.loads(ctx.work.seg_manifest.read_text(encoding="utf-8"))
        units = units_of(man)
        if sorted(i for u in units for i in u["ids"]) != list(range(len(segs))):
            raise RuntimeError("manifest units do not cover translation ids (verify never-drop)")

        # session-owned: one whisper-small load per stage SWEEP. Inside a stage the session
        # also dedupes it against synthesize's reseed verifier when both run in the same
        # sweep — across stages it is loaded once per sweep, released at each sweep's end.
        # Loaded ONLY when the round-trip runs: with it off the stage is pure CPU text work and
        # loading whisper would spend the whole cost the switch exists to avoid.
        roundtrip = bool(cfg.verify_roundtrip)
        t_load = time.perf_counter()
        model = ctx.session.whisper(cfg, cfg.verify_model, role="verify") if roundtrip else None
        load_s = time.perf_counter() - t_load
        if not roundtrip:
            print("       [info] verify: round-trip OFF (verify_roundtrip) — units are NOT "
                  "checked against the audio; completeness still runs", file=sys.stderr)
        rep = report.load(ctx.work.report)                 # preserve any assemble fields
        n_flag = n_retried = n_repaired = 0
        # Judged on the key the manifest was rendered under, not on the config: synthesize skips
        # a complete manifest under another synth_key with a warning, so a flag stamped on a
        # render the bounds were not measured on would otherwise reach the report.
        duration_checked = (duration_bounds_apply(man.get("synth_key"))
                            and all("duration_flag" in u for u in units))
        for u in units:
            lead = u["ids"][0]
            wav = ctx.work.seg_wav(lead)
            # reference from CURRENT translation — the stale-translation net
            ref = normalize_for_compare(" ".join(
                (segs[i].get("text_tts") or "").strip() for i in u["ids"]).strip())
            sim: float | None = None
            vflag: str | None = None
            hyp = ""

            if not roundtrip:
                # Every per-unit verdict stays None: NOT SCANNED, which is a different fact from
                # "clean" and must never render as one. The distinction is carried out of here by
                # rep["verify"]["roundtrip"] below, because a null similarity alone is
                # indistinguishable from a unit whose check failed to produce a number.
                pass
            elif not ref:
                vflag = "empty_ref"
            elif not wav.exists() or _frames(wav) == 0:
                vflag = "missing_wav"
            else:
                try:
                    sim, hyp, hyp_n = roundtrip_similarity(model, wav, ref, cfg.target_lang)
                except Exception as e:
                    vflag = "unreadable_wav"
                    print(f"       [flag] u{lead}: unreadable_wav {e}", file=sys.stderr)
                else:
                    if not hyp_n:
                        vflag = "empty_hyp"
                    else:                                  # compressed units → stricter gate
                        need_sim = unit_sim_threshold(cfg, u.get("speed"))
                        vflag = None if sim >= need_sim else "low_similarity"

            attempts = u.get("attempts") or 0
            if attempts > 1:
                n_retried += 1
                if vflag is None:
                    n_repaired += 1
            for sid in u["ids"]:
                report.upsert(
                    rep, sid, status=segs[sid]["status"], translate_flag=segs[sid].get("flag"),
                    group_id=lead,
                    similarity=(round(sim, 4) if sim is not None else None),
                    verify_flag=vflag, hypothesis=(hyp if sid == lead else None),
                    tts_seed=u.get("seed"), tts_attempts=(attempts or None),
                    tts_speed=u.get("speed"), synth_sim=u.get("synth_sim"),
                    duration_flag=(u.get("duration_flag") if duration_checked else None),
                )
            if vflag:
                n_flag += 1
                tail = "" if sim is None else f" ({sim:.2f})"
                print(f"       [flag] u{lead} (ids {u['ids']}): {vflag}{tail}", file=sys.stderr)

        report.prune(rep, {s["id"] for s in segs})
        rep["video_id"] = ctx.work.root.name
        rep["similarity_threshold"] = cfg.similarity_threshold
        rep["similarity_threshold_compressed"] = cfg.similarity_threshold_compressed
        rep["verify"] = {"model": (cfg.verify_model if roundtrip else None),
                         "roundtrip": roundtrip,          # False => n_flagged 0 means NOT SCANNED
                         "synth_key": man.get("synth_key"),
                         "units_key": man.get("units_key"),
                         "n_units": len(units), "n_segments": len(segs), "n_flagged": n_flag,
                         "n_retried": n_retried, "n_repaired": n_repaired,
                         # False for a render the bounds were not measured on, and for a
                         # manifest synthesized before synthesize stamped duration_flag: its
                         # units were never checked, which is not "none long"
                         "duration_checked": duration_checked,
                         "duration_key": duration_key(units)}

        # The whisper model is released by the session at the end of the stage sweep, not here.
        comp = completeness_pass(rep, segs, cfg)

        report.save(ctx.work.report, rep)
        # The load is kept out of work_sec because the session hands the model to every video of
        # a sweep: the first one pays for it and the rest get it for nothing. model_load_sec is
        # written on every run, 0.0 included — the entry is merged into the file, so a run that
        # loaded nothing would otherwise keep the figure of an earlier one that did.
        timings.record_stage_detail(
            ctx.work, "verify", work_sec=round(time.perf_counter() - t0 - load_s, 3),
            model_load_sec=round(load_s, 3))
        print(f"       {len(units)} units / {len(segs)} sentences verified "
              f"({n_flag} flagged, {n_retried} retried, {n_repaired} repaired)")
        print(completeness_line(comp))
