"""Unit tests for scripts/resegment_cut_audit.py on synthetic sentences — no media, no work/.

Run: .venv-asr/Scripts/python.exe -X utf8 tests/test_resegment_cut_audit.py   (or via pytest)

Contract. A length cut is a boundary whose left sentence does not end in a terminator (closers
stripped) and whose two sentences share a speaker; it belongs to the unit on its left. In a
multi-speaker workdir the two units of a change and one unit on either side of them are out of
every count. The verdict is taken over the summed counts, against a share of the units and a
rate per ten minutes of speech.
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_ROOT))
sys.path.insert(0, str(_ROOT / "scripts"))

import resegment_cut_audit as rca  # noqa: E402


def _sents(rows: list[tuple]) -> list[dict]:
    """rows of (speaker, text) or (speaker, text, duration); sentences laid end to end."""
    out, t = [], 0.0
    for i, row in enumerate(rows):
        spk, text = row[0], row[1]
        dur = row[2] if len(row) > 2 else 2.0
        s = {"id": i, "text": text, "start": round(t, 3), "end": round(t + dur, 3)}
        if spk is not None:
            s["speaker"] = spk
        out.append(s)
        t += dur + 0.1
    return out


def _tr(sents: list[dict], truncated: set[int] = frozenset()) -> list[dict]:
    return [{"id": s["id"], "start": s["start"], "end": s["end"],
             "src": "truncated" if s["id"] in truncated else "ok"} for s in sents]


def _count(rows: list[tuple], group: str, truncated: set[int] = frozenset()) -> rca.Tally:
    sents = _sents(rows)
    return rca.count("v", group, sents, _tr(sents, truncated))


def test_unfinished_strips_closers() -> None:
    assert not rca.unfinished("He said «yes.»")
    assert not rca.unfinished('It was "done."')
    assert not rca.unfinished("And then…")
    assert not rca.unfinished("Really?")
    assert rca.unfinished("He said «yes»")
    assert rca.unfinished("so we went,")


def test_unfinished_strips_what_the_rebuild_strips() -> None:
    assert not rca.unfinished("He said “yes.”")
    assert not rca.unfinished("Was it ‘fine?’")
    assert not rca.unfinished("(It was done.)}")
    t = _count([(None, "He said “we left.”"), (None, "Then it rained.")], "undiarized", {0})
    assert t.cuts == 0


def test_length_cut_belongs_to_the_left_unit() -> None:
    t = _count([(None, "We went to the shop and"), (None, "bought some milk.")],
               "undiarized", {0})
    assert (t.units, t.cuts, t.truncated, t.cut_truncated) == (2, 1, 1, 1)
    t = _count([(None, "We went to the shop and"), (None, "bought some milk.")],
               "undiarized", {1})
    assert (t.cuts, t.truncated, t.cut_truncated) == (1, 1, 0)


def test_cut_after_an_abbreviation_is_not_a_length_cut() -> None:
    t = _count([(None, "Then we called Dr."), (None, "Smith about it.")], "undiarized", {0})
    assert t.cuts == 0 and t.cut_truncated == 0 and t.truncated == 1


def test_last_unit_has_no_cut() -> None:
    t = _count([(None, "First one."), (None, "and the tail")], "undiarized")
    assert t.cuts == 0


def test_cut_needs_one_speaker_on_both_sides() -> None:
    t = _count([(0, "So the thing is"), (1, "right, yes we know.")], "single", {0})
    assert t.cuts == 0                  # outside "multi" nothing is left out, but no cut either


def test_multi_leaves_out_the_change_and_its_neighbours() -> None:
    rows = [(0, "A one and"),           # 0 counted: cut, its right side same speaker
            (0, "a two and"),           # 1 counted: cut
            (0, "a three and"),         # 2 out: neighbour of the change 3|4
            (0, "a four and"),          # 3 out: on the change
            (1, "five and"),            # 4 out: on the change
            (1, "six and"),             # 5 out: neighbour
            (1, "seven and"),           # 6 counted: cut
            (1, "eight.")]              # 7 counted
    t = _count(rows, "multi", truncated=set(range(8)))
    assert t.units == 4
    assert t.truncated == 4
    assert t.cuts == 3 and t.cut_truncated == 3
    assert abs(t.seconds - 8.0) < 1e-9
    assert abs(t.all_seconds - 16.0) < 1e-9     # every sentence, the left-out ones included
    assert rca.excluded_at_changes(_sents(rows)) == {2, 3, 4, 5}


def test_rate_over_every_sentence_counts_every_sentence() -> None:
    # the multi fixture above, all truncated: 6 same-speaker cuts over all 16 s, 3 over the
    # counted 8 s; a rate must take its cuts and its minutes from the same units
    rows = [(0, "A one and"), (0, "a two and"), (0, "a three and"), (0, "a four and"),
            (1, "five and"), (1, "six and"), (1, "seven and"), (1, "eight.")]
    t = _count(rows, "multi", truncated=set(range(8)))
    cells = [c.strip() for c in rca.group_table([t]).splitlines()[3].split("|")]
    assert cells[9] == "225.00"                 # per 10 min, counted units: 3 over 8 s
    assert cells[-2] == "225.00"                # per 10 min of all: 6 over 16 s


def test_multi_exclusion_is_clipped_at_the_edges() -> None:
    assert rca.excluded_at_changes(_sents([(0, "A"), (1, "B"), (1, "C"), (1, "D")])) == {0, 1, 2}


def test_mismatch_by_count_and_by_record() -> None:
    sents = _sents([(None, "One."), (None, "Two.")])
    assert rca.mismatch(sents, _tr(sents)) is None
    assert "2 sentences, 1" in rca.mismatch(sents, _tr(sents)[:1])
    tr = _tr(sents)
    tr[1]["end"] += 0.5
    assert "record 1" in rca.mismatch(sents, tr)


def test_verdict_arms() -> None:
    # 2 of 100 units is the share bar exactly
    assert rca.verdict(rca.Tally("c", "", units=100, seconds=36000.0, cut_truncated=2))[0]
    # 1 of 100 units over 10 minutes: under the share, on the rate bar
    opens, share, rate = rca.verdict(rca.Tally("c", "", units=100, seconds=600.0, cut_truncated=1))
    assert opens and share == 0.01 and rate == 1.0
    # 1 of 100 units over 20 minutes: under both
    opens, _, rate = rca.verdict(rca.Tally("c", "", units=100, seconds=1200.0, cut_truncated=1))
    assert not opens and rate == 0.5


def _workdir(root: Path, vid: str, rows: list[tuple], *, asr: str = "parakeet-tdt-0.6b-v3|vad=True",
             speakers: "int | None" = None, view: bool = False, tr_rows: int | None = None) -> None:
    wd = root / vid
    wd.mkdir()
    sents = _sents(rows)
    (wd / "timings.json").write_text(
        json.dumps({"detail": {"transcribe": {"asr_key": asr}}}), encoding="utf-8")
    (wd / "sentences.json").write_text(json.dumps(sents), encoding="utf-8")
    tr = _tr(sents)
    (wd / "translation.json").write_text(json.dumps(tr[:tr_rows]), encoding="utf-8")
    if speakers is not None:
        (wd / "diar.json").write_text(json.dumps({"speakers": speakers}), encoding="utf-8")
    if view:
        (wd / "transcript_view.json").write_text("[]", encoding="utf-8")


def test_scan_groups_and_skips() -> None:
    one = [(None, "One."), (None, "Two.")]
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        _workdir(root, "a_undiar", one)
        _workdir(root, "b_single", one, speakers=1)
        _workdir(root, "c_multi", [(0, "One."), (1, "Two.")], speakers=2)
        _workdir(root, "d_whisper", one, asr="large-v3|float16|beam=5|cond=False")
        _workdir(root, "e_view", one, view=True)
        _workdir(root, "f_short", one, tr_rows=1)
        _workdir(root, "g_unlabelled", one, speakers=3)
        tallies, skipped = rca.scan(root)
    assert [(t.vid, t.group) for t in tallies] == [
        ("a_undiar", "undiarized"), ("b_single", "single"), ("c_multi", "multi")]
    assert [v for v, _ in skipped] == ["e_view", "f_short", "g_unlabelled"]


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print(f"ok  {name}")
    print("all resegment-cut-audit tests passed")
