"""Pluggable TTS engines behind the TtsEngine protocol (base.py)."""

from __future__ import annotations

from ..config import Config
from .base import TtsEngine


def build_engine(cfg: Config) -> TtsEngine:
    if cfg.tts_engine == "silero":
        from .silero import SileroEngine

        return SileroEngine(voice=cfg.tts_voice, sample_rate=cfg.tts_sample_rate,
                            model_id=cfg.silero_model, breaks=cfg.silero_ssml_breaks)
    raise ValueError(f"unknown tts_engine: {cfg.tts_engine!r}")


def engine_sample_rate(cfg: Config) -> int:
    """Engine output sample rate WITHOUT loading a model — synthesize's lazy/resume path
    needs it before any model exists."""
    return cfg.tts_sample_rate


# Measured ru chars/sec per Silero voice, and the fixed per-unit overhead that goes with them
# (2026-07-25, over every Silero manifest on disk). The rate is a VOICE fact, not an engine one:
# eugene runs 35% faster than baya, so a single engine-wide number would mis-size every slot on a
# voice change. eugene's own figure is the well-measured one (247 units, 2 videos, between-video
# spread 3.9% — smaller than the ±11% p05/p95 spread BETWEEN units, which is why more videos would
# not sharpen it). The others are one video each: usable, not audited.
#
# Why two parameters. Silero's rate is flat above ~60 chars (19.50 / 19.42 / 19.75 ch/s across the
# 60-120 / 120-250 / 250-500 buckets) but drops to 17.86 below it — short units carry edge padding
# that does not scale with text. Modelling that as a fixed 163 ms per unit removes the bias
# (pred/actual median 1.004, p05 0.888 vs 0.851 for the one-parameter form), and 12% of real units
# are short enough to care.
_VOICE_RATE = {                     # voice: (ru chars per second, fixed seconds per unit)
    "eugene": (19.85, 0.163),
    "xenia": (17.83, 0.163),
    "kseniya": (15.47, 0.163),
    "aidar": (14.87, 0.163),
    "baya": (14.41, 0.163),
}


# Timbre of every Silero voice the palettes may name: (median F0 Hz, formant spacing ΔF Hz), measured
# by overdub.timbre on 30 v5_5_ru sentences per voice (2026-10-27). Measured, not derived from the
# variant's name: rubberband's formant shift lands at about half its nominal factor, and for aidar
# and xenia the 0.88 variant even reads ABOVE its base.
VOICE_TIMBRE = {
    "eugene": (95.2, 953.2), "aidar": (128.7, 942.8), "xenia": (202.5, 1085.0),
    "kseniya": (254.0, 1252.2), "baya": (251.3, 1312.0),
    "eugene+formant=0.88": (96.6, 943.5), "eugene+formant=1.12": (96.2, 1009.3),
    "aidar+formant=0.88": (129.4, 974.2), "aidar+formant=1.12": (129.0, 972.0),
    "xenia+formant=0.88": (203.4, 1119.2), "xenia+formant=1.12": (202.5, 1094.1),
    "kseniya+formant=0.88": (255.3, 1212.7), "kseniya+formant=1.12": (254.0, 1317.4),
}


def parse_voice(name: str) -> tuple[str, float]:
    """("eugene+formant=1.12") → ("eugene", 1.12); a stock voice has formant factor 1.0."""
    base, sep, rest = name.partition("+")
    if not sep:
        return name, 1.0
    key, eq, value = rest.partition("=")
    if key != "formant" or not eq:
        raise ValueError(f"unknown voice variant {name!r} (expected <voice>+formant=<factor>)")
    return base, float(value)


def unit_rate(voice: str | None) -> tuple[float, float] | None:
    """(chars_per_sec, fixed_sec) for one rendered unit's voice, or None when unknown.

    A formant variant ("eugene+formant=1.12") speaks at its base voice's rate: the shift changes
    timbre, not duration. A voice with no measured rate, or a variant parse_voice cannot read, is
    None — the same rule as voice_rate: never borrow another voice's rate."""
    if not voice:
        return None
    try:
        base, _factor = parse_voice(voice)
    except ValueError:
        return None
    return _VOICE_RATE.get(base)


# Bounds on a unit's actual/expected duration, outside which synthesize stamps `duration_flag`.
# Chosen on 92459 units of 664 videos (every manifest under work/ synthesized by v5_5_ru with
# breaks=0, 2026-12-13, scripts/duration_flag_corpus.py): the ratio ran 0.822..2.544, p0.1 0.878,
# p99.9 1.882. The long tail is the duration model's own error, not broken audio: the fixed
# 163 ms per unit undercounts Silero's edge padding on a unit of a word or two ("Я" renders
# 1.76-2.06x its model, median 1.47 over units of 1-10 characters), so the long side skips units
# shorter than DURATION_LONG_MIN_CHARS; above that the outliers are units dense in sentence
# breaks, where the voice pauses at each one (up to 1.975). At these values the corpus flags
# 4 units short and 10 long — 0.15 per 1000.
DURATION_RATIO_SHORT = 0.85
DURATION_RATIO_LONG = 1.9
DURATION_LONG_MIN_CHARS = 11


def duration_bounds_apply(key: str | None) -> bool:
    """True only when `key` (a synth_key: the config's, or the one a manifest was rendered under)
    names the render the bounds above were measured on: Silero v5_5_ru with SSML breaks off.
    Breaks on puts the pauses grouping swallowed back into a unit, and v4_ru is a different voice
    under the same speaker name, so on either the units go unchecked — the same rule as
    voice_rate for an unmeasured voice. A key without `breaks=` predates the knob and is out."""
    parts = (key or "").split("|")
    return parts[:2] == ["silero", "v5_5_ru"] and "breaks=0" in parts


def duration_ratio(text: str, duration: float, voice: str | None) -> tuple[float, int] | None:
    """(actual/expected duration, spoken characters) of one unit, or None when the voice has no
    rate or the unit has no text. Stress marks (`+`) are not spoken and are not counted."""
    rate = unit_rate(voice)
    chars = len((text or "").replace("+", ""))
    if rate is None or not chars:
        return None
    cps, fixed = rate
    return duration / (chars / cps + fixed), chars


def duration_flag(text: str, duration: float, voice: str | None) -> str | None:
    """"short" / "long" for a rendered unit whose duration is far from what its voice's rate
    predicts, else None — also None when the unit cannot be checked (see duration_ratio)."""
    got = duration_ratio(text, duration, voice)
    if got is None:
        return None
    ratio, chars = got
    if ratio < DURATION_RATIO_SHORT:
        return "short"
    if ratio > DURATION_RATIO_LONG and chars >= DURATION_LONG_MIN_CHARS:
        return "long"
    return None


def palettes(cfg: Config) -> dict[str, list[str]]:
    """{pool: ordered voices}, every name checked against VOICE_TIMBRE — an unmeasured voice
    cannot be matched to anyone, so it fails here instead of being skipped."""
    out = {"male": list(cfg.voice_palette_male), "female": list(cfg.voice_palette_female)}
    for pool, names in out.items():
        if not names:
            raise ValueError(f"voice_palette_{pool} is empty")
        unknown = [n for n in names if n not in VOICE_TIMBRE]
        if unknown:
            raise ValueError(f"voice_palette_{pool}: no measured timbre for {unknown}")
    return out


def voice_rate(cfg: Config) -> tuple[float, float] | None:
    """(chars_per_sec, fixed_sec) for the configured voice, or None when unknown.

    None means "no duration model available", and every caller must treat it as a reason to keep
    the previous behaviour — NEVER as a reason to fall back to another voice's rate. A wrong rate
    silently mis-sizes every translation in the run, which is worse than not sizing them at all."""
    if cfg.tts_engine != "silero":
        return None
    return _VOICE_RATE.get(cfg.tts_voice)


def target_chars(slot_sec: float | None, cfg: Config) -> int | None:
    """How many ru characters the voice can say inside `slot_sec`, or None if unknowable.

    This is the number the translator aims at instead of imitating the English length — the
    source's pace varies enormously (CV 41.7%) while the engine's does not (CV ~5%), so "keep it
    about as long as the English" cannot fit slots that were never the same shape.

    Deliberately NOT clamped to a minimum: a slot too short for any sentence is a real signal, and
    swallowing it here would hide it from the caller that can act on it."""
    rate = voice_rate(cfg)
    if rate is None or slot_sec is None:
        return None
    cps, fixed = rate
    return max(0, round((slot_sec - fixed) * cps))


def synth_key(cfg: Config) -> str:
    """Canonical fingerprint of everything that changes rendered audio for the current
    config. The synthesize reuse guard compares it before serving any cached wav.

    INVARIANT: any new audio-affecting knob MUST enter this string — an omission is a
    silent-staleness bug by definition.
    """
    # model release is audio-affecting (v4_ru and v5_5_ru are different voices under the same
    # speaker name), so it MUST be in the key — see the INVARIANT above. Legacy manifests keyed
    # without it predate the knob and were all v4_ru; they re-render once, which is correct.
    # breaks= joins for the same reason the release does: with it on, a grouped unit renders
    # with its swallowed pauses back in, which is different audio from the same text. Legacy
    # manifests keyed without it re-render once, which is correct.
    return (f"silero|{cfg.silero_model}|{cfg.tts_voice}|sr={cfg.tts_sample_rate}"
            f"|breaks={int(cfg.silero_ssml_breaks)}")
