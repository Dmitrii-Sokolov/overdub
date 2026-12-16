"""Unit tests for the echo check of scripts/build_translation.py.

Run: .venv-asr/Scripts/python.exe -X utf8 tests/test_build_echo.py   (or via pytest)
Filesystem only.

On 2026-10-28 two shipped dubs carried other videos' lines at the same ids: their translators had
split the draft into batch files in the scratchpad every agent of the wave shares, and merged
batch files another agent had written over theirs under the same names. Every record had a
well-formed id, so no structural check could see it. Each draft record now carries `en`, the first
words of the English it translates, and the build compares it with sentences.json at that id.
Every mismatch warns; 7 of them within 10 lines in a row -- a foreign batch, a shift -- or 20% of
the video -- foreign lines mixed in -- refuse, naming every mismatched id, and
--allow-echo-mismatch builds anyway. The real line is in
fixtures/cross-video-contamination/id5.json.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import tempfile
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_ROOT))
sys.path.insert(0, str(_ROOT / "scripts"))

import build_translation  # noqa: E402
from overdub.workdir import WorkDir  # noqa: E402

_BASE = 1_700_000_000.0
_FIXTURE = json.loads((_ROOT / "fixtures" / "cross-video-contamination" / "id5.json")
                      .read_text(encoding="utf-8"))


def _stamp(path: Path, at: float, text: str = "") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    os.utime(path, (_BASE + at, _BASE + at))
    return path


def _tree(tmp: Path) -> list[str]:
    return sorted(str(p.relative_to(tmp)) for p in tmp.rglob("*"))


def _head(en: str) -> str:
    """What a translator echoes: the first three words, as they stand."""
    return " ".join(en.split()[:3])


def _video(tmp: Path, english: list[str], records: list[dict]) -> WorkDir:
    """A per-video workdir whose agent has finished: sentences of `english`, the draft `records`
    (ids added in order) at t=100, translate.done at t=160 and translate.pending."""
    tmp.mkdir(parents=True, exist_ok=True)
    work = WorkDir(root=tmp)
    work.sentences.write_text(
        json.dumps([{"id": i, "text": en, "start": i * 2.0, "end": i * 2.0 + 1.5}
                    for i, en in enumerate(english)]), encoding="utf-8")
    _stamp(tmp / "translation.draft.json", 100,
           json.dumps([{"id": i, **r} for i, r in enumerate(records)], ensure_ascii=False))
    _stamp(work.translate_done, 160)
    _stamp(work.translate_pending, 50)
    return work


def _main(workdir: Path, *argv: str) -> tuple[str | None, str]:
    """Run main() on `workdir`. Returns (the refusal message or None if it built, stdout)."""
    out = io.StringIO()
    try:
        with contextlib.redirect_stdout(out):
            build_translation.main([str(workdir), "--config", str(workdir / "absent.toml"), *argv])
    except SystemExit as e:
        assert isinstance(e.code, str) and e.code, "a refusal exits non-zero WITH its reason"
        return e.code, out.getvalue()
    return None, out.getvalue()


# Twenty English lines of one video and a Russian line of about the same length for each, so the
# length_short share never fires and only the echo can tell a line's owner.
# Every line opens with words of its own, so a neighbour's echo or the other video's is no match.
_EN = [f"Wo{i}a wo{i}b wo{i}c talks about cooling the workstation for quite a while."
       for i in range(20)]
_RU = [f"Предложение номер {i} из ролика про сборку говорит кое-что об охлаждении."
       for i in range(20)]
_OTHER_EN = [f"Re{i}a re{i}b re{i}c adds a pinch of salt and stirs it well once again."
             for i in range(20)]


def _own(i: int) -> dict:
    return {"text_ru": _RU[i], "en": _head(_EN[i]), "src": "ok"}


def _foreign(i: int) -> dict:
    """A line another video's translator wrote for ITS id i: the echo is that video's English."""
    return {"text_ru": _RU[i], "en": _head(_OTHER_EN[i]), "src": "ok"}


def _refused_for_echo(why: str | None) -> bool:
    return why is not None and "'en'" in why


# --- the 2026-10-28 line ------------------------------------------------------------------------


def test_the_line_of_2026_10_28_is_refused_in_both_videos_it_reached() -> None:
    # The victim's English at every id, the source video's Russian and echo at every id: the draft
    # is the source video's, filed under the victim. Both victims of the fixture.
    src = _FIXTURE["source"]
    for name, victim in _FIXTURE["victims"].items():
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            n = 10
            work = _video(tmp, [victim["en"]] * n,
                          [{"text_ru": src["text_ru"], "en": _head(src["en"]), "src": "ok"}] * n)
            before = _tree(tmp)
            why, _ = _main(tmp)
            assert _refused_for_echo(why), (name, why)
            assert f"{n}/{n} lines" in why and "ids 0-9" in why, why
            # drain.py reports the LAST line of a failed build: the reason has to be that line
            assert len(why.strip().splitlines()) == 1
            assert not work.translation.exists() and work.translate_pending.exists()
            assert _tree(tmp) == before


def test_the_same_line_builds_under_its_own_english() -> None:
    src = _FIXTURE["source"]
    with tempfile.TemporaryDirectory() as d:
        work = _video(Path(d), [src["en"]] * 4,
                      [{"text_ru": src["text_ru"], "en": _head(src["en"]), "src": "ok"}] * 4)
        why, out = _main(Path(d))
        assert why is None, why
        assert work.translation.exists() and not work.translate_pending.exists()
        assert "'en'" not in out, out


# --- the rule -----------------------------------------------------------------------------------


def test_a_draft_of_another_video_whose_lengths_fit_is_refused() -> None:
    # Nothing but the echo tells these lines apart from the video's own: same ids, same lengths.
    with tempfile.TemporaryDirectory() as d:
        work = _video(Path(d), _EN, [_foreign(i) for i in range(20)])
        why, _ = _main(Path(d))
        assert _refused_for_echo(why), why
        assert "20/20" in why
        assert not work.translation.exists()


def test_one_foreign_batch_inside_an_own_draft_is_refused_and_its_ids_named() -> None:
    recs = [_own(i) for i in range(20)]
    for i in range(5, 12):                                # seven in a row: the bar exactly
        recs[i] = _foreign(i)
    with tempfile.TemporaryDirectory() as d:
        work = _video(Path(d), _EN, recs)
        why, out = _main(Path(d))
        assert _refused_for_echo(why), why
        assert "7/20 lines" in why and "7+ of 10 lines in a row" in why, why
        assert "ids 5-11 --" in why, why
        assert not work.translation.exists() and work.translate_pending.exists()


def test_the_refusal_names_every_foreign_stretch_not_only_the_first() -> None:
    # Two foreign batches: a chunked video re-runs every chunk the message names, so both must be.
    en = [f"Wo{i}a wo{i}b wo{i}c talks about cooling the workstation for a while." for i in range(60)]
    other = [f"Re{i}a re{i}b re{i}c adds a pinch of salt and stirs it once again." for i in range(60)]
    recs = [{"text_ru": _RU[i % 20], "en": _head((other if 3 <= i <= 12 or 40 <= i <= 49
                                                   else en)[i]), "src": "ok"} for i in range(60)]
    with tempfile.TemporaryDirectory() as d:
        _video(Path(d), en, recs)
        why, _ = _main(Path(d))
        assert _refused_for_echo(why), why
        assert "ids 3-12, 40-49 --" in why, why


def test_foreign_lines_mixed_in_among_the_video_s_own_are_refused_on_their_share() -> None:
    # Every other line foreign: no ten lines in a row hold seven, but half the video is not its own.
    recs = [_foreign(i) if i % 2 else _own(i) for i in range(20)]
    with tempfile.TemporaryDirectory() as d:
        work = _video(Path(d), _EN, recs)
        why, _ = _main(Path(d))
        assert _refused_for_echo(why), why
        assert "50% of the 20 lines checked" in why and "ids 1, 3, 5" in why, why
        assert not work.translation.exists()


def test_a_common_opening_pair_does_not_make_another_sentence_s_echo_match() -> None:
    # "So the" opens both: only the echo's third word tells the two sentences apart.
    en = [f"So the w{i}x part cools the workstation down for quite a while." for i in range(20)]
    recs = [{"text_ru": _RU[i], "en": f"So the r{i}y", "src": "ok"} for i in range(20)]
    with tempfile.TemporaryDirectory() as d:
        _video(Path(d), en, recs)
        why, _ = _main(Path(d))
        assert _refused_for_echo(why), why


def test_a_long_echo_of_another_video_does_not_match_on_its_common_words() -> None:
    # A translator who echoes the whole English of another video's line: "i", "think", "the" occur
    # in order at the start of almost any English, so three words in order cannot be the bar for
    # fourteen.
    en = [f"I think the cooling of the w{i} build is what matters most here." for i in range(20)]
    recs = [{"text_ru": _RU[i],
             "en": f"I really think that the salt goes into the r{i} soup before it boils",
             "src": "ok"} for i in range(20)]
    with tempfile.TemporaryDirectory() as d:
        work = _video(Path(d), en, recs)
        why, _ = _main(Path(d))
        assert _refused_for_echo(why), why
        assert "20/20" in why, why
        assert not work.translation.exists()


def test_a_short_or_a_long_echo_of_the_line_s_own_english_matches() -> None:
    en = "Um, I think the cooling of the build is, uh, what matters most here."
    for echo in ("I think the", "Um, I think", "I think the cooling of the build is what matters most",
                 en):
        with tempfile.TemporaryDirectory() as d:
            _video(Path(d), [en] * 4, [{"text_ru": "Я думаю, важнее всего здесь охлаждение.",
                                        "en": echo, "src": "ok"}] * 4)
            why, out = _main(Path(d))
            assert why is None and "'en'" not in out, (echo, why, out)


def test_an_honest_draft_with_scattered_miscopies_builds_with_a_warning() -> None:
    # 7 of 700 lines miscopied, one every hundred: the count a fixed bar would refuse forever.
    en = [f"Line {i} of a long talk about the build and its cooling." for i in range(700)]
    recs = [{"text_ru": f"Строка {i} длинного доклада о сборке и её охлаждении.",
             "en": _head(en[i]), "src": "ok"} for i in range(700)]
    for i in range(50, 700, 100):
        recs[i]["en"] = "Something else entirely"
    with tempfile.TemporaryDirectory() as d:
        work = _video(Path(d), en, recs)
        why, out = _main(Path(d))
        assert why is None, why
        assert work.translation.exists() and not work.translate_pending.exists()
        warn = next(ln for ln in out.splitlines() if "'en'" in ln)
        assert warn.startswith("[warn] 7/700") and "ids 50, 150, 250" in warn, warn


def test_one_or_two_miscopied_echoes_never_refuse_on_their_own() -> None:
    # A two-sentence video, and a draft where only two records carry `en`: both miss and warn.
    for english, recs in ((_EN[:2], [_foreign(0), _foreign(1)]),
                          (_EN, [_foreign(0), _foreign(1)]
                           + [{k: v for k, v in _own(i).items() if k != "en"} for i in range(2, 20)])):
        with tempfile.TemporaryDirectory() as d:
            work = _video(Path(d), english, recs)
            why, out = _main(Path(d))
            assert why is None and work.translation.exists(), why
            assert "[warn] 2/" in out, out
    with tempfile.TemporaryDirectory() as d:              # three of three is a run
        work = _video(Path(d), _EN[:3], [_foreign(i) for i in range(3)])
        why, _ = _main(Path(d))
        assert _refused_for_echo(why) and not work.translation.exists(), why
        assert "3+ of 3 lines in a row" in why, why       # the bar it was held to, not 7 of 10


def test_an_honest_echo_that_drops_a_filler_or_spells_out_slang_matches() -> None:
    en = "Um, so I'm gonna show you the drivers today."
    for echo in ("I am going", "so I'm gonna", "Um so I'm", "I'm going to"):
        with tempfile.TemporaryDirectory() as d:
            _video(Path(d), [en] * 4, [{"text_ru": "Сегодня я покажу вам драйверы.",
                                        "en": echo, "src": "ok"}] * 4)
            why, out = _main(Path(d))
            assert why is None and "'en'" not in out, (echo, why, out)


def test_allow_echo_mismatch_builds_with_a_warning_and_bypasses_nothing_else() -> None:
    with tempfile.TemporaryDirectory() as d:
        work = _video(Path(d), _EN, [_foreign(i) for i in range(20)])
        why, out = _main(Path(d), "--allow-echo-mismatch")
        assert why is None, why
        assert work.translation.exists() and not work.translate_pending.exists()
        assert "[warn] echo check bypassed" in out
    with tempfile.TemporaryDirectory() as d:              # length_short still refuses
        work = _video(Path(d), _EN, [{**_foreign(i), "text_ru": "Коротко."} for i in range(20)])
        why, _ = _main(Path(d), "--allow-echo-mismatch")
        assert why is not None and "length_short" in why, why
        assert not work.translation.exists()


def test_a_draft_shifted_off_its_ids_is_refused() -> None:
    # Each line is the translation of the NEXT sentence: the video's own words, one id late.
    recs = [{"text_ru": _RU[i], "en": _head(_EN[(i + 1) % 20]), "src": "ok"} for i in range(20)]
    with tempfile.TemporaryDirectory() as d:
        _video(Path(d), _EN, recs)
        why, _ = _main(Path(d))
        assert _refused_for_echo(why), why


def test_a_stray_miscopied_echo_warns_and_builds() -> None:
    recs = [_own(i) for i in range(20)]
    recs[4] = _foreign(4)
    recs[9] = _foreign(9)
    with tempfile.TemporaryDirectory() as d:
        work = _video(Path(d), _EN, recs)
        why, out = _main(Path(d))
        assert why is None, why
        assert work.translation.exists()
        warn = next(ln for ln in out.splitlines() if "'en'" in ln)
        assert warn.startswith("[warn]") and "ids 4, 9 --" in warn, warn


def test_the_echo_is_compared_by_words_not_by_bytes() -> None:
    en = ["  Well, I'm GOING to start   with the drivers today."]
    for echo in ("well im going", "Well, I'm going to start", "WELL — I'M GOING"):
        with tempfile.TemporaryDirectory() as d:
            _video(Path(d), en * 4, [{"text_ru": "Ну, я начну сегодня с драйверов.",
                                      "en": echo, "src": "ok"}] * 4)
            why, out = _main(Path(d))
            assert why is None and "'en'" not in out, (echo, why, out)
    with tempfile.TemporaryDirectory() as d:              # a shortening typed with no apostrophe
        _video(Path(d), ["I'm here."] * 4, [{"text_ru": "Я здесь.", "en": "Im here", "src": "ok"}] * 4)
        why, out = _main(Path(d))
        assert why is None and "'en'" not in out, (why, out)


def test_three_words_that_hold_a_bare_symbol_still_match() -> None:
    # Copied as they stand, "With 10 %" is two words once the symbol is dropped.
    for en, echo in (("With 10 % off charms this weekend.", "With 10 %"),
                     ("Jeff - это не конкурент.", "Jeff - это")):
        with tempfile.TemporaryDirectory() as d:
            _video(Path(d), [en] * 4, [{"text_ru": "Скидка десять процентов на подвески.",
                                        "en": echo, "src": "ok"}] * 4)
            why, out = _main(Path(d))
            assert why is None and "'en'" not in out, (echo, why, out)


def test_one_word_of_a_longer_sentence_is_not_an_echo() -> None:
    with tempfile.TemporaryDirectory() as d:
        _video(Path(d), _EN, [{"text_ru": _RU[i], "en": "Sentence", "src": "ok"}
                              for i in range(20)])
        why, _ = _main(Path(d))
        assert _refused_for_echo(why), why


def test_a_sentence_shorter_than_three_words_is_echoed_whole() -> None:
    with tempfile.TemporaryDirectory() as d:
        _video(Path(d), ["Yeah."] * 4, [{"text_ru": "Ага.", "en": "Yeah.", "src": "ok"}] * 4)
        why, out = _main(Path(d))
        assert why is None and "'en'" not in out, (why, out)


def test_a_draft_with_no_echo_builds_with_a_warning() -> None:
    with tempfile.TemporaryDirectory() as d:
        work = _video(Path(d), _EN, [{"text_ru": _RU[i], "src": "ok"} for i in range(20)])
        why, out = _main(Path(d))
        assert why is None, why
        assert work.translation.exists() and not work.translate_pending.exists()
        assert any(ln.startswith("[warn] no record carries 'en'") for ln in out.splitlines()), out


def test_a_draft_with_some_echoes_missing_names_the_share_checked() -> None:
    recs = [_own(i) for i in range(20)]
    for i in range(15, 20):
        del recs[i]["en"]
    with tempfile.TemporaryDirectory() as d:
        why, out = _main(_video(Path(d), _EN, recs).root)
        assert why is None, why
        assert any(ln.startswith("[warn] only 15/20 records carry 'en'")
                   for ln in out.splitlines()), out


def test_allow_incomplete_does_not_bypass_the_echo() -> None:
    with tempfile.TemporaryDirectory() as d:
        work = _video(Path(d), _EN, [_foreign(i) for i in range(20)])
        why, _ = _main(Path(d), "--allow-incomplete")
        assert _refused_for_echo(why), why
        assert not work.translation.exists()


# --- the chunked path ---------------------------------------------------------------------------


def _chunked(tmp: Path, records: list[dict], budget: int) -> WorkDir:
    """A chunked workdir: sentences of _EN, its cut at `budget` written as chunk files of
    `records` with fresh .done markers."""
    tmp.mkdir(parents=True, exist_ok=True)
    work = WorkDir(root=tmp)
    sentences = [{"id": i, "text": en, "start": i * 2.0, "end": i * 2.0 + 1.5}
                 for i, en in enumerate(_EN)]
    work.sentences.write_text(json.dumps(sentences), encoding="utf-8")
    for ch in build_translation.plan_by_chars(sentences, budget):
        name = f"{ch['from']}-{ch['to']}"
        part = [{"id": i, **records[i]} for i in range(ch["from"], ch["to"] + 1)]
        _stamp(work.translate_dir / f"{name}.json", 100, json.dumps(part, ensure_ascii=False))
        _stamp(work.translate_dir / f"{name}.done", 160)
    _stamp(work.translate_pending, 50)
    return work


def test_join_keeps_the_echo_and_the_build_checks_it() -> None:
    budget = 400                                          # several chunks over twenty lines
    with tempfile.TemporaryDirectory() as d:
        work = _chunked(Path(d), [_own(i) for i in range(20)], budget)
        why, out = _main(work.root, "--join", "--chunk-chars", str(budget))
        assert why is None, why
        joined = json.loads((work.root / "translation.draft.json").read_text(encoding="utf-8"))
        assert [r["en"] for r in joined] == [_head(en) for en in _EN]
        assert "'en'" not in out, out


def test_join_refuses_a_chunk_holding_another_video_s_lines() -> None:
    budget = 400
    recs = [_own(i) for i in range(20)]
    for i in range(6, 14):
        recs[i] = _foreign(i)
    with tempfile.TemporaryDirectory() as d:
        work = _chunked(Path(d), recs, budget)
        why, _ = _main(work.root, "--join", "--chunk-chars", str(budget))
        assert _refused_for_echo(why), why
        assert "chunk" in why
        assert not work.translation.exists() and work.translate_pending.exists()


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print(f"ok  {name}")
    print("all build_echo tests passed")
