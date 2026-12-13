"""Pipeline stages, in execution order."""

from __future__ import annotations

from ..config import Config
from ..pipeline import Stage
from .assemble import AssembleStage
from .diarize import DiarizeStage
from .download import DownloadStage
from .mux import MuxStage
from .separate import SeparateStage
from .synthesize import SynthesizeStage
from .transcribe import TranscribeStage
from .translate import TranslateStage
from .verify import VerifyStage


def all_stages(cfg: Config) -> list[Stage]:
    return [
        DownloadStage(),
        TranscribeStage(),
        DiarizeStage(),    # before translate: a multi-speaker re-cut must land before the seam
        TranslateStage(),
        SynthesizeStage(),
        VerifyStage(),
        AssembleStage(),
        SeparateStage(),   # no-op unless dub_mix == "bed" (done() gates on the mode)
        MuxStage(),
    ]


def transcribe_only_stages(cfg: Config) -> list[Stage]:
    """The --transcribe-only list: fetch audio, transcribe, stop (DECISIONS 2026-07-20).

    A LIST, not `only={"download","transcribe"}`. run_pipeline checks STOP BEFORE the
    only/done filters, so an --only composition would still sweep 8 stages per video and grid
    8 STOP checkpoints to do 2 stages of work; the header-suppression branch in the stage-major
    driver exists to hide exactly that noise. Semantically `only` means "run these", not "the
    pipeline ends here" — and it cannot express the audio-only download at all, because that
    lives INSIDE the stage.

    The audio-only DownloadStage and the truncation are constructed HERE, together, in one
    expression. That is the point: the two facts can never desynchronize into "truncated list
    + full download" (100 GB for a transcript pass) or "full list + audio-only download" (mux
    fails at the end of an eight-hour run).

    Must stay a strict PREFIX of all_stages: a promoted video re-enters the full pipeline on
    the artifacts these two produced. Pinned by tests/test_transcribe_only.py.

    Under stage-major ONE DownloadStage instance serves every video of the batch. Safe: stages
    carry no per-instance state beyond `audio_only`, which is a constant for the whole run.

    `keep_dub` is the same kind of fact: a transcript is a read, so a workdir that already has a
    translation must come out of this list with that translation and its dub intact.

    `cfg` is unused; it is accepted for symmetry with all_stages so the call site in cli stays
    a single expression.
    """
    return [DownloadStage(audio_only=True), TranscribeStage(), DiarizeStage(keep_dub=True)]


def subs_only_stages(cfg: Config, *, force: bool = False) -> list[Stage]:
    """The --subs-only list: the run after the translate seam that ships the original audio with
    both subtitle tracks and no dub, as the intended result rather than a degradation.

    translate only checks that translation.json is there; assemble writes the two srt tracks off
    the translation's source timings and runs the completeness check verify would have run; mux
    ships the container without a dub.
    separate, synthesize and verify are left out, and so are the stages before the seam: the
    seam cannot be crossed in one call, so download and transcribe are route B's steps 1-2.

    `force` reaches mux alone, through its constructor, and the caller runs this list with
    force off. Forcing the whole list would run translate's body, which raises on any video
    with speech and, where it did not, would overwrite the seam's wall in timings.json; assemble
    in this mode runs on every call anyway.

    Like transcribe_only_stages, the mode lives in the stage constructors, so the list and the
    behaviour of its stages cannot drift apart. `cfg` is unused, for the same symmetry.
    """
    return [TranslateStage(), AssembleStage(subs_only=True), MuxStage(subs_only=True, force=force)]
