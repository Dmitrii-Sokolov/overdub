"""Unit tests for the duration check on rendered units (OVD-43).

Run: .venv-asr/Scripts/python.exe -X utf8 tests/test_duration_flag.py   (or via pytest)
No GPU, no Silero: a fake engine whose wav length is set per text, a synthetic manifest.

The failure classes this pins:

  * A BROKEN RENDER PASSES SILENTLY. With the round-trip off, a unit far longer or shorter than
    its voice's rate predicts must carry `duration_flag` in the manifest and in report.json.
  * A UNIT WITH NOTHING TO MEASURE IS FLAGGED. empty_tts, synth_error and a voice with no
    measured rate are never checked.
  * A VARIANT LOSES ITS RATE. "eugene+formant=1.12" speaks at eugene's rate; a variant
    parse_voice cannot read is unchecked, not borrowed.
  * A REUSED UNIT KEEPS AN OLD MANIFEST'S SILENCE. The flag is recomputed from `duration`.
  * THE FLAG LEAKS INTO `flag`. It must not move n_flagged, reuse or units_key.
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

from overdub.config import Config                                  # noqa: E402
from overdub.pipeline import Context                               # noqa: E402
from overdub.stages.synthesize import SynthesizeStage              # noqa: E402
from overdub.stages.verify import VerifyStage                      # noqa: E402
from overdub.tts import (DURATION_LONG_MIN_CHARS, DURATION_RATIO_LONG,  # noqa: E402
                         DURATION_RATIO_SHORT, duration_flag)
from overdub.workdir import WorkDir                                # noqa: E402

TEXT = "а" * 40                       # eugene: 40 / 19.85 + 0.163 = 2.178 s expected
EXPECTED = 40 / 19.85 + 0.163


def test_duration_flag_bounds() -> None:
    assert duration_flag(TEXT, EXPECTED, "eugene") is None
    assert duration_flag(TEXT, EXPECTED * (DURATION_RATIO_SHORT - 0.01), "eugene") == "short"
    assert duration_flag(TEXT, EXPECTED * (DURATION_RATIO_LONG + 0.01), "eugene") == "long"


def test_stress_marks_are_not_counted() -> None:
    assert duration_flag("+" * 40 + TEXT, EXPECTED, "eugene") is None


def test_the_long_side_skips_a_unit_of_a_word_or_two() -> None:
    short = "а" * (DURATION_LONG_MIN_CHARS - 1)
    assert duration_flag(short, 5.0, "eugene") is None
    assert duration_flag(short, 0.01, "eugene") == "short"     # the short side still applies
    assert duration_flag("а" * DURATION_LONG_MIN_CHARS, 5.0, "eugene") == "long"


def test_a_variant_speaks_at_its_base_voices_rate() -> None:
    assert duration_flag(TEXT, EXPECTED * 2.5, "eugene+formant=1.12") == "long"
    # baya is slower than eugene: eugene's expected length is short for baya, not long
    assert duration_flag(TEXT, 40 / 14.41 + 0.163, "baya") is None


def test_an_unknown_voice_or_variant_is_not_checked() -> None:
    for voice in ("nobody", "eugene+pitch=2", None, ""):
        assert duration_flag(TEXT, EXPECTED * 5, voice) is None, voice


# --- the stage, on a synthetic manifest ----------------------------------------------------------
class _Engine:
    supports_seed = False

    def __init__(self, sample_rate: int, seconds: dict[str, float]) -> None:
        self.sample_rate = sample_rate
        self.seconds = seconds

    def begin_video(self) -> None:
        return None

    def synthesize(self, text, path, *, seed=None, voice=None, **kw):
        if text not in self.seconds:
            raise RuntimeError("engine refused")
        sf.write(str(path), np.zeros(int(self.seconds[text] * self.sample_rate), dtype="float32"),
                 self.sample_rate, format="WAV")


def _ctx(tmp: Path, texts: list[str], seconds: dict[str, float], voice: str = "eugene"):
    work = WorkDir(root=tmp)
    (tmp / "segments").mkdir(parents=True, exist_ok=True)
    segs = [{"id": i, "start": i * 10.0, "end": i * 10.0 + 9.0, "src_en": "x", "text_ru": t,
             "text_tts": t, "status": "ok"} for i, t in enumerate(texts)]
    work.translation.write_text(json.dumps(segs, ensure_ascii=False), encoding="utf-8")
    cfg = Config()
    cfg.work_root = tmp.parent
    cfg.tts_voice = voice
    cfg.diarize = False
    cfg.group_gap_max = 0.0                                       # one unit per sentence
    ctx = Context(url="https://youtu.be/x", cfg=cfg, work=work)
    engine = _Engine(cfg.tts_sample_rate, seconds)
    ctx.session.tts_engine = lambda c: engine                     # type: ignore[method-assign]
    return ctx


def _manifest(ctx) -> dict:
    return json.loads(ctx.work.seg_manifest.read_text(encoding="utf-8"))


LONG, SHORT, OK = "б" * 40, "в" * 40, TEXT
SECONDS = {OK: EXPECTED, LONG: EXPECTED * 2.5, SHORT: EXPECTED * 0.5}
TEXTS = [OK, LONG, SHORT, "", "НЕ СКАЖЕТ"]                       # "" → empty_tts, last → synth_error


def test_the_stage_flags_a_unit_out_of_bounds_and_leaves_the_rest() -> None:
    with tempfile.TemporaryDirectory() as d:
        ctx = _ctx(Path(d), TEXTS, SECONDS)
        SynthesizeStage().run(ctx)
        doc = _manifest(ctx)
        units = doc["units"]
        assert [u["duration_flag"] for u in units] == [None, "long", "short", None, None]
        assert [u["flag"] for u in units] == [None, None, None, "empty_tts", "synth_error"]
        assert doc["n_flagged"] == 2                               # `flag` alone, as before

        VerifyStage().run(ctx)
        rep = json.loads(ctx.work.report.read_text(encoding="utf-8"))
        assert [s["duration_flag"] for s in rep["segments"]] == [None, "long", "short", None, None]
        assert rep["verify"]["duration_checked"] is True


def test_a_voice_without_a_rate_is_not_checked() -> None:
    with tempfile.TemporaryDirectory() as d:
        ctx = _ctx(Path(d), [LONG, SHORT], SECONDS, voice="nobody")
        SynthesizeStage().run(ctx)
        assert [u["duration_flag"] for u in _manifest(ctx)["units"]] == [None, None]


def test_a_reused_unit_gets_the_flag_and_units_key_does_not_move() -> None:
    with tempfile.TemporaryDirectory() as d:
        ctx = _ctx(Path(d), [OK, LONG], SECONDS)
        SynthesizeStage().run(ctx)
        doc = _manifest(ctx)
        key = doc["units_key"]
        for u in doc["units"]:                                     # a manifest from before
            del u["duration_flag"]
        ctx.work.seg_manifest.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")

        VerifyStage().run(ctx)                                     # unchecked, not clean
        rep = json.loads(ctx.work.report.read_text(encoding="utf-8"))
        assert rep["verify"]["duration_checked"] is False

        ctx.session.tts_engine = None                              # type: ignore[assignment]
        SynthesizeStage().run(ctx)                                 # all reused: no engine call
        doc = _manifest(ctx)
        assert [u["duration_flag"] for u in doc["units"]] == [None, "long"]
        assert doc["units_key"] == key

        # same units_key, new flags: verify must run again or the flag never reaches the report
        assert VerifyStage().done(ctx) is False
        VerifyStage().run(ctx)
        rep = json.loads(ctx.work.report.read_text(encoding="utf-8"))
        assert rep["verify"]["duration_checked"] is True
        assert [s["duration_flag"] for s in rep["segments"]] == [None, "long"]
        assert VerifyStage().done(ctx) is True


def test_a_render_the_bounds_were_not_measured_on_is_not_checked() -> None:
    # The bounds come from v5_5_ru with SSML breaks off. Breaks on puts the swallowed pauses back
    # into a grouped unit, and v4_ru is another voice under the same name: unmeasured, so unchecked.
    for knob, value in (("silero_ssml_breaks", True), ("silero_model", "v4_ru")):
        with tempfile.TemporaryDirectory() as d:
            ctx = _ctx(Path(d), [OK, LONG, SHORT], SECONDS)
            setattr(ctx.cfg, knob, value)
            SynthesizeStage().run(ctx)
            assert all("duration_flag" not in u for u in _manifest(ctx)["units"]), knob
            VerifyStage().run(ctx)
            rep = json.loads(ctx.work.report.read_text(encoding="utf-8"))
            assert rep["verify"]["duration_checked"] is False, knob      # unchecked, not clean
            assert [s["duration_flag"] for s in rep["segments"]] == [None, None, None], knob


def test_verify_drops_flags_a_manifest_carries_from_an_unmeasured_render() -> None:
    # synthesize skips a complete manifest under another synth_key with a warning only, so a
    # manifest whose flags were stamped on another render can reach verify as it is: verify
    # judges the manifest's own key, not the config's.
    for old, new in (("|v5_5_ru|", "|v4_ru|"), ("|breaks=0", "|breaks=1")):
        with tempfile.TemporaryDirectory() as d:
            ctx = _ctx(Path(d), [OK, LONG, SHORT], SECONDS)
            SynthesizeStage().run(ctx)
            doc = _manifest(ctx)
            assert [u["duration_flag"] for u in doc["units"]] == [None, "long", "short"]
            doc["synth_key"] = doc["synth_key"].replace(old, new)
            assert old not in doc["synth_key"], old
            ctx.work.seg_manifest.write_text(json.dumps(doc, ensure_ascii=False),
                                             encoding="utf-8")
            VerifyStage().run(ctx)
            rep = json.loads(ctx.work.report.read_text(encoding="utf-8"))
            assert rep["verify"]["duration_checked"] is False, new
            assert [s["duration_flag"] for s in rep["segments"]] == [None, None, None], new


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print(f"ok  {name}")
    print("all duration-flag tests passed")
