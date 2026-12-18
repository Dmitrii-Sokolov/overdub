"""Stage runner: sequential per video, resumable, skip-if-artifact-exists.

Every stage is artifact-driven — `done(ctx)` checks whether its output already
exists so a re-run resumes instead of redoing work. Stages can be run in
isolation via the CLI `--only` flag.
"""

from __future__ import annotations

import gc
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from . import timings
from .config import Config
from .workdir import WorkDir

STOP_NAME = "STOP"

_STOP_LOCK = threading.Lock()
"""Serializes the see-and-consume in check_stop.

The invariant that needs protecting is "exactly ONE (stage, video) pair can ever observe a STOP"
— the whole reason the file is consumed at honor time. It held for free while every checkpoint
ran on one thread; the download PREFETCH (cli._prefetch_downloads) broke that assumption, and
two threads racing the exists()/unlink() pair would both raise and report two videos as stopped
for one operator action."""


class StopRequested(Exception):
    """STOP file seen at a checkpoint; str(exc) says where ("before stage 'x'")."""


def check_stop(work_root: Path, where: str) -> None:
    """O(1) stop-switch checkpoint: if work_root/STOP exists, consume it and raise.
    Consuming at honor time means a plain re-run resumes; the stale-file sweep at
    run start (cli.main) is the safety net for a crash between detect and unlink."""
    stop = work_root / STOP_NAME
    with _STOP_LOCK:                 # see-and-consume is one indivisible step — see _STOP_LOCK
        if not stop.exists():
            return
        try:
            stop.unlink()
        except OSError:
            print(f"[warn] could not remove {stop} — remove it manually")
    raise StopRequested(where)


HELD_BY_RETRANSLATE = frozenset({"translate", "synthesize", "verify", "assemble", "mux"})
"""The stages that do not run while a video's translate.pending stands: the seam itself and every
stage that works from translation.json or from what was synthesized off it.

`separate` is left out on purpose. It reads the source video and nothing else, and it is the one
stage that runs beside the translate wave, when the mark stands on every video being translated."""


class RetranslatePending(Exception):
    """A stage in HELD_BY_RETRANSLATE was asked to run while translate.pending stands; str(exc)
    says so and names the stage. Not a failure: the video is held, and nothing ran."""


def check_retranslate(work: WorkDir, stage: str) -> None:
    """Raise if `stage` would run on a translation that is being replaced.

    The mark is set before a translator is spawned over a workdir that may already hold a
    translation, and from then until the build writes the new text the old translation.json is
    still on disk, complete and consistent. Every artifact check passes on it, so a resume would
    dub the text that is being replaced and report the video as done. The mark is the only thing
    that says otherwise, hence a check of its own, ahead of any done()."""
    if stage in HELD_BY_RETRANSLATE and work.translate_pending.exists():
        raise RetranslatePending(
            f"{work.translate_pending.name} stands — a re-translate is announced and no build "
            f"has gone through since; '{stage}' not run")


class Session:
    """Loaded models shared across the videos of ONE stage sweep.

    Two invariants make it safe:

    GET-OR-CREATE AT THE USE SITE, never eagerly at stage start — synthesize must still
    load no engine at all for a batch whose wavs are all reusable (its `if need:` gate).

    LIFETIME IS EXACTLY ONE STAGE SWEEP. Peak VRAM stays the MAX over models instead of
    their sum, which is what lets a heavy stage have the whole budget with no parking or
    eviction policy. For a single video a "sweep" is one video, i.e. exactly the per-stage
    teardown the stages used to do in their own finally blocks.
    """

    def __init__(self) -> None:
        self._cache: dict = {}

    def get(self, key, factory):
        if key not in self._cache:
            self._cache[key] = factory()
        return self._cache[key]

    def whisper(self, cfg: Config, model: str, *, role: str):
        """faster-whisper keyed by every knob load_whisper takes. transcribe asks for
        cfg.whisper_model; verify AND synthesize's reseed verifier both ask for
        cfg.verify_model — inside one stage those two share one instance. Safe to share:
        no concurrency (the sweep is strictly sequential), CTranslate2 is stateless, and
        roundtrip_similarity drains its lazy generator before returning (asr.py).

        `role` is "transcribe" or "verify" and is REQUIRED (not defaulted) so a new call site
        must state which instrument it is asking for rather than inheriting whichever one
        happened to be first.

        The key carries the RESOLVED compute type and beam, never the role: two roles that
        resolve to the same (model, device, compute_type, beam) are genuinely the same instance
        and must share it — that is today's behaviour for large-v3/small and must not change. It
        carries the BEAM because the warmup tunes kernels for a beam (asr._warm): an instance
        warmed at 5 is not interchangeable with one warmed at 1, and a key that omitted it would
        silently hand an in-process A/B two references to one build.

        num_workers is absent from the key only because the session never varies it
        (load_whisper's default 1). If it ever becomes a cfg knob it MUST enter the key."""
        from .asr import VERIFY_BEAM_SIZE, load_whisper

        ct = cfg.compute_type_for(role)
        beam = cfg.whisper_beam_size if role == "transcribe" else VERIFY_BEAM_SIZE
        return self.get(("whisper", model, cfg.whisper_device, ct, beam),
                        lambda: load_whisper(model, cfg.whisper_device, ct, beam_size=beam))

    def parakeet(self, cfg: Config):
        """The .venv-parakeet ASR worker, one live process per stage sweep.

        Keyed on what changes the process's OUTPUT (interpreter, attention mode, VAD), so a config
        change gets a new worker instead of silently reusing one started under the old settings.
        clear() finds its close() by the same duck-typing every other cached object goes through —
        and unlike a WhisperModel, failing to call it leaks an OS process, so this must stay in the
        cache rather than being constructed per video."""
        from .parakeet import ParakeetWorker

        return self.get(("parakeet", str(cfg.parakeet_python), bool(cfg.parakeet_vad)),
                        lambda: ParakeetWorker(cfg.parakeet_python, vad=bool(cfg.parakeet_vad)))

    def diarizer(self, cfg: Config):
        """The .venv-parakeet DIARIZATION worker — a separate process from parakeet(), never the
        same one (the worker's serve() says why)."""
        from .parakeet import ParakeetWorker

        return self.get(("diarizer", str(cfg.parakeet_python)),
                        lambda: ParakeetWorker(cfg.parakeet_python, model="diar"))

    def tts_engine(self, cfg: Config):
        from .tts import build_engine

        return self.get(_tts_key(cfg), lambda: build_engine(cfg))

    def clear(self) -> None:
        """Release everything. Never raises: a teardown failure PRINTS and must not mask
        an exception already unwinding through the caller."""
        if not self._cache:      # nothing was loaded (download, assemble, mux, an all-skip
            return               # resume): don't drag torch into a run that never used it
        for key, obj in list(self._cache.items()):
            self._cache.pop(key, None)
            close = getattr(obj, "close", None)         # whisper models have none — the
            if close is not None:                       # ref-drop + gc below is their release
                try:
                    close()
                except Exception as e:
                    print(f"[warn] session: closing {key[0]} failed ({e}) — continuing",
                          file=sys.stderr)
        gc.collect()
        try:
            import torch

            torch.cuda.empty_cache()
        except Exception:
            pass


def _tts_key(cfg: Config):
    """TTS engine cache key. synth_key is the project's canonical "what changes rendered
    audio" fingerprint and carries an explicit INVARIANT (tts/__init__.py) that every new
    audio-affecting knob enters it — reusing it means this key can never silently fall
    behind. cfg is loaded once per process, so the key is constant across a batch."""
    from .tts import synth_key

    return ("tts", synth_key(cfg))


@dataclass
class Context:
    url: str
    cfg: Config
    work: WorkDir
    session: Session = field(default_factory=Session)
    # The --only of the run this video is in, None for every stage. run_pipeline records it, so a
    # stage whose own rule depends on what else the run does (download's smaller-picture refusal)
    # can read it; None, the default, is a full run.
    only: set[str] | None = None


class Stage(Protocol):
    name: str

    def done(self, ctx: Context) -> bool: ...

    def run(self, ctx: Context) -> None: ...


def run_pipeline(
    ctx: Context,
    stages: list[Stage],
    *,
    force: bool = False,
    only: set[str] | None = None,
    owns_session: bool = True,
) -> None:
    ctx.only = only
    for st in stages:
        # before the only/done filters: a stop halts at the next stage boundary even
        # through a run of [skip] lines (predictability beats racing to finish)
        check_stop(ctx.cfg.work_root, f"before stage '{st.name}'")
        if only is not None and st.name not in only:
            continue
        # after the only filter: a stage nobody asked for holds nothing. Before done() and
        # regardless of force: a finished-looking video is exactly the case the mark exists for.
        check_retranslate(ctx.work, st.name)
        if not force and st.done(ctx):
            print(f"[skip] {st.name}  (artifact exists)")
            continue
        print(f"[run ] {st.name}")
        enqueued = timings.now_iso()
        started = timings.now_iso()
        t0 = time.perf_counter()
        try:
            st.run(ctx)
            elapsed = time.perf_counter() - t0
            print(f"[ok  ] {st.name}  {elapsed:.1f}s")
            # persist this stage's wall-clock (only stages that ACTUALLY ran — the [skip] and
            # --only-excluded branches above continue before here, so a resumed/partial run keeps
            # every other stage's last real timing). Best-effort: never raises into the runner.
            timings.record_stage_timing(ctx.work, st.name, elapsed)
            timings.record_stage_span(ctx.work, st.name, enqueued=enqueued, started=started,
                                      finished=timings.now_iso())
        finally:
            # UNCONDITIONAL: teardown used to live in each stage's own `finally`, so it ran on
            # the raising path too. A stage that raises can otherwise leave a loaded model
            # holding VRAM until this process dies. Timing stays INSIDE the try so only stages
            # that actually completed are recorded.
            if owns_session:
                # a model's lifetime is ONE stage sweep. An owning caller runs one video per
                # sweep, so clearing here reproduces the old per-stage teardown exactly; the
                # stage-major driver passes owns_session=False and clears after ITS sweep.
                ctx.session.clear()
