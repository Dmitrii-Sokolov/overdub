# Pipeline the batch instead of running it stage by stage

## Goal + AC

Shorten the time until the FIRST video reaches its post-translate tail, so that tail overlaps the
translation of the next video. **The objective is a LATENCY, not a stage speed-up** (user,
2026-08-06): no stage on this list is being optimized — translate is the longest and is
deliberately out of scope, and the rest are near their practical ceilings.
AC: not frozen — task imported from PLAN.md (2026-08-24), fix AC at pickup.

## Plan

What is left, in order:

- [x] **`mux` — profiled and taken (2026-10-30).** It was 19.3% of machine time on the baseline;
  94% of the stage turned out to be the AAC encode. The fast coder, the P-core pin and concurrent
  mux shipped — numbers in Findings.
- [ ] **A clean end-to-end batch figure.** Every phase has been measured on its own; the batch
  total has not, because transcribe's wall varies 35× on identical work
  (tasks/transcribe-wall-variance.md) and pollutes any total it appears in. That task gates this
  step.
- [ ] **Acceptance — the artifacts must not move.** Never run, and its original phrasing is now
  broken: it assumed Parakeet was deterministic, and it is not (INBOX 2026-08-07). Re-phrase
  before running it. Bit-stability has to be established per artifact first — `source_bed.wav`
  has never been shown to be stable either — or the comparison reads noise as a regression.
- [ ] **Per-video dispatch of the TRANSLATORS** — the trigger's other half, deliberately not
  built. The wave ends on its slowest agent, which starts when ITS transcript exists either way,
  so the win is bounded by the spread of the transcribe phase (151.4 s over 10 videos,
  2026-08-07) and not by the wave. It also cannot use `Workflow` as it stands: the whole queue
  goes in one call by contract (`docs/queue-contract.md` §6). Do the arithmetic on a real batch
  before building it.
- [ ] **A GPU mutex and LONGEST-first ordering — PARTS of a future scheduler, not steps toward
  one.** No two GPU stages can meet inside one process today, so a mutex would guard nothing; the
  live hazard is two PROCESSES, which an in-process lock cannot see. Ordering is inert for the
  same structural reason: every sweep stage is a full barrier. When a scheduler does arrive, the
  ordering argument is transcribe at RTF 0.0103 against a tail at 0.0777 (2026-08-07) — 7.5×
  apart — so the long pole goes first. Check rather than assume that the tail scales with
  duration per video, and that a long video's CHUNKED translation is not itself the slowest agent.

## State

The overlap half and the mux lever are both taken (mux 2026-10-30: fast AAC coder, P-core pin,
concurrent mux under a RAM gate — see Findings). Next: the clean end-to-end batch figure, still
gated behind tasks/transcribe-wall-variance.md, then the acceptance re-phrase.

## Findings

**Standing constraints for any work here live in `overdub/CLAUDE.md`** (GPU co-residency,
verify_roundtrip as a third consumer, the `timings.json` read-modify-write hazard, and the two
rules about summing/attributing batch numbers). Read them before touching the sweep.

**What shipped** (git history + DECISIONS 2026-08-06/07 carry the numbers): the instrument
(`spans[<stage>]`, `work/runs.jsonl`), the baseline, the concurrent download pre-pass, `separate`
moved into the translate wave, and `scripts/drain.py` — the per-video trigger, which needed no
pipeline change at all. All confirmed on real media; the drain measured ×1.40 on the wave+tail
phase (10 videos, 2026-08-07) with 10 drained, 0 failed, 0 pending. **The ~1.7× projection this
item opened with is withdrawn** — it came off a batch where the tail fitted inside the wave, and
on the 10-video baseline the inequality runs the other way.

**Mux on one long video, 2026-09-19** (routed from INBOX 2026-10-27): `GDN3mPqJdvo` (5.02 h of
audio, 3171 sentences, `dub_mix = "bed"`) spent 1312.4 s in mux = 12.8% of a 10253.6 s stage
total — the order of synthesize (1289.3 s), 13.5× assemble (97.2 s), with the video stream never
re-encoded. Inputs: a 3.19 GB uncompressed `source_bed.wav`, a 2.66 GB output. Where the time
goes is unmeasured and it is one video, so no rate: split the stage per ffmpeg stream on two or
three lengths before drawing anything.

**Mux profiled and taken, 2026-10-29/30** (routed from INBOX 2026-11-24; DECISIONS 2026-10-30):

- **The encode was the stage.** `xAfdSak2fs8` (2.66 h), 2026-10-29: the AAC encode was 575 of
  621 s of mux (94%), everything else ~40 s, the video copy 1.9 s. On a 20-min mix twoloop took
  72.4 s against 15.2 s for `-aac_coder fast` (×4.8). Ear verdict (user, 60 s A/B at 192k):
  difference negligible. Shipped; old exports are not re-muxed for it.
- **The core decided the speed.** The final ffmpeg is single-threaded: a 3-min twoloop encode ran
  5.9 s pinned to a P-core against 11.4 s on an E-core (i9-13900HX, 2026-10-29) — the likely
  cause of `xAfdSak2fs8` mux reading 348 s in the 2026-10-26 batch and 621 s re-profiled on an
  idle host. The encode is now pinned to the P-cores (`overdub/host.py`, mask from
  `GetSystemCpuSetInformation`, 0xffff on this host). Pinned-serial `yh1g7fARGjc` 30.6 s against
  27.6 s unpinned the day before: the pin showed no gain on that run, it only removes the E-core
  case.
- **Concurrent mux.** The stage-major mux sweep runs up to `mux_concurrency` (4) videos at once
  and `drain.py` splits mux off each video's serial tail into background children; both admit a
  mux only while the running ones' RAM needs fit (`stages/mux.ram_need`: 3.01 GiB estimated
  against a 2.92 GiB measured peak on `yh1g7fARGjc`). Measured 2026-10-30 on 3 videos
  (2802 + 7383 + 5321 s), `--only mux --force`, same queue both ways: serial 169.5 s elapsed
  (mux 30.6 / 81.2 / 56.8 s) against parallel 102.1 s (49.1 / 101.1 / 79.0 s) = ×1.66; a mux runs
  ~1.4× slower beside two others. drain also counts the NEXT video's `separate` before starting
  its tail beside the muxes (`stages/separate.ram_need`, 18.2 GiB per chunk-hour: 17.32 GiB peak
  on a 3600 s chunk, 13.74 GiB on a 46.6-min video).
- **The admission gate counts RAM only.** Each concurrent mux holds `_mix_ru.wav` and a growing
  `output.mkv.tmp` on disk until it ends (the three extraction wavs are deleted right after their
  read since 2026-11-07). The disk peak at `mux_concurrency` 4 on long videos is unmeasured.

**Multi-speaker synthesize, 2026-10-30:** `yh1g7fARGjc` (46.6 min, 6 speakers) spent 189.6 s in
synthesize for 170 units / 1705 s of audio; 158 units use a `+formant` voice, i.e. an extra
ffmpeg rubberband pass each, which ran at ×27.8 realtime on 10 units (~60 s of the 190 by
extrapolation). Candidate lever: run the rubberband passes concurrently — they are independent
single-threaded ffmpeg children.

**Two processes on one GPU, first sighting 2026-11-06** (the hazard the mutex step names): three
sessions each started their own Parakeet worker within ~2 min (`--transcribe-only` on
`kUKrL4-0Ucg`, `GHEBkhT1K7A`, `gyorKJJsatg`), alongside four Unity Editors and the Oculus
runtime. `kUKrL4-0Ucg` died in the worker with `AcceleratorError: CUDA error: unspecified launch
failure` (host_guard right after: 100% util, 9087/12282 MiB, 87 C); the same command on an idle
GPU later finished in 48 s. The pipeline starts transcribe on a busy card without refusing or
waiting — `host_guard` gates only `asr_probe.py`. One crash, so neither cause nor rate.
