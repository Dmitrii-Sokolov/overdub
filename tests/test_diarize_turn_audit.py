"""Unit tests for scripts/diarize_turn_audit.py on synthetic sentences — no media, no work/.

Run: .venv-asr/Scripts/python.exe -X utf8 tests/test_diarize_turn_audit.py   (or via pytest)

Contract. A change is two neighbouring sentences with different speakers; each class is
counted by its literal definition, one change may fall into several, the closers » " ' ) ] are
stripped before the terminator test, and the truncated class is n/a without a translation.json
that matches the cut.
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_ROOT))
sys.path.insert(0, str(_ROOT / "scripts"))

import diarize_turn_audit as dta  # noqa: E402


def _sents(rows: list[tuple]) -> list[dict]:
    """rows of (speaker, text) or (speaker, text, duration); sentences laid end to end."""
    out, t = [], 0.0
    for i, row in enumerate(rows):
        spk, text = row[0], row[1]
        dur = row[2] if len(row) > 2 else 2.0
        out.append({"id": i, "text": text, "start": round(t, 3), "end": round(t + dur, 3),
                    "speaker": spk})
        t += dur + 0.1
    return out


def _tr(sents: list[dict], src: dict[int, str] | None = None) -> list[dict]:
    src = src or {}
    return [{"id": s["id"], "start": s["start"], "end": s["end"],
             "src": src.get(s["id"], "ok")} for s in sents]


def _classify(rows: list[tuple], src: dict[int, str] | None = None, translation=True):
    sents = _sents(rows)
    return dta.classify("v", sents, _tr(sents, src) if translation else None)


def test_unfinished_strips_closers() -> None:
    assert not dta.unfinished("He said «yes.»")
    assert not dta.unfinished('It was "done."')
    assert not dta.unfinished("(As planned.)")
    assert not dta.unfinished("Well, [sic!]")
    assert not dta.unfinished("And then…")
    assert dta.unfinished("He said «yes»")
    assert dta.unfinished("the plan (roughly)")
    assert dta.unfinished("so,")


def test_change_counts_speaker_pairs_only() -> None:
    t = _classify([(0, "One."), (0, "Two."), (1, "Three."), (None, "Four."), (0, "Five.")])
    assert t.changes == 1
    assert t.counts["unfinished"] == 0


def test_long_reply_needs_more_than_island_words_over_the_run() -> None:
    t = _classify([(0, "We went to"), (1, "Right. Okay then."), (1, "Yes."), (0, "Fine.")])
    assert t.counts["unfinished"] == 1
    assert t.counts["long_reply"] == 1          # 4 words over two sentences of the run
    assert t.long_replies == [1]
    t = _classify([(0, "We went to"), (1, "Right, okay, yes."), (0, "Fine.")])
    assert t.counts["unfinished"] == 1
    assert t.counts["long_reply"] == 0          # 3 words is an island
    t = _classify([(0, "We went there."), (1, "Right, okay, then, yes."), (0, "Fine.")])
    assert t.counts["long_reply"] == 0          # after a finished sentence


def test_late_cut() -> None:
    t = _classify([(0, "I went home. And then"), (1, "we left for good.")])
    assert t.counts["late"] == 1 and t.counts["early"] == 0
    t = _classify([(0, "I went home. And then"), (1, "We left for good.")])
    assert t.counts["late"] == 0                # next starts upper-case
    t = _classify([(0, "Home. I went there and then"), (1, "we left for good.")])
    assert t.counts["late"] == 0                # the terminator is not in the last 3 words


def test_early_cut() -> None:
    t = _classify([(0, "We talked about"), (1, "it. Then we left.")])
    assert t.counts["early"] == 1 and t.counts["late"] == 0
    t = _classify([(0, "We talked about"), (1, "it all. Then we left.")])
    assert t.counts["early"] == 1               # second word
    t = _classify([(0, "We talked about"), (1, "it all day. Then we left.")])
    assert t.counts["early"] == 0               # third word
    t = _classify([(0, "We talked about it."), (1, "it. Then we left.")])
    assert t.counts["early"] == 0               # the sentence before is finished


def test_lower_case_start_skips_opening_quotes() -> None:
    t = _classify([(0, "We talked about"), (1, "«it.» Then we left.")])
    assert t.counts["early"] == 1


def test_one_change_in_several_classes() -> None:
    t = _classify([(0, "It was fine. But the"), (1, "rest. Okay, so we go on now.")])
    assert t.changes == 1
    for c in ("unfinished", "long_reply", "late", "early"):
        assert t.counts[c] == 1, c
    assert t.counts["late_or_early"] == 1       # counted once
    assert t.classes_at[1] == ["unfinished", "long_reply", "late", "early", "late_or_early"]


def test_shard() -> None:
    t = _classify([(0, "Long sentence here."), (1, "Mm.", 0.32), (0, "And more.")])
    assert t.counts["shard"] == 1 and t.shards == [1]
    t = _classify([(0, "Long sentence here."), (1, "Mm.", 0.40), (0, "And more.")])
    assert t.counts["shard"] == 0               # too long
    t = _classify([(0, "Long sentence here."), (1, "Mm.", 0.24), (2, "And more.")])
    assert t.counts["shard"] == 0               # neighbours differ
    t = _classify([(0, "Long sentence here."), (0, "Mm.", 0.24), (0, "And more.")])
    assert t.counts["shard"] == 0               # same speaker throughout


def test_one_word() -> None:
    t = _classify([(0, "Yes.", 0.5), (0, "No.", 1.0), (1, "Okay.", 0.9), (1, "Two words.", 0.5)])
    assert t.counts["one_word"] == 2            # "No." lasts 1.0 s, not under it
    assert t.counts["one_word_turn"] == 1       # only "Okay." sits on a change


def test_truncated_needs_both_sides() -> None:
    rows = [(0, "First part of a"), (1, "thing."), (0, "Next."), (1, "Last.")]
    t = _classify(rows, {0: "truncated", 1: "truncated", 2: "truncated"})
    assert t.truncated_known
    assert t.counts["truncated"] == 2           # 0|1 and 1|2; 2|3 has one side only


def test_truncated_na_without_translation() -> None:
    t = _classify([(0, "One"), (1, "two.")], translation=False)
    assert not t.truncated_known
    assert t.counts["truncated"] == 0
    assert "n/a" in dta.table([t], set()).splitlines()[2]


def test_truncated_na_when_translation_does_not_match_the_cut() -> None:
    sents = _sents([(0, "One"), (1, "two.")])
    tr = _tr(sents, {0: "truncated", 1: "truncated"})
    tr[1]["end"] += 0.5
    t = dta.classify("v", sents, tr)
    assert not t.truncated_known
    assert t.counts["truncated"] == 0


def test_table_keeps_apart_videos_out_of_the_total() -> None:
    a = _classify([(0, "I went to"), (1, "the shop for milk.")])
    b = dta.classify("x", _sents([(0, "One."), (1, "Two."), (0, "Three.")]), None)
    lines = dta.table([a, b], {"x"}).splitlines()
    total = next(line for line in lines if "total" in line)
    assert "| 1 |" in total                     # the one change of `v`, not the two of `x`
    assert lines[-1].startswith("| `x` (apart)")


def _population(n_videos: int, shards_per_video: int, wav: bool = True):
    pop = []
    for v in range(n_videos):
        rows = []
        for _ in range(shards_per_video):
            rows += [(0, "We went to the"), (1, "Mm.", 0.24)]
        rows.append((0, "End."))
        sents = _sents(rows)
        pop.append((dta.classify(f"v{v:02d}", sents, None), sents, wav))
    return pop


def test_sample_caps_per_video_and_is_seeded() -> None:
    pop = _population(12, 5)
    rows, drawn = dta.sample(pop, set(), 0, 30, 3)
    assert drawn["shard"] == (30, 30)
    per = {}
    for r in rows:
        per[r["video"]] = per.get(r["video"], 0) + 1
    assert max(per.values()) <= 3
    assert len(per) >= 10
    again, _ = dta.sample(pop, set(), 0, 30, 3)
    assert again == rows
    other, _ = dta.sample(pop, set(), 1, 30, 3)
    assert other != rows


def test_sample_skips_no_wav_and_apart_and_reports_shortfall() -> None:
    pop = _population(2, 5) + _population(1, 5, wav=False)
    pop[-1] = (pop[-1][0], pop[-1][1], False)
    rows, drawn = dta.sample(pop, {"v01"}, 0, 30, 3)
    assert {r["video"] for r in rows} == {"v00"}
    assert drawn["shard"] == (3, 30)
    r = next(r for r in rows if r["class"] == "shard")
    assert r["after"] == "Mm." and r["before"] == "We went to the"
    assert r["classes"] == "unfinished,shard,one_word,one_word_turn"
    assert float(r["ss"]) == max(0.0, float(r["time"]) - 3)


def test_shard_row_lists_the_classes_of_the_change_out_of_it() -> None:
    sents = _sents([(0, "Long sentence here."), (1, "And", 0.24), (0, "we went on and on."),
                    (0, "Fine.")])
    pop = [(dta.classify("v", sents, None), sents, True)]
    rows, _ = dta.sample(pop, set(), 0, 30, 3)
    shard = next(r for r in rows if r["class"] == "shard")
    assert shard["classes"] == "shard,one_word,one_word_turn,out:unfinished,out:long_reply"
    reply = next(r for r in rows if r["class"] == "long_reply")
    assert not any(c.startswith("out:") for c in reply["classes"].split(","))


def test_scan_reads_only_multi_speaker_labelled_workdirs() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        for vid, speakers, labelled in (("multi", 2, True), ("single", 1, False),
                                        ("unlabelled", 2, False)):
            wd = root / vid
            wd.mkdir()
            (wd / "diar.json").write_text(json.dumps({"speakers": speakers}), encoding="utf-8")
            sents = _sents([(0, "One"), (1, "two.")])
            if not labelled:
                for s in sents:
                    del s["speaker"]
            (wd / "sentences.json").write_text(json.dumps(sents), encoding="utf-8")
        (root / "multi" / "source.wav").write_bytes(b"")
        pop = dta.scan(root)
    assert [(t.vid, wav) for t, _, wav in pop] == [("multi", True)]
    assert not pop[0][0].truncated_known


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print(f"ok  {name}")
    print("all diarize-turn-audit tests passed")
