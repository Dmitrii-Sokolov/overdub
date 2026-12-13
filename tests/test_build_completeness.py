"""Unit tests for the two meaning checks of scripts/build_translation.py.

Run: .venv-asr/Scripts/python.exe -X utf8 tests/test_build_completeness.py   (or via pytest)
Filesystem only.

2026-10-28 two shipped dubs carried another video's lines (27% and 54% of their lines), and every
check of the build passed them: they were well-formed, complete and Cyrillic. Two checks answer
that shape:

  - the completeness share: length_short, the per-sentence flag of overdub.completeness.check(),
    counted over the whole video. From 5% the build warns, from 15% it refuses and writes nothing;
    --allow-incomplete bypasses that refusal alone.
  - the cross-folder check: lines of 30+ characters this video shares with another workdir under
    the same work_root. It names the folder and the count, and never refuses -- the video the lines
    were taken FROM shares them just as much.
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


def _stamp(path: Path, at: float, text: str = "") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    os.utime(path, (_BASE + at, _BASE + at))
    return path


def _tree(tmp: Path) -> list[str]:
    return sorted(str(p.relative_to(tmp)) for p in tmp.rglob("*"))


def _video(tmp: Path, pairs: list[tuple[str, str]], *, pending: bool = False) -> WorkDir:
    """A per-video workdir whose agent has finished: sentences from the English of `pairs`, a
    draft of their Russian at t=100, translate.done at t=160, and translate.pending when asked."""
    tmp.mkdir(parents=True, exist_ok=True)
    work = WorkDir(root=tmp)
    work.sentences.write_text(
        json.dumps([{"id": i, "text": en, "start": i * 2.0, "end": i * 2.0 + 1.5}
                    for i, (en, _) in enumerate(pairs)]), encoding="utf-8")
    _stamp(tmp / "translation.draft.json", 100,
           json.dumps([{"id": i, "text_ru": ru, "src": "ok"} for i, (_, ru) in enumerate(pairs)],
                      ensure_ascii=False))
    _stamp(work.translate_done, 160)
    if pending:
        _stamp(work.translate_pending, 50)
    return work


def _main(workdir: Path, *argv: str, config: Path | None = None) -> tuple[str | None, str]:
    """Run main() on `workdir`. Returns (the refusal message or None if it built, stdout)."""
    out = io.StringIO()
    cfg = config if config is not None else workdir / "absent.toml"
    try:
        with contextlib.redirect_stdout(out):
            build_translation.main([str(workdir), "--config", str(cfg), *argv])
    except SystemExit as e:
        assert isinstance(e.code, str) and e.code, "a refusal exits non-zero WITH its reason"
        return e.code, out.getvalue()
    return None, out.getvalue()


def _share_line(out: str) -> str:
    return next(ln for ln in out.splitlines() if "length_short" in ln)


# --- the completeness share ---------------------------------------------------------------------

# A full line and its translation: ratio near 1, so never length_short.
_FULL = ("This sentence is long enough to be checked for length.",
         "Это предложение достаточно длинное, чтобы проверить длину.")
# The same English with a Russian line under 0.45 of its length: length_short.
_SHORT = (_FULL[0], "Коротко.")


def _shares(n_short: int, n: int) -> list[tuple[str, str]]:
    return [_SHORT] * n_short + [_FULL] * (n - n_short)


def test_the_share_is_printed_with_one_decimal_on_every_build() -> None:
    for n_short, n, shown in ((0, 20, "0.0%"), (1, 21, "4.8%"), (2, 30, "6.7%")):
        with tempfile.TemporaryDirectory() as d:
            _video(Path(d), _shares(n_short, n))
            why, out = _main(Path(d))
            assert why is None, why
            line = _share_line(out)
            assert shown in line and f"{n_short}/{n}" in line, line


def test_a_share_of_exactly_five_percent_warns_and_builds() -> None:
    with tempfile.TemporaryDirectory() as d:
        work = _video(Path(d), _shares(1, 20))
        why, out = _main(Path(d))
        assert why is None and work.translation.exists()
        line = _share_line(out)
        assert line.startswith("[warn]") and "5.0%" in line, line
    with tempfile.TemporaryDirectory() as d:     # just under: printed, not warned
        _video(Path(d), _shares(1, 21))
        _, out = _main(Path(d))
        assert not _share_line(out).startswith("[warn]"), out


def test_a_share_of_exactly_fifteen_percent_refuses_writes_nothing_and_keeps_the_mark() -> None:
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        work = _video(tmp, _shares(3, 20), pending=True)
        before = _tree(tmp)
        why, out = _main(tmp)
        assert why is not None
        assert "15.0%" in _share_line(out)                 # printed before the refusal, too
        # drain.py reports the LAST line of a failed build: the reason has to be that line
        assert len(why.strip().splitlines()) == 1
        assert "length_short" in why and "15.0%" in why and "--allow-incomplete" in why, why
        assert not work.translation.exists() and work.translate_pending.exists()
        assert _tree(tmp) == before
    with tempfile.TemporaryDirectory() as d:     # just under: a warning, and the build goes through
        work = _video(Path(d), _shares(3, 21), pending=True)
        why, out = _main(Path(d))
        assert why is None and work.translation.exists() and not work.translate_pending.exists()
        line = _share_line(out)
        assert line.startswith("[warn]") and "14.3%" in line, line


def test_allow_incomplete_bypasses_the_refusal_and_says_so() -> None:
    with tempfile.TemporaryDirectory() as d:
        work = _video(Path(d), _shares(10, 20), pending=True)
        why, out = _main(Path(d), "--allow-incomplete")
        assert why is None and work.translation.exists() and not work.translate_pending.exists()
        assert "[warn] completeness check bypassed" in out
        assert "50.0%" in _share_line(out)


def test_allow_incomplete_bypasses_nothing_else() -> None:
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        work = _video(tmp, _shares(0, 4))
        work.translate_done.unlink()
        why, _ = _main(tmp, "--allow-incomplete")
        assert why is not None and "translate.done is missing" in why
        assert not work.translation.exists()


# The shape of the 2026-10-28 contamination: the English of one video (a workstation build), the
# Russian of every other line taken from another video (a recipe). The foreign lines are short
# beside the English they replace -- under 0.45 of its length, which is what length_short sees.
_CONTAMINATED = [
    ("Today we are going to build a workstation around a single big graphics card.",
     "Сегодня мы соберём рабочую станцию вокруг одной большой видеокарты."),
    ("The first thing to decide is how much memory the models you run actually need.",
     "Добавьте щепотку соли."),
    ("A twelve gigabyte card is enough for transcription and a small speech model.",
     "Двенадцатигигабайтной карты хватит на распознавание и небольшую модель речи."),
    ("Cooling matters more than people think once the card runs for hours at a time.",
     "Варите десять минут."),
    ("I put the radiator at the front of the case so it pulls in cold air from outside.",
     "Я поставил радиатор спереди корпуса, чтобы он забирал холодный воздух снаружи."),
    ("The power supply should have some headroom above the peak draw of the whole system.",
     "Посыпьте зеленью."),
    ("For storage I use one fast drive for the work folder and a big slow one for archives.",
     "Для хранения у меня один быстрый диск под рабочую папку и большой медленный под архив."),
    ("Now let us install the drivers and check that the card is visible to the toolkit.",
     "Подавайте горячим."),
    ("If the card does not show up, the first suspect is the driver version, not the card.",
     "Если карта не видна, первым подозреваемым будет версия драйвера, а не сама карта."),
    ("Finally we run a short benchmark to see how long one video takes from start to end.",
     "Приятного аппетита."),
]


def test_a_draft_half_taken_from_another_video_is_refused() -> None:
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        work = _video(tmp, _CONTAMINATED, pending=True)
        why, out = _main(tmp)
        assert why is not None and "length_short" in why, why
        assert "50.0%" in out and "5/10" in out
        assert not work.translation.exists() and work.translate_pending.exists()


# --- the cross-folder check ---------------------------------------------------------------------


def _foreign(root: Path, name: str, lines: list[str], *, draft: bool = False) -> None:
    """Another video's workdir under `root` whose translation.json -- or, with `draft`, only its
    translation.draft.json -- carries `lines`."""
    folder = root / name
    folder.mkdir(parents=True)
    recs = [{"id": i, "text_ru": t} for i, t in enumerate(lines)]
    (folder / ("translation.draft.json" if draft else "translation.json")).write_text(
        json.dumps(recs, ensure_ascii=False), encoding="utf-8")


def _cross(tmp: Path, lines: list[str], others: dict[str, tuple[list[str], bool]],
           *, own: list[str] | None = None) -> tuple[str | None, str, WorkDir]:
    """Build vidA, whose Russian is `lines` (English of the same lengths, so no length_short),
    under a work_root that also holds `others`: name -> (their lines, draft only). `own` is an
    earlier translation.json of vidA itself."""
    root = tmp / "work"
    for name, (theirs, draft) in others.items():
        _foreign(root, name, theirs, draft=draft)
    work = _video(root / "vidA", [("x" * len(t), t) for t in lines])
    if own is not None:
        work.translation.write_text(
            json.dumps([{"id": i, "text_ru": t} for i, t in enumerate(own)], ensure_ascii=False),
            encoding="utf-8")
    cfg = tmp / "overdub.toml"
    cfg.write_text(f'work_root = "{root.as_posix()}"\n', encoding="utf-8")
    why, out = _main(work.root, config=cfg)
    return why, out, work


_LONG = [f"Это длинная строка номер {i}, в ней больше тридцати символов." for i in range(20)]


def _cross_warning(out: str) -> str | None:
    return next((ln for ln in out.splitlines()
                 if ln.startswith("[warn]") and "another workdir" in ln), None)


def test_lines_shared_with_another_workdir_are_named_with_the_count_and_never_refused() -> None:
    # Three of twenty lines (15%) are in vidB's translation, case and spacing aside; vidC's draft
    # holds two (10%, at the bar), one of them in [[written|spoken]] markup; vidD shares one (5%,
    # under it).
    theirs_b = [_LONG[0].upper(), "  ".join(_LONG[1].split()), _LONG[2],
                "Чужая строка, которой в нашем видео нет вовсе."]
    marked = _LONG[6].replace("номер 6", "номер [[6|шесть]]")
    assert marked != _LONG[6]
    with tempfile.TemporaryDirectory() as d:
        why, out, work = _cross(Path(d), _LONG, {"vidB": (theirs_b, False),
                                                 "vidC": ([_LONG[5], marked], True),
                                                 "vidD": ([_LONG[9]], False)})
        assert why is None and work.translation.exists()
    warn = _cross_warning(out)
    assert warn is not None, out
    assert "vidB 3/20" in warn and "vidC 2/20" in warn, warn
    assert "vidD" not in out and "vidA" not in warn


def test_short_lines_every_video_says_are_never_a_match() -> None:
    short = ["Да.", "Спасибо.", "Хорошо.", "Итак, начнём.", "Давайте посмотрим."]
    with tempfile.TemporaryDirectory() as d:
        why, out, work = _cross(Path(d), short * 4, {"vidB": (short, False)})
        assert why is None and work.translation.exists()
    assert _cross_warning(out) is None and "vidB" not in out


def test_the_video_s_own_files_are_not_compared() -> None:
    # vidA's own translation.json, left from an earlier build, holds every line of the new draft:
    # that is the same video, not a foreign one.
    with tempfile.TemporaryDirectory() as d:
        why, out, _ = _cross(Path(d), _LONG, {}, own=_LONG)
        assert why is None
    assert _cross_warning(out) is None, out


def test_a_workdir_outside_work_root_compares_nothing() -> None:
    # Only the siblings inside work_root are compared: a workdir built from elsewhere has none.
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        _foreign(tmp / "work", "vidB", _LONG)
        work = _video(tmp / "elsewhere" / "vidA", [("x" * len(t), t) for t in _LONG])
        _foreign(tmp / "elsewhere", "vidC", _LONG)
        cfg = tmp / "overdub.toml"
        cfg.write_text(f'work_root = "{(tmp / "work").as_posix()}"\n', encoding="utf-8")
        why, out = _main(work.root, config=cfg)
        assert why is None
    assert _cross_warning(out) is None, out


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print(f"ok  {name}")
    print("all build_completeness tests passed")
