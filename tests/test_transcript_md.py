"""Unit tests for overdub.transcript_md: sentences → paragraphs with speakers.

Run: .venv-asr/Scripts/python.exe -X utf8 tests/test_transcript_md.py   (or via pytest)
No GPU, no media, no network.

The failure classes this pins:

  * TWO PEOPLE GLUED INTO ONE PARAGRAPH. A speaker change must break even with no pause at all.
  * A SINGLE-SPEAKER TRANSCRIPT GROWS LABELS. One voice reads as prose, not as a dialogue.
  * ROUTE E CHANGES SHAPE. Records without `speaker` must paragraph exactly as before.
  * A NO-SPEECH VIDEO PRODUCES AN EMPTY DOCUMENT.
"""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_ROOT))

from overdub import cli                                       # noqa: E402
from overdub.transcript_md import paragraphs, render_transcript   # noqa: E402
from overdub.workdir import WorkDir                           # noqa: E402


def _s(i: int, start: float, end: float, text: str, speaker=None) -> dict:
    rec = {"id": i, "start": start, "end": end, "text": text}
    if speaker is not None:
        rec["speaker"] = speaker
    return rec


def test_a_speaker_change_breaks_without_any_pause() -> None:
    paras = paragraphs([_s(0, 0.0, 1.0, "Hello.", 0), _s(1, 1.0, 2.0, "Hi there.", 1)])
    assert [(p["speaker"], p["text"]) for p in paras] == [(0, "Hello."), (1, "Hi there.")]


def test_the_same_speaker_without_a_pause_stays_one_paragraph() -> None:
    paras = paragraphs([_s(0, 0.0, 1.0, "One.", 2), _s(1, 1.1, 2.0, "Two.", 2)])
    assert len(paras) == 1 and paras[0]["text"] == "One. Two." and paras[0]["speaker"] == 2


def test_records_without_a_speaker_keep_the_route_e_shape() -> None:
    paras = paragraphs([_s(0, 0.0, 1.0, "A."), _s(1, 5.0, 6.0, "B.")])
    assert paras == [{"start": 0.0, "text": "A."}, {"start": 5.0, "text": "B."}]


def test_speaker_zero_is_a_speaker_not_a_missing_one() -> None:
    paras = paragraphs([_s(0, 0.0, 1.0, "A.", 0)])
    assert paras[0]["speaker"] == 0


def test_labels_appear_only_when_several_people_talk() -> None:
    two = render_transcript([_s(0, 0.0, 1.0, "Hello.", 0), _s(1, 1.0, 2.0, "Hi.", 1)],
                            title="T", duration=125.0)
    assert "**Speaker 0** [0:00]" in two and "**Speaker 1** [0:01]" in two
    assert "Duration: 2:05 · 2 speakers" in two
    one = render_transcript([_s(0, 0.0, 1.0, "Hello.", 0), _s(1, 9.0, 10.0, "Again.", 0)],
                            title="T", duration=None)
    assert "Speaker" not in one and "speakers" not in one


def test_the_header_counts_participants_not_inserts() -> None:
    # shares are of WORDS: the insert below is one sentence of three, and 2 words of 102
    host = _s(0, 0.0, 20.0, " ".join(["word"] * 50), 0)
    guest = _s(1, 20.0, 40.0, " ".join(["word"] * 50), 1)
    clip = _s(2, 40.0, 41.0, "Breaking news.", 2)
    md = render_transcript([host, guest, clip], title="T", duration=125.0)
    assert "Duration: 2:05 · 2 speakers" in md, md
    assert "**Speaker 2** [0:40]" in md                   # the insert keeps its label in the body

    third = _s(2, 40.0, 45.0, "I am here as well.", 2)    # 5 words of 105: a participant
    assert "· 3 speakers" in render_transcript([host, guest, third], title="T", duration=125.0)

    monologue = _s(0, 0.0, 40.0, " ".join(["word"] * 100), 0)
    solo = render_transcript([monologue, clip], title="T", duration=125.0)
    assert "speakers" not in solo and "**Speaker 2**" in solo


def test_a_long_monologue_gets_periodic_timecodes() -> None:
    sents = [_s(i, i * 100.0, i * 100.0 + 50.0, f"Line {i}.", 0) for i in range(4)]
    md = render_transcript(sents, title="T", duration=None)
    assert "**[0:00]**" in md and "**[3:20]**" in md and "**[1:40]**" not in md


def test_no_speech_says_so() -> None:
    assert "_No speech detected._" in render_transcript([], title="T", duration=60.0)


def test_description_sits_between_the_header_and_the_body() -> None:
    md = render_transcript([_s(0, 0.0, 1.0, "Hello.", 0)], title="T", duration=None,
                           info={"description": "0:00 Intro\r\n12:30 Q&A\r\nGuest: Jane\n"})
    assert "## Description\n\n0:00 Intro\n12:30 Q&A\nGuest: Jane\n\n## Transcript\n" in md
    assert md.index("## Description") < md.index("Hello.")
    for blank in (None, {}, {"description": ""}, {"description": "  \n"}, {"description": 5}):
        assert "## Description" not in render_transcript([_s(0, 0.0, 1.0, "Hi.", 0)], title="T",
                                                         duration=None, info=blank)


def test_the_facts_line_prints_only_what_is_there() -> None:
    full = {"channel": "Lex Fridman", "channel_follower_count": 5_070_000,
            "upload_date": "20250203", "view_count": 2_120_661, "like_count": 28_478}
    md = render_transcript([_s(0, 0.0, 1.0, "Hi.", 0)], title="T", duration=None, info=full)
    assert "Lex Fridman (5.1M subscribers) · 2025-02-03 · 2.1M views · 28.5K likes" in md
    part = render_transcript([_s(0, 0.0, 1.0, "Hi.", 0)], title="T", duration=None,
                             info={"channel": "C", "view_count": 999, "like_count": None,
                                   "upload_date": "bad"})
    assert "C · 999 views" in part and "None" not in part and "likes" not in part


def test_the_uploader_stands_in_for_a_missing_channel() -> None:
    # Vimeo and podcast hosts name an uploader and no channel. The follower count belongs to a
    # channel, so beside an uploader it is left out even when the sidecar carries one.
    def facts(info: dict) -> str:
        return render_transcript([_s(0, 0.0, 1.0, "Hi.", 0)], title="T", duration=None, info=info)

    md = facts({"uploader": "Vimeo", "channel_follower_count": 1_000, "upload_date": "20131008"})
    assert "Vimeo · 2013-10-08" in md and "subscribers" not in md
    assert "Vimeo · 2013-10-08" in facts({"channel": "", "uploader": "Vimeo",
                                           "upload_date": "20131008"})
    full = {"channel": "Lex Fridman", "uploader": "lexfridman", "channel_follower_count": 5_070_000}
    md = facts(full)
    assert "Lex Fridman (5.1M subscribers)" in md and "lexfridman" not in md


def test_chapters_become_headings_and_repeat_the_speaker() -> None:
    sents = [_s(0, 0.0, 5.0, "Intro.", 0), _s(1, 70.0, 75.0, "Topic.", 0),
             _s(2, 75.0, 80.0, "Reply.", 1)]
    info = {"chapters": [{"start_time": 0, "title": "Intro"},
                         {"start_time": 60, "title": "Main"},
                         {"start_time": 600, "title": "Never reached"},
                         {"start_time": "x", "title": "Broken"}, {"title": "No time"}]}
    md = render_transcript(sents, title="T", duration=None, info=info)
    assert "### Intro [0:00]" in md and "### Main [1:00]" in md
    assert "Never reached" not in md and "Broken" not in md
    assert md.index("### Main") < md.index("**Speaker 0** [1:10]") < md.index("Topic.")
    assert md.count("**Speaker 0**") == 2                 # again after the heading


def test_a_monologue_chapter_heading_replaces_the_timecode() -> None:
    md = render_transcript([_s(0, 0.0, 1.0, "A.", 0), _s(1, 30.0, 31.0, "B.", 0)], title="T",
                           duration=None, info={"chapters": [{"start_time": 20, "title": "Two"}]})
    assert "### Two [0:20]" in md and "**[0:30]**" not in md


def test_finalize_writes_the_document_and_never_raises() -> None:
    with tempfile.TemporaryDirectory() as d:
        work = WorkDir(Path(d) / "abc12345678")
        work.root.mkdir()
        ctx = type("C", (), {"work": work})()
        assert "no readable sentences.json" in cli._finalize_transcript(ctx)
        assert not work.transcript_md.exists()
        work.sentences.write_text(
            '[{"id": 0, "text": "Hi.", "start": 0.0, "end": 1.0, "speaker": 0},'
            ' {"id": 1, "text": "Yo.", "start": 1.0, "end": 2.0, "speaker": 1}]',
            encoding="utf-8")
        assert cli._finalize_transcript(ctx).startswith("transcribed")
        assert "Speaker 1" in work.transcript_md.read_text(encoding="utf-8")
        assert "## Description" not in work.transcript_md.read_text(encoding="utf-8")
        work.info_json.write_text('{"title": "T", "description": "Guest: Jane"}', encoding="utf-8")
        cli._finalize_transcript(ctx)
        assert "Guest: Jane" in work.transcript_md.read_text(encoding="utf-8")


def test_finalize_renders_the_view_of_a_finished_dub() -> None:
    with tempfile.TemporaryDirectory() as d:
        work = WorkDir(Path(d) / "abc12345678")
        work.root.mkdir()
        ctx = type("C", (), {"work": work})()
        work.sentences.write_text('[{"id": 0, "text": "Hi. Yo.", "start": 0.0, "end": 2.0}]',
                                  encoding="utf-8")
        work.transcript_view.write_text(
            '[{"id": 0, "text": "Hi.", "start": 0.0, "end": 1.0, "speaker": 0},'
            ' {"id": 1, "text": "Yo.", "start": 1.0, "end": 2.0, "speaker": 1}]',
            encoding="utf-8")
        cli._finalize_transcript(ctx)
        assert "**Speaker 1**" in work.transcript_md.read_text(encoding="utf-8")


def test_finalize_reads_the_sidecar_under_its_single_format_name() -> None:
    # 24 workdirs of 956 carry only this name (2026-10-31); without it they lose the upload date
    with tempfile.TemporaryDirectory() as d:
        work = WorkDir(Path(d) / "abc12345678")
        work.root.mkdir()
        ctx = type("C", (), {"work": work})()
        work.sentences.write_text('[{"id": 0, "text": "Hi.", "start": 0.0, "end": 1.0}]',
                                  encoding="utf-8")
        (work.root / "source.mkv.info.json").write_text(
            '{"title": "T", "channel": "C", "upload_date": "20240520"}', encoding="utf-8")
        cli._finalize_transcript(ctx)
        md = work.transcript_md.read_text(encoding="utf-8")
        assert md.startswith("# T\n") and "C · 2024-05-20" in md


def test_the_header_carries_comments_and_the_link() -> None:
    md = render_transcript([_s(0, 0.0, 1.0, "Hi.", 0)], title="T", duration=None,
                           info={"channel": "C", "comment_count": 110,
                                 "webpage_url": "https://www.youtube.com/watch?v=abc12345678"})
    assert "C · 110 comments\n\nhttps://www.youtube.com/watch?v=abc12345678\n" in md
    for blank in ({}, {"webpage_url": 5}):
        assert "http" not in render_transcript([_s(0, 0.0, 1.0, "Hi.", 0)], title="T",
                                               duration=None, info=blank)


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print(f"ok  {name}")
    print("all transcript_md tests passed")
