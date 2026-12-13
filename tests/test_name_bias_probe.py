"""Unit tests for the name-bias probe's folding — no GPU, no NeMo, no child process.

Run: .venv-asr/Scripts/python.exe -X utf8 tests/test_name_bias_probe.py   (or via pytest)
Contract: `claude` and the candidate mishearings are counted after lower-casing, edge
punctuation and a possessive; the outside-the-list diff ignores list words and candidates, so a
Cloud -> Claude fix is not damage; the verdict adopts a branch only on a name gain above the
spread, no loss anywhere and damage within the noise band; the control branch is never adopted;
and the probe refuses a busy card before it starts a single decode.
"""

from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import name_bias_probe as nb  # noqa: E402

BUSY = {"util": 5, "mem_used": 9000, "mem_total": 12282, "temp": 60, "sm_clock": 210}


def _w(*texts):
    return [{"text": t, "start": float(i), "end": i + 0.5} for i, t in enumerate(texts)]


def test_counts_possessive_punctuation_and_casing() -> None:
    c = nb.count_names(_w("Claude's", "claude,", "Cloud.", "cloud", "Claud", "Claude-based"),
                       nb.FIXED_PHRASES)
    assert c["claude"] == 2 and c["cloud"] == 2 and c["claud"] == 1 and c["clawd"] == 0
    assert c["capital"] == {"cloud": 1, "clawd": 0, "claud": 1}
    assert c["list"] == {"anthropic": 0, "code": 0}


def test_claude_counts_its_possessive_without_apostrophe_as_the_mask_hides_it() -> None:
    words = _w("Claudes", "answers", "claudes")
    assert nb.count_names(words, nb.FIXED_PHRASES)["claude"] == 2
    assert nb.outside(words, nb.mask_set(nb.FIXED_PHRASES)) == ["answers"]


def test_title_words_keep_capitalised_long_non_stop_words() -> None:
    t = "Lesson 7: Effective prompting techniques (Deep Dive) | AI Fluency: What & Course"
    assert nb.title_words(t, "Anthropic") == ["Lesson", "Effective", "Deep", "Dive", "Fluency",
                                              "Course", "Anthropic"]
    assert nb.phrase_list("Designing Claude Code", "Anthropic") == [
        "Claude", "Claude Code", "Anthropic", "Designing", "Code"]


def test_outside_diff_ignores_a_fixed_name_but_counts_other_words() -> None:
    mask = nb.mask_set(nb.FIXED_PHRASES)
    a = nb.outside(_w("I", "use", "Cloud", "Code", "daily."), mask)
    b = nb.outside(_w("I", "use", "Claude", "Code", "daily."), mask)
    assert nb.diff_count(a, b) == 0
    c = nb.outside(_w("I", "used", "Claude", "Code", "daily"), mask)
    assert nb.diff_count(a, c) == 2


def test_outside_diff_ignores_a_list_word_in_its_possessive_without_apostrophe() -> None:
    mask = nb.mask_set(nb.FIXED_PHRASES)
    a = nb.outside(_w("like", "anthropics", "models,"), mask)
    b = nb.outside(_w("like", "Anthropics", "models,"), mask)
    assert a == b == ["like", "models,"]


def test_a_retried_decode_replaces_its_error_and_an_error_is_not_done() -> None:
    err = {"rep": 0, "video": V1, "branch": "a2.0", "error": "exit 1"}
    ok = _row(V1, "a2.0", 0, 3)
    assert (0, V1, "a2.0") in nb.pending(3, [err])
    assert (0, V1, "a2.0") not in nb.pending(3, [err, ok])
    assert nb.latest_rows([err, ok]) == [ok]
    assert nb.latest_rows([ok, err]) == [err]


def test_fold_only_needs_no_wav_and_takes_the_list_from_the_rows() -> None:
    stock = {V1: [0, 0, 0], V2: [30, 30, 30], CTRL: [4, 4, 4]}
    meta = {"nemo_version": "2.7.3", "stock_strategy": "greedy_batch",
            "stock_decoding": {"strategy": "greedy_batch"},
            "used_decoding": {"strategy": "greedy_batch"}}
    rows = [dict(r, phrases=nb.FIXED_PHRASES, **meta) for r in _rows(stock, stock)]
    with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()), \
            contextlib.redirect_stderr(io.StringIO()):
        (Path(tmp) / "rows.jsonl").write_text(
            "".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
        assert nb.main(["--data-root", tmp, "--out", tmp, "--fold-only"]) == 0
        summary = json.loads((Path(tmp) / "summary.json").read_text(encoding="utf-8"))
    assert summary["phrases"][V1] == nb.FIXED_PHRASES
    assert summary["fold"]["verdict"] == "не внедрять"


def _row(vid, branch, rep, claude, text=("a", "b", "c"), error=None):
    if error:
        return {"video": vid, "branch": branch, "rep": rep, "error": error}
    words = _w(*text, *(["Claude"] * claude))
    return {"video": vid, "branch": branch, "rep": rep, "words": words, "n_words": len(words),
            "counts": nb.count_names(words, nb.FIXED_PHRASES), "fusion_engaged": branch != "stock"}


def _rows(stock, branch, name="a1.0", text=None):
    """stock and branch: {video: [claude count per decode]}; every other branch mirrors stock."""
    rows = []
    for vid in nb.VIDEOS:
        for b in nb.BRANCHES:
            counts = branch[vid] if b == name else stock[vid]
            for rep, n in enumerate(counts):
                t = (text or {}).get((vid, rep)) if b == name else None
                rows.append(_row(vid, b, rep, n, **({"text": t} if t else {})))
    return rows


PH = {v: nb.FIXED_PHRASES for v in nb.VIDEOS}
V1, V2, CTRL = list(nb.VIDEOS)


def test_gain_above_spread_with_no_loss_adopts() -> None:
    stock = {V1: [0, 1, 0], V2: [30, 29, 31], CTRL: [4, 4, 4]}
    gain = {V1: [12, 13, 12], V2: [30, 30, 31], CTRL: [4, 4, 4]}
    f = nb.fold(_rows(stock, gain), PH)
    c = f["cells"][V1]["a1.0"]["checks"]
    assert c["gain"] == 12 and c["spread"] == 1 and c["name_win"] and c["text_ok"]
    assert f["branches"]["a1.0"]["adopt"] and f["verdict"] == "внедрять" and f["best"] == "a1.0"


def test_a_loss_on_the_control_video_blocks_adoption() -> None:
    stock = {V1: [0, 0, 0], V2: [30, 30, 30], CTRL: [4, 4, 4]}
    gain = {V1: [12, 12, 12], V2: [30, 30, 30], CTRL: [3, 3, 4]}
    f = nb.fold(_rows(stock, gain), PH)
    assert not f["cells"][CTRL]["a1.0"]["checks"]["not_worse"]
    assert not f["branches"]["a1.0"]["adopt"] and f["verdict"] == "не внедрять"


def test_gain_within_the_spread_is_no_win() -> None:
    stock = {V1: [0, 3, 1], V2: [30, 30, 30], CTRL: [4, 4, 4]}
    gain = {V1: [3, 3, 2], V2: [30, 30, 30], CTRL: [4, 4, 4]}
    f = nb.fold(_rows(stock, gain), PH)
    assert not f["cells"][V1]["a1.0"]["checks"]["name_win"]
    assert not f["branches"]["a1.0"]["adopt"]


def test_damage_above_the_noise_band_blocks_adoption() -> None:
    stock = {V1: [0, 0, 0], V2: [30, 30, 30], CTRL: [4, 4, 4]}
    gain = {V1: [12, 12, 12], V2: [30, 30, 30], CTRL: [4, 4, 4]}
    changed = {(CTRL, r): ("a", "x", "y") for r in range(3)}
    f = nb.fold(_rows(stock, gain, text=changed), PH)
    c = f["cells"][CTRL]["a1.0"]["checks"]
    assert c["noise_band"] == 0 and c["damage_median"] == 2 and not c["text_ok"]
    assert not f["branches"]["a1.0"]["adopt"]


def test_a_crashing_branch_is_not_adopted_and_the_control_never_is() -> None:
    stock = {V1: [0, 0, 0], V2: [30, 30, 30], CTRL: [4, 4, 4]}
    rows = _rows(stock, {V1: [12, 12, 12], V2: [30, 30, 30], CTRL: [4, 4, 4]}, name="a0.0")
    rows = [r for r in rows if r["branch"] != "a2.0"]
    rows += [_row(v, "a2.0", r, 0, error="exit 1: CUDA error") for v in nb.VIDEOS for r in range(3)]
    f = nb.fold(rows, PH)
    assert "a0.0" not in f["branches"]
    assert f["branches"]["a2.0"]["errors"] == 9 and not f["branches"]["a2.0"]["adopt"]
    assert f["cells"][V1]["a2.0"]["errors"] == ["exit 1: CUDA error"] * 3


def test_list_branches_are_also_diffed_against_the_control() -> None:
    stock = {V1: [0, 0, 0], V2: [30, 30, 30], CTRL: [4, 4, 4]}
    changed = {(CTRL, r): ("a", "x", "y") for r in range(3)}
    f = nb.fold(_rows(stock, stock, text=changed), PH)
    assert f["cells"][CTRL]["a1.0"]["damage_vs_a0.0"] == [2] * 9
    assert f["cells"][V1]["a1.0"]["damage_vs_a0.0"] == [0] * 9
    assert "damage_vs_a0.0" not in f["cells"][CTRL]["a0.0"]


def test_plan_runs_every_cell_reps_times_and_rotates_the_first_branch() -> None:
    p = nb.plan(3)
    assert len(p) == 3 * len(nb.VIDEOS) * len(nb.BRANCHES) == len(set(p))
    firsts = {p[i][2] for i in range(0, len(p), len(nb.BRANCHES))}
    assert len(firsts) > 1


def test_config_diff_lists_only_changed_keys() -> None:
    d = nb.config_diff({"greedy": {"a": 1, "b": 2}}, {"greedy": {"a": 1, "b": 3, "c": 4}})
    assert d == {"greedy.b": [2, 3], "greedy.c": [None, 4]}


def test_refuses_a_busy_card_before_any_decode() -> None:
    started = mock.Mock()
    with tempfile.TemporaryDirectory() as tmp, \
            mock.patch.object(nb.host_guard, "sample", return_value=[BUSY] * 3), \
            mock.patch.object(nb, "run_child", started), \
            contextlib.redirect_stderr(io.StringIO()):
        try:
            nb.main(["--data-root", tmp, "--out", tmp])
            msg = None
        except SystemExit as e:
            msg = str(e)
    assert msg and "--allow-busy-gpu" in msg
    started.assert_not_called()


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print(f"ok  {name}")
    print("all name bias probe tests passed")
