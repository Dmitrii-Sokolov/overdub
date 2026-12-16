"""Unit tests for the mux TRACK SET and the dub's encoder — no ffmpeg, no real media.

Run: .venv-asr/Scripts/python.exe -X utf8 tests/test_mux_tracks.py   (or via pytest)

Contract: only source.mkv is required. The dub and the two subtitle tracks are optional, and a
missing one is omitted END TO END — input, -map, codec, metadata and disposition together. The
failure this guards is specific: a -map that outlives its -i names an input that does not
exist, and ffmpeg reports that as a stream-specifier error at the END of an hour-long run,
which reads as "mux is broken", not as "there was no dub".

The full-track case is pinned VERBATIM against the argv that shipped before the tracks became
optional. That is the whole safety argument for the refactor: the normal path must be
byte-identical, or every muxed video since 2026-07-15 stops being comparable to the next one.
One deliberate change since: the dub's AAC encoder runs `-aac_coder fast` (2026-10-30, ear
verdict: no audible difference from twoloop at 192k). The encoder and bitrate are config keys
since 2026-12-13 (`dub_codec`, `dub_bitrate`), and their default is Opus 128k since 2026-12-16;
`_SHIPPED` stays the aac-fast 192k argv, which is also the fallback. An encoder this ffmpeg lacks
falls back to aac-fast 192k, and the mux stamp names the encoder used; those run() tests fake
the extractions with tones and the encode with a recorder.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from overdub.config import Config                                    # noqa: E402
from overdub.pipeline import Context                                 # noqa: E402
from overdub.stages import mux as mux_mod                            # noqa: E402
from overdub.stages.mux import (MuxStage, gained_tracks, mux_args,   # noqa: E402
                                tracks_on_disk)
from overdub.workdir import WorkDir                                  # noqa: E402

V, D, EN, RU, OUT = "src.mkv", "mix.wav", "en.srt", "ru.srt", "out.mkv.tmp"
ALL_SUBS = [("eng", EN), ("rus", RU)]

# The exact command mux.run builds for a complete workdir: the argv from before the tracks became
# optional plus the one deliberate change since, `-aac_coder:a:1 fast` (2026-10-30). An export
# muxed before that date was encoded with the default twoloop coder, not with this list. It is
# the argv at dub_codec "aac" and dub_bitrate "192k", the fallback encoder; an export muxed at
# the defaults since 2026-12-16 carries an Opus 128k track instead.
_SHIPPED = [
    "ffmpeg", "-y", "-loglevel", "error",
    "-i", V, "-i", D, "-i", EN, "-i", RU,
    "-map", "0:v:0", "-map", "0:a:0", "-map", "1:a:0", "-map", "2:0", "-map", "3:0",
    "-c:v", "copy", "-c:a:0", "copy", "-c:a:1", "aac", "-aac_coder:a:1", "fast", "-b:a:1", "192k",
    "-c:s", "srt",
    "-metadata:s:a:0", "language=eng", "-metadata:s:a:0", "title=Original",
    "-metadata:s:a:1", "language=rus",
    "-metadata:s:a:1", "title=Russian dub (bed)",
    "-metadata:s:s:0", "language=eng", "-metadata:s:s:1", "language=rus",
    "-disposition:a:0", "0", "-disposition:a:1", "default",
    "-f", "matroska", OUT,
]


def _args(*, dub=D, subs=ALL_SUBS, mix="bed") -> list[str]:
    return mux_args(V, dub=dub, subs=subs, out=OUT, dub_mix=mix)


def _map_indices(cmd: list[str]) -> list[int]:
    return [int(cmd[i + 1].split(":")[0]) for i, tok in enumerate(cmd) if tok == "-map"]


def _n_inputs(cmd: list[str]) -> int:
    return sum(1 for tok in cmd if tok == "-i")


# --- the normal path may not move ---------------------------------------------
def test_full_track_set_is_byte_identical_to_the_shipped_command() -> None:
    assert _args() == _SHIPPED


def test_dub_mix_reaches_the_track_title() -> None:
    assert "title=Russian dub (duck)" in _args(mix="duck")


# --- the dub's encoder ----------------------------------------------------------
def _codec_args(cmd: list[str]) -> list[str]:
    start = cmd.index("-c:a:1")
    return cmd[start:cmd.index("-b:a:1") + 2]


def test_the_fallback_encoder_is_the_shipped_argv() -> None:
    codec, bitrate = mux_mod.FALLBACK_ENCODER
    cmd = mux_args(V, dub=D, subs=ALL_SUBS, out=OUT, dub_mix="bed", codec=codec, bitrate=bitrate)
    assert cmd == _SHIPPED


def test_the_defaults_are_opus_at_128k() -> None:
    cfg = Config()
    cmd = mux_args(V, dub=D, subs=ALL_SUBS, out=OUT, dub_mix="bed",
                   codec=cfg.dub_codec, bitrate=cfg.dub_bitrate)
    assert _codec_args(cmd) == ["-c:a:1", "libopus", "-application:a:1", "audio",
                                "-b:a:1", "128k"]
    assert cmd[:cmd.index("-c:a:1")] == _SHIPPED[:_SHIPPED.index("-c:a:1")]
    assert cmd[cmd.index("-b:a:1") + 2:] == _SHIPPED[_SHIPPED.index("-b:a:1") + 2:]


def test_opus_runs_the_audio_application_and_no_aac_coder() -> None:
    cmd = mux_args(V, dub=D, subs=ALL_SUBS, out=OUT, dub_mix="bed",
                   codec="libopus", bitrate="128k")
    assert _codec_args(cmd) == ["-c:a:1", "libopus", "-application:a:1", "audio",
                                "-b:a:1", "128k"]
    assert not [t for t in cmd if t.startswith("-aac_coder")]


def test_aac_keeps_the_fast_coder_at_any_bitrate() -> None:
    cmd = mux_args(V, dub=D, subs=ALL_SUBS, out=OUT, dub_mix="bed", codec="aac", bitrate="256k")
    assert _codec_args(cmd) == ["-c:a:1", "aac", "-aac_coder:a:1", "fast", "-b:a:1", "256k"]
    assert "-application:a:1" not in cmd


def test_config_refuses_a_codec_outside_the_list() -> None:
    with tempfile.TemporaryDirectory() as td:
        path = Path(td) / "overdub.toml"
        path.write_text('dub_codec = "mp3"\n', encoding="utf-8")
        with pytest.raises(ValueError, match="dub_codec"):
            Config.load(path)
        path.write_text("dub_bitrate = 128\n", encoding="utf-8")
        with pytest.raises(ValueError, match="dub_bitrate"):   # ffmpeg's argv takes strings only
            Config.load(path)
        path.write_text('dub_codec = "libopus"\ndub_bitrate = "128k"\n', encoding="utf-8")
        cfg = Config.load(path)
    assert (cfg.dub_codec, cfg.dub_bitrate) == ("libopus", "128k")


_ENCODERS = """Encoders:
 V..... = Video
 ------
 A....D aac                  AAC (Advanced Audio Coding)
 A....D aac_mf               AAC via MediaFoundation (codec aac)
 A..X.D opus                 Opus
"""


def test_encoder_available_reads_the_name_column(monkeypatch) -> None:
    monkeypatch.setattr(mux_mod.subprocess, "run",
                        lambda argv, **kw: subprocess.CompletedProcess(argv, 0, _ENCODERS, ""))
    assert mux_mod.encoder_available("aac") is True
    assert mux_mod.encoder_available("libopus") is False   # the native "opus" is another one
    assert mux_mod.encoder_available("AAC") is False       # a description word is not a name


# --- run(): the encoder used, the fallback and its stamp -------------------------
SR = 24000
URL = "https://youtu.be/aaaaaaaaaaa"


def _dub_workdir(td: str, codec: str, bitrate: str) -> Context:
    work = WorkDir.for_url(URL, Path(td))
    cfg = Config()
    cfg.clean_after_mux = False
    cfg.dub_codec, cfg.dub_bitrate = codec, bitrate
    work.source_video.write_bytes(b"video")
    work.source_bed.write_bytes(b"bed")
    work.seg_manifest.parent.mkdir(parents=True, exist_ok=True)
    work.seg_manifest.write_text(json.dumps(
        {"units": [{"ids": [0], "start": 0.0, "end": 1.0, "samples": SR, "text_tts": "Один."}],
         "sample_rate": SR, "complete": True, "synth_key": "k"}), encoding="utf-8")
    t = np.arange(2 * SR) / SR
    sf.write(str(work.dub_audio), (0.3 * np.sin(2 * np.pi * 220 * t)).astype("float32"), SR,
             subtype="PCM_16")
    return Context(url=URL, cfg=cfg, work=work)


def _fake_media(monkeypatch, *, available: set[str]) -> dict:
    """No ffmpeg: extractions write a tone, the encode records its argv, and the encoder probe
    answers from `available` and records each name it was asked."""
    seen: dict = {"probed": []}

    def extract(src, dst, *, sr=mux_mod._MIX_SR, ch=2) -> None:
        t = np.arange(2 * sr) / sr
        tone = (0.3 * np.sin(2 * np.pi * 220 * t)).astype("float32")
        sf.write(str(dst), np.stack([tone] * ch, axis=1), sr, subtype="FLOAT")

    def probe(name: str) -> bool:
        seen["probed"].append(name)
        return name in available

    class Encode:
        def __init__(self, argv):
            seen["argv"] = list(argv)
            Path(argv[-1]).write_bytes(b"mkv")
            self.returncode = None

        def wait(self):
            self.returncode = 0
            return 0

    monkeypatch.setattr(mux_mod.shutil, "which", lambda _name: "ffmpeg")
    monkeypatch.setattr(mux_mod, "_extract", extract)
    monkeypatch.setattr(mux_mod, "integrated_lufs", lambda _path: None)
    monkeypatch.setattr(mux_mod, "encoder_available", probe)
    monkeypatch.setattr(mux_mod.host, "pin", lambda _proc, _mask: False)
    monkeypatch.setattr(mux_mod.subprocess, "Popen", Encode)
    monkeypatch.setattr(mux_mod.workdir, "probe_video_size", lambda _path: None)
    return seen


def _mux_stamp(ctx: Context) -> dict:
    return json.loads(ctx.work.report.read_text(encoding="utf-8"))["mux"]


def test_an_available_encoder_is_used_and_stamped(monkeypatch) -> None:
    seen = _fake_media(monkeypatch, available={"aac", "libopus"})
    with tempfile.TemporaryDirectory() as td:
        ctx = _dub_workdir(td, "libopus", "128k")
        MuxStage().run(ctx)
        stamp = _mux_stamp(ctx)
    assert _codec_args(seen["argv"]) == ["-c:a:1", "libopus", "-application:a:1", "audio",
                                         "-b:a:1", "128k"]
    assert (stamp["dub_codec"], stamp["dub_bitrate"]) == ("libopus", "128k")


def test_a_missing_encoder_falls_back_to_fast_aac_at_192k(monkeypatch, capsys) -> None:
    seen = _fake_media(monkeypatch, available={"aac"})
    with tempfile.TemporaryDirectory() as td:
        ctx = _dub_workdir(td, "libopus", "128k")
        MuxStage().run(ctx)
        stamp = _mux_stamp(ctx)
    assert "[warn]" in capsys.readouterr().err
    assert _codec_args(seen["argv"]) == ["-c:a:1", "aac", "-aac_coder:a:1", "fast",
                                         "-b:a:1", "192k"]
    assert (stamp["dub_codec"], stamp["dub_bitrate"]) == ("aac", "192k")


def test_aac_asks_ffmpeg_nothing(monkeypatch) -> None:
    seen = _fake_media(monkeypatch, available=set())
    with tempfile.TemporaryDirectory() as td:
        ctx = _dub_workdir(td, "aac", "192k")
        MuxStage().run(ctx)
        stamp = _mux_stamp(ctx)
    assert seen["probed"] == []
    assert (stamp["dub_codec"], stamp["dub_bitrate"]) == ("aac", "192k")


def test_a_dubless_mux_stamps_no_encoder(monkeypatch) -> None:
    seen = _fake_media(monkeypatch, available=set())
    with tempfile.TemporaryDirectory() as td:
        work = WorkDir.for_url(URL, Path(td))
        work.source_video.write_bytes(b"video")
        cfg = Config()
        cfg.dub_codec = "libopus"
        ctx = Context(url=URL, cfg=cfg, work=work)
        MuxStage().run(ctx)
        stamp = _mux_stamp(ctx)
    assert seen["probed"] == []
    assert stamp["dub_codec"] is None and stamp["dub_bitrate"] is None


def test_a_codec_change_does_not_remux() -> None:
    # a new codec reaches a shipped export through --force only, like a voice or a mix setting;
    # the manifest and the matching dub_mix are what carry done() down to its last gate
    with tempfile.TemporaryDirectory() as td:
        work = WorkDir.for_url(URL, Path(td))
        work.segments_dir.mkdir(parents=True, exist_ok=True)
        work.seg_manifest.write_text(json.dumps({"units": [], "synth_key": "k"}),
                                     encoding="utf-8")
        for path in (work.dub_audio, work.source_bed, work.en_srt, work.ru_srt):
            _touch(path, 1000)
        _touch(work.output, 2000)
        work.report.write_text(json.dumps({"mux": {
            "dub_mix": "bed", "synth_key": "k", "dub_codec": "aac", "dub_bitrate": "192k",
            "tracks": {"dub": True, "en_srt": True, "ru_srt": True},
            "orig_passthrough_sec": 0.0, "orig_passthrough_spans": 0}}), encoding="utf-8")
        cfg = Config()
        cfg.dub_codec, cfg.dub_bitrate = "libopus", "128k"
        assert MuxStage().done(Context(url=URL, cfg=cfg, work=work)) is True


# --- degraded shapes ----------------------------------------------------------
def test_no_dub_drops_input_map_codec_and_disposition_together() -> None:
    cmd = _args(dub=None)
    assert D not in cmd                                   # no input
    assert "1:a:0" not in cmd                             # no map at the vacated index
    assert "aac" not in cmd and "-b:a:1" not in cmd        # no encoder for a track that is gone
    assert not [t for t in cmd if t.startswith("-disposition")]
    assert not [t for t in cmd if t.startswith("-metadata:s:a:1")]
    assert "-c:a:0" in cmd and "copy" in cmd               # the original is still stream-copied


def test_subtitle_inputs_shift_down_when_the_dub_is_absent() -> None:
    cmd = _args(dub=None)
    assert cmd[cmd.index(EN) - 1] == "-i" and cmd.index(EN) < cmd.index(RU)
    assert _map_indices(cmd) == [0, 0, 1, 2]               # v, orig, en, ru — no gap at 1


def test_only_en_srt_present_numbers_one_subtitle_stream() -> None:
    cmd = _args(subs=[("eng", EN)])
    assert "-metadata:s:s:0" in cmd and "-metadata:s:s:1" not in cmd
    assert cmd[cmd.index("-metadata:s:s:0") + 1] == "language=eng"


def test_only_ru_srt_present_lands_on_stream_zero_as_russian() -> None:
    # the lang travels with the FILE, not with a fixed slot: a lone ru.srt must not be
    # stamped eng just because it is the first subtitle stream
    cmd = _args(subs=[("rus", RU)])
    assert cmd[cmd.index("-metadata:s:s:0") + 1] == "language=rus"
    assert "-metadata:s:s:1" not in cmd


def test_no_subtitles_at_all_drops_the_subtitle_codec() -> None:
    cmd = _args(subs=[])
    assert "-c:s" not in cmd and "srt" not in cmd
    assert not [t for t in cmd if t.startswith("-metadata:s:s:")]


def test_video_and_original_audio_survive_every_combination() -> None:
    for dub in (D, None):
        for subs in ([], [("eng", EN)], [("rus", RU)], ALL_SUBS):
            cmd = mux_args(V, dub=dub, subs=subs, out=OUT, dub_mix="bed")
            assert "0:v:0" in cmd and "0:a:0" in cmd, (dub, subs)
            assert cmd[-3:] == ["-f", "matroska", OUT], (dub, subs)


def test_every_map_points_at_an_input_that_exists() -> None:
    # THE invariant the function exists for: an index past the last -i is an ffmpeg
    # stream-specifier error at the very end of a long run
    for dub in (D, None):
        for subs in ([], [("eng", EN)], [("rus", RU)], ALL_SUBS):
            cmd = mux_args(V, dub=dub, subs=subs, out=OUT, dub_mix="bed")
            n = _n_inputs(cmd)
            assert max(_map_indices(cmd)) < n, (dub, subs, cmd)
            assert sorted(set(_map_indices(cmd))) == list(range(n)), (dub, subs, cmd)


# --- gained_tracks: upgrade only ----------------------------------------------
def test_a_track_that_appeared_triggers_a_remux() -> None:
    stamped = {"dub": False, "en_srt": True, "ru_srt": False}
    now = {"dub": True, "en_srt": True, "ru_srt": True}
    assert gained_tracks(stamped, now) == ["dub", "ru_srt"]


def test_a_track_that_vanished_does_not() -> None:
    # workdir cleanup deletes binaries after a successful mux — re-muxing there would strip
    # the RU track out of an MKV that already shipped it
    stamped = {"dub": True, "en_srt": True, "ru_srt": True}
    assert gained_tracks(stamped, {"dub": False, "en_srt": True, "ru_srt": True}) == []


def test_no_stamp_yields_no_gain_claims() -> None:
    assert gained_tracks(None, {"dub": True}) == ["dub"]
    assert gained_tracks({"dub": True}, None) == []


# --- done(): the gate a degraded output must not survive ----------------------
def _workdir(td: str) -> Context:
    work = WorkDir.for_url("https://youtu.be/aaaaaaaaaaa", Path(td))
    return Context(url="u", cfg=Config(), work=work)


def _stamp(ctx: Context, tracks: dict) -> None:
    ctx.work.report.write_text(
        json.dumps({"mux": {"dub_mix": "bed", "tracks": tracks}}), encoding="utf-8")


def _touch(path: Path, mtime: float) -> None:
    path.write_bytes(b"x")
    os.utime(path, (mtime, mtime))


def test_degraded_output_stays_done_while_nothing_new_arrived() -> None:
    with tempfile.TemporaryDirectory() as td:
        ctx = _workdir(td)
        _touch(ctx.work.en_srt, 1000)
        _touch(ctx.work.output, 2000)
        _stamp(ctx, {"dub": False, "en_srt": True, "ru_srt": False})
        assert MuxStage().done(ctx) is True


def test_a_dub_arriving_with_an_older_mtime_still_remuxes() -> None:
    # the case the make-style mtime check CANNOT see: a hardlinked baseline (work-exp/) lands
    # with the mtime of the file it was linked from, which can predate output.mkv
    with tempfile.TemporaryDirectory() as td:
        ctx = _workdir(td)
        _touch(ctx.work.en_srt, 1000)
        _touch(ctx.work.output, 2000)
        _touch(ctx.work.dub_audio, 1500)                   # older than output.mkv
        _stamp(ctx, {"dub": False, "en_srt": True, "ru_srt": False})
        assert MuxStage().done(ctx) is False


def test_a_deleted_dub_does_not_force_a_downgrade_remux() -> None:
    with tempfile.TemporaryDirectory() as td:
        ctx = _workdir(td)
        _touch(ctx.work.en_srt, 1000)
        _touch(ctx.work.ru_srt, 1000)
        _touch(ctx.work.output, 2000)
        _stamp(ctx, {"dub": True, "en_srt": True, "ru_srt": True})
        assert MuxStage().done(ctx) is True


def test_tracks_on_disk_reads_the_three_optional_artifacts() -> None:
    with tempfile.TemporaryDirectory() as td:
        ctx = _workdir(td)
        assert tracks_on_disk(ctx.work) == {"dub": False, "en_srt": False, "ru_srt": False}
        _touch(ctx.work.ru_srt, 1000)
        assert tracks_on_disk(ctx.work) == {"dub": False, "en_srt": False, "ru_srt": True}


def test_a_legacy_report_without_a_tracks_stamp_keeps_the_old_gate() -> None:
    # pre-2026-07-28 workdirs: absent tracks means UNKNOWN, so nothing may be inferred from it
    with tempfile.TemporaryDirectory() as td:
        ctx = _workdir(td)
        _touch(ctx.work.output, 2000)
        _touch(ctx.work.dub_audio, 1500)
        ctx.work.report.write_text(json.dumps({"mux": {"dub_mix": "bed"}}), encoding="utf-8")
        assert MuxStage().done(ctx) is True


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
