"""Mux stage: build the RU audio track per cfg.dub_mix, then ffmpeg assembles the MKV.

Modes (dead-air design, DECISIONS 2026-07-16):
  replace — RU track = the dub alone (Phase-1 behavior, plus loudness alignment);
  duck    — original audio under the dub, ducked −15 dB during unit SPANS (not just placed
            audio: cap-clamped underfill must not let full-level EN pop through mid-span)
            via an explicit sample-exact gain envelope — deterministic depth, no compressor
            pumping, intervals merged when gaps < 1 s so the original doesn't "breathe";
  bed     — Demucs no-vocals bed (separate stage) at ORIGINAL level under the dub
            (ear 2026-07-17: attenuating the bed is worse; production default).

ORIGINAL-AUDIO PASSTHROUGH (2026-08-06), bed mode only. Where the ASR produced no text the
bed plays music and room tone with the voice stripped out, so speech the pipeline LOST is
indistinguishable from a deliberate pause and the viewer has no way to tell. Over the spans
transcribe stamped as unrecovered, the original (voice included) is cross-faded in instead:
you hear an English voice, badly recorded or not, and the failure explains itself. Masked on
`holes_unrecovered` only and with the dub's own intervals subtracted, so the original can
never play under Russian speech; the dub's timeline is untouched, so picture sync cannot move.


All modes give the dub one static gain, before the bed or the original is added under it, that
brings its integrated loudness (ffmpeg ebur128, the whole track) to that of the WHOLE original
track: switching tracks in a player should not jump in loudness, and an A/B between modes
compares MECHANISMS, not loudness. The gain is capped at ±6 dB and is 1.0 when either side has
no measurable loudness; the 0.99 peak guard on the finished sum still scales the whole mix down
when it fires, so the stamp records the cap and the guard beside both loudness values.

Units whose wav is empty (empty_tts / synth_error) are NOT ducked — the original EN plays there at full level as the
honest fallback. The mix is built in numpy at 48 kHz stereo and encoded by the same ffmpeg
invocation that muxes; video is stream-copied, never re-encoded. done() self-heals: a
dub_mix flip, a resynthesis (synth_key stamp) or a track that has APPEARED since the last
mux all re-run mux automatically.

DEGRADED OUTPUT (2026-07-28). Only source.mkv is required. The dub and the two subtitle
tracks are OPTIONAL: whatever is on disk is muxed, whatever is missing is omitted END TO END
(input, -map, codec, metadata, disposition), and the omission is printed as a [warn] and
recorded in the report's `tracks` stamp. Rationale: a video whose translate or synthesize
never produced anything used to yield NO artifact at all — the run died on `mux input
missing` after the video was already downloaded and transcribed. The missing-artifact case
DEGRADES; an INCONSISTENT one (a dub with no manifest, an unknown dub_mix, bed mode with no
bed) still raises — losing a track is a reportable outcome, shipping a wrong one is not.

CLEANUP (cfg.clean_after_mux). A mux that shipped the dub ends by deleting the binaries it was
built from — source.mkv, source.wav, the bed, dub_ru.wav and segments/ — because the result is
in output.mkv and its export. A mux without a dub deletes nothing: those sources are still owed
to the dub. output.mkv is never read back as a source: the picture and the original track come
from source.mkv only, so mux on a workdir without it raises and names download, and a cleaned
workdir is rebuilt by a run that fetches the source again. A planned run does that only once
the translation has changed: the stamp records the fingerprint of the translation.json the dub
was built from — the one synthesize rendered, read off its manifest, not the file as it stands
when mux runs — and shipped_unchanged() lets the drivers skip a video whose text still matches
it, before any stage is asked. A cleaned workdir is also
where a missing dub does NOT degrade: the dub exists only inside output.mkv, a dub-less re-mux
would overwrite exactly that file, and so run() raises instead — also once source.mkv has been
fetched again, and also over an export whose stamp cannot be read, which may be such a workdir.

A SMALLER PICTURE (smaller_picture). Since a cleaned workdir is rebuilt only through a new fetch,
a fetch YouTube served at 640x360 with exit 0 would replace a 1080p output.mkv for good. When
source.mkv's short side is shorter than output.mkv's, run() raises before writing anything and
names both ways out: delete source.mkv, source.wav and the sidecar (source.info.json or
source.mkv.info.json, whichever is on disk) to fetch again, or delete output.mkv to accept the
smaller picture. A probe with no answer on either side skips the check. download raises the
same refusal (smaller_picture_refusal) in a run that builds any part of the dub, so a rebuild
stops before the GPU stages, and shipped_unchanged does not skip such a workdir, so every later
planned run stops there again. A run of transcript stages alone (`--only download transcribe
diarize`) writes no export, and its download does not refuse; without --force it does not fetch
over the smaller file either.

SUBTITLES ONLY (MuxStage(subs_only=True), the --subs-only run). The container carries the
original audio and the two subtitle tracks and never a dub: dub_ru.wav, the bed and the manifest
are neither muxed nor read by done(), so a leftover dub neither re-muxes the export nor reaches
it. The stamp records `tracks.dub` false, and nothing is cleaned. Such a run writes over no export
but its own: an output.mkv whose stamp does not say it shipped without a dub is refused
(subs_only_refusal), cleaned after mux or not.

The refusals, in the order run() raises them, all before anything is written: no ffmpeg; an
unknown dub_mix; --subs-only over an export that is not a dub-less one; no dub_ru.wav where
output.mkv is the only copy of the dub; no source.mkv; a source.mkv smaller than output.mkv; bed
mode with no bed; a dub with no manifest; a silent dub.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import time

import numpy as np
import soundfile as sf

from .. import host, report, timings, workdir
from ..pipeline import Context
from ..runreport import unrecovered_spans
from ..workdir import TRANSLATION_FINGERPRINT, replace_retry
from .synthesize import units_of

_MIX_SR = 48000
_DUCK_GAIN = 10 ** (-15 / 20)     # −15 dB under RU speech (VO standard)
_BED_GAIN = 1.0                   # bed at original level (ear 2026-07-17: no attenuation)
_ATTACK_S = 0.05                  # duck edge ramps
_RELEASE_S = 0.30
_MERGE_GAP_S = 1.0                # merge duck intervals closer than this (no phrase-rate pumping)
_GAIN_CAP_DB = 6.0                # dub loudness alignment is capped to ±6 dB
_PASS_FADE_S = 0.030              # bed↔original cross-fade at each passthrough edge: the two
                                  # sources differ in level AND spectrum, so a hard cut is a click
_PASS_MIN_S = 0.25                # a passthrough piece shorter than this is dropped — it cannot
                                  # carry a word, so all it contributes is a transient per edge


def _extract(src, dst, *, sr=_MIX_SR, ch=2) -> None:
    """Decode the FIRST audio track of `src` to a wav. Mapped explicitly: a:0 is the track
    mux_args ships as the original, and the loudness reference has to be that same track."""
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(src),
                    "-map", "0:a:0", "-vn", "-ac", str(ch), "-ar", str(sr),
                    "-c:a", "pcm_s16le", str(dst)],
                   check=True)


_CHUNK = 10_000_000

# Peak below which a finished dub is silence, not a quiet track. The broken dub of 2026-08-04
# peaked at -91.0 dBFS; the re-synthesized ones averaged -22 dBFS, so the bar sits far from both.
_SILENT_PEAK_DBFS = -60.0


def dub_peak_dbfs(path) -> float:
    """Peak level of a wav in dBFS, read in blocks; -inf for an all-zero or empty file."""
    peak = 0.0
    for block in sf.blocks(str(path), blocksize=1 << 20, dtype="float32", always_2d=True):
        if block.size:
            peak = max(peak, float(np.abs(block).max()))
    return 20 * float(np.log10(peak)) if peak > 0 else float("-inf")


GAIN_METHOD = "ebur128_integrated"
"""The `gain_method` the mux stamp carries: the dub's integrated loudness matched to the whole
original track's. A stamp without the key was aligned on RMS over the unit spans."""

_SILENT_LUFS = -70.0              # ebur128's absolute gate: a signal with no block above it reads
                                  # exactly this, which is "no loudness", not a quiet track


def parse_integrated_lufs(log: str) -> float | None:
    """The integrated loudness in the summary ffmpeg's ebur128 filter prints at the end of its
    log; None for a signal with no block above the absolute gate. Raises when there is no
    summary: a measurement that did not happen is not a quiet track."""
    found = re.findall(r"^\s*I:\s+(\S+) LUFS", log, re.M)
    if not found:
        raise RuntimeError("ffmpeg ebur128 printed no integrated loudness")
    value = float(found[-1])
    return value if value > _SILENT_LUFS else None             # nan compares False too


def integrated_lufs(path) -> float | None:
    """Integrated loudness of the first audio track of `path` (ffmpeg ebur128), None when it has
    none (parse_integrated_lufs)."""
    proc = subprocess.run(["ffmpeg", "-nostats", "-hide_banner", "-i", str(path),
                           "-map", "0:a:0", "-af", "ebur128=framelog=quiet", "-f", "null", "-"],
                          capture_output=True, text=True, encoding="utf-8", errors="replace")
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg ebur128 failed on {path}: {proc.stderr.strip()[-500:]}")
    return parse_integrated_lufs(proc.stderr)


def _lufs_text(lufs: float | None) -> str:
    return "silent" if lufs is None else f"{lufs:.1f} LUFS"


def loudness_gain(orig_lufs: float | None, dub_lufs: float | None) -> tuple[float, bool]:
    """(linear gain, capped): the static gain that brings the dub's integrated loudness to the
    original's, and whether the ±6 dB cap cut it short. (1.0, False) when either side has no
    measurable loudness — a silent original gives the dub nothing to match."""
    if orig_lufs is None or dub_lufs is None:
        return 1.0, False
    want = orig_lufs - dub_lufs
    db = float(np.clip(want, -_GAIN_CAP_DB, _GAIN_CAP_DB))
    return 10 ** (db / 20), db != want


def _duck_envelope(n: int, spans: list[tuple[int, int]]) -> np.ndarray:
    """Sample-exact gain envelope: 1.0 outside spans, _DUCK_GAIN inside, linear ramps."""
    env = np.ones(n, dtype="float32")
    if not spans:
        return env
    merged: list[list[int]] = []
    for a, b in sorted(spans):
        if merged and a - merged[-1][1] < int(_MERGE_GAP_S * _MIX_SR):
            merged[-1][1] = max(merged[-1][1], b)
        else:
            merged.append([a, b])
    atk, rel = int(_ATTACK_S * _MIX_SR), int(_RELEASE_S * _MIX_SR)
    down = np.linspace(1.0, _DUCK_GAIN, atk, dtype="float32")
    up = np.linspace(_DUCK_GAIN, 1.0, rel, dtype="float32")
    for a, b in merged:
        a0, b1 = max(0, a - atk), min(n, b + rel)
        env[max(0, a):min(n, b)] = np.minimum(env[max(0, a):min(n, b)], _DUCK_GAIN)
        seg = env[a0:max(0, a)]
        seg[:] = np.minimum(seg, down[-len(seg):] if len(seg) else seg)
        seg = env[min(n, b):b1]
        seg[:] = np.minimum(seg, up[:len(seg)])
    return env


def passthrough_mask(spans_sec, dub_spans, limit, *, sr=_MIX_SR) -> list[tuple[int, int]]:
    """Sample intervals where the ORIGINAL audio replaces the bed: the unrecovered-speech spans
    MINUS every interval the dub occupies, clipped to `limit` samples. Pure.

    Subtracting `dub_spans` is not tidiness. A unit's slot runs to the NEXT unit's start, so the
    unit BEFORE a hole is free to place audio into it, and swapping there would put the English
    original under Russian speech — the one thing this feature may never do. `dub_spans` is the
    same pre-atempo upper bound the duck envelope uses, i.e. a superset of the placed audio, so
    the subtraction errs toward keeping the bed.

    `spans_sec` must be the UNRECOVERED holes only. A recovered one has a dub over it by
    definition, and passing `holes` here would mask exactly where the pipeline succeeded.
    """
    out: list[tuple[int, int]] = []
    floor = int(_PASS_MIN_S * sr)
    for a_sec, b_sec in spans_sec or []:
        pieces = [(max(0, round(float(a_sec) * sr)), min(int(limit), round(float(b_sec) * sr)))]
        for da, db in dub_spans or []:
            cut: list[tuple[int, int]] = []
            for pa, pb in pieces:
                if db <= pa or da >= pb:                   # disjoint: the piece survives whole
                    cut.append((pa, pb))
                    continue
                if pa < da:
                    cut.append((pa, da))
                if db < pb:
                    cut.append((db, pb))
            pieces = cut
        out += [(a, b) for a, b in pieces if b - a >= floor]
    return sorted(out)


def _xfade(n: int, f: int) -> np.ndarray:
    """Weight of the ORIGINAL across an n-sample mask: 0→1 in, flat, 1→0 out. Linear, like every
    other ramp in this pipeline (the duck envelope here, assemble's clip fades)."""
    w = np.ones(n, dtype="float32")
    if f > 0:
        w[:f] = np.linspace(0.0, 1.0, f, dtype="float32")
        w[-f:] = np.linspace(1.0, 0.0, f, dtype="float32")
    return w


def swap_in_original(base: np.ndarray, patches, *, sr=_MIX_SR) -> float:
    """Cross-fade each (offset, original-slice) patch over `base` IN PLACE; returns seconds swapped.

    Strictly inside the mask: a sample outside every patch is not read, not written and not
    scaled, which is what makes "the rest of the mix did not move" checkable instead of hoped
    for. The one thing that still acts globally is run()'s peak guard — that is a property of the
    finished sum, and making it per-region would be a worse cure than the disease.
    """
    total = 0
    fade = int(_PASS_FADE_S * sr)
    for a, clip in patches or []:
        b = min(a + len(clip), len(base))
        n = b - a
        if n <= 0:
            continue
        w = _xfade(n, min(fade, n // 2))[:, None]
        seg = base[a:b]
        seg *= 1.0 - w
        seg += clip[:n] * w
        total += n
    return total / sr


FALLBACK_ENCODER = ("aac", "192k")
"""(codec, bitrate) the RU track is encoded with when this ffmpeg lacks the configured encoder:
the native aac encoder is part of every ffmpeg build."""


def encoder_available(name: str) -> bool:
    """Whether this ffmpeg lists `name` among its encoders (`ffmpeg -encoders`, second column)."""
    proc = subprocess.run(["ffmpeg", "-hide_banner", "-encoders"], capture_output=True,
                          text=True, encoding="utf-8", errors="replace")
    return any(line.split()[1:2] == [name] for line in proc.stdout.splitlines())


def mux_args(video, *, dub=None, subs=(), out, dub_mix: str,
             codec: str = "aac", bitrate: str = "192k") -> list[str]:
    """The complete ffmpeg argv for the final MKV, given only the tracks that EXIST.

    `dub` is the mixed RU wav or None; `subs` is an ordered sequence of (lang, path) whose
    lang is the 3-letter code stamped on the stream. Every optional track is added or omitted
    in ONE place — input, -map, codec, metadata and disposition together — which is the whole
    reason this is a function and not four `if`s scattered through run(): a -map that outlives
    its -i names an input that does not exist, and ffmpeg reports that as a stream-specifier
    error at the end of an hour-long run, not as a missing dub.

    Input indices are assigned as inputs are appended, so the subtitle inputs shift down by
    one when there is no dub. Pure — no filesystem, no ffmpeg; the caller decides what exists.

    Disposition is emitted ONLY alongside a dub. `-disposition:a:0 0` exists to un-default the
    ORIGINAL so a player picks the RU track; with no RU track it would ship an MKV whose sole
    audio stream is marked non-default, which some players then refuse to auto-select.
    """
    inputs = ["-i", str(video)]
    maps = ["-map", "0:v:0", "-map", "0:a:0"]
    codecs = ["-c:v", "copy", "-c:a:0", "copy"]
    meta = ["-metadata:s:a:0", "language=eng", "-metadata:s:a:0", "title=Original"]
    disp: list[str] = []
    idx = 1
    if dub is not None:
        inputs += ["-i", str(dub)]
        maps += ["-map", f"{idx}:a:0"]
        codecs += ["-c:a:1", codec]
        if codec == "aac":
            # fast coder, not the default twoloop: the encode was 94% of mux (575 of 621 s on a
            # 2.66 h video, 2026-10-29), fast is 4.8x quicker, and the ear found no difference
            codecs += ["-aac_coder:a:1", "fast"]
        else:
            codecs += ["-application:a:1", "audio"]        # libopus: music-and-speech tuning
        codecs += ["-b:a:1", bitrate]
        meta += ["-metadata:s:a:1", "language=rus",
                 "-metadata:s:a:1", f"title=Russian dub ({dub_mix})"]
        disp += ["-disposition:a:0", "0", "-disposition:a:1", "default"]
        idx += 1
    sub_meta: list[str] = []
    for k, (lang, path) in enumerate(subs):
        inputs += ["-i", str(path)]
        maps += ["-map", f"{idx}:0"]
        sub_meta += [f"-metadata:s:s:{k}", f"language={lang}"]
        idx += 1
    if subs:
        codecs += ["-c:s", "srt"]
    return (["ffmpeg", "-y", "-loglevel", "error"] + inputs + maps + codecs + meta + sub_meta
            + disp + ["-f", "matroska", str(out)])


_RAM_ARRAYS = 3                   # float32 48 kHz stereo tracks resident at mux's peak: dub, original
                                  # and bed, between the bed read and `del orig`


def ram_need(work) -> int:
    """Bytes of RAM one mux of this workdir holds at its peak — what a scheduler running several
    at once must find free before starting another. Derived from the video's duration; 0 when the
    duration is unknown, which lets the caller fall back to the concurrency cap alone. 3.01 GiB
    estimated against 2.92 GiB measured peak on a 46.6-min video (2026-10-30)."""
    return int(work.source_duration() * _MIX_SR * 2 * 4 * _RAM_ARRAYS)


def tracks_on_disk(work) -> dict[str, bool]:
    """Which optional tracks a mux run right now WOULD carry. The stamp's vocabulary."""
    return {"dub": work.dub_audio.exists(),
            "en_srt": work.en_srt.exists(),
            "ru_srt": work.ru_srt.exists()}


def gained_tracks(stamped, now) -> list[str]:
    """Tracks present NOW that the stamped mux did not carry — the re-mux trigger.

    UPGRADE-ONLY on purpose. A track that has VANISHED must NOT re-mux: the binaries in
    `work/<id>/` may be cleaned off disk after a successful mux, and hardlinked baselines in `work-exp/`
    can even arrive with an OLDER mtime than the output, so a symmetric comparison would
    silently strip the RU track out of an MKV that already shipped it. Losing a track is only
    ever an explicit operator act; gaining one is the pipeline finishing its job.
    """
    stamped = stamped or {}
    return sorted(k for k, v in (now or {}).items() if v and not stamped.get(k))


def shipped_stamp(work) -> dict:
    """The stamp of the mux that wrote output.mkv; {} when there is no output.mkv or its report
    holds none (unreadable, or no mux recorded)."""
    if not work.output.exists():
        return {}
    try:
        stamp = json.loads(work.report.read_text(encoding="utf-8"))["mux"]
    except (OSError, ValueError, KeyError, TypeError):
        return {}
    return stamp if isinstance(stamp, dict) else {}


REBUILD_STAGES = ("download", "synthesize", "verify", "assemble", "separate", "mux")
"""The stages that rebuild the dub of a workdir cleaned after mux, in pipeline order: the fetch of
the source the cleanup deleted, then everything from the unit wavs to the container. transcribe
and translate are left out, their text is still on disk."""


def rebuild_command(url: str) -> str:
    """The arguments of the run that rebuilds a cleaned workdir's dub, as a refusal prints them.

    An --only list and not a plain run: a planned run skips a shipped video whose translation
    has not changed, and that is the workdir these refusals are raised on."""
    return f"-m overdub {url} --only {' '.join(REBUILD_STAGES)}"


def dubless_command(url: str) -> str:
    """The arguments of the run that ships a video without a dub once its output.mkv has been
    deleted, as mux's refusal prints them: the fetch of the source and the mux, with none of
    the stages that would build a dub from the translation in between."""
    return f"-m overdub {url} --only download mux"


def smaller_picture(work) -> tuple[tuple[int, int], tuple[int, int]] | None:
    """((width, height) of output.mkv, (width, height) of source.mkv) when the fetched picture
    is smaller than the shipped one, else None.

    Smaller means a shorter short side. Both sizes come from one probe of the file itself:
    WorkDir.source_size reads the sidecar of the new fetch, which says nothing of output.mkv.
    No source.mkv or output.mkv, or a probe with no answer on either side, is no check at all."""
    if not (work.source_video.exists() and work.output.exists()):
        return None
    new = workdir.probe_video_size(work.source_video)
    old = workdir.probe_video_size(work.output)
    if new is None or old is None:
        return None
    return (old, new) if min(new) < min(old) else None


def smaller_picture_refusal(work, url: str) -> str | None:
    """The one-line refusal download and mux raise while source.mkv is smaller than output.mkv,
    or None when it is not (smaller_picture). Both stages raise the same text: download stops a
    rebuild before the GPU stages, mux guards the export when download did not run.

    The way out that fetches again names every sidecar on disk beside the two sources: the
    smaller fetch wrote one, and left behind it would describe that fetch's picture as the one
    in output.mkv (WorkDir.source_size), a false low resolution in every later run.json. The
    next fetch writes its own."""
    smaller = smaller_picture(work)
    if smaller is None:
        return None
    (ow, oh), (nw, nh) = smaller
    names = [work.source_video.name, work.source_audio.name,
             *(p.name for p in work.info_paths if p.exists())]
    return (f"{work.source_video.name} is smaller than the picture in {work.output.name} "
            f"({ow}x{oh} → {nw}x{nh}) — refusing to go on; {work.output.name} is left as it was. "
            f"To fetch the source again, delete {', '.join(names[:-1])} and {names[-1]} and run "
            f"`{rebuild_command(url)}` (while the sources are on disk this refusal repeats). "
            f"To accept the smaller picture, delete {work.output.name} and run the same command")


def subs_only_refusal(work, url: str) -> str | None:
    """Why a --subs-only run must not write over this workdir's output.mkv, or None when it may.

    It may when there is no output.mkv, or when the stamp of the mux that wrote it says it
    shipped without a dub — a second --subs-only run over its own export. Every other export is
    refused: one whose stamp says it carries a dub, cleaned after mux or not, and one with no
    readable stamp, which may be either. A shipped dub is never replaced by a dub-less export.
    assemble raises this before writing its srt tracks, mux before writing anything."""
    if not work.output.exists() or (shipped_tracks(work) or {}).get("dub") is False:
        return None
    return (f"{work.output.name} carries a dub (or its mux stamp does not say it shipped without "
            f"one) — --subs-only refuses to replace it with a dub-less container; "
            f"{work.output.name} is left as it was. To ship this video with subtitles only, "
            f"delete {work.output.name} (and, if the workdir was cleaned after mux, fetch the "
            f"source again with `-m overdub {url} --only download`), then run the same command")


def shipped_tracks(work) -> dict | None:
    """The `tracks` stamp of the mux that wrote output.mkv: which optional tracks that container
    carries. None when there is no output.mkv or its report holds no stamp (written before
    2026-07-28, or unreadable) — unknown, never "no tracks"."""
    tracks = shipped_stamp(work).get("tracks")
    return tracks if isinstance(tracks, dict) else None


FINGERPRINT = TRANSLATION_FINGERPRINT
"""Key of the mux stamp that records which translation.json the shipped dub was built from: the
fingerprint synthesize wrote into the manifest it rendered, copied by built_from() when
assemble's stamp names the same one. Once the cleanup has deleted that manifest, the stamp is
the only record of it."""


def built_from(work, man: dict) -> str | None:
    """The fingerprint of the translation the dub about to be muxed was BUILT from, or None when
    nothing on disk says which one that was.

    Never the fingerprint of translation.json as it reads now: a translation built again after
    the dub was synthesized — before an `--only mux`, or between assemble and mux — is not what
    the container speaks, and stamped as such it would be skipped as shipped for good. The
    answer is the one synthesize left in the manifest, for the document it rendered.

    None in three cases, and a stamp with None is rebuilt by the next planned run rather than
    trusted. The manifest names no translation: it was written before synthesize recorded one.
    Or dub_ru.wav was not assembled from this manifest: assemble stamps the units_key it read,
    and a manifest that synthesize has rewritten since carries another — its fingerprint
    describes unit wavs that are not in the dub yet. Or assemble read another translation than
    synthesize did, or names none: assemble is what writes the two subtitle tracks, and
    units_key does not see them — it covers text_tts, so a translation changed in text_ru
    alone and synthesized again keeps its units_key while ru.srt still carries the old text.

    The stage gates close that last case without --force: synthesize runs when the manifest's
    fingerprint differs from translation.json's and the run would render no unit (it re-stamps
    the manifest), assemble runs when the manifest's fingerprint differs from the one it read
    there last time and writes ru.srt and dub_ru.wav again, and the newer dub_ru.wav re-muxes
    under a matching pair. A fingerprint missing on either side of a gate wakes nothing there.
    So on a workdir kept by clean_after_mux off, a None stamped because the translation was
    built again between synthesize and assemble is replaced by the next run's mux.
    """
    fingerprint = man.get(FINGERPRINT)
    if not isinstance(fingerprint, str):
        return None
    try:
        assembled = json.loads(work.report.read_text(encoding="utf-8"))["assemble"]
        units = assembled["units_key"]
        same_units = units is not None and units == man["units_key"]
        same_text = assembled[FINGERPRINT] == fingerprint
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return fingerprint if same_units and same_text else None


def shipped_unchanged(work) -> str | None:
    """Why a planned run has nothing to do for this workdir, or None when it has work to do.

    Nothing to do means: output.mkv carries a dub, the mux that wrote it cleaned the workdir,
    and translation.json still reads as the text that dub was built from. The stage gates
    cannot say this — download and synthesize find none of their files and read as not done —
    so the drivers ask here before any stage, and only for a run with no --only and no --force.

    Decided on the stamp, not on which binaries are on disk: a transcript sweep run with --only
    fetches source.mkv again, and that does not turn a shipped dub into an unfinished one. The
    one exception is the picture of that source.mkv, below.

    translate.pending outranks it: a video being translated again is not finished whatever its
    fingerprint says, and the hold on its stages is what handles it. So does a fetched source.mkv
    smaller than output.mkv (smaller_picture): a rebuild refused on it is not finished either,
    and the planned run goes on to download, which raises the same refusal again.

    A stamp written before the fingerprint existed has no such key. That workdir is taken as
    shipped from the translation it holds now, and the key is WRITTEN into the stamp here — the
    one side effect of this function — so the next change of the text is seen. A key that is
    present and null is a different thing: that mux found nothing naming the translation its
    dub was built from (built_from), nothing vouches for the dub, and the video is rebuilt.
    """
    stamp = shipped_stamp(work)
    tracks = stamp.get("tracks")
    if (stamp.get("cleaned") is not True or not isinstance(tracks, dict)
            or tracks.get("dub") is not True or work.translate_pending.exists()
            or smaller_picture(work) is not None):
        return None
    now = work.translation_fingerprint()
    if now is None:
        return None
    if FINGERPRINT not in stamp:
        rep = report.load(work.report)
        rep["mux"][FINGERPRINT] = now
        report.save(work.report, rep)
        return (f"dub already shipped in {work.output.name}; its mux stamp named no translation, "
                f"so the fingerprint of the {work.translation.name} on disk is recorded as the "
                f"text it was built from — nothing run")
    if stamp[FINGERPRINT] != now:
        return None
    return (f"dub already shipped in {work.output.name} and {work.translation.name} has not "
            f"changed since — nothing run (--force rebuilds it)")


class MuxStage:
    name = "mux"

    def __init__(self, *, subs_only: bool = False, force: bool = False) -> None:
        # subs_only: ship the original audio and the subtitle tracks, never a dub, whatever
        # dub_ru.wav and the manifest left on disk say. force: re-mux in that mode even when the
        # container is current — the --subs-only list runs with the pipeline's force off.
        self.subs_only = subs_only
        self.force = force

    def tracks(self, work) -> dict[str, bool]:
        """The optional tracks this mux carries: those on disk, without the dub in --subs-only."""
        tracks = tracks_on_disk(work)
        if self.subs_only:
            tracks["dub"] = False
        return tracks

    def done(self, ctx: Context) -> bool:
        if not ctx.work.output.exists():
            return False
        if self.subs_only:
            return not self.force and self._subs_only_current(ctx.work)
        try:                                               # make-style freshness: a re-assembled
            for dep in (ctx.work.dub_audio, ctx.work.source_bed,    # dub, a new bed or a
                        ctx.work.en_srt, ctx.work.ru_srt):          # rewritten srt re-muxes
                if dep.exists() and dep.stat().st_mtime > ctx.work.output.stat().st_mtime:
                    print(f"       [info] mux: {dep.name} newer than output.mkv — re-muxing",
                          file=sys.stderr)
                    return False
        except OSError:
            return False
        try:
            rep = json.loads(ctx.work.report.read_text(encoding="utf-8"))
            stamp = rep.get("mux") or {}
        except Exception:
            return True                                    # legacy/torn report → keep old gate
        # BEFORE the manifest read, which is the point: a degraded workdir has no manifest, and
        # the old order (read the manifest first, let its absence fall into `except: pass`)
        # would skip every gate below it — i.e. a dub-less output.mkv would stay forever even
        # once the dub arrived. mtime covers the common case; this covers an artifact that
        # arrives with an older mtime (a hardlinked baseline).
        gained = gained_tracks(stamp.get("tracks"), tracks_on_disk(ctx.work))
        if stamp.get("tracks") is not None and gained:
            print(f"       [info] mux: {', '.join(gained)} now present — re-muxing",
                  file=sys.stderr)
            return False
        # Original-audio passthrough lands in the finished MIX while moving no mtime, no track
        # set, no synth_key and no dub_mix — so without a gate here an output.mkv muxed before
        # 2026-08-06 keeps playing the bed over its uncovered speech and still reads as current.
        # Absent key = muxed before the feature existed, so it re-muxes ONCE and gains the stamp
        # (assemble's atempo_floor gate, same shape). Gated on the video actually HAVING uncovered
        # speech, because otherwise every workdir on disk would re-encode a multi-GB container to
        # produce a byte-identical file. A stamped 0.0 is a real answer and never churns.
        if (ctx.cfg.dub_mix == "bed" and "orig_passthrough_sec" not in stamp
                and unrecovered_spans(ctx.work)):
            print("       [info] mux: uncovered speech plays the bed in this output — re-muxing "
                  "with the original passed through", file=sys.stderr)
            return False
        try:
            man = json.loads(ctx.work.seg_manifest.read_text(encoding="utf-8"))
        except Exception:
            return True                                    # no manifest → nothing else to gate on
        if stamp.get("dub_mix") != ctx.cfg.dub_mix:
            print(f"       [info] mux: dub_mix changed ({stamp.get('dub_mix')} → "
                  f"{ctx.cfg.dub_mix}) — re-muxing", file=sys.stderr)
            return False
        if stamp.get("synth_key") and stamp["synth_key"] != man.get("synth_key"):
            print("       [info] mux: manifest synth_key changed — re-muxing", file=sys.stderr)
            return False
        return True

    def _subs_only_current(self, work) -> bool:
        """--subs-only: output.mkv is a dub-less export of the subtitle tracks on disk now.

        The dub, the bed and the manifest are not read: this mode ships none of them, so a
        leftover dub_ru.wav must neither re-mux the container on every run nor count as a track
        it carries. An export that carries a dub, or has no readable stamp, is not current, and
        run() refuses it (subs_only_refusal)."""
        tracks = shipped_tracks(work)
        if tracks is None or tracks.get("dub") is not False:
            return False
        try:
            for dep in (work.en_srt, work.ru_srt):
                if dep.exists() and dep.stat().st_mtime > work.output.stat().st_mtime:
                    print(f"       [info] mux: {dep.name} newer than output.mkv — re-muxing",
                          file=sys.stderr)
                    return False
        except OSError:
            return False
        gained = gained_tracks(tracks, self.tracks(work))
        if gained:
            print(f"       [info] mux: {', '.join(gained)} now present — re-muxing",
                  file=sys.stderr)
            return False
        return True

    def run(self, ctx: Context) -> None:
        cfg = ctx.cfg
        t0 = time.perf_counter()
        if shutil.which("ffmpeg") is None:
            raise RuntimeError("ffmpeg not found on PATH — required for mux. "
                               "Install ffmpeg; overdub does not auto-install.")
        w = ctx.work
        video = w.source_video
        if cfg.dub_mix not in ("replace", "duck", "bed"):
            raise ValueError(f"unknown dub_mix: {cfg.dub_mix!r}")
        tracks = self.tracks(w)
        refusal = subs_only_refusal(w, ctx.url) if self.subs_only else None
        if refusal:
            # ahead of the check below, whose exception for a dub deleted by hand beside its
            # manifest would let a dub-less export replace a dubbed one this mode never removed
            raise RuntimeError(refusal)
        if not tracks["dub"]:
            # Degrading here would not lose a track, it would DESTROY one: the container about
            # to be replaced is the only place the dub still exists. Raised before anything is
            # written, like the silent-dub gate below, and ahead of the missing-source check, so
            # that a cleaned workdir gets the one message that covers both of its missing files.
            # A workdir cleaned after mux stays one until a mux with a dub writes a new stamp:
            # neither a re-fetched source.mkv nor a manifest that synthesize has already
            # rewritten puts the dub back on disk — a rebuild that stopped before assemble
            # finished has both. Read off the stamp's own `cleaned`, and off a dubbed export
            # with no manifest for a workdir emptied by hand. An export with NO readable stamp
            # is refused as well, whatever else is on disk: report.json gone or torn leaves
            # nothing to say the container is dub-less, and unknown is not dub-less. Two exports
            # are replaced: one whose stamp says it shipped without a dub, and one whose dub was
            # deleted by hand beside its manifest where no cleanup ran — that still drops the
            # track.
            stamp = shipped_stamp(w)
            shipped = (shipped_tracks(w) or {}).get("dub")
            by_hand = (shipped is True and stamp.get("cleaned") is not True
                       and w.seg_manifest.exists())
            if w.output.exists() and shipped is not False and not by_hand:
                raise RuntimeError(
                    f"dub_ru.wav is missing while {w.output.name} is the only copy of the dub "
                    f"(the workdir was cleaned after mux, or its mux stamp does not say the "
                    f"export shipped without one) — a re-mux now would replace it with a "
                    f"dub-less container. {w.output.name} is left as it was. To keep a dub, "
                    f"rebuild it: `{rebuild_command(ctx.url)}` (download fetches "
                    f"{w.source_video.name} again when it is gone, and the stages from "
                    f"synthesize to mux build the new dub). To ship the video without a dub, "
                    f"delete {w.output.name} and run `{dubless_command(ctx.url)}`: no stage of "
                    f"that run builds a dub, and mux ships the tracks the workdir has. A run "
                    f"without --only is not that run: where {w.translation.name} still has "
                    f"text, it builds a new dub")
        if not video.exists():
            # the ONE hard input: without a video stream there is no container to degrade into.
            # output.mkv does not stand in for it, whatever it carries.
            raise RuntimeError(f"mux input missing: {w.source_video} — run download first")
        refusal = smaller_picture_refusal(w, ctx.url)
        if refusal:
            raise RuntimeError(refusal)
        # Only behind a shipped dub: a dub-less mux is a video whose dub is still to come, and
        # that dub is built from exactly the files the cleanup deletes.
        clean = bool(cfg.clean_after_mux and tracks["dub"])
        subs = [(lang, p) for lang, p in (("eng", w.en_srt), ("rus", w.ru_srt)) if p.exists()]
        missing = [name for name, present in (("dub_ru.wav", tracks["dub"]),
                                              ("en.srt", tracks["en_srt"]),
                                              ("ru.srt", tracks["ru_srt"]))
                   if not present and not (self.subs_only and name == "dub_ru.wav")]
        if missing:
            print(f"       [warn] mux: DEGRADED — {', '.join(missing)} missing; the MKV ships "
                  f"without {'those tracks' if len(missing) > 1 else 'that track'}",
                  file=sys.stderr)
        if tracks["dub"]:
            if cfg.dub_mix == "bed" and not w.source_bed.exists():
                raise RuntimeError(
                    "source_bed.wav missing — run separate before mux (dub_mix=bed)")
            if not w.seg_manifest.exists():
                # INCONSISTENT, not missing: a dub exists, so the unit spans that decide the
                # duck envelope and the loudness reference must exist too. Guessing them would
                # ship a wrongly-mixed track, which is the one thing degrading may not do.
                raise RuntimeError("segments/manifest.json missing while dub_ru.wav exists — "
                                   "re-run synthesize/assemble (mux needs the unit spans)")
            man = json.loads(w.seg_manifest.read_text(encoding="utf-8"))
            fingerprint = built_from(w, man)
            # A silent dub is INCONSISTENT too, and it must raise rather than degrade: degrading
            # would re-mux a dub-less container over an output.mkv that may carry the good dub.
            # Raising before the tmp is written leaves any existing export exactly as it was.
            # Whatever the cause (missing unit wavs, all-empty text_tts, a broken mix), this is
            # the last point where refusing still protects the export.
            peak_db = dub_peak_dbfs(w.dub_audio)
            if peak_db < _SILENT_PEAK_DBFS:
                raise RuntimeError(
                    f"dub_ru.wav is silent (peak {peak_db:.1f} dBFS) — refusing to mux it; "
                    f"{w.output.name} is left as it was. Check assemble's flags in report.json "
                    f"and re-run assemble once the unit wavs are back")
        else:
            man = {}
            fingerprint = None
        codec, bitrate = cfg.dub_codec, cfg.dub_bitrate
        if tracks["dub"] and codec != "aac" and not encoder_available(codec):
            codec, bitrate = FALLBACK_ENCODER
            print(f"       [warn] mux: ffmpeg has no {cfg.dub_codec} encoder — the RU track is "
                  f"encoded {codec} {bitrate} instead", file=sys.stderr)

        dub48 = w.root / "_mix_dub48.wav"
        orig48 = w.root / "_mix_orig48.wav"
        bed48 = w.root / "_mix_bed48.wav"
        mix_wav = w.root / "_mix_ru.wav"
        gain = 1.0
        orig_lufs = dub_lufs = None
        capped = False
        peak_limit_db = 0.0
        pass_sec = 0.0
        pass_patches: list[tuple[int, np.ndarray]] = []
        try:
            if tracks["dub"]:
                # Each extraction wav is deleted as soon as it is in memory, not in the finally:
                # nothing reads it again, and on a long video the three together are gigabytes
                # of scratch that would otherwise sit on disk through the whole encode — times
                # the number of muxes running at once. The finally still covers the error path.
                # Both loudness values are read off these 48 kHz stereo extractions, the signals
                # that enter the mix: ebur128 sums channel energies, so the mono dub measured
                # before its upmix would read quieter than the stereo track it becomes.
                _extract(w.dub_audio, dub48)               # 24k mono → 48k stereo
                dub, _ = sf.read(str(dub48), dtype="float32")
                dub_lufs = integrated_lufs(dub48)
                dub48.unlink()
                _extract(video, orig48)                    # original: gain reference (+ duck base)
                orig, _ = sf.read(str(orig48), dtype="float32")
                orig_lufs = integrated_lufs(orig48)
                orig48.unlink()

                # duck intervals = unit spans EXTENDED to the placed audio: the slot-fill
                # neutral branch deliberately spills RU past the span into the free gap, and
                # that tail must not ride over full-level EN. samples/man_sr is the pre-atempo
                # upper bound (atempo only shortens; overshoot lands in the next ducked span).
                man_sr = man.get("sample_rate") or _MIX_SR
                spans = []
                for u in units_of(man):
                    if (u.get("samples") or 0) > 0:
                        end_sec = max(u["end"], u["start"] + u["samples"] / man_sr)
                        spans.append((round(u["start"] * _MIX_SR), round(end_sec * _MIX_SR)))
                gain, capped = loudness_gain(orig_lufs, dub_lufs)
                dub *= gain                                # before anything is added under it
                if cfg.dub_mix == "bed":
                    _extract(w.source_bed, bed48)
                    base = sf.read(str(bed48), dtype="float32")[0]
                    bed48.unlink()
                    # The passthrough slices are cut out HERE, while orig is still in memory: they
                    # are seconds of audio against a whole track, and the `del` below is what keeps
                    # a 40-minute video from holding two full copies of it.
                    #
                    # bed ONLY, and by decision rather than by omission. Under `duck` the base
                    # already IS the original and no unit span covers an unrecovered hole, so it
                    # plays there at full level already — the swap would be a no-op on top of a
                    # behaviour that is correct by construction. Under `replace` the original is
                    # deliberately absent, and letting it back in for some spans would make the
                    # mode mean two things at once.
                    pass_patches = [(a, orig[a:b].copy()) for a, b in
                                    passthrough_mask(unrecovered_spans(w), spans, len(orig))]
                    del orig
                else:
                    base = orig

                n = max(len(base), len(dub))               # the dub may outlast the video
                if len(base) < n:
                    base = np.vstack([base, np.zeros((n - len(base), base.shape[1]), "float32")])
                if len(dub) < n:
                    dub = np.vstack([dub, np.zeros((n - len(dub), dub.shape[1]), "float32")])

                if cfg.dub_mix == "replace":
                    mix = dub
                elif cfg.dub_mix == "duck":
                    np.multiply(base, _duck_envelope(n, spans)[:, None], out=base)   # in place
                    base += dub
                    mix = base
                else:                                      # bed
                    base *= _BED_GAIN
                    pass_sec = swap_in_original(base, pass_patches)
                    base += dub
                    mix = base
                peak = 0.0                                 # chunked: no full |mix| copy
                flat = mix.reshape(-1)
                for i in range(0, flat.size, _CHUNK):
                    c = flat[i:i + _CHUNK]
                    peak = max(peak, float(c.max(initial=0.0)), float(-c.min(initial=0.0)))
                if peak > 0.99:                            # summing headroom guard
                    mix *= 0.99 / peak
                    peak_limit_db = round(20 * float(np.log10(0.99 / peak)), 2)
                sf.write(str(mix_wav), mix, _MIX_SR, format="WAV", subtype="PCM_16")
                del base, dub, mix, flat

            tmp = w.output.with_suffix(".mkv.tmp")
            argv = mux_args(video, dub=(mix_wav if tracks["dub"] else None),
                            subs=subs, out=tmp, dub_mix=cfg.dub_mix, codec=codec, bitrate=bitrate)
            # the dub's encode is single-threaded and nearly all of this stage's wall clock, so it
            # goes to the P-cores rather than wherever the scheduler happens to put it
            proc = subprocess.Popen(argv)
            try:
                host.pin(proc, host.performance_mask())
                proc.wait()
            except BaseException:
                # what subprocess.run does and a bare Popen does not: an interrupt here would
                # otherwise leave ffmpeg encoding on its own, holding the mix wav and the tmp
                # open, and the finally's unlink of them would raise over the interrupt itself
                proc.kill()
                proc.wait()
                raise
            if proc.returncode != 0:
                raise subprocess.CalledProcessError(proc.returncode, argv)
            # artifact flips BEFORE the stamp (assemble's "done-gate flips LAST" discipline):
            # a crash between them leaves new-mkv + old-stamp → harmless idempotent re-mux;
            # stamp-first would ship the OLD mix labeled as the new mode after a failed swap
            replace_retry(tmp, w.output)
            rep = report.load(w.report)
            rep["mux"] = {"dub_mix": cfg.dub_mix, "synth_key": man.get("synth_key"),
                          # what the container ACTUALLY carries. done() re-muxes on a gained
                          # track, and run.json reads it to list the tracks a dub-less export
                          # lacks in `degraded` — the export name is unchanged, so this stamp is
                          # the only record. A --subs-only export lacks its dub by design, and
                          # run.json leaves `no_dub` out for it (assemble.subs_only)
                          "tracks": tracks,
                          # The encoder and bitrate the RU track was actually encoded with, after
                          # the fallback for a missing encoder; None when no dub was mixed.
                          # done() does not read them: a new codec reaches an export via --force.
                          "dub_codec": codec if tracks["dub"] else None,
                          "dub_bitrate": bitrate if tracks["dub"] else None,
                          "dub_gain_db": (round(20 * float(np.log10(gain)), 2)
                                          if tracks["dub"] else None),
                          # What the gain was computed from, and what kept the RU track off the
                          # original's loudness: the cap cut the gain short, or the peak guard
                          # scaled the finished mix down (dB, 0.0 when it did not fire). None
                          # throughout when no dub was mixed; the lufs keys are also None for a
                          # side with no measurable loudness, which leaves the gain at 1.0.
                          "orig_lufs": orig_lufs,
                          "dub_lufs": dub_lufs,
                          "gain_method": GAIN_METHOD if tracks["dub"] else None,
                          "gain_capped": capped if tracks["dub"] else None,
                          "peak_limit_db": peak_limit_db if tracks["dub"] else None,
                          # How much of this container plays the ENGLISH original because the ASR
                          # lost the speech there. Reported for the same reason the degraded
                          # `tracks` stamp is: the export name is unchanged, so without this a
                          # silent VISUAL failure is merely traded for a silent audible one. 0.0
                          # is a real answer (nothing to pass through, or a mode that does not do
                          # it); None means no dub was mixed at all. It also gates done() below.
                          "orig_passthrough_sec": (round(pass_sec, 1) if tracks["dub"] else None),
                          "orig_passthrough_spans": (len(pass_patches) if tracks["dub"] else None),
                          # Written BEFORE the cleanup below deletes anything: from that moment
                          # this container is the only copy of its dub, and a later mux that
                          # finds no dub_ru.wav has to know that whatever else has come back to
                          # the workdir since. Stamped after the deletion, a crash between the
                          # two would leave a cleaned workdir that does not say so.
                          "cleaned": clean,
                          # Which translation the shipped dub speaks. The cleanup deletes the
                          # manifest that used to answer this, and shipped_unchanged() reads it
                          # to tell a finished video from one whose text has changed since.
                          # None: no dub was mixed, or nothing names the translation it was
                          # built from.
                          FINGERPRINT: fingerprint}
            report.save(w.report, rep)
        finally:
            for p in (dub48, orig48, bed48, mix_wav, w.output.with_suffix(".mkv.tmp")):
                p.unlink(missing_ok=True)
        # The whole wall is work: the extractions, the mix and the encode all grow with the video.
        timings.record_stage_detail(ctx.work, "mux", work_sec=round(time.perf_counter() - t0, 3))
        if tracks["dub"]:
            print(f"       loudness: original {_lufs_text(orig_lufs)}, dub {_lufs_text(dub_lufs)} → "
                  f"gain {20 * float(np.log10(gain)):+.1f} dB"
                  + (" (capped at ±6 dB)" if capped else "")
                  + (f", peak guard {peak_limit_db:+.1f} dB" if peak_limit_db else ""))
        if pass_sec:
            print(f"       {len(pass_patches)} span(s) / {pass_sec:.1f}s of uncovered speech play "
                  f"the ENGLISH original instead of the bed")
        shipped = ("dub_mix=" + cfg.dub_mix if tracks["dub"]
                   else "subtitles only" if self.subs_only else "NO DUB")
        print(f"       → {w.output.name} ({shipped}, subs: "
              f"{'+'.join(lang for lang, _ in subs) or 'none'})")
        # LAST, after the container and its stamp are both in place: until then every one of
        # these files is still an input to a retry.
        if clean:
            removed, failed = w.clean_after_mux()
            if removed:
                print(f"       cleaned: {', '.join(removed)}")
            for why in failed:
                print(f"       [warn] mux: could not clean {why}", file=sys.stderr)
