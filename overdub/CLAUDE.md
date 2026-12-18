# overdub/ — module facts

Measured facts and standing constraints local to the pipeline package. Tasks live on the
Deck board, project `OVD`; rationale in `../DECISIONS.md`. **Do not quote a number across a fence below.**

## Corpus provenance — work/ and timings

- **Everything measured on `work/` BEFORE 2026-07-26 is F5 at grouping 0.4.** Those 36 manifests
  report `engine=f5`, `group_gap_max=0.4` — that pair is how you IDENTIFY them on disk, and the
  engine left the code, not the manifests. Every compression, slot and unit-count figure derived
  from that corpus describes a configuration this pipeline no longer runs; the boundary is a
  DATE, not a directory. `run.json` carries NO engine field (193 checked 2026-08-02), so these
  documents are the corpus's only provenance.
- The post-boundary corpus (eleven unique videos over the two 2026-07-26 batches) is a SAMPLE,
  not a baseline: fill medians are PER VIDEO and cannot be averaged across videos, and none of it
  is quotable beside a pre-2026-07-26 number. Triage rates from those batches are re-scored
  under the shipped classifier to **0 of 7 and 1 of 5** (DECISIONS 2026-07-27) — do not quote
  the older pair.
- **`total_wall_s` CHANGED SCOPE on 2026-08-05 — it now includes the translate seam.**
  `build_translation.py` records the Sonnet wave into `stages["translate"]`, so from that date a
  run's `total_wall_s`, `rtf` and `breakdown_pct` count the seam. The BATCH totals do not:
  `queueview.batch_totals` leaves translate out of pipeline work, throughput and the stage split
  since 2026-10-29 (parallel sub-agent spans do not add up), and since 2026-11-07 counts mux as
  the interval union of the per-video `spans["mux"]` (concurrent muxes overlap) instead of a sum.
  Before it, `translate` was absent from the `stages` map of all 252 timings.json on disk — the
  two eras are not comparable (measured on `7xTGNNLPyMI` the same day: stage walls alone imply
  ×3.73, the real end-to-end figure was ×1.31). Three traps reading the new number: it is only
  as good as `translate.started`, so a video whose agent skipped the marker silently reverts to
  the old meaning (the helper prints a `[warn]` and that warning is the only signal); a chunked
  video whose middle chunk was re-run alone measures from the ORIGINAL wave's marker, so its
  wall is a floor; and the seam wall is orchestrator time, not machine time — right for the
  overlap question, wrong for a GPU-utilisation one. `total_wall_s` is a per-video SUM; the
  batch window lives in `work/runs.jsonl` — the two must not be mixed.
- **A transcript pass over a finished dub still moves that dub's records:** the driver stamps the
  diarize wall into `timings.json` and the rollup rebuilds `run.json`, so `total_wall_s` of
  `EwJFSZE2kws` went 78.34 → 89.34 s and `rtf` 0.332 → 0.379 for work unrelated to the dub
  (scratch copy, 2026-10-31). And the mux interval union above removes mux-over-mux overlap only:
  drain's background mux runs beside the next video's tail stages and is still counted in both.
- Transcribe's time on one wav spread 2.5 to 14.1 s per decode (195 s of audio, 2026-12-13,
  OVD-86), with every outlier in `vad_sec` (reading the wav and the Silero VAD, both on the
  CPU) and none in the decode; `vad_sec` is also two thirds of the worker's work on ten videos. The older 35× (238 s,
  2026-08-07) did not reproduce and predates the phase split. A transcribe figure is quoted
  with its spread and its `vad_sec` / `decode_sec` split, never alone
  (`../docs/measurements.md`, "Transcribe wall variance").
- Retired figures (F5-era stage shares, pre-2026-07-22 wall-clock derivatives): DECISIONS
  2026-08-24 lists them; do not re-quote.

## Standing pipeline constraints

- Two stages hold the GPU — `transcribe` (the Parakeet worker) and `separate` — and they DO
  co-reside (9930 MiB of 12282, no OOM, DECISIONS 2026-08-06), so nothing forces a phase
  barrier; 19% headroom on one pair of videos is not a licence for arbitrary lengths. Silero is
  CPU, assemble and mux are ffmpeg, download is network. If `verify_roundtrip` is ever turned
  back on it is a THIRD GPU consumer and the queue must cover it by construction.
- The `separate` sweep must finish before `build_translation.py`: both read-modify-write
  `timings.json` and a real overlap drops one stage entry silently. If that becomes awkward to
  hold by hand, the fix is a lock in `overdub/timings.py`, not a rule in a fifth place.
- **Two rules about batch numbers, both learned the hard way.** Never sum an overlapping stage:
  the translate spans are sub-agent wall clocks and summing them read 4.41× on 6 videos and
  6.20× on 10, growing with fan-out width — report a union or an elapsed window. And
  tail-to-wave is a property of the QUEUE, not of the pipeline, so no single ×N generalises;
  quote the phase and the queue with it, and keep machine time apart from the attended session
  span (2438.6 s against 5700.6 s on the 2026-08-06 baseline — the difference is the
  orchestrator thinking).

- **`--transcribe-only` is a read and never costs a finished dub** (owner decision 2026-10-31).
  `DiarizeStage(keep_dub=True)` gives a translated workdir with several speakers its cut in
  `transcript_view.json` and writes no `diar.json`; `--transcribe-only --force` on a translated
  video is refused per video (2026-11-07). Route B's `--only download transcribe diarize` keeps
  the destructive re-cut, and route E on such a workdir reads an unlabelled `sentences.json`.
- **The pinned `web_embedded` client fails in three shapes under YouTube's SABR experiment**
  (yt-dlp 2026.08.19, 7 videos 2026-11-06…11-23): `HTTP Error 403: Forbidden` on format 251;
  "Some web_embedded client https formats have been skipped ... SABR-only streaming experiment" →
  "Requested format is not available"; and a SILENT downgrade — `vx4PATD81cQ` printed the same
  warning and shipped format 18 (640x360), exit 0. A plain re-run recovered 4 of the 5 videos
  that were re-run; `c_IN9KUWpWY` (two audio tracks) failed twice and the default client chain
  fetched it on the first try. The failed log of `8YeTA1Ua_Ys` shows no second attempt despite
  `--retries 10`.
- **What the download stage does about them** (`stages/download.py`, `_run_ytdlp`): a non-zero
  yt-dlp exit gets ONE more yt-dlp process on the default client chain, in both modes, and
  `detail.download.client` in `timings.json` names the client that delivered the file
  (`web_embedded` or `default`). The second process starts clean: every `source.*` file the failed
  attempt wrote or rewrote is removed first (per-format files, partials, its sidecar, a finished
  `source.mkv`; in audio mode `source.audio.*`), and what was in the workdir before the fetch
  stays as it was — a sidecar that existed before the fetch and was rewritten by the failed
  attempt (a video promoted from an audio-only pass) is put back byte for byte, so two failed
  attempts leave the title and the duration on disk. The silent shape exits 0, so it is NOT
  retried — it is reported: `run.json.download` carries the `width` and `height` of
  `source.mkv`'s video stream (`WorkDir.source_size`: the sidecar; ffprobe when the sidecar names
  no height or both sidecar names are on disk), and a stream below the 720p CLASS adds
  `low_resolution_<h>p` to `run.json.degraded` and sets `needs_triage`. The class is "long side
  at least 1280 or short side at least 720" (`runreport._below_720p`), not 720 lines: a 720p
  rendition of a picture wider than 16:9 (1280x694) is not low resolution, 640x360 and 854x480
  are. Where such a fetch would replace a larger picture, the run refuses instead
  (`stages/mux.py`, `smaller_picture`): when the short side of `source.mkv`'s video stream is
  shorter than that of `output.mkv`'s, both probed with `workdir.probe_video_size`, download
  raises right after the fetch, before the GPU stages, and mux raises before writing anything.
  The refusal (`smaller_picture_refusal`) names both sizes and two ways out — delete
  `source.mkv`, `source.wav` and every sidecar on disk (`source.info.json`,
  `source.mkv.info.json`) and run `rebuild_command` to fetch again, or delete `output.mkv` and
  run the same command to accept the smaller picture. The sidecar goes with the sources because
  the smaller fetch wrote it: left behind, `WorkDir.source_size` would read that fetch's size as
  the picture of `output.mkv` and mark the export `low_resolution_<h>p`. Until a way out is
  taken the refusal repeats on every run that builds the dub: download reads as not done and
  refuses before fetching (`--force` included), and `shipped_unchanged` does not skip the
  workdir. Download refuses only in a run that names a stage from `synthesize` to `mux`
  (`stages/download.py`, `_DUB_STAGES`; a full run, the `scripts/drain.py` tail too, whose mux
  follows in its own child): a run of transcript stages alone, `--only download transcribe
  diarize`, writes no export, so its download takes the smaller `source.mkv` as done and
  neither refuses nor, without `--force`, fetches again. mux refuses in every run. While such a
  fetch sits beside the export, `WorkDir.source_size` reports the picture of `output.mkv`
  (probed whenever both files are on disk) where its short side is the longer one, so the
  transcript pass's `run.json` does not mark the export `low_resolution_<h>p` by the smaller
  fetch. A probe with no answer on either side, or no
  `output.mkv`, skips the check. An audio-only workdir has no `source.mkv` and gets no size; a
  workdir cleaned after mux has none either and keeps its size, read from the sidecar or probed on `output.mkv`, whose video
  stream is a copy of the fetched one. The duration in `run.json` comes from the sidecar, then
  from ffprobe (`runreport._ffprobe_duration`): `format=duration` of `source.wav` or `source.mkv`,
  and on a cleaned workdir the `DURATION` tag of stream a:0 of `output.mkv`, the original audio
  track — never `format=duration` of `output.mkv`, because a container is as long as its longest
  track and the dub can outlast the original. Last comes the final sentence's end. For the same
  reason `separate` and `mux` read `source.mkv` only, and a cleaned workdir is rebuilt by a run
  that includes `download`.
- **`run.json.degraded` is a LIST of reasons** (`runreport._build_run_report`): assemble's own
  reason, `no_<track>` per track mux shipped without, `low_resolution_<h>p`. Empty means not
  degraded. A `run.json` written before 2026-11-24 carries a bool there — read it by truthiness.
  `run.json.no_speech` beside it is true when the list holds only what an empty transcript
  causes (`no_transcript` and the `no_<track>` entries), `sentences.json` is an empty list and
  no unrecovered speech span is recorded; that run is degraded and not in `needs_triage`. A
  `run.json` written before 2026-12-09 has no such key, and a reader takes absence as false
  (`queueview.no_speech`). A `--subs-only` run (`subs_only_stages`) is not degraded by its
  missing dub: assemble stamps `assemble.subs_only` instead of a reason, the list leaves out
  `no_dub` (a missing srt track is still listed), `run.json.subs_only` is true, and speed
  offenders, assemble flags and the verify record left in `report.json` by an earlier dub are
  not counted (verify reads as round-trip off), so the flag alone sets no `needs_triage`. The
  run counts as subtitle-only only while the mux stamp also says `tracks.dub: false`: an
  ordinary `--only mux` over the `dub_ru.wav` such a run left behind ships a dub, and the
  report follows the export. verify does not run in this mode, so the subs-only assemble runs
  its completeness check (`verify.completeness_pass`) on the text `ru.srt` ships. Absent before
  2026-12-13, read as false (`queueview.subs_only`).
- **Phantom speaker names are deleted from Parakeet's word stream before sentences are built.**
  At a speaker change Parakeet writes the literals "Aaron Powell" / "Aaron Ross Powell" / "Trevor
  Burrus", with or without a "Jr." tail — hosts of a Cato Institute podcast, and no such person
  appears in any of the six videos read. `drop_phantom_names` (`stages/transcribe.py`) removes a
  name of that fixed list (`PHANTOM_NAMES`) when it took under 0.15 s per word
  (`PHANTOM_NAME_MAX_SEC_PER_WORD`: first word's start to last word's end, over the word count),
  "Jr." included. It runs on Parakeet's words only (owner decision 2026-12-08), in the
  transcribe stage and in `--transcribe-file`, so there the name reaches neither `words.json`
  nor `sentences.json`, and no sentence made of a name alone is built. With
  `asr_engine = "whisper"` no word is removed, in the stage, in `--transcribe-file` or in the
  windows `--repair-asr` re-reads: the limit was read off Parakeet's timestamps, and whisper
  stamps every word of a collapsed alignment 0.02 s (`flatten`, `MIN_WORD_DUR`), so there a name
  somebody said is as short as an inserted one. A
  terminator and a segment end that sat on the name move to the word before it ("…versus the
  Trevor Burrus. It's so…" keeps its two sentences); a comma and the period of "Jr." do not
  move. After a single letter or an abbreviation of `_ABBREV` (`a`, `I`, `us`, `no`) a period
  would read as part of the word and end nothing, so that word takes `...` instead, which ends a
  sentence before a capitalised word and not before a lower-case one. The number of names
  removed per video is
  `detail.transcribe.phantom_names_removed` in `timings.json` (0 is written too; a whisper pass
  writes `null`, nothing was checked, and so replaces the count an earlier Parakeet pass over
  the workdir left), and the stage's line prints it when it is above zero. The same name
  at a spoken pace stays, and there is no general detector of zero-length words: the list is all
  it knows. It is done at the source
  because the translator rarely drops the names: of the 458 translated sentences that carried
  one, at least 437 had it in `text_tts`, i.e. voiced (2026-12-08). A transcript decoded before
  the filter existed keeps its names until it is decoded again (35 of 1000 `sentences.json`,
  2026-12-08). A Russian relative on `--transcribe-file` is a different mechanism and is not
  covered: "Редактор субтитров А.Семкин Корректор А.Егорова" over the outro of 2 of 4 podcast mp3
  (2026-11-19).

## Smaller standing facts

- `_title_of` is a networked `yt-dlp --print title` (30 s timeout) for pre-2026-07-20 workdirs;
  in the finish sweep those queue back-to-back — an offline resume of 12 videos can sit ~6 min
  in one block at the very end. A caveat, not a bug.
- **Silero is deterministic to rounding, not to the byte:** unit wavs of one text can differ by
  ≤ 5.5e-4 (≈ −66 dB, inaudible) between synthesize processes (`DmgujoZ1mmk`, 4 renders, the
  first process off the other three, 2026-10-28). A byte-identity check across two runs needs a
  tolerance or a single process; reseeding stays a no-op. Suspected lever: `overdub/tts/silero.py`
  does not pin torch's thread count.
- **Silero `v5_5_ru` punctuation** (`eugene`, A/B in one process, one sentence per mark,
  2026-11-24): «» quotes and parentheses are DELETED — the render is byte-identical to the
  sentence without them. An em dash is not deleted although `model.symbols` lists only the en
  dash: the two render byte-identically, 0.33 s longer than the sentence with no mark and 0.16 s
  longer than with a comma. The model strips every character outside `model.symbols` itself —
  measured on `%` without its number, `№`, `π`, `²`, `§`, `/` (2026-12-08,
  `../docs/measurements.md` OVD-51) — and the em dash is the one exception. That is the engine's
  behaviour: `overdub/tts/silero.py` drops no character of its own.
- **`apply_tts` has a ceiling of about 62 s of audio per call** (2026-12-08,
  `../docs/measurements.md` OVD-51), and a dub unit is one call: `SileroEngine.synthesize` feeds
  it the unit's whole `text_tts`. `group_span_max` / `group_chars_max` bound only the GLUING of
  sentences in `build_units`; a single long sentence is a unit of its own with no limit. The
  longest unit on disk is far below it: 599 characters of `text_tts` and 40.44 s of audio at
  most, over 92463 units of the 683 manifests in `work/` (2026-12-13; the longest single
  sentence is 325 characters, 21.07 s). A unit that does hit the ceiling does not fail the
  stage: `apply_tts` raises, and synthesize writes an empty wav and flags the unit
  `synth_error`.
- `word_timestamps=True` stays load-bearing: sentence resegmentation, timing sync and
  `--repair-asr` are all built on it.
