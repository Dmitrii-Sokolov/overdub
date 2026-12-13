"""How the Silero dub fills its slots: under-fill (a hole the source spoke into) against
over-run (audio longer than its slot), per video and over the corpus.

Read-only over <root>/<id>/report.json and translation.json; writes nothing. The corpus is every
workdir whose report.json `assemble.synth_key` names v5_5_ru. A unit is the report rows sharing
one `group_id` (the unit's values are copied into each row); the last unit of a video has no slot
(`slot_sec` null) and is left out, its speech included.

Per unit: `raw_sec / slot_sec` (two-sided: `placed_sec` is cut at the slot and cannot see an
over-run); on the floor when `stretch_factor` equals `assemble.atempo_floor`; sped up by
`speed_factor`. Hole = max(0, speech - placed_sec), speech being the sum of end - start of the
unit's sentences in translation.json; over-run = max(0, raw_sec - slot_sec). Hole % of a video
or of the corpus = sum of holes / sum of speech.

A unit whose audio never reached the dub (`assemble_flag` assemble_error or missing_audio,
`placed_sec` 0) and a unit with nothing to say (`raw_sec` 0 with no such flag: synthesize wrote
an empty wav for an empty text) say nothing about the fit: they are left out of every figure and
counted on lines of their own with the speech they cover. Emptiness is read off the render, not
off translation.json, so a render of another text cannot move a unit between the two. The corpus
line pools the remaining units; the p10/p50/p90 after it are taken over the per-video medians of
raw/slot (medians of different videos are never averaged). A workdir that cannot be read
consistently is skipped and counted by reason: no translation.json; a translation.json other
than the one assemble read (its fingerprint differs from `assemble.translation_sha256`, or, on a
stamp without that key, the file is newer than ru.srt); units rendered from another translation
than the one assemble read (`assemble.manifest_translation_sha256` set and different from
`assemble.translation_sha256`); ids that differ from the report's; a unit with no raw or slot
before the last; rows of one group that disagree. The last line checks the grouping against the
report's own stamps: units with speed_factor > 1 against `assemble.n_sped`, units with
stretch_factor < 1 against `assemble.n_stretched`, both counted over the units with audio.

Run with the .venv-asr python from the repo root:

    .venv-asr\\Scripts\\python.exe -X utf8 scripts\\slot_fit_probe.py [--root work]
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from overdub.stages.assemble import ASSEMBLED_AGAINST  # noqa: E402
from overdub.workdir import TRANSLATION_FINGERPRINT, translation_fingerprint  # noqa: E402

_UNIT_KEYS = ("speed_factor", "slot_sec", "raw_sec", "placed_sec", "stretch_factor",
              "assemble_flag")
_LOST = ("assemble_error", "missing_audio")
_FLOOR_TOL = 1e-3
_SPEED_BARS = (1.3, 1.8)


def _quantile(asc: list[float], q: float) -> float:
    rank = q * (len(asc) - 1)
    lo = int(rank)
    hi = min(lo + 1, len(asc) - 1)
    return asc[lo] + (asc[hi] - asc[lo]) * (rank - lo)


def _p10_50_90(values: list[float]) -> tuple[float, float, float]:
    asc = sorted(values)
    return _quantile(asc, 0.1), _quantile(asc, 0.5), _quantile(asc, 0.9)


class Skip(Exception):
    pass


def _check_translation(assemble: dict, translation: list, tr_path: Path) -> None:
    """Raise Skip unless translation.json is the document assemble read: its fingerprint equals
    the one assemble stamped, or, on a stamp written before the fingerprint, the file was last
    written no later than ru.srt. Assemble writes ru.srt after reading the translation and leaves
    an identical one untouched, so ru.srt's mtime is never later than the last assemble."""
    stamped = assemble.get(TRANSLATION_FINGERPRINT)
    if stamped is not None:
        if stamped != translation_fingerprint(translation):
            raise Skip("translation.json differs from the one assemble read")
        rendered = assemble.get(ASSEMBLED_AGAINST)
        if rendered is not None and rendered != stamped:
            raise Skip("units rendered from another translation than assemble read")
        return
    srt = tr_path.parent / "ru.srt"
    if not srt.is_file():
        raise Skip("no fingerprint and no ru.srt")
    if tr_path.stat().st_mtime > srt.stat().st_mtime:
        raise Skip("no fingerprint, translation.json newer than ru.srt")


def _units(report: dict, translation: list) -> tuple[list[dict], list[dict], list[dict], bool]:
    """The video's units with audio, the lost ones and the ones with nothing to say, all in
    timeline order and without the last unit, and whether the report's stamps agree with the
    grouping."""
    a = report["assemble"]
    floor = a.get("atempo_floor")
    if floor is None:
        raise Skip("no atempo_floor")
    rows = report.get("segments") or []
    if not rows:
        raise Skip("no segments")
    spans = {s["id"]: s["end"] - s["start"] for s in translation}
    if set(spans) != {r["id"] for r in rows}:
        raise Skip("ids differ from translation.json")
    groups: dict[int, list[dict]] = {}
    for r in rows:
        if r.get("group_id") is None:
            raise Skip("row without group_id")
        groups.setdefault(r["group_id"], []).append(r)
    units = []
    for gid in sorted(groups):
        g = groups[gid]
        vals = {k: g[0].get(k) for k in _UNIT_KEYS}
        if any({k: r.get(k) for k in _UNIT_KEYS} != vals for r in g[1:]):
            raise Skip("rows of one group disagree")
        vals["speech"] = sum(spans[r["id"]] for r in g)
        vals["lost"] = vals["assemble_flag"] in _LOST
        vals["empty"] = not vals["lost"] and vals["raw_sec"] == 0
        units.append(vals)
    voiced = [u for u in units if not u["lost"]]
    sped = sum(1 for u in voiced if (u["speed_factor"] or 0) > 1.0)
    stretched = sum(1 for u in voiced if (u["stretch_factor"] or 1.0) < 1.0)
    stamps_agree = sped == a.get("n_sped") and stretched == a.get("n_stretched")
    last, body = units[-1], units[:-1]
    if last["slot_sec"] is not None:
        raise Skip("last unit has a slot")
    fit, lost, empty = [], [], []
    for u in body:
        if u["lost"]:
            lost.append(u)
            continue
        if u["empty"]:
            empty.append(u)
            continue
        if not u["slot_sec"] or u["raw_sec"] is None or u["placed_sec"] is None \
                or u["stretch_factor"] is None or u["speed_factor"] is None:
            raise Skip("unit without raw/slot before the last")
        u["ratio"] = u["raw_sec"] / u["slot_sec"]
        u["floor"] = abs(u["stretch_factor"] - floor) < _FLOOR_TOL
        u["hole"] = max(0.0, u["speech"] - u["placed_sec"])
        u["over"] = max(0.0, u["raw_sec"] - u["slot_sec"])
        fit.append(u)
    return fit, lost, empty, stamps_agree


def _row(label: str, units: list[dict], tail: str = "") -> str:
    n = len(units)
    p10, p50, p90 = _p10_50_90([u["ratio"] for u in units])
    speech = sum(u["speech"] for u in units)
    hole = sum(u["hole"] for u in units)
    cells = [f"{label:<14}", f"{n:>6}", f"{p10:>6.3f}", f"{p50:>6.3f}", f"{p90:>6.3f}",
             f"{100 * sum(u['floor'] for u in units) / n:>6.1f}"]
    cells += [f"{100 * sum(u['speed_factor'] >= b for u in units) / n:>6.1f}" for b in _SPEED_BARS]
    cells += [f"{100 * hole / speech if speech else 0.0:>6.2f}",
              f"{sum(u['over'] for u in units):>8.1f}"]
    return " ".join(cells) + tail


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", type=Path, default=Path("work"), help="work root to scan")
    args = ap.parse_args(argv)

    per_video: list[tuple[str, list[dict]]] = []
    lost_units: list[dict] = []
    lost_videos = 0
    empty_units: list[dict] = []
    empty_videos = 0
    skipped: Counter[str] = Counter()
    n_stamp_mismatch = 0
    for rep_path in sorted(args.root.glob("*/report.json")):
        report = json.loads(rep_path.read_text(encoding="utf-8"))
        a = report.get("assemble") or {}
        if "v5_5_ru" not in (a.get("synth_key") or ""):
            continue
        tr_path = rep_path.parent / "translation.json"
        try:
            if not tr_path.is_file():
                raise Skip("no translation.json")
            translation = json.loads(tr_path.read_text(encoding="utf-8"))
            _check_translation(a, translation, tr_path)
            units, lost, empty, stamps_agree = _units(report, translation)
            lost_units += lost
            lost_videos += bool(lost)
            empty_units += empty
            empty_videos += bool(empty)
            if not units:
                raise Skip("no unit with audio and text before the last" if lost or empty
                           else "one unit only")
        except Skip as e:
            skipped[str(e)] += 1
            continue
        n_stamp_mismatch += not stamps_agree
        per_video.append((rep_path.parent.name, units))
    if not per_video:
        sys.exit(f"no v5_5_ru workdir with units under {args.root}")

    head = (f"{'video':<14} {'units':>6} {'p10':>6} {'p50':>6} {'p90':>6} {'floor%':>6} "
            f"{'sf1.3%':>6} {'sf1.8%':>6} {'hole%':>6} {'over_s':>8}")
    print(head)
    for video, units in per_video:
        print(_row(video, units))
    print("-" * len(head))
    pooled = [u for _, units in per_video for u in units]
    print(_row("corpus", pooled, f"  · videos {len(per_video)}"))
    m10, m50, m90 = _p10_50_90([_p10_50_90([u["ratio"] for u in units])[1]
                                for _, units in per_video])
    print(f"per-video median raw/slot: p10 {m10:.3f} · p50 {m50:.3f} · p90 {m90:.3f}")
    hole = sum(u["hole"] for u in pooled)
    over = sum(u["over"] for u in pooled)
    speech = sum(u["speech"] for u in pooled)
    print(f"hole {hole:.1f} s of {speech:.1f} s speech · over-run {over:.1f} s · "
          f"hole/over {hole / over if over else float('inf'):.3f}")
    print(f"left out, audio never placed ({'/'.join(_LOST)}): {len(lost_units)} units in "
          f"{lost_videos} videos, {sum(u['speech'] for u in lost_units):.1f} s speech, "
          f"{sum(max(0.0, u['raw_sec'] - u['slot_sec']) for u in lost_units):.1f} s over-run")
    print(f"left out, nothing to say (raw_sec 0, no flag): {len(empty_units)} units "
          f"in {empty_videos} videos, {sum(u['speech'] for u in empty_units):.1f} s speech")
    print("skipped videos: "
          + (", ".join(f"{k} {v}" for k, v in sorted(skipped.items())) or "none"))
    print(f"stamp check (n_sped, n_stretched vs units with audio): {n_stamp_mismatch} of "
          f"{len(per_video)} videos disagree")
    return 0


if __name__ == "__main__":
    sys.exit(main())
