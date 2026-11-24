"""Unit tests for the pre-flight host guard — no GPU, no nvidia-smi: its output is substituted.

Run: .venv-asr/Scripts/python.exe -X utf8 tests/test_host_guard.py   (or via pytest)
BUSY and IDLE are REAL readings from 2026-07-25, the session that made this guard necessary:
the same laptop with a game on the card and without it. AT_REST is the real 2026-08-07 line
that read 35% utilisation on a card doing nothing. Contract: the SM clock and the memory in
use decide, each on its own; utilisation is printed and decides nothing, whatever it reads;
`--allow-busy-gpu` reports a busy card without refusing it; and a host we cannot inspect is
never reported as busy — an absent nvidia-smi must forfeit the guarantee, not block the work.
"""

from __future__ import annotations

import contextlib
import io
import itertools
import subprocess
import sys
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import host_guard  # noqa: E402
from host_guard import (  # noqa: E402
    BUSY_MEM_MIB, BUSY_SM_MHZ, describe, main, parse_row, require_idle, sample, verdict)

BUSY = "98, 8634, 12282, 86, 1740"        # D2R holding the card
IDLE = "27, 1347, 12282, 61, 390"         # same host, game closed

AT_REST = "35, 815, 12282, 57, 210"       # idle clock under a utilisation figure in the tens
CLOCK_ONLY = "5, 815, 12282, 57, 2445"    # the clock of a real transcribe, nothing else moved
MEM_ONLY = "3, 3000, 12282, 50, 210"      # a loaded model on a card that is not computing


@contextlib.contextmanager
def _nvidia_smi(*rows: str):
    """An nvidia-smi on PATH that answers each call with the next of `rows`, cycling."""
    answers = itertools.cycle(rows)

    def run(cmd, **_kwargs):
        return subprocess.CompletedProcess(cmd, 0, stdout=next(answers) + "\n", stderr="")

    with mock.patch.object(host_guard.shutil, "which", return_value="nvidia-smi"), \
            mock.patch.object(host_guard.subprocess, "run", side_effect=run), \
            mock.patch.object(host_guard.time, "sleep"):
        yield


@contextlib.contextmanager
def _no_nvidia_smi():
    with mock.patch.object(host_guard.shutil, "which", return_value=None):
        yield


def _cli(*argv: str) -> tuple[int, str]:
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        code = main(list(argv))
    return code, buf.getvalue()


def test_parses_a_real_row() -> None:
    assert parse_row(IDLE) == {"util": 27, "mem_used": 1347, "mem_total": 12282,
                               "temp": 61, "sm_clock": 390}


def test_unparseable_rows_are_none() -> None:
    assert parse_row("[N/A], [N/A], [N/A], [N/A], [N/A]") is None
    assert parse_row("27, 1347") is None
    assert parse_row("") is None


def test_busy_host_is_refused() -> None:
    v = verdict([parse_row(BUSY)] * 3)
    assert v["busy"] and v["known"]
    assert str(BUSY_MEM_MIB) in v["reason"]


def test_idle_host_passes() -> None:
    v = verdict([parse_row(IDLE)] * 3)
    assert not v["busy"] and v["known"]


def test_idle_clock_is_idle_and_utilisation_is_still_printed() -> None:
    with _nvidia_smi(AT_REST):
        v = verdict(sample())
    assert v["known"] and not v["busy"]
    line = describe(v)
    assert "35% util" in line and "210 MHz" in line and line.endswith("idle")


def test_boost_clock_alone_is_busy() -> None:
    with _nvidia_smi(CLOCK_ONLY):
        v = verdict(sample())
    assert v["busy"]
    assert "2445 MHz" in v["reason"] and str(BUSY_SM_MHZ) in v["reason"]
    assert "MiB" not in v["reason"]


def test_memory_alone_is_busy() -> None:
    with _nvidia_smi(MEM_ONLY):
        v = verdict(sample())
    assert v["busy"]
    assert "3000 MiB" in v["reason"] and str(BUSY_MEM_MIB) in v["reason"]
    assert "MHz" not in v["reason"]


def test_utilisation_never_decides() -> None:
    # Every sample far above any bar a percentage could be given, on an idle-clocked card.
    with _nvidia_smi("99, 815, 12282, 57, 210"):
        v = verdict(sample())
    assert v["util"] == 99 and not v["busy"]


def test_clock_uses_median() -> None:
    # One boosted sample out of three is not a load; two are. The odd sample comes LAST in
    # both, so neither the last reading nor the max or min gives these answers. The clock in
    # the verdict is the one that decided, so the printed line cannot disagree with it.
    with _nvidia_smi(AT_REST, AT_REST, CLOCK_ONLY):
        once = verdict(sample())
    assert not once["busy"] and once["sm_clock"] == 210
    with _nvidia_smi(CLOCK_ONLY, CLOCK_ONLY, AT_REST):
        twice = verdict(sample())
    assert twice["busy"] and twice["sm_clock"] == 2445


def test_two_samples_are_never_averaged() -> None:
    # An unparseable row is dropped, so two readings reach the verdict. One boost out of two
    # is still not a load, and the clock reported is one that was read, in either order.
    na = "[N/A], [N/A], [N/A], [N/A], [N/A]"
    for rows in ((AT_REST, na, CLOCK_ONLY), (CLOCK_ONLY, na, AT_REST)):
        with _nvidia_smi(*rows):
            got = sample()
        assert len(got) == 2
        v = verdict(got)
        assert not v["busy"] and v["sm_clock"] == 210
    with _nvidia_smi(CLOCK_ONLY, na, CLOCK_ONLY):
        both = verdict(sample())
    assert both["busy"] and both["sm_clock"] == 2445


def test_memory_uses_max_not_median() -> None:
    # A load that frees memory between samples must still be caught.
    rows = [parse_row(IDLE), parse_row("30, 9000, 12282, 70, 900"), parse_row(IDLE)]
    assert verdict(rows)["busy"]


def test_unknown_host_is_not_busy() -> None:
    v = verdict([])
    assert not v["busy"] and not v["known"]


def test_cli_exits_1_on_a_busy_card_and_0_on_an_idle_one() -> None:
    with _nvidia_smi(CLOCK_ONLY):
        code, out = _cli()
    assert code == 1 and "BUSY" in out
    with _nvidia_smi(AT_REST):
        code, out = _cli()
    assert code == 0 and "idle" in out


def test_allow_busy_gpu_reports_the_busy_card_and_exits_0() -> None:
    with _nvidia_smi(CLOCK_ONLY):
        code, out = _cli("--allow-busy-gpu")
    assert code == 0 and "BUSY" in out


def test_require_idle_refuses_a_busy_card_unless_allowed() -> None:
    with _nvidia_smi(MEM_ONLY):
        try:
            require_idle(quiet=True)
        except SystemExit as e:
            assert "--allow-busy-gpu" in str(e)
        else:
            raise AssertionError("a busy card was not refused")
        assert require_idle(allow_busy=True, quiet=True)["busy"]


def test_absent_nvidia_smi_is_unguarded_and_never_refused() -> None:
    with _no_nvidia_smi():
        assert sample() == []
        code, out = _cli()
        v = require_idle(quiet=True)
    assert code == 0 and "UNGUARDED" in out
    assert not v["busy"] and not v["known"]


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print(f"ok  {name}")
    print("all host guard tests passed")
