"""Unit tests for the diarize stage and the speaker boundary in resegment — 2026-10-27.

Run: .venv-asr/Scripts/python.exe -X utf8 tests/test_diarize.py   (or via pytest)
No GPU, no NeMo, no media: the diarization worker is replaced by canned segments.

The failure classes this pins:

  * TWO PEOPLE'S LINES READ AS ONE. Unpunctuated turns ("...you wanted to share" / "No we never
    agreed") used to land in one sentence, and the short-sentence merge glued a "Yes." from one
    speaker onto the other's line. A speaker change must be a hard boundary in both places.
  * A SINGLE-SPEAKER VIDEO IS TOUCHED. The corpus is single-speaker by selection; diarizing an old
    workdir must leave its transcript and translation byte-for-byte alone, or every old video
    silently loses a Sonnet translation.
  * A RE-CUT KEEPS A STALE TRANSLATION. When sentences.json changes, translation.json describes
    sentences that no longer exist — it must be preserved aside and removed, not left in place.
  * A TURN CUTS A PHRASE. A diarizer edge a word late or early leaves "…difficult. I" / "agree
    with that…"; the change must move to the phrase end next to it, and never erase a reply.
  * A REPAIR IS UNDONE. A --repair-asr transcript is not derivable from words.json, so a re-cut
    from the words would silently revert it.
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

import numpy as np
import soundfile as sf

_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_ROOT))

from overdub.config import Config                                   # noqa: E402
from overdub.pipeline import Context                                # noqa: E402
from overdub.stages.diarize import (ISLAND_MAX_WORDS, DiarizeStage,  # noqa: E402
                                    assign_speakers, smooth_islands, snap_turns)
from overdub.stages.transcribe import W, resegment                  # noqa: E402
from overdub.workdir import WorkDir                                 # noqa: E402

URL = "https://youtu.be/xxxxxxxxxxx"

ASK = "Is that the plan you wanted to share with all of us"     # no terminator: one sentence
NO = "No we never agreed on any of that."


def _words(text: str, t0: float, step: float = 0.3) -> list[dict]:
    return [{"text": t, "start": round(t0 + i * step, 3), "end": round(t0 + i * step + 0.25, 3),
             "seg_end": False} for i, t in enumerate(text.split())]


def _seg(start: float, end: float, speaker: str) -> dict:
    return {"start": start, "end": end, "speaker": speaker}


WORDS = _words(ASK, 0.0) + _words(NO, 4.0)
TWO = [_seg(0.0, 3.6, "speaker_1"), _seg(3.9, 6.5, "speaker_0")]
ONE = [_seg(0.0, 6.5, "speaker_0")]


# --- 1. word → speaker ------------------------------------------------------------------

def test_a_word_goes_to_the_speaker_it_overlaps_most() -> None:
    words = [{"start": 1.0, "end": 2.0}]
    segs = [_seg(0.0, 1.2, "a"), _seg(1.2, 2.0, "b")]
    assert assign_speakers(words, segs) == [0]          # b: 0.8 s of the word, a: 0.2 s
    assert assign_speakers(words, [_seg(0.0, 1.8, "a"), _seg(1.8, 2.0, "b")]) == [0]


def test_a_word_in_a_gap_goes_to_the_nearest_segment() -> None:
    words = [{"start": 0.0, "end": 0.5}, {"start": 5.0, "end": 5.2}, {"start": 9.0, "end": 9.4}]
    segs = [_seg(0.0, 1.0, "a"), _seg(5.8, 9.5, "b")]
    assert assign_speakers(words, segs) == [0, 1, 1]    # 5.1 is 0.7 s from b, 4.1 s from a


def test_speakers_are_numbered_by_first_appearance_among_words() -> None:
    # the diarizer's own labels are arbitrary; the numbering must not depend on them, and a label
    # that owns no word (a false split of a few frames) must not take a number
    words = [{"start": 0.0, "end": 0.5}, {"start": 2.0, "end": 2.5}]
    segs = [_seg(0.0, 1.0, "speaker_3"), _seg(1.9, 3.0, "speaker_0"), _seg(10.0, 10.1, "speaker_2")]
    assert assign_speakers(words, segs) == [0, 1]


def test_no_segments_means_no_speakers() -> None:
    assert assign_speakers([{"start": 0.0, "end": 1.0}], []) == [None]


# --- 2. the speaker boundary in resegment -----------------------------------------------

def _flat(words: list[dict], labels) -> list[W]:
    return [W(w["text"], w["start"], w["end"], w["seg_end"], lab) for w, lab in zip(words, labels)]


def test_an_unpunctuated_turn_change_splits_the_sentence() -> None:
    plain = resegment(_flat(WORDS, [None] * len(WORDS)))
    assert len(plain) == 1, plain                       # the defect: two turns, one sentence
    labels = assign_speakers(WORDS, TWO)
    cut = resegment(_flat(WORDS, labels))
    assert [s["text"] for s in cut] == [ASK, NO], cut
    assert [s["speaker"] for s in cut] == [0, 1]


def test_a_short_reply_is_not_merged_into_the_other_speakers_line() -> None:
    words = _words("This sentence is comfortably long enough to stand alone.", 0.0) + _words("Yes.", 2.9)
    plain = resegment(_flat(words, [None] * len(words)))
    assert len(plain) == 1, plain                       # "Yes." merges into its neighbour
    labels = [0] * (len(words) - 1) + [1]
    cut = resegment(_flat(words, labels))
    assert [s["text"] for s in cut][-1] == "Yes.", cut


def test_a_single_speaker_transcript_carries_no_speaker_field() -> None:
    assert all("speaker" not in s for s in resegment(_flat(WORDS, [None] * len(WORDS))))


# --- 2b. islands -------------------------------------------------------------------------

def _speakers_after_smoothing(text: str, labels: list[int]) -> list[int]:
    flat = _flat(_words(text, 0.0), labels)
    smooth_islands(flat)
    return [w.speaker for w in flat]


def test_a_short_island_inside_an_unfinished_sentence_goes_back() -> None:
    # "...correct all the | time." — the speaker's own word under the listener's "right"
    assert _speakers_after_smoothing("they are correct all the time.", [1, 1, 1, 1, 1, 0]) == [1] * 6


def test_a_chain_of_islands_resolves_to_the_speaker_before_them() -> None:
    # "And then | Mac | minis." measured on z7cNbsr3b5s: two islands, two different labels
    assert _speakers_after_smoothing("And then Mac minis.", [1, 1, 0, 2]) == [1, 1, 1, 1]


def test_a_backchannel_after_a_finished_sentence_keeps_its_speaker() -> None:
    assert _speakers_after_smoothing("It is correct. Right. And so on.",
                                     [1, 1, 1, 0, 1, 1, 1]) == [1, 1, 1, 0, 1, 1, 1]


def test_a_real_interruption_mid_sentence_is_kept() -> None:
    labels = [1, 1, 1] + [0] * (ISLAND_MAX_WORDS + 1)
    assert _speakers_after_smoothing("so the plan was no that is not right", labels) == labels


# --- 3. the stage -----------------------------------------------------------------------

class _FakeDiarizer:
    def __init__(self, segments) -> None:
        self.segments = segments
        self.calls = 0

    def diarize(self, wav):
        self.calls += 1
        return self.segments, {"model": "fake", "n_speakers": len({s["speaker"] for s in self.segments})}


class _FakeSession:
    def __init__(self, diarizer) -> None:
        self._d = diarizer

    def diarizer(self, cfg):
        return self._d


def _ctx(tmp: Path, segments, *, translated: bool = True, words: "list[dict] | None" = None) -> Context:
    words = WORDS if words is None else words
    cfg = Config()
    cfg.work_root = tmp
    work = WorkDir(root=tmp / "vid")
    work.root.mkdir(parents=True, exist_ok=True)
    work.words.write_text(json.dumps(words), encoding="utf-8")
    sf.write(str(work.source_audio), np.zeros(16000 * 7, dtype=np.int16), 16000)
    work.sentences.write_text(json.dumps(resegment(_flat(words, [None] * len(words))), indent=2),
                              encoding="utf-8")
    if translated:
        work.translation.write_text('[{"id": 0, "text_ru": "x"}]', encoding="utf-8")
    ctx = Context(url=URL, cfg=cfg, work=work)
    ctx.session = _FakeSession(_FakeDiarizer(segments))
    return ctx


def test_one_speaker_leaves_the_transcript_and_translation_untouched() -> None:
    with tempfile.TemporaryDirectory() as d:
        ctx = _ctx(Path(d), ONE)
        before = (ctx.work.sentences.read_bytes(), ctx.work.translation.read_bytes())
        DiarizeStage().run(ctx)
        assert (ctx.work.sentences.read_bytes(), ctx.work.translation.read_bytes()) == before
        assert not ctx.work.pre_diarize_translation.exists()
        assert json.loads(ctx.work.diar.read_text(encoding="utf-8"))["speakers"] == 1
        assert DiarizeStage().done(ctx)


def test_two_speakers_recut_the_transcript_and_retire_the_translation() -> None:
    with tempfile.TemporaryDirectory() as d:
        ctx = _ctx(Path(d), TWO)
        old_translation = ctx.work.translation.read_bytes()
        DiarizeStage().run(ctx)
        sents = json.loads(ctx.work.sentences.read_text(encoding="utf-8"))
        assert [s["speaker"] for s in sents] == [0, 1], sents
        assert not ctx.work.translation.exists()
        assert ctx.work.pre_diarize_translation.read_bytes() == old_translation
        assert json.loads(ctx.work.words.read_text(encoding="utf-8")) == WORDS   # never written


def test_speakers_info_sits_above_the_segments() -> None:
    # the route-B translator reads only the head of diar.json to learn each speaker's gender
    with tempfile.TemporaryDirectory() as d:
        ctx = _ctx(Path(d), TWO)
        DiarizeStage().run(ctx)
        lines = ctx.work.diar.read_text(encoding="utf-8").splitlines()
        head = next(i for i, ln in enumerate(lines) if ln.startswith(' "segments"'))
        assert head < 200
        assert "speakers_info" in "\n".join(lines[:head])
        assert all("gender" in s for s in json.loads(ctx.work.diar.read_text(encoding="utf-8"))["speakers_info"])


def test_a_speaker_owning_only_an_island_is_not_counted() -> None:
    # the z7cNbsr3b5s false split: a fourth "speaker" with one word, inside another's sentence
    segs = [_seg(0.0, 3.6, "a"), _seg(1.4, 1.6, "ghost"), _seg(3.9, 6.5, "b")]
    with tempfile.TemporaryDirectory() as d:
        ctx = _ctx(Path(d), segs)
        DiarizeStage().run(ctx)
        assert json.loads(ctx.work.diar.read_text(encoding="utf-8"))["speakers"] == 2
        sents = json.loads(ctx.work.sentences.read_text(encoding="utf-8"))
        assert [s["text"] for s in sents] == [ASK, NO], sents


def test_a_rerun_with_the_same_cut_keeps_the_new_translation() -> None:
    # after the re-cut, route B translates the new sentences; diarizing again (--force) yields the
    # same cut and must not throw that translation away
    with tempfile.TemporaryDirectory() as d:
        ctx = _ctx(Path(d), TWO)
        DiarizeStage().run(ctx)
        ctx.work.translation.write_text('[{"id": 0}, {"id": 1}]', encoding="utf-8")
        DiarizeStage().run(ctx)
        assert ctx.work.translation.read_text(encoding="utf-8") == '[{"id": 0}, {"id": 1}]'


def test_a_repaired_transcript_with_two_speakers_raises_and_stays_not_done() -> None:
    with tempfile.TemporaryDirectory() as d:
        ctx = _ctx(Path(d), TWO)
        ctx.work.pre_repair_sentences.write_text("[]", encoding="utf-8")
        before = ctx.work.sentences.read_bytes()
        try:
            DiarizeStage().run(ctx)
        except RuntimeError as e:
            assert "repair" in str(e)
        else:
            raise AssertionError("a re-cut over a repaired transcript must raise")
        assert ctx.work.sentences.read_bytes() == before
        assert not DiarizeStage().done(ctx)


def test_a_transcript_pass_leaves_a_finished_dub_alone() -> None:
    with tempfile.TemporaryDirectory() as d:
        ctx = _ctx(Path(d), TWO)
        ctx.work.dub_audio.write_bytes(b"dub")
        before = (ctx.work.sentences.read_bytes(), ctx.work.translation.read_bytes())
        stage = DiarizeStage(keep_dub=True)
        stage.run(ctx)
        assert (ctx.work.sentences.read_bytes(), ctx.work.translation.read_bytes()) == before
        assert ctx.work.dub_audio.exists() and not ctx.work.pre_diarize_translation.exists()
        view = json.loads(ctx.work.transcript_view.read_text(encoding="utf-8"))
        assert [(s["speaker"], s["text"]) for s in view] == [(0, ASK), (1, NO)], view
        assert stage.done(ctx)


def test_a_full_run_still_owes_a_kept_dub_its_recut() -> None:
    with tempfile.TemporaryDirectory() as d:
        ctx = _ctx(Path(d), TWO)
        DiarizeStage(keep_dub=True).run(ctx)
        assert not ctx.work.diar.exists() and not DiarizeStage().done(ctx)
        DiarizeStage().run(ctx)
        assert not ctx.work.translation.exists() and not ctx.work.transcript_view.exists()


def test_a_view_without_the_translation_it_spares_is_not_done() -> None:
    # the view stands in for diar.json only to keep a translation alive; once that is gone the
    # transcript pass owes the real re-cut, and a skipped diarize would keep rendering the old view
    with tempfile.TemporaryDirectory() as d:
        ctx = _ctx(Path(d), TWO)
        stage = DiarizeStage(keep_dub=True)
        stage.run(ctx)
        assert stage.done(ctx)
        ctx.work.translation.unlink()
        assert not stage.done(ctx)
        stage.run(ctx)
        assert ctx.work.diar.exists() and not ctx.work.transcript_view.exists()


def test_a_view_does_not_outlive_the_authoritative_diarization() -> None:
    # the speaker count can move on one wav: a later one-speaker verdict leaves no re-cut to clear
    # the view, and a surviving one would keep rendering two speakers over sentences.json
    with tempfile.TemporaryDirectory() as d:
        ctx = _ctx(Path(d), TWO)
        DiarizeStage(keep_dub=True).run(ctx)
        ctx.session._d.segments = ONE
        DiarizeStage().run(ctx)
        assert ctx.work.diar.exists() and not ctx.work.transcript_view.exists()


def test_a_transcript_pass_with_nothing_translated_recuts_as_usual() -> None:
    with tempfile.TemporaryDirectory() as d:
        ctx = _ctx(Path(d), TWO, translated=False)
        DiarizeStage(keep_dub=True).run(ctx)
        sents = json.loads(ctx.work.sentences.read_text(encoding="utf-8"))
        assert [s["speaker"] for s in sents] == [0, 1], sents
        assert ctx.work.diar.exists() and not ctx.work.transcript_view.exists()


def test_a_transcript_pass_over_one_speaker_marks_the_workdir_diarized() -> None:
    with tempfile.TemporaryDirectory() as d:
        ctx = _ctx(Path(d), ONE)
        DiarizeStage(keep_dub=True).run(ctx)
        assert ctx.work.diar.exists() and not ctx.work.transcript_view.exists()


def test_a_transcript_pass_shows_a_repaired_transcript_unlabelled() -> None:
    # words.json predates the repair, so a re-cut would quietly bring the repaired text back wrong
    with tempfile.TemporaryDirectory() as d:
        ctx = _ctx(Path(d), TWO)
        ctx.work.pre_repair_sentences.write_text("[]", encoding="utf-8")
        before = ctx.work.sentences.read_bytes()
        DiarizeStage(keep_dub=True).run(ctx)
        assert ctx.work.sentences.read_bytes() == before
        assert (json.loads(ctx.work.transcript_view.read_text(encoding="utf-8"))
                == json.loads(before))


def test_no_words_skips_the_model() -> None:
    with tempfile.TemporaryDirectory() as d:
        ctx = _ctx(Path(d), TWO, translated=False)
        ctx.work.words.write_text("[]", encoding="utf-8")
        DiarizeStage().run(ctx)
        assert ctx.session._d.calls == 0
        assert json.loads(ctx.work.diar.read_text(encoding="utf-8"))["speakers"] == 0


def test_silence_yields_no_timbre_rather_than_a_voice() -> None:
    with tempfile.TemporaryDirectory() as d:
        ctx = _ctx(Path(d), ONE)
        DiarizeStage().run(ctx)
        info = json.loads(ctx.work.diar.read_text(encoding="utf-8"))["speakers_info"]
        assert info == [{"speaker": 0, "words": len(WORDS), "share": 1.0, "main": True,
                         "f0_hz": None, "delta_f_hz": None, "voiced_frames": 0, "pool": None,
                         "gender": "unknown"}], info


def _cut(words: list[dict], segments) -> list[tuple[int, str]]:
    """(speaker, text) per sentence after the stage re-cut `words` under `segments`."""
    with tempfile.TemporaryDirectory() as d:
        ctx = _ctx(Path(d), segments, translated=False, words=words)
        DiarizeStage().run(ctx)
        return [(s.get("speaker"), s["text"])
                for s in json.loads(ctx.work.sentences.read_text(encoding="utf-8"))]


def test_a_change_one_word_late_moves_back_to_the_phrase_end() -> None:
    # f-D4266zN_U 108/109: "…extremely difficult. I" / "agree with that…"
    words = _words("That is extremely difficult.", 0.0) + _words("I agree with that point.", 1.5)
    segs = [_seg(0.0, 1.7, "a"), _seg(1.7, 3.5, "b")]       # "I" overlaps a more than b
    assert _cut(words, segs) == [(0, "That is extremely difficult."),
                                 (1, "I agree with that point.")]


def test_a_change_one_word_early_moves_on_to_the_pause() -> None:
    # P03bQlczlK0 144/145: "Introducing Mars" / "X. It's a little pitchy…"; "X." reads as an
    # initial, so the phrase end is the pause after it, nearer than "can." two junctions back
    words = (_words("Now you can.", 0.0) + _words("Introducing Mars X.", 1.2)
             + _words("It's a little weird.", 2.35))
    segs = [_seg(0.0, 1.78, "a"), _seg(1.78, 4.0, "b")]     # "X." overlaps b only
    cut = _cut(words, segs)
    assert cut[-1] == (1, "It's a little weird."), cut
    assert {spk for spk, _ in cut[:-1]} == {0}, cut


def test_a_change_with_no_phrase_end_in_reach_stays() -> None:
    words = _words("we went to the shop and then they came back home quickly", 0.0)
    segs = [_seg(0.0, 1.78, "a"), _seg(1.78, 4.0, "b")]     # six words each, no mark, no pause
    assert _cut(words, segs) == [(0, "we went to the shop and"),
                                 (1, "then they came back home quickly")]


def test_a_move_never_erases_a_short_reply() -> None:
    # the change out of "Yes" has its nearest phrase end after "done." — moving there would hand
    # the whole reply back to the first speaker
    words = _words("It is done. Yes so we carry on with the plan.", 0.0)
    segs = [_seg(0.0, 0.88, "a"), _seg(0.88, 1.18, "b"), _seg(1.18, 4.0, "a")]
    assert _cut(words, segs) == [(0, "It is done."), (1, "Yes"),
                                 (0, "so we carry on with the plan.")]


def test_a_move_never_leaves_a_turn_for_smooth_islands_to_erase() -> None:
    # the nearest phrase end of the change into "Mars it is great." is the bare pause after
    # "Mars"; moving there leaves three words after an unfinished one, which smooth_islands
    # would hand back whole
    words = (_words("so we went to Mars", 0.0) + _words("it is great.", 1.8)
             + _words("Then we left the room.", 2.7))
    segs = [_seg(0.0, 1.18, "a"), _seg(1.18, 2.68, "b"), _seg(2.68, 5.0, "a")]
    assert _cut(words, segs) == [(0, "so we went to"), (1, "Mars it is great."),
                                 (0, "Then we left the room.")]
    # the mirror: moving the change out of "so then we left" back onto the pause after "then"
    words = _words("we sat there and so then", 0.0) + _words("we left it rained all day.", 2.1)
    assert _cut(words, segs) == [(0, "we sat there and"), (1, "so then we left"),
                                 (0, "it rained all day.")]


def test_a_move_never_counts_on_the_next_one() -> None:
    # moving onto the pause after "Mars" would leave "it is so" an island; the next change keeps
    # off an island's edge, so nothing would lengthen it back — this change stays, and the next
    # one, out of the four words "Mars it is so", moves on to "great."
    words = (_words("so we went to Mars", 0.0) + _words("it is so really great.", 1.8)
             + _words("Then we left the room.", 3.6))
    segs = [_seg(0.0, 1.18, "a"), _seg(1.18, 2.68, "b"), _seg(2.68, 6.0, "a")]
    assert _cut(words, segs) == [(0, "so we went to"), (1, "Mars it is so really great."),
                                 (0, "Then we left the room.")]


def test_the_edges_of_an_island_stay_for_smooth_islands() -> None:
    # "it. Like" is an island inside "We talked about it. Like we did before"; moving its start
    # onto "it." would leave "Like" after a finished sentence, a fragment smooth_islands keeps
    # in the other voice
    words = (_words("Okay I hear you now.", 0.0)
             + _words("We talked about it. Like we did before", 2.0))
    segs = [_seg(0.0, 1.6, "b"), _seg(1.6, 2.85, "a"), _seg(2.85, 3.48, "b"),
            _seg(3.48, 5.0, "a")]
    assert _cut(words, segs) == [(0, "Okay I hear you now."), (1, "We talked about it."),
                                 (1, "Like we did before")]
    # the way out: moving the end of the island "the way to" on to "town." would make it four
    # words, a turn smooth_islands keeps in the other voice
    words = (_words("Okay I hear you now.", 0.0)
             + _words("We drove along the way to town. Then we swam there.", 2.0))
    segs = [_seg(0.0, 1.6, "b"), _seg(1.6, 2.85, "a"), _seg(2.85, 3.75, "b"),
            _seg(3.75, 6.0, "a")]
    assert _cut(words, segs) == [(0, "Okay I hear you now."),
                                 (1, "We drove along the way to town."),
                                 (1, "Then we swam there.")]


def test_a_long_chain_of_short_replies_keeps_every_reply() -> None:
    # every reply's nearest phrase end is the pause after its first word, where a move would
    # leave three words for smooth_islands to hand back; a chain of hundreds keeps them all
    words, labels, t = [], [], 0.0
    for i in range(800):
        for k, text in enumerate(("so", "we", "went", "there")):
            words.append({"text": text, "start": round(t, 3), "end": round(t + 0.25, 3),
                          "seg_end": False})
            labels.append(i % 2)
            t += 0.6 if k == 0 else 0.3
    flat = _flat(words, labels)
    snap_turns(flat)
    assert [w.speaker for w in flat] == labels


def test_diarize_off_is_done_without_an_artifact() -> None:
    with tempfile.TemporaryDirectory() as d:
        ctx = _ctx(Path(d), TWO)
        ctx.cfg.diarize = False
        assert DiarizeStage().done(ctx)


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print(f"ok  {name}")
    print("all diarize tests passed")
