"""Unit tests for the speaker names the ASR inserts where the speaker changes.

Run: .venv-asr/Scripts/python.exe -X utf8 tests/test_phantom_names.py   (or via pytest)
No GPU, no ASR venv, no media. The Parakeet worker is a fake that hands back word windows cut out
of real words.json files, timestamps as decoded: fixtures/phantom-names/<video id>/words-<start>s.json.

The failure classes this pins:

  * A NAME NOBODY SAID REACHES THE DUB. "Aaron Powell" between two sentences of an interview goes
    into en.srt, the translation and the Russian voice unless it is gone before words.json exists.
  * A NAME SOMEBODY DID SAY IS DELETED. The list holds real people's names, so the only thing that
    tells an insertion from speech is how long the words took.
  * THE REMOVAL IS INVISIBLE. Deleting words with no count beside them makes a transcript nobody
    can audit.
  * THE NAME TAKES A SENTENCE END WITH IT. When the only period between two speakers sits on the
    name, deleting the name alone makes one sentence out of two people's lines. So does handing
    that period to a word it reads as part of: "a." is an initial, "us." an abbreviation.
  * A WHISPER TRANSCRIPT LOSES A NAME SOMEBODY SAID. The limit was read off Parakeet's
    timestamps. Whisper stamps every word of a collapsed alignment 0.02 s, so there a spoken name
    is as short as an inserted one. Only Parakeet's words are filtered: the whisper fallback,
    --transcribe-file on whisper and the windows --repair-asr re-reads keep every word.
"""

from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
import wave
from pathlib import Path
from types import SimpleNamespace

_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_ROOT))

from overdub import repair, transcribefile                       # noqa: E402
from overdub.config import Config                                # noqa: E402
from overdub.pipeline import Context, Session                    # noqa: E402
from overdub.stages import transcribe as tr                      # noqa: E402
from overdub.stages.transcribe import TranscribeStage, W, norm_text  # noqa: E402
from overdub.workdir import WorkDir                              # noqa: E402

_FIXTURES = _ROOT / "fixtures" / "phantom-names"
_NAME_TOKENS = {"aaron", "ross", "powell", "trevor", "burrus", "jr"}
URL = "https://youtu.be/vid00000001"


def _window(video: str, start: int) -> list[dict]:
    return json.loads((_FIXTURES / video / f"words-{start}s.json").read_text(encoding="utf-8"))


def _is_name(text: str) -> bool:
    return norm_text(text) in _NAME_TOKENS


def _without_names(words: list[dict]) -> list[dict]:
    return [w for w in words if not _is_name(w["text"])]


class _FakeWorker:
    def __init__(self, words: list[dict]) -> None:
        self.words = words

    def transcribe(self, wav):
        return self.words, {"holes": [], "hole_words_recovered": 0, "vad_blocks": 1,
                            "vad_speech_sec": 12.0}


class _FakeSession:
    def __init__(self, words: list[dict]) -> None:
        self._worker = _FakeWorker(words)

    def parakeet(self, cfg):
        return self._worker


def _run_stage(words: list[dict]) -> tuple[list[dict], list[dict], dict, str]:
    """The Parakeet stage over canned worker words → (words.json, sentences.json, detail, output)."""
    with tempfile.TemporaryDirectory() as d:
        cfg = Config(asr_engine="parakeet")
        cfg.work_root = Path(d)
        work = WorkDir(root=Path(d) / "vid")
        work.root.mkdir(parents=True)
        ctx = Context(url=URL, cfg=cfg, work=work)
        ctx.session = _FakeSession(words)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            TranscribeStage().run(ctx)
        detail = json.loads((work.root / "timings.json").read_text(encoding="utf-8"))["detail"]
        return (json.loads(work.words.read_text(encoding="utf-8")),
                json.loads(work.sentences.read_text(encoding="utf-8")),
                detail["transcribe"], buf.getvalue())


def _ws(text: str, *, start: float, per_word: float) -> list[W]:
    return [W(tok, round(start + i * per_word, 3), round(start + (i + 1) * per_word, 3), False)
            for i, tok in enumerate(text.split())]


# --- 1. an inserted name never reaches the artifacts ------------------------------------

def test_an_inserted_name_is_in_neither_words_nor_sentences() -> None:
    window = _window("-RXD4bTuFTo", 484)
    assert sum(_is_name(w["text"]) for w in window) == 4, "the fixture lost its two names"
    words, sents, _detail, _out = _run_stage(window)
    assert words == _without_names(window), words
    # every other word survived, in order, and no sentence is left holding a name
    assert " ".join(s["text"] for s in sents) == " ".join(w["text"] for w in words), sents
    assert [s["id"] for s in sents] == list(range(len(sents))), sents
    assert len(sents) == 3, sents


def test_the_jr_tail_leaves_with_the_name() -> None:
    # "Aaron Ross Powell, Jr." and "Trevor Burrus, Jr." — a "Jr." left behind would be a sentence
    # of its own at the speaker change.
    window = _window("48pxVdmkMIE", 1600)
    assert sum(norm_text(w["text"]) == "jr" for w in window) == 2, "the fixture lost its Jr. tails"
    words, sents, detail, _out = _run_stage(window)
    assert words == _without_names(window), words
    assert not any(_is_name(tok) for s in sents for tok in s["text"].split()), sents
    assert [s["id"] for s in sents] == list(range(len(sents))), sents
    assert detail["phantom_names_removed"] == 4, detail        # four names, thirteen words


def test_the_measure_is_the_average_over_the_name_not_its_longest_word() -> None:
    # 1651.28-1651.68 "Aaron Ross Powell": two of the three words take 0.16 s each, the name as a
    # whole 0.133 s per word. A rule on the longest word would keep this insertion.
    window = _window("48pxVdmkMIE", 1644)
    longest = max(w["end"] - w["start"] for w in window if _is_name(w["text"]))
    assert longest > tr.PHANTOM_NAME_MAX_SEC_PER_WORD, longest
    words, _sents, detail, _out = _run_stage(window)
    assert words == _without_names(window), words
    assert detail["phantom_names_removed"] == 2, detail


def _silent_wav(folder: Path) -> Path:
    """One second of the 16 kHz mono wav --transcribe-file reads without an ffmpeg pass."""
    src = folder / "clip.wav"
    with wave.open(str(src), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(b"\x00\x00" * 16000)
    return src


def _transcribe_file(src: Path, cfg: Config, **kw) -> Path:
    """transcribe_file on a pipeline wav, which is never probed: the probe records a call instead
    of running the host's ffprobe, and a recorded call fails the test."""
    probed: list[Path] = []
    dst = transcribefile.transcribe_file(src, cfg, probe=lambda p: probed.append(p), **kw)
    assert probed == [], f"a pipeline wav was probed: {probed}"
    return dst


def test_transcribe_file_drops_the_name_through_the_same_decode_path() -> None:
    window = _window("-RXD4bTuFTo", 484)
    with tempfile.TemporaryDirectory() as d:
        src = _silent_wav(Path(d))
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            dst = _transcribe_file(src, Config(asr_engine="parakeet"),
                                   session=_FakeSession(window))
        doc = dst.read_text(encoding="utf-8")
    assert "breakthroughs." in doc and "conjecture." in doc, doc
    assert "Aaron" not in doc and "Powell" not in doc, doc
    assert "2 phantom speaker name(s) removed" in buf.getvalue(), buf.getvalue()


def test_every_form_seen_in_the_corpus_is_recognised() -> None:
    for form in ("Aaron Powell", "Aaron Powell,", "Aaron Ross Powell", "Aaron Ross Powell,",
                 "Trevor Burrus", "Trevor Burrus.", "Trevor Burrus, Jr.", "Trevor Burrus, Jr.:",
                 "Aaron Ross Powell, Jr.", "Aaron Powell, Jr."):
        flat = (_ws("the math breakthroughs.", start=10.0, per_word=0.3)
                + _ws(form, start=11.0, per_word=0.04)
                + _ws("My view is that", start=11.5, per_word=0.3))
        kept, dropped = tr.drop_phantom_names(flat)
        assert dropped == 1, form
        assert [w.text for w in kept] == "the math breakthroughs. My view is that".split(), form


# --- 2. a name that was said stays --------------------------------------------------------

def test_the_same_name_at_a_spoken_pace_stays() -> None:
    # One window, both sides of the threshold: "Aaron Ross Powell" at 747.88 takes 0.08 s per word
    # and goes, the one at 755.24 takes 0.187 s per word and stays.
    window = _window("9V6tWC4CdFQ", 745)
    words, sents, detail, _out = _run_stage(window)
    names = [w for w in words if _is_name(w["text"])]
    assert [(w["text"], w["start"]) for w in names] == [
        ("Aaron", 755.24), ("Ross", 755.4), ("Powell", 755.48)], names
    assert len(words) == len(window) - 3, (len(words), len(window))
    assert any("Aaron Ross Powell sometimes the unspoken" in s["text"] for s in sents), sents
    assert detail["phantom_names_removed"] == 1, detail


def test_the_threshold_itself_is_on_the_keeping_side() -> None:
    # 0.15 s per word, spelled out: the constant moving is a change this test has to notice.
    # 100.0 → 100.3 is 0.29999999999999716 in floats: a name at exactly the limit must not be
    # decided by that residue.
    at_limit = _ws("Aaron Powell", start=100.0, per_word=0.15)
    kept, dropped = tr.drop_phantom_names(at_limit)
    assert (dropped, len(kept)) == (0, 2), (dropped, kept)
    just_under = [at_limit[0], W("Powell", at_limit[1].start, round(at_limit[1].end - 0.001, 3),
                                 False)]
    kept, dropped = tr.drop_phantom_names(just_under)
    assert (dropped, kept) == (1, []), (dropped, kept)


def test_a_spoken_name_keeps_its_jr() -> None:
    flat = _ws("Trevor Burrus, Jr. said so.", start=5.0, per_word=0.36)
    kept, dropped = tr.drop_phantom_names(flat)
    assert (dropped, kept) == (0, flat), (dropped, kept)


def test_part_of_a_name_is_not_a_name() -> None:
    # The list holds whole names. "Aaron" alone, "Ross Powell", or "Jr." after someone else's
    # name are ordinary words however short the decoder made them.
    for text in ("Aaron said so.", "Ross Powell said so.", "Aaron Ross said so.",
                 "Aaron Burrus said so.", "Martin Luther King Jr. said so."):
        flat = _ws(text, start=5.0, per_word=0.0)
        kept, dropped = tr.drop_phantom_names(flat)
        assert (dropped, kept) == (0, flat), text


# --- 3. the removal is counted ------------------------------------------------------------

def test_the_count_is_stamped_and_printed() -> None:
    _words, _sents, detail, out = _run_stage(_window("-RXD4bTuFTo", 484))
    assert detail["phantom_names_removed"] == 2, detail
    assert "2 phantom speaker name(s) removed" in out, out


def test_a_clean_transcript_stamps_zero_and_prints_nothing_about_names() -> None:
    # Zero is written, not omitted: "checked and clean" has to be tellable from a transcript
    # that predates the check.
    words = [{"text": t, "start": i * 0.4, "end": i * 0.4 + 0.3, "seg_end": False}
             for i, t in enumerate("The first sentence is long enough to stand alone.".split())]
    kept, _sents, detail, out = _run_stage(words)
    assert kept == words, kept
    assert detail["phantom_names_removed"] == 0, detail
    assert "phantom" not in out, out


# --- 4. the sentence end the name carried stays -------------------------------------------

def test_the_sentence_end_on_a_dropped_name_moves_to_the_word_before() -> None:
    # "...focused on that versus the Trevor Burrus. It's so unfortunate...": the first speaker is
    # cut off mid-phrase, and the only period between the two speakers sits on the name.
    window = _window("PrSf7IOYu-I", 2933)
    words, sents, detail, _out = _run_stage(window)
    assert detail["phantom_names_removed"] == 1, detail
    before = next(w for w in words if w["start"] == 2936.52)
    assert (before["text"], before["seg_end"]) == ("the.", True), before
    assert [s["text"].split()[0] for s in sents] == ["then", "It's"], sents
    assert sents[0]["text"].endswith("versus the."), sents


def test_a_name_with_no_sentence_end_of_its_own_hands_nothing_over() -> None:
    # A comma is not a sentence end, and the period of "Jr." belongs to the abbreviation.
    for name in ("Trevor Burrus", "Trevor Burrus,", "Trevor Burrus, Jr.", "Trevor Burrus, Jr.:"):
        before = _ws("disagree with the", start=10.0, per_word=0.3)
        after = _ws("no, no.", start=11.5, per_word=0.3)
        kept, dropped = tr.drop_phantom_names(before + _ws(name, start=11.0, per_word=0.02) + after)
        assert (dropped, kept) == (1, before + after), name


def test_a_segment_end_moves_too_and_a_word_keeps_the_mark_it_has() -> None:
    flat = (_ws("How does it work?", start=10.0, per_word=0.3)
            + [W("Trevor", 11.3, 11.32, False), W("Burrus.", 11.32, 11.32, True)]
            + _ws("Yeah.", start=11.5, per_word=0.3))
    kept, _dropped = tr.drop_phantom_names(flat)
    assert [(w.text, w.seg_end) for w in kept] == [
        ("How", False), ("does", False), ("it", False), ("work?", True), ("Yeah.", False)], kept


def test_the_handed_over_end_cuts_after_a_word_a_period_would_not_end() -> None:
    # "...we focused on a" / "Trevor Burrus." / "It's so unfortunate.": "a." reads as an initial
    # and "us." as an abbreviation, so a period handed to either would end nothing and the two
    # speakers' lines would be one sentence.
    for word in ("a", "I", "us", "no", "vs", "am"):
        said = f"then we focused on {word}".split()
        window = ([{"text": t, "start": 10.0 + i * 0.3, "end": 10.3 + i * 0.3, "seg_end": False}
                   for i, t in enumerate(said)]
                  + [{"text": "Trevor", "start": 11.6, "end": 11.68, "seg_end": True},
                     {"text": "Burrus.", "start": 11.68, "end": 11.68, "seg_end": True}]
                  + [{"text": t, "start": 11.84 + i * 0.3, "end": 12.14 + i * 0.3, "seg_end": False}
                     for i, t in enumerate("It's so unfortunate that it went this way.".split())])
        words, sents, detail, _out = _run_stage(window)
        assert detail["phantom_names_removed"] == 1, word
        assert [s["text"].split()[0] for s in sents] == ["then", "It's"], (word, sents)
        assert sents[0]["text"] == f"then we focused on {word}...", (word, sents)
        # diarize and a later re-cut build their sentences from words.json alone
        recut = tr.resegment([W(**w) for w in words])
        assert [s["text"] for s in recut] == [s["text"] for s in sents], (word, recut)


# --- 5. only Parakeet's words are filtered ------------------------------------------------

def _whisper_model(window: list[dict]) -> SimpleNamespace:
    segment = SimpleNamespace(words=[SimpleNamespace(word=w["text"], start=w["start"], end=w["end"])
                                     for w in window])
    return SimpleNamespace(transcribe=lambda *a, **kw: ([segment], None))


def _stage_pass(work: WorkDir, engine: str, window: list[dict]) -> tuple[dict, str]:
    """One transcribe pass over `work` on `engine` → (detail.transcribe of timings.json, output)."""
    cfg = Config(asr_engine=engine)
    cfg.work_root = work.root.parent
    cfg.transcribe_floor_run_max = 0.0              # the alignment guard is not under test
    ctx = Context(url=URL, cfg=cfg, work=work)
    if engine == "parakeet":
        ctx.session = _FakeSession(window)
    else:
        model = _whisper_model(window)
        ctx.session.whisper = lambda c, m, *, role: model      # type: ignore[method-assign]
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
        TranscribeStage().run(ctx)
    detail = json.loads((work.root / "timings.json").read_text(encoding="utf-8"))["detail"]
    return detail["transcribe"], buf.getvalue()


def test_the_whisper_fallback_keeps_the_name() -> None:
    window = _window("-RXD4bTuFTo", 484)
    with tempfile.TemporaryDirectory() as d:
        work = WorkDir(root=Path(d) / "vid")
        work.root.mkdir(parents=True)
        detail, out = _stage_pass(work, "whisper", window)
        words = json.loads(work.words.read_text(encoding="utf-8"))
        sents = json.loads(work.sentences.read_text(encoding="utf-8"))
    assert [w["text"] for w in words] == [w["text"] for w in window], words
    assert sum("Aaron Powell" in s["text"] for s in sents) == 2, sents
    # null, not a count: a zero here would say the transcript was checked for names
    assert detail["phantom_names_removed"] is None, detail
    assert "phantom" not in out, out


def test_a_whisper_pass_does_not_keep_the_count_of_an_earlier_parakeet_pass() -> None:
    # timings.json is updated key by key. A count Parakeet left would stand beside a whisper
    # transcript that has every name in it, saying two were removed.
    window = _window("-RXD4bTuFTo", 484)
    with tempfile.TemporaryDirectory() as d:
        work = WorkDir(root=Path(d) / "vid")
        work.root.mkdir(parents=True)
        detail, _out = _stage_pass(work, "parakeet", window)
        assert detail["phantom_names_removed"] == 2, detail
        detail, _out = _stage_pass(work, "whisper", window)
        sents = json.loads(work.sentences.read_text(encoding="utf-8"))
    assert sum("Aaron Powell" in s["text"] for s in sents) == 2, sents
    assert detail["phantom_names_removed"] is None, detail


def test_transcribe_file_on_whisper_keeps_the_name() -> None:
    window = _window("-RXD4bTuFTo", 484)
    model = _whisper_model(window)
    session = Session()
    session.whisper = lambda c, m, *, role: model              # type: ignore[method-assign]
    with tempfile.TemporaryDirectory() as d:
        src = _silent_wav(Path(d))
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            dst = _transcribe_file(src, Config(asr_engine="whisper"), session=session)
        doc = dst.read_text(encoding="utf-8")
    assert doc.count("Aaron Powell") == 2, doc
    assert "phantom" not in buf.getvalue(), buf.getvalue()


def test_a_repair_window_keeps_the_name_whisper_read() -> None:
    # --repair-asr is a whisper-only mode: what its window reads is whisper's words.
    sents = [{"id": i, "text": f"Sentence number {i} of the transcript.", "start": i * 4.0,
              "end": i * 4.0 + 4.0} for i in range(4)]
    w = repair.Window(lo=1, hi=2, seeds=[1], reasons=["explicit"], t0=4.0, t1=12.0)
    reading = (_ws("One line is read here.", start=0.5, per_word=0.3)
               + _ws("Aaron Powell", start=2.5, per_word=0.02)
               + _ws("And another one follows it.", start=3.0, per_word=0.3))
    r = repair.repair_window(sents, w, window_asr=lambda t0, t1, cond: list(reading))
    assert r.accepted, r.reason
    assert " ".join(r.new_texts) == " ".join(x.text for x in reading), r.new_texts


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print(f"ok  {name}")
    print("all phantom-name tests passed")
