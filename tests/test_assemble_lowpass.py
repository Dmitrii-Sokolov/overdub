"""Unit tests for the dub-track finishing pass: the low-pass gate (effective_lowpass), the
filter-chain knob (effective_chain, dub_filter_args) and the assemble gate over both — no
audio, no ffmpeg.

Run: .venv-asr/Scripts/python.exe -X utf8 tests/test_assemble_lowpass.py   (or via pytest)
Contract: the cutoff is applied only when it sits comfortably below Nyquist, so a 48 kHz
track loses its vocoder hiss while a 24 kHz track is left untouched (the filter would ride
that band edge and recolour the voice for nothing). run() writes the stamp from this
function and done() re-derives it from the same one — a legacy stamp with no lowpass_hz
field reads as None and must NOT churn a 24 kHz run, whose effective cutoff is also None
at the shipped default. The filter chain runs after the low-pass in the same pass; blank is
off and leaves the argv as it was, and a stamp without the key reads as blank.
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from overdub.config import Config             # noqa: E402
from overdub.pipeline import Context          # noqa: E402
from overdub.stages.assemble import (         # noqa: E402
    AssembleStage, dub_filter_args, effective_chain, effective_lowpass)
from overdub.workdir import WorkDir           # noqa: E402

_SILERO_SR = 48000
_LOW_SR = 24000


def test_silero_rate_applies_shipped_default() -> None:
    assert effective_lowpass(Config().dub_lowpass_hz, _SILERO_SR) == 11000


def test_low_rate_skips_shipped_default() -> None:
    # 11 kHz vs 12 kHz Nyquist: the band edge. Skipped, so switching engines never silently
    # recolours the production track.
    assert effective_lowpass(Config().dub_lowpass_hz, _LOW_SR) is None


def test_zero_disables() -> None:
    assert effective_lowpass(0, _SILERO_SR) is None


def test_missing_inputs_are_no_ops() -> None:
    # done() feeds this straight from a manifest that may predate the field.
    assert effective_lowpass(None, _SILERO_SR) is None
    assert effective_lowpass(11000, None) is None


def test_boundary_is_exclusive_at_four_tenths_rate() -> None:
    assert effective_lowpass(19199, _SILERO_SR) == 19199
    assert effective_lowpass(19200, _SILERO_SR) is None      # exactly 0.4*sr: not "comfortably"


def test_legacy_low_rate_stamp_does_not_churn() -> None:
    # The done() comparison, spelled out: absent field vs freshly derived cutoff.
    legacy_stamp: dict = {"synth_key": "k", "units_key": "u"}
    assert legacy_stamp.get("lowpass_hz") == effective_lowpass(Config().dub_lowpass_hz, _LOW_SR)


def test_cutoff_change_invalidates_a_silero_dub() -> None:
    stamp = {"lowpass_hz": effective_lowpass(11000, _SILERO_SR)}
    assert stamp["lowpass_hz"] != effective_lowpass(9000, _SILERO_SR)


# --- the filter chain: the argv of the finishing pass ------------------------------------
_COMP = "acompressor=threshold=-18dB:ratio=3:attack=5:release=100"
_EQ = "equalizer=f=3000:t=q:w=1:g=3"


def _argv(graph: str) -> list[str]:
    # the low-pass-only argv the pass had before the chain existed, with its graph swapped
    return ["ffmpeg", "-y", "-loglevel", "error", "-f", "wav", "-i", "in.tmp",
            "-filter:a", graph, "-ar", "48000", "-ac", "1",
            "-c:a", "pcm_s16le", "-f", "wav", "in.tmp.lp"]


def test_empty_chain_keeps_the_lowpass_only_argv() -> None:
    for chain in ("", "   ", "\t\n", None):
        assert dub_filter_args("in.tmp", "in.tmp.lp", 48000, 11000, chain) \
            == _argv("lowpass=f=11000"), repr(chain)
    assert dub_filter_args("in.tmp", "in.tmp.lp", 48000, 11000) == _argv("lowpass=f=11000")


def test_chain_runs_after_the_lowpass_then_the_resample() -> None:
    args = dub_filter_args("in.tmp", "in.tmp.lp", 48000, 11000, f"  {_COMP},{_EQ} ")
    assert args == _argv(f"lowpass=f=11000,{_COMP},{_EQ}")
    assert args.index("-filter:a") < args.index("-ar") < args.index("-ac")


def test_chain_alone_when_the_lowpass_is_off() -> None:
    for hz in (None, 0):
        assert dub_filter_args("in.tmp", "in.tmp.lp", 48000, hz, _COMP) == _argv(_COMP), hz


def test_nothing_to_apply_is_no_pass() -> None:
    assert dub_filter_args("in.tmp", "in.tmp.lp", 48000, None, "  ") is None


def test_shipped_chain_is_off() -> None:
    assert effective_chain(Config().dub_filter_chain) == ""


def test_config_refuses_a_chain_that_is_not_a_string() -> None:
    # refused at load, not by an AttributeError in assemble after the GPU stages have run
    with tempfile.TemporaryDirectory() as td:
        path = Path(td) / "overdub.toml"
        path.write_text("dub_filter_chain = 3\n", encoding="utf-8")
        with pytest.raises(ValueError, match="dub_filter_chain"):
            Config.load(path)
        path.write_text(f'dub_filter_chain = "{_COMP}"\n', encoding="utf-8")
        assert Config.load(path).dub_filter_chain == _COMP


# --- the chain in the assemble gate ------------------------------------------------------
def _assembled(td: str, stamp_chain=..., knob: str = "") -> Context:
    """A workdir whose dub was assembled from its manifest, its stamp agreeing on every key
    but the filter chain: `stamp_chain` is what the stamp holds (... = no key, a stamp written
    before the knob existed), `knob` what the config asks for now."""
    cfg = Config()
    cfg.work_root = Path(td)
    cfg.dub_filter_chain = knob
    ctx = Context(url="https://youtu.be/aaaaaaaaaaa", cfg=cfg,
                  work=WorkDir.for_url("https://youtu.be/aaaaaaaaaaa", cfg.work_root))
    man = {"synth_key": "s", "units_key": "u", "sample_rate": _SILERO_SR}
    stamp = {"synth_key": "s", "units_key": "u", "atempo_floor": cfg.atempo_floor,
             "slot_fill_target": cfg.slot_fill_target,
             "lowpass_hz": effective_lowpass(cfg.dub_lowpass_hz, _SILERO_SR)}
    if stamp_chain is not ...:
        stamp["filter_chain"] = stamp_chain
    ctx.work.seg_manifest.write_text(json.dumps(man), encoding="utf-8")
    ctx.work.report.write_text(json.dumps({"assemble": stamp}), encoding="utf-8")
    ctx.work.dub_audio.write_bytes(b"RIFF")
    return ctx


def test_unchanged_chain_does_not_reassemble() -> None:
    with tempfile.TemporaryDirectory() as td:
        assert AssembleStage().done(_assembled(td, stamp_chain="", knob="")) is True
    with tempfile.TemporaryDirectory() as td:
        assert AssembleStage().done(_assembled(td, stamp_chain=_COMP, knob=_COMP)) is True


def test_legacy_stamp_without_the_key_does_not_reassemble_on_an_empty_knob() -> None:
    for knob in ("", "   "):
        with tempfile.TemporaryDirectory() as td:
            assert AssembleStage().done(_assembled(td, knob=knob)) is True, repr(knob)


def test_changed_chain_reassembles() -> None:
    with tempfile.TemporaryDirectory() as td:
        assert AssembleStage().done(_assembled(td, stamp_chain="", knob=_COMP)) is False
    with tempfile.TemporaryDirectory() as td:
        assert AssembleStage().done(_assembled(td, stamp_chain=_COMP, knob=_EQ)) is False
    with tempfile.TemporaryDirectory() as td:
        assert AssembleStage().done(_assembled(td, stamp_chain=_COMP, knob="")) is False
    with tempfile.TemporaryDirectory() as td:
        assert AssembleStage().done(_assembled(td, knob=_COMP)) is False   # legacy stamp


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print(f"ok  {name}")
    print("all lowpass gate tests passed")
