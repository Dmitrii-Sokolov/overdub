# Measurements — dated evidence by subsystem

What was MEASURED and what a measurement ruled out: the evidence behind the Deck cards of project `OVD`
and the entries of `DECISIONS.md`. Not always loaded — read the section for the subsystem you are
about to touch, or grep a video id or a number here before quoting it anywhere.

- **Every block carries its measurement date and its video ids.** A number without a date is not
  written (CLAUDE.md, "Artifacts").
- **New evidence is appended under the subsystem it is about.** A Deck card holds
  only Goal, Plan and State while the work is in flight; what it measures is appended HERE as it
  is found, so nothing is lost when the card closes.
- **A retracted or superseded figure stays, marked as such.** The marker is what stops it being
  quoted again.
- **Three homes, three questions.** Why something was chosen: `docs/decisions-log.md`. What is
  true of the shipped pipeline: `overdub/CLAUDE.md`. What was measured on the way: this file.
- A heading names the Deck card a block belongs to by its slug and key (the slug is the name
  the block had while open work lived in `BACKLOG.md`, until 2026-11-24). "Approach notes" are the
  constraints a plan carried, kept so that picking the task up does not re-derive them.

## ASR and transcribe

### Proper nouns at the source pass — `asr-name-list` (OVD-9)

**Approach notes.**

- Decide where the names come from (video title + channel are free and on disk; a per-queue
  list is an operator step) — open sub-question before any code.
- Look at NeMo's own context biasing first (a `biasing_cfg` rides on every `Hypothesis`) —
  unmeasured on this corpus; `initial_prompt` / `hotwords` are faster-whisper arguments and do
  not exist on Parakeet.
- Adopt only off a measurement on the six fixture videos (`docs/repair-fixture.md`), never
  because it reads well — biasing an ASR toward a word list also changes decoding elsewhere in
  the transcript, which is what `scripts/asr_probe.py` measures (whisper side).

The SOURCE pass is `stages/transcribe.transcribe_words`; `asr.py` calls the same API for the
verify round-trip, and a name list must NOT reach that one — a judge handed the answer stops
being one, and the similarity score would rise on exactly the words it is there to check. The
verify round-trip still runs on whisper after the engine switch, so this warning holds unchanged.

Measured 2026-07-26: `vLIDHi-1PVU` ("Designing Claude Code") came back with **16 × "Cloud" and
0 × "Claude"** at large-v3/fp16/beam 5 — so DECISIONS 2026-07-20's proper-noun class is not a
beam-1-only artifact. Fixing it at the translate seam is possible but partial and expensive: it
needs a `src` flag on every normalised record, it makes 27 of 28 `entity_loss` offenders false,
and it cannot reach `en.srt` at all (not re-timed by design — the rule and its reason are in
`assemble._ru_cue_rows`'s docstring, beside the RU path that IS re-timed — one MKV shipped with
15 × "Cloud" in EN subs against 35 × "Claude" in RU). A name list closes all three surfaces at
once.

**Conditions, non-negotiable:** it changes source text, so it goes into `asr_key`; adoption is
by fixture measurement only. Rationale: DECISIONS 2026-07-26.

**Parakeet (2026-08-06):** produced 6 × `Cloud` against 30 × `Claude` in `2YCaBqP8muw`, where
whisper had 0 — but in `RyvXxApfHkk` it was the only source of the three (whisper, the human
transcript, itself) to write `Claude` correctly all four times. Neither engine owns this class.

**Name-list probe on Parakeet, OVD-9, measured 2026-12-13** with `scripts/name_bias_probe.py`
(its `--help` holds the counting and verdict definitions; raw rows and `summary.json` under
`work-exp/name-bias/probe/`, consumable). NeMo 2.7.3, `nvidia/parakeet-tdt-0.6b-v3`, local
attention, the worker's VAD gate and windows, no second read of uncovered speech, every decode a
fresh process. The model's stock decoding strategy is `greedy_batch` (`greedy.max_symbols` 10).
The list rides on NeMo's boosting tree, `greedy.boosting_tree`: `key_phrases_list` per video,
`use_triton` false (triton is not installed in `.venv-parakeet`), and NeMo's defaults for the
rest: `context_score` 1.0, `depth_scaling` 2.0, `unk_score` 0.0, `final_eos_score` 1.0,
`score_per_phrase` 0.0, `uniform_weights` false, `use_bpe_dropout` false, `source_lang` en;
`boosting_tree_alpha` 0.5, 1.0 and 2.0. The resolved decoding config of stock and of the list
branches differs in the boosting keys only. A fifth branch, alpha 0.0 with the list, is a
control and no candidate: any boosting model switches NeMo's TDT decoder off CUDA graphs (it
logs "Fusion model used that is incompatible with CUDA graphs"), and at alpha 0 that switch is
all that differs from stock. Lists: Claude, Claude Code, Anthropic plus title and channel words —
`vLIDHi-1PVU` Designing, Code; `2YCaBqP8muw` Lesson, Effective, Deep, Dive, Fluency, Framework,
Foundations, Course; `RyvXxApfHkk` the same without Effective. Audio: `vLIDHi-1PVU` fetched
audio-only (723.3 s), the two others from `work-exp/parakeet/fixture/` (714.3 s, 380.6 s).
Host: the guard read the card idle at the start (1706 MiB, 900 MHz) and before every one of the
45 decodes (at most 1932 MiB, 750 MHz); CPU load was not guarded.

`claude` per decode, then `cloud` in any casing / capitalised; `clawd` and `claud` were 0 in
every decode:

| video | stock | a0.0 (control) | a0.5 | a1.0 | a2.0 |
|---|---|---|---|---|---|
| `vLIDHi-1PVU` | 5 5 6 · 28 28 27 / 18 18 18 | 5 7 5 · 28 26 28 / 18 18 20 | 12 12 11 · 21 21 22 / 15 15 15 | 15 14 16 · 18 19 17 / 13 14 13 | 22 16 21 · 11 17 12 / 9 14 10 |
| `2YCaBqP8muw` | 29 29 29 · 7 7 7 / 6 6 6 | 29 29 29 · 7 7 7 / 6 6 6 | 30 31 30 · 6 5 6 / 5 4 5 | 31 31 32 · 5 5 4 / 4 4 3 | 33 33 32 · 3 3 4 / 3 3 4 |
| `RyvXxApfHkk` | 4 4 4 · 0 | 4 4 4 · 0 | 4 4 4 · 0 | 4 4 4 · 0 | 4 4 4 · 0 |

Words outside the list (list words, each also with a bare trailing `s`, and the three
candidates masked; raw text, difflib word count). The bare `s` is there because Parakeet writes
the possessive without its apostrophe ("like Anthropics models"); masking only `'s` counted the
list word's own capitalisation, `anthropics` → `Anthropics`, as damage. Noise: the three pairs inside a branch. Against stock and against the control: the
median of the nine cross pairs. Gain: median `claude` minus stock's; spread: the larger max-min
of the two branches.

| video | branch | noise | vs stock | band | vs a0.0 | gain / spread |
|---|---|---|---|---|---|---|
| `vLIDHi-1PVU` | stock | 12 10 6 | | | | |
| | a0.0 | 8 14 10 | 11 | 14 | | 0 / 2 |
| | a0.5 | 8 13 11 | 10 | 13 | 11 | 7 / 1 |
| | a1.0 | 15 11 8 | 10 | 15 | 11 | 10 / 2 |
| | a2.0 | 7 13 12 | 11 | 13 | 11 | 16 / 6 |
| `2YCaBqP8muw` | stock | 3 3 0 | | | | |
| | a0.0 | 2 0 2 | 2 | 3 | | 0 / 0 |
| | a0.5 | 0 0 0 | 0 | 3 | 0 | 1 / 1 |
| | a1.0 | 4 1 3 | 3 | 4 | 2 | 2 / 1 |
| | a2.0 | 0 1 1 | 1 | 3 | 1 | 4 / 1 |
| `RyvXxApfHkk` | stock | 0 2 2 | | | | |
| | a0.0 | 0 0 0 | 0 | 2 | | 0 / 0 |
| | a0.5 | 0 2 2 | 0 | 2 | 0 | 0 / 0 |
| | a1.0 | 2 0 2 | 0 | 2 | 0 | 0 / 0 |
| | a2.0 | 2 0 2 | 2 | 2 | 2 | 0 / 0 |

**Verdict by the card's rule: внедрять, alpha 2.0.** A branch passes when its median `claude` is
not below stock's on any video, its median damage stays within the noise band on all three, and
its gain beats the spread on at least one. All three alphas pass: 0.5 wins on `vLIDHi-1PVU`
only, 1.0 and 2.0 on both name videos, and 2.0 has the largest summed gain (20 against 12 and
8). alpha 2.0 passes the control video on the edge of the band: 2 words against 2, a comma
dropped after `LLMs` and after `models`, where alpha 1.0 stays at 0. On `RyvXxApfHkk` no list branch moved `claude` (4 of 4 in every decode), and the
counts of the other list words stayed as stock's on all three videos, except `anthropic` 3 → 4
on `vLIDHi-1PVU` at alpha 2.0 (`Enthropic.` → `Anthropic.`). `claude` plus `cloud` is the same
in every decode of a video (33, 36, 4), so every name gained is a `cloud` replaced, never a
`Claude` inserted.

What the verdict does not say:

- **The fix is partial.** At alpha 2.0 `vLIDHi-1PVU` still carries 11-17 `cloud`, 9-14 of them
  capitalised; at alpha 1.0 17-19, 13-14 capitalised, "Cloud Relations" and "Cloud AI" among
  them. The phrase the list names moved least: `cloud code` in any casing 9-14 times per decode
  at alpha 2.0 and 14-15 at alpha 1.0 against 19-21 on stock, `Cloud Code` capitalised 8-12 and
  10-11 against 12. The list also turned a lower-case `cloud code` into `Cloud Code`, still
  wrong (first decodes of stock and of alphas 1.0 and 2.0 compared).
- **alpha 2.0 is also the least stable on names:** its `claude` on `vLIDHi-1PVU` spread 16-22
  over three decodes, against 14-16 at alpha 1.0 and 5-6 on stock.
- **The text check passed on a wide band.** On `vLIDHi-1PVU` two fresh stock processes differ by
  6-12 words outside the list, so the damage of every branch (median 10-11) sits inside it.
  Against the control the list branches differ by the same median 11, and what differs from
  stock outside the names is of the kind noise is made of: commas, a dropped "Uh,", `Talk` →
  `Can talk` (first decodes of stock and alpha 1.0 compared). The control itself is 11 words off stock at a band of 14,
  so the CUDA-graph switch is not told apart from process noise here.
- **The decode is 3.6-5.4 times slower with any list**, by the median `decode_sec` of alphas
  0.5-2.0 against stock's: min-max over the decodes 2.68-3.00 s against 12.11-23.45 s on
  `vLIDHi-1PVU`, 2.71-2.97 against 10.16-19.05 on `2YCaBqP8muw`, 1.60-1.71 against 5.22-7.14 on
  `RyvXxApfHkk`; model load excluded. The span holds more than the graph-less decode: every
  `transcribe` call with timestamps rebuilds the decoder, and with a list that rebuilds the
  boosting tree too (NeMo logs reading it again after "Timestamps requested"). How the time
  splits between the two, and whether triton would keep the graphs, was not measured.
- Counts: whisper's 16 `Cloud` on `vLIDHi-1PVU` (2026-07-26, above) is the capitalised count;
  its `words.json` holds 36 `cloud` in any casing. Stock Parakeet on `2YCaBqP8muw` gave 29 / 7
  in all three decodes, against 30 / 6 from the worker on 2026-08-06.

**The list in the worker, speed without triton, OVD-127, measured 2026-12-18.** The shipped
path: `scripts/parakeet_worker.transcribe_one` with the list of `overdub.parakeet.name_list`
(`data/asr_names.txt` plus the title and channel words of `work/<id>/source.info.json`, the
same lists as the probe's above), alpha 2.0, `use_triton` false (triton not importable), the
VAD gate and the second read of uncovered speech on. Same three wavs. Each series of three videos
is one process that loads the model (39.9-45.4 s), decodes 20 s of its first video with its own
config (0.86-1.48 s, not counted) and then the three videos in turn, so the list branch changes
the decoding config between videos as a sweep does; three processes per branch, the video order
rotated by one per repeat and the branch order alternated. Every list decode ran with the
boosting model engaged and CUDA graphs off, every decode without the list with graphs on. No
video had an uncovered span to re-read (`hole_reread_sec` at most 0.003 s).

Host: no pipeline stage and no other measurement ran (process list read before the series); desktop
programs were up. `scripts/host_guard.py` before each process read BUSY at 2649 and 2648 MiB
for the first two (bar 2500, 0% util, 210-225 MHz) and idle at 1253-1506 MiB for the other
four. The CPU was not guarded, and the third list process shows it: its `vad_sec` (reading the
wav and the Silero VAD, CPU only) came out 1.8-3.1 times that of the other repeats on two videos.

`decode_sec` and `vad_sec` per decode, in repeat order, and their medians:

| video | branch | decode_sec | median | vad_sec | median |
|---|---|---|---|---|---|
| `vLIDHi-1PVU` | no list | 2.75 2.83 2.82 | 2.82 | 11.52 12.86 13.11 | 12.86 |
| `vLIDHi-1PVU` | list | 68.43 33.01 90.08 | 68.43 | 17.66 13.05 31.85 | 17.66 |
| `2YCaBqP8muw` | no list | 2.88 2.86 2.87 | 2.87 | 11.46 13.41 11.03 | 11.46 |
| `2YCaBqP8muw` | list | 28.03 32.93 73.27 | 32.93 | 15.79 11.71 36.56 | 15.79 |
| `RyvXxApfHkk` | no list | 1.90 1.33 1.75 | 1.75 | 7.16 6.15 5.98 | 6.15 |
| `RyvXxApfHkk` | list | 14.07 13.01 31.92 | 14.07 | 7.89 7.22 7.62 | 7.62 |

- **With the list the decode took 28.03-90.08 s against 2.75-2.88 s without it on
  `vLIDHi-1PVU`/`2YCaBqP8muw`, 13.01-31.92 against 1.33-1.90 s on `RyvXxApfHkk`** (min-max over
  the three decodes). The decodes without the list match the probe's stock (2.68-3.00 s on
  `vLIDHi-1PVU`); the list decodes do not: even the fastest of them, 33.01 s there, is about
  twice the probe's 12.11-23.45 s. The third list process was contended (its `vad_sec` above),
  and the first two processes started on a BUSY guard reading, so the slow end of the list
  range is the host's as much as the list's. Without the list the spread stayed at 0.56 s at
  most; with it, 13.01-31.92 s on one video. Why the list decode moves with the host and the
  graph replay does not was not measured.
- `vad_sec` does not depend on the list: it runs before the decode and spread 5.98-13.41 s
  without it, 7.22-36.56 s with it, the top of that range in the contended process.
- The words: the same count in all three decodes of `2YCaBqP8muw` and `RyvXxApfHkk` on both
  branches; `vLIDHi-1PVU` 2529-2530 without the list, 2530-2533 with it.

**The list with triton, OVD-127, measured 2026-12-19.** `pip install triton` finds no
distribution for this host (`from versions: none`: the official wheels are Linux only); the
Windows build is the separate package `triton-windows`, and `3.6.0.post26` matches the
`triton==3.6.0` torch 2.11.0 pins on Linux. Installed into `.venv-parakeet` alone, it changed no
other package (`pip check` clean). Same harness as the series above, with three branches
interleaved in one session: no list, the list with `use_triton` forced false, and the list on
triton; the branch order rotated per repeat as well as the video order. Model load 22.1-31.8 s,
warm-up 0.50-1.09 s, neither counted. A smoke decode before the series had compiled the triton
kernels, so their first compile on a cold cache is not in these figures. Every triton decode ran
its tree on triton (read off the live boosting model) with CUDA graphs on (`full_graph`), every
list decode without triton with graphs off; with graphs on, the list changed between the videos
of one process with no failure (nine videos in three processes, two more in the smoke run).

Host: no pipeline stage and no other measurement (process list read before the series). Before
each process `scripts/host_guard.py` and the CPU load averaged over 3 s: idle at 1785-2215 MiB
for six, BUSY for three (2553 MiB at 1320 MHz, 3016 MiB, and an SM clock of 1035 MHz at 36% util
before the second process without the list, whose `vLIDHi-1PVU` decode is the 14.21 s outlier);
CPU 4.0-21.8%.

Per decode in repeat order, with `claude` counted as in the probe:

| video | branch | decode_sec | median | vad_sec | median | `claude` |
|---|---|---|---|---|---|---|
| `vLIDHi-1PVU` | no list | 2.41 14.21 2.38 | 2.41 | 5.85 6.89 6.85 | 6.85 | 9 7 7 |
| `vLIDHi-1PVU` | list, no triton | 19.40 23.50 18.93 | 19.40 | 5.92 7.27 8.70 | 7.27 | 18 18 17 |
| `vLIDHi-1PVU` | list, triton | 3.25 3.30 2.89 | 3.25 | 9.19 5.95 5.06 | 5.95 | 17 17 20 |
| `2YCaBqP8muw` | no list | 2.47 2.80 2.41 | 2.47 | 6.80 6.01 5.82 | 6.01 | 30 29 29 |
| `2YCaBqP8muw` | list, no triton | 15.84 17.58 13.82 | 15.84 | 9.02 9.87 7.95 | 9.02 | 33 33 33 |
| `2YCaBqP8muw` | list, triton | 2.84 2.72 2.45 | 2.72 | 13.85 5.84 5.80 | 5.84 | 33 33 33 |
| `RyvXxApfHkk` | no list | 1.25 1.34 1.25 | 1.25 | 3.94 3.93 3.08 | 3.93 | 4 4 4 |
| `RyvXxApfHkk` | list, no triton | 5.71 9.19 5.24 | 5.71 | 3.20 3.27 2.90 | 3.20 | 4 4 4 |
| `RyvXxApfHkk` | list, triton | 1.54 1.62 1.29 | 1.54 | 4.08 3.08 3.25 | 3.25 | 4 4 4 |

- **On triton the list costs 1.10-1.35 times the decode without it** by the medians (2.89-3.30 s
  against 2.38-2.41 on `vLIDHi-1PVU`, the outlier aside; 2.45-2.84 against 2.41-2.80;
  1.29-1.62 against 1.25-1.34). Without triton the same session gave 4.6-8.1 times
  (5.24-23.50 s), and the series of 2026-12-18 above more.
- **triton keeps what the list buys:** `claude` 17-20 on `vLIDHi-1PVU` against 17-18 without
  triton and 7-9 without the list; 33 on `2YCaBqP8muw` in all six list decodes against 29-30;
  `RyvXxApfHkk` 4 everywhere. The word streams are not identical across the two list branches
  on `vLIDHi-1PVU` (no triton decode equals one without it, and the three decodes without the
  list differ from each other too); on `2YCaBqP8muw` two of three triton decodes equal one
  without it, on `RyvXxApfHkk` all three.
- `vad_sec` does not depend on the branch: 2.90-13.85 s over all 27 decodes.
- No decode had an uncovered span to re-read (`hole_reread_sec` at most 0.004 s).

### Transcribe wall variance and repeat decodes — `transcribe-wall-variance` (OVD-16)

The variance is explained (or bounded) so transcribe figures become quotable again. Until then
**no transcribe wall figure is quotable, and the closed 2026-07-24 transcribe-speed axis must
not be re-measured against** — that closure assumed a stable wall. This also gates the clean
end-to-end batch figure of `pipeline-batch-latency`.
**The quotability ban is superseded by the OVD-86 block below (2026-12-13):** the spread is
bounded and located, so a transcribe figure is quoted with its spread and its `vad_sec` /
`decode_sec` split, never alone.

Transcribe is 5-6% of machine time,
so the variance changes no decision — but it makes any transcribe figure unquotable until understood, and
it is why the 2026-08-07 end-to-end comparison was scoped to the wave and the tail.

**Approach notes.** Start a clean series from a fresh workdir — the spans for the diagnostic
videos are contaminated by the two `--force` re-runs.

Measured 2026-08-07: `IOMCDpzpNaQ` (617 s of audio) recorded `work_sec` of **6.8 s** (as the
10th video of a warm 10-video sweep), then **238.2 s**, **32.7 s** and **22.4 s** on three later
decodes of the same file. At batch level the same day: transcribe summed 151.2 s on the baseline
and 539.3 s on a re-run of the same ten videos.
Those `work_sec` figures predate OVD-16, and until it the first video of a worker process carried the
Parakeet model load in its `work_sec`; since OVD-16 the load is `model_load_sec` beside it.

Ruled OUT: a busy card (clocks and power measured healthy under load, DECISIONS 2026-08-07) and
a changed input (`vad_speech_sec` identical to 0.1 s on all ten, so the VAD saw the same audio).
Partial candidate: first-use CUDA kernel compilation, which a warm sweep amortises and an
isolated run pays in full — but it does not explain the FIRST video of the re-run being slow
too.

**Parakeet repeat-decodes are not bit-identical — measure it with the same harness** (routed from
INBOX 2026-10-27). 2026-08-07: two `--force` decodes of the same `source.wav` (`IOMCDpzpNaQ`)
gave 1531 and 1530 words, 94 sentences both times; `uFYLIdYXntk` the day before reproduced
exactly (2055 words / 150 sentences) — one confirmation was luck, not proof. 2026-08-11: one
byte-identical wav (SHA256 compared) decoded three times gave 915, 910 and 918 words, differing
in words, not timestamps (one reading lost «модифицирующие путь» mid-sentence); batch mode and
`--serve` both, same model, `--attn local` and VAD gate, so the entry point is not the variable.
The GPU was busy (49%, 87 °C) during two of the three — a hypothesis, not a measurement. What
rests on the claim: the `--repair-asr` refusal on Parakeet (DECISIONS 2026-08-06, "two readings
agree" vacuously true), every before/after keyed on `asr_key`, and the scheduler's "same queue →
same artifacts" acceptance. Next step is one measurement, not a code change: `host_guard.py`,
then N decodes of one wav on an idle host, then under load — word counts and word-stream diffs.
A repeat-decode harness answers the wall variance and the determinism rate for one price.

**A slow video mid-sweep, 2026-11-09** (routed from INBOX 2026-11-24): `XAREKtxKFW4` (195 s of
audio, 340 words, 0 holes) logged `88.7s excl. model load`, while `kEJYLAhejfs`, the next video
in the same sweep (546 s, 1528 words), took 11.8 s. Not a first-in-sweep warm-up: the first
video of earlier sweeps runs at the usual rate (`4pG3SJQPAwk` 13.8 s for 717 s on 2026-10-31).
Where the 88 s went inside the worker (VAD, decode, something else) is unmeasured.

**Series on one wav, OVD-86 `transcribe-wall-variance`, measured 2026-12-13** with
`scripts/transcribe_variance.py` (raw rows and `summary.json` under
`work-exp/transcribe-variance/`, consumable). File: `XAREKtxKFW4` `source.wav`, 195.4 s, SHA256
`6d5b0373e32212cc47732240266c9ab4c78adfa34460c4fcdf594a220e67d492`, unchanged across all series.
Host: before every series the guard read the card busy by memory alone, 3136-3196 MiB held by
desktop programs at an idle clock (210-285 MHz, 0-2% util), so the series ran with
`--allow-busy-gpu` on the Captain's decision. CPU load was not guarded, and other agents were
working on the machine that hour. Figures are min / median / max; "client" is the time from the
request to the worker's answer, model load excluded.

| series | runs | client, s | `vad_sec` | `decode_sec` | other |
|---|---|---|---|---|---|
| warm, one process | 10 after the warm-up | 2.55 / 3.65 / 14.06 | 1.85 / 2.86 / 13.13 | 0.64 / 0.68 / 0.92 | warm-up 3.56 s |
| cold, a process per decode | 10 | 2.45 / 2.70 / 7.87 | 1.47 / 1.70 / 6.72 | 0.87 / 1.00 / 1.84 | model load to `ready` 23.7 / 26.8 / 44.8 s |
| under load, one process | 10 after the warm-up | 2.58 / 2.63 / 3.14 | 1.40 / 1.47 / 1.94 | 1.15 / 1.18 / 1.24 | warm-up 4.44 s |

The load was a torch matmul loop beside the worker: at the end of the series nvidia-smi read
99% util, 1290 MHz SM, 9001 MHz memory clock, 93.6 W and 4889 MiB, against 210 MHz, 6001 MHz,
20.6 W and 3136 MiB before it; the SM clock was back at 210 MHz 6.9 s after the load stopped.
The time the worker's own clocks do not cover (client minus `vad_sec` and `wall_sec`) stayed
under 0.01 s on every decode, and no decode had a hole to re-read.

- **Time: the spread is in `vad_sec`, not the decode.** `vad_sec` clocks reading the wav and
  the Silero VAD, both on the CPU. Every outlier sits there: the slowest warm decode took
  14.06 s, of which 13.13 s `vad_sec` and 0.92 s decode. CPU contention is the likely cause and
  a hypothesis: CPU load was not measured. A busy GPU moved the decode (median 0.68 → 1.18 s)
  and not `vad_sec`. The 238.2 s (2026-08-07) and 88.7 s (2026-11-09) did not reproduce: the
  upper bound in this session is 14.06 s per decode on 195 s of audio, model load excluded. Both
  predate OVD-16's phase split, so where their time went stays unknown. The 2026-08-07 32.7 s and
  22.4 s are consistent with the model load (23.7-44.8 s here) inside `work_sec`, as it was
  before OVD-16, if each ran in a fresh worker process, as an isolated re-run of one video does.
- **Words: not deterministic across processes; no repeat differed inside one.** Both 11-decode
  processes (warm, load) returned one text and one set of timestamps each: 0 of 20 repeats,
  which bounds the in-process rate below about 14% (95%) on this one file and proves nothing
  more. The 12 processes of the session
  (warm, 10 cold, load) returned 4 distinct word streams: 7 processes one, 3 another (the warm
  one among them), 1 each the last two. The differences are `TOPS.` against `tops.` and `80 GB`
  (two words) against `80GB` (one), i.e. 340 against 339 words. Against the warm process's first
  decode: warm 0 of 11 differ, cold 8 of 10 differ in text and 2 more in timestamps only, load 11
  of 11 differ — all of them with the most common stream, which 6 cold processes also gave, so
  in the one loaded process the load did not change the words; the process did. Inside a
  process: 0 of 10 repeats on the card under a desktop baseline, 0 of 10 under load. Across
  processes: 9 of the 11 others differ from the warm process. What sets a process's stream is
  not measured (kernel selection at first CUDA use is a hypothesis), and the file decodes as one
  window: a chunked file (over 15 min) was not tested.

**Pass through the pipeline, same session:** `--only transcribe` twice (the second with
`--force`) over 10 videos of 2.7-19.9 min, `XAREKtxKFW4`, `-OH1y7CjIew`, `0pe4xJbouhE`,
`1E_aUPivw1c`, `1fmcdz2EO_c`, `1n0T2Y18hOQ`, `1XgvnwCs2Cw`, `20p5-kQXF_Q`, `2iipfNfks7A`,
`4pG3SJQPAwk` (the first 10 by id with a `source.wav` of 2-20 min and a non-empty transcript,
`XAREKtxKFW4` first), copied into a scratch work root. Pass 1 ran under a 2552 MiB baseline the
guard read busy, pass 2 on a card it read idle (432 MiB).

| pass | stage walls, sum | model load | `vad_sec` | `decode_sec` | `hole_reread_sec` |
|---|---|---|---|---|---|
| 1 | 85.2 s | 21.8 s | 42.9 s | 19.9 s | 0.39 s |
| 2 | 82.0 s | 25.8 s | 38.8 s | 16.8 s | 0.45 s |

`vad_sec` is two thirds of the worker's work on these videos (42.9 of 63.4 s, 38.8 of 56.2 s).
Per video, `work_sec` moved by at most 4.07 s between the passes, on `4pG3SJQPAwk` (14.14 →
10.07 s, of which the decode 6.97 → 4.54 s); every other video moved by 1.6 s or less. The two
passes are two worker processes: at least 6 of the 10 videos came back with word counts one
apart (`worker_n_words`); the second pass overwrote the first one's words, so a change that
keeps the count was not diffed.

### Repeats inside one sentence — only the translator sees them (BACKLOG line `src-seed-repair` cut 2026-11-24)

**Measured 2026-07-25** on `8zJlKmgMT44` (audible repeats at 3:22 and 9:53): `#44` repeats "and
the subtle ways that they can affect our behavior" at a normal 18 ch/s, `#105` repeats "we had to
move stuff around…" plus a stump in a 1.50 s slot. `dup_adjacent` compares NEIGHBOURS and
`rate_implausible` needs a timing anomaly, so both are blind to a clause repeated INSIDE one
sentence. Only the translator's reading pass caught them (`src=garbled` in `translation.json`),
and that signal is printed and goes nowhere.

The line was cut because it fed the signal into `--repair-asr` seeds, a whisper-only mode since
2026-08-06. The observation is not whisper-specific: Parakeet produces repetition too (the
`_dehallucinate` case in CLAUDE.md), and `src` is written by the translator on every route-B run
whatever the engine. Approach note for whoever consumes it: repair seeds are read BEFORE
translation (`auto --batch` on a fresh transcript is the normal case), so `src` can only ever be
an ADDITIONAL seed source, present when `translation.json` already exists.

### Phantom speaker names — `phantom-speaker-names` (OVD-4)

At a speaker change the ASR text carries the names of the hosts of someone else's podcast:
"Aaron Powell", "Aaron Ross Powell", "Trevor Burrus", each also with a "Jr." tail. Nobody in the
video says them. `drop_phantom_names` (`overdub/stages/transcribe.py`) deletes them from
Parakeet's word stream; this block is the evidence its list and its threshold rest on.

**Approach notes** (owner decisions 2026-12-08): a fixed list of names, no general detector; the
removal is at word level, before sentences are built; the number removed is visible per video;
only Parakeet's words are filtered, with `asr_engine = "whisper"` no word is removed.

**Measured 2026-12-08 over `work/`** — 1000 workdirs with a transcript; 933 of their `words.json`
hold words and 67 are empty.

- **Where the names are.** In 35 of 1000 `sentences.json`, and all 35 were written on or after
  2026-08-06, the day the pipeline moved to Parakeet. Among the transcripts with two or more
  speakers written since that date: 30 of 76, up to 66 sentences per video. Of the 430
  name-carrying sentences that have a speaker label, 363 sit on a speaker change; 84 sentences
  are the name and nothing else.
- **They are voiced.** Of the 458 translated sentences that carry a name, at least 437 have it in
  `text_tts`.
- **The name is inserted, not spoken.** The 933 `words.json` hold 508 such sequences. Time per
  word — from the first word's start to the last word's end, over the word count — has a median
  of 0.04 s; 507 of 508 are under 0.15 s and the maximum is 0.19 s. Example, `-RXD4bTuFTo`:
  `breakthroughs.` 486.48–486.96, `Aaron` 487.04–487.12, `Powell,` 487.12–487.12, `no`
  487.44–487.60.
- **A spoken name takes longer.** 9864 pairs of capitalised words in mid-sentence in the same
  files: median 0.36 s per word; 1.0% of the pairs are under 0.15 s, 6.0% under 0.20 s, 16.0%
  under 0.25 s.
- **Forms among the 508**, punctuation aside: "Aaron Powell" 343, "Aaron Ross Powell" 86,
  "Trevor Burrus, Jr." 47, "Trevor Burrus" 18, "Aaron Ross Powell, Jr." 13, and "Aaron Powell,
  Jr." once. The name's last word carries a comma in 19 and a period in 2 ("Trevor Burrus.");
  "Jr." is followed by a colon in 13.
- **Nothing else has this shape.** No other literal made of capitalised words, each no longer
  than 80 ms, occurs in two or more videos.

**What the 0.15 s threshold costs.** One of the 508 insertions stays in the text (`9V6tWC4CdFQ`
at 755.24 s, 0.187 s per word), and a listed name that is really spoken faster than the threshold
is deleted. The measure has to be the average over the name and not its longest word: the five
insertions between 0.10 and 0.15 s per word (`48pxVdmkMIE` three times, `jvqFAi7vkBc`,
`myP8UjAM1pk`; 0.107–0.133 s) each hold a 0.16 s word.

**The sentence end on the name.** The word before the name ends in `.` or `?` in 503 of 508. In
the other 5 it has no terminator, and they are two different cases. In 2 (`PrSf7IOYu-I` at
2936.76 s, `WLBsUarvWTw` at 7053.60 s) the only period between the two speakers, and the segment
end, sit on the name: "…versus the Trevor Burrus. It's so unfortunate…". Deleting the name alone
would make one sentence of two people's lines, so `drop_phantom_names` moves the name's
terminator and segment end to the word before it. Those two words are `the` and `they`. A single
letter or an abbreviation in that place (`a`, `I`, `us`, `no`, `vs`, `am`) has no instance among
the 508, and a period handed to it would end nothing: `_ends_sentence` reads "a." as an initial
and "us." as "U.S.". Such a word takes `...` instead, the form the decoders write (2352 words in
92 `words.json` end in three periods, 4 words in 3 files in `…`, 2026-12-08). An ellipsis ends a
sentence only before a capitalised word or an opening quote or bracket, so after such a word a
line that starts in lower case or with a digit still joins the one before it. In 3 (`48pxVdmkMIE`
at 1542.16 s, `_9V_Hbe-N1A` at 4221.88 s, `kWcPg8t1kJ4` at 1362.88 s) the name carries a comma or
nothing: the text around it was one sentence with the name in it and is one sentence without it,
unless diarize finds a speaker change there.

**Earlier readings, superseded by the block above:** 33 of 956 `sentences.json` carried "Aaron
Powell" (2026-10-31); up to 26 names per video in Dwarkesh Patel and Lex Fridman transcripts
(2026-11-09…11-11); `frYSOKvNiiE` had 21 `text_tts` records with a name.

**Not measured.** The whisper fallback: all 35 transcripts are Parakeet's, and the threshold was
read off its 80 ms timestamp grid. That is why the filter leaves whisper's words alone, in the
stage, in `--transcribe-file` and in the windows `--repair-asr` re-reads: `flatten` stamps every
word of a collapsed whisper alignment 0.02 s (`MIN_WORD_DUR`), so a listed name somebody said in
such a stretch would be under the threshold and deleted. The Russian relative on
`--transcribe-file` ("Редактор субтитров А.Семкин Корректор А.Егорова" over an outro) is a
different mechanism and is not covered by the list.

**Fixture.** `fixtures/phantom-names/<video id>/words-<start>s.json` — five word windows of
`-RXD4bTuFTo`, `48pxVdmkMIE`, `9V6tWC4CdFQ` and `PrSf7IOYu-I`, timestamps as decoded;
`tests/test_phantom_names.py` runs the transcribe stage and `--transcribe-file` over them. The
`9V6tWC4CdFQ` window holds both sides of the threshold: one name at 0.08 s per word and the one
at 0.187 s. The `PrSf7IOYu-I` window is the period that sits on the name.

### `MIN_SENT_CHARS` on Silero — `min-sent-chars-silero` (OVD-28)

`MIN_SENT_CHARS = 15` (`stages/transcribe.py`, `_merge_short`) was calibrated on the retired F5
engine. The question is whether a sentence shorter than that breaks on Silero when it reaches the
engine alone; the answer is an ear verdict on rendered pairs.

**Material, rendered 2026-12-13** by `scripts/min_sent_chars_probe.py` (its docstring is the
runbook: what it selects, how the neighbour is picked, what it skips):

    .venv-asr\Scripts\python.exe -X utf8 scripts\min_sent_chars_probe.py

into `work-exp/min-sent-chars/`: `<id>_<sid>_alone.wav` (the short's `text_tts` alone) and
`<id>_<sid>_merged.wav` (joined with its neighbour in timeline order), Silero `v5_5_ru`, voice
`eugene`, plain text, both versions in one process; `sample.json` beside them holds both texts
and both durations. A candidate is a render unit (`build_units`, shipped grouping) of one
sentence with `src_en` under 15 chars and a non-empty `text_tts`, from the workdirs whose
`translation.json` was written on or after 2026-07-26: **1782 such units with an adjacent
same-speaker neighbour on 2026-12-13**, counted before the `text_tts` dedupe (a short with no
such neighbour is not counted). The sample takes each `text_tts` once, cycles
through EN lengths 1-14 and caps a video at 3: 42 pairs from 25 videos, no render error. Several
shorts are not short utterances but sentences cut mid-phrase ("The", "What I", "I jump in the"),
so the sample mixes two classes: a short that is complete on its own and a fragment of a longer
sentence.

The sample (`side` names the neighbour the merged version joins):

| video | sid | EN len | `src_en` | `text_tts` | side |
|---|---|---|---|---|---|
| `xAfdSak2fs8` | 334 | 1 | I | Я | prev 333 |
| `4G8Ov9ZN6Rs` | 1973 | 2 | Uh | Эм | prev 1972 |
| `6yQEA18C-XI` | 189 | 2 | Um | Эм. | prev 188 |
| `EGiY_Q5mu64` | 1333 | 2 | Um | Э. | prev 1332 |
| `GDN3mPqJdvo` | 2855 | 2 | Um | Э-э. | prev 2854 |
| `L_Guz73e6fw` | 1036 | 3 | The | Кривая | prev 1035 |
| `WLBsUarvWTw` | 1937 | 3 | And | И | prev 1936 |
| `bIEivGo2Ybw` | 2209 | 3 | Oh. | О. | next 2210 |
| `cOehASNva8A` | 2 | 3 | No! | Нет! | prev 1 |
| `69mQPj-c77M` | 229 | 4 | 1-0. | один:ноль. | next 230 |
| `bIEivGo2Ybw` | 1955 | 4 | Hmm. | Хм. | prev 1954 |
| `ul0WwD1Jjac` | 120 | 4 | Yes! | Да! | prev 119 |
| `4G8Ov9ZN6Rs` | 2771 | 5 | Yeah. | Да. | prev 2770 |
| `5epxvUlBRgs` | 632 | 5 | Yeah. | Ага. | next 633 |
| `x4hLyM_aGhM` | 3580 | 5 | Okay. | Окей. | next 3581 |
| `C7307qRmlMI` | 0 | 6 | Hello. | Привет. | next 1 |
| `FV3079hBPnU` | 469 | 6 | Still? | Всё ещё? | prev 468 |
| `_xbGK_5wlfs` | 607 | 6 | What I | Что я | next 608 |
| `FGCP2F_7rQk` | 895 | 7 | cherry. | вишня. | next 896 |
| `krXjSmyLUC0` | 1316 | 7 | Orange. | Оранжевый. | next 1317 |
| `x4hLyM_aGhM` | 1873 | 7 | Really? | Серьёзно? | next 1874 |
| `EGiY_Q5mu64` | 2112 | 8 | Uh Okay. | Э, ладно. | prev 2111 |
| `Y_ZHGak4U-o` | 1567 | 8 | I think. | Кажется. | prev 1566 |
| `krXjSmyLUC0` | 2030 | 8 | I guess. | Наверное. | prev 2029 |
| `4G8Ov9ZN6Rs` | 3248 | 9 | Um, okay. | Эм, ладно. | prev 3247 |
| `GDN3mPqJdvo` | 3066 | 9 | Maybe I'm | Может, я | prev 3065 |
| `Y_ZHGak4U-o` | 234 | 9 | Um, okay. | Так, ладно. | next 235 |
| `5t1vTLU7s40` | 777 | 10 | something. | чего-то ещё. | next 778 |
| `E4PHFnvMzFc` | 1789 | 10 | Hell yeah. | Вот это да. | prev 1788 |
| `dORGO8kTc4U` | 666 | 10 | Thank you. | Спасибо. | next 667 |
| `GDN3mPqJdvo` | 2586 | 11 | I will what | Передам, что | prev 2585 |
| `dkITChVXii0` | 294 | 11 | GP10 sound? | Звук джи-пи десять? | next 295 |
| `nVA0ASqbBhY` | 913 | 11 | Okay. So... | Ладно. Так... | next 914 |
| `5epxvUlBRgs` | 1050 | 12 | Right. Okay. | Верно. Так. | prev 1049 |
| `dORGO8kTc4U` | 1550 | 12 | Um You know? | Знаете? | next 1551 |
| `x4hLyM_aGhM` | 2816 | 12 | That's neat. | Классно. | next 2817 |
| `FGCP2F_7rQk` | 818 | 13 | I jump in the | Я прыгаю в | prev 817 |
| `dORGO8kTc4U` | 898 | 13 | Look at that. | Смотрите-ка. | prev 897 |
| `krXjSmyLUC0` | 470 | 13 | Yes, it does. | Да, делает. | next 471 |
| `EGiY_Q5mu64` | 1908 | 14 | Text mesh pro. | текстмешпро. | next 1909 |
| `P03bQlczlK0` | 225 | 14 | run by itself. | работало само по себе. | next 226 |
| `bIEivGo2Ybw` | 3037 | 14 | Mail settings. | Настройки почты. | prev 3036 |

`work/` and `work-exp/` are consumables: a later run over a changed corpus selects a different
sample, so this table, not `sample.json`, is the record of what was rendered.

**Verdict, the owner's ear, 2026-12-16:** 4 of the 42 `_alone` renders break —
`xAfdSak2fs8` 334 ("I" → «Я»), `4G8Ov9ZN6Rs` 1973 ("Uh" → «Эм»), `EGiY_Q5mu64` 1333
("Um" → «Э.») and `WLBsUarvWTw` 1937 ("And" → «И»); the other 38 pairs are fine. Every break
is a single word of EN length 3 or less, a filler or a bare conjunction: 4 of the 9 heard at
lengths 1-3, none of the 33 at lengths 4-14.

The 4 of 42 is the SAMPLE's rate and is not the answer: the sample is flat over EN length and
hears each text once, while the candidates are neither. The verdict is therefore carried over to
the candidates offline, with no new render (2026-12-16, 1785 candidates, three more than at the
render):

    .venv-asr\Scripts\python.exe -X utf8 scripts\min_sent_chars_probe.py --weigh 4G8Ov9ZN6Rs_1973 EGiY_Q5mu64_1333 WLBsUarvWTw_1937 xAfdSak2fs8_334

Lengths 1-3 are 123 of the 1785 candidates (6.9%); lengths 5 and 8 alone are 47%. Weighting each
length's break rate in the sample by its share of the candidates gives **3.0%**. Giving each
candidate whose `text_tts` was heard that text's verdict (404 candidates; «Эм» alone is 34 of
them, all broken) and the rest their length's rate gives **3.7%**. A bound for what the sample
could have missed: every candidate of length 1-3 broken plus the 95% upper bound for 0 breaks in
33 at lengths 4-14 (8.7%) comes to about 15%. All three are under the card's bar of 1 in 5, so
`MIN_SENT_CHARS = 15` holds on Silero and is not changed.

The verdict is bounded by the sample: single-sentence render units only, so almost every short
sat more than `group_gap_max` (1.2 s) from its neighbour, and every pair was voiced by `eugene`.

### Length cuts of the sentence rebuild under Parakeet — `rebuild-truncated-endings` (OVD-95)

**Measured 2026-12-16** with `scripts/resegment_cut_audit.py --root work` (the definitions are
its docstring), read-only over the `sentences.json`, `translation.json`, `diar.json` and
`timings.json` on disk; nothing re-cut, re-transcribed or re-translated. Population: the
workdirs whose `timings.json` carries a Parakeet `asr_key` and that hold `translation.json`,
without the 10 of the transcript route that kept their dub (`transcript_view.json`, no
`diar.json`): 550, of which 549 counted and 1 skipped for a translation that does not pair with
its sentences (all eleven listed below). A unit is one `translation.json` record.

- **Length cut**, read from the text because `_split_overlong` leaves no mark in
  `sentences.json`: a boundary whose left sentence, with the quotes and brackets the rebuild
  strips before its own terminator test (`transcribe._WRAP`) taken off its end, does not end in
  `.!?…` and whose two sentences carry the same `speaker` (both absent counts as the same). It is counted on
  the unit to its LEFT, and "truncated on cuts" is a cut whose left unit has `src: truncated`.
- **Groups:** `single` — `diar.json` names one speaker; `multi` — two or more, with the two units
  of every speaker change and one unit on either side of them left out of every count, minutes
  included; `undiarized` — no `diar.json`, the speaker unknown.
- **Minutes** are the summed `end - start` of the counted units ("min"). A cross-check counts the
  truncated units on length cuts and the minutes both over every sentence of the same workdirs
  ("truncated on cuts, all", "all min"), the units left out of `multi` included in both; it
  differs from the counted figures in `multi` alone.
- **What the text cannot tell.** A speaker who really broke off mid-phrase reads exactly like a
  rebuild cut, and an abbreviation or an initial ("Dr.", "J.") ends in a period and is not counted
  as a cut. A scratch check on the same day, approximate: 8080 of the 8415 cuts (1410 of the 1462
  truncated ones) sit between two sentences that together run over 15 s or 240 characters of
  joined text, i.e. `_split_overlong`'s caps give or take one character of its count; a pair under
  them can still come from a parent split more than once. 25 cuts read as text (15 truncated, 10
  drawn from all, seed 0): 12 at a comma, 8 before a conjunction (one of them a restart, `BwAV0L9wuUQ`
  #1526), 2 at the hard midpoint inside a clause, 1 a real break-off joined across a pause
  (`4G8Ov9ZN6Rs` #3582, "…the last last thing before we" | "This is my little boy Toast."), and 2
  a turn of another speaker read as one voice (`GDN3mPqJdvo` #2585, #2586) — in the undiarized
  group "no speaker" is not "one voice", and such a change counts there as a length cut.
- **Cross-check.** `GDN3mPqJdvo` reproduces the 2026-09-19 figure: 121 `truncated` of 3171 units.
- **Re-run the same day with the rebuild's `_WRAP`** in place of a shorter closer list (» " ' ) ]):
  the output is byte-identical: no sentence on the left of a same-speaker boundary ends its
  terminator inside curly quotes, braces or the other marks the short list missed, and every
  figure below stands for both.

**Totals, 2026-12-16** (`n (share)`: truncated and length cuts over the units, truncated on cuts
over the cuts; "per unit" and "per 10 min" are the truncated units on cuts over the counted units
and their minutes, "per 10 min of all" is "truncated on cuts, all" over "all min"):

| group | videos | units | min | truncated | length cuts | truncated on cuts | per unit | per 10 min | all min | truncated on cuts, all | per 10 min of all |
|---|---|---|---|---|---|---|---|---|---|---|---|
| single | 17 | 3731 | 338.5 | 49 (1.3%) | 133 (3.6%) | 37 (27.8%) | 0.99% | 1.09 | 338.5 | 37 | 1.09 |
| multi | 69 | 47545 | 4363.3 | 686 (1.4%) | 3617 (7.6%) | 505 (14.0%) | 1.06% | 1.16 | 8119.0 | 808 | 1.00 |
| undiarized | 463 | 108340 | 8617.0 | 1273 (1.2%) | 4665 (4.3%) | 920 (19.7%) | 0.85% | 1.07 | 8617.0 | 920 | 1.07 |
| corpus | 549 | 159616 | 13318.8 | 2008 (1.3%) | 8415 (5.3%) | 1462 (17.4%) | 0.92% | 1.10 | 17074.4 | 1765 | 1.03 |

**Verdict by the card's rule** (the fix opens when truncated units on length cuts are at least 2%
of the units or at least one per 10 minutes of speech, over the whole corpus). As counted: 1462
of 159616 units, **0.92%**, under the share bar; **1.10 per 10 minutes** over the 13318.8 minutes
of the counted units, over the rate bar, so the rule's literal output is "opens". The cross-check
over every sentence reads the same way: 1765 over 17074.4 minutes, 1.03 per 10 minutes.

That output does not survive the cuts that are not the rebuild's. Both rates count every
text-read cut as a rebuild cut, and the sample above found 2 of the 15 truncated cuts read are
not (`4G8Ov9ZN6Rs` #3582, a real break-off; `GDN3mPqJdvo` #2586, a turn of another speaker):
13.3%, with a 95% Clopper-Pearson interval of 1.7-40.5%. The counted rate stays over the bar for
any such share under 8.9% (1 - 1/1.0977), the cross-check for any share under 3.3%; both
break-evens lie inside the interval. With the share taken out at the interval's ends the counted
rate runs from 0.65 to 1.08 per 10 minutes, 0.95 at the point estimate. Two biases pull opposite
ways and their net is unknown: cuts that are not the rebuild's push the count down, and the cuts
after "Dr." or an initial, which the text test misses, push it up.

**The measurement does not separate the rate from the bar** (2026-12-16): as counted it opens,
with the sample's share taken out it closes, and 15 rows cannot say which. Deciding it takes more
truncated length cuts read by hand, the number set by how far the true share sits from the 8.9%
break-even (95% interval, normal approximation, its half-width equal to that distance, no
finite-population correction over the 1462): about 230 if the share is near the sample's 13.3%,
about 420 at 12%, about 2900 at 10%. A share that close to the break-even is not decidable by any
sample, since 1462 exist; the rate then sits at the bar within what the text can tell. A turn
change in the undiarized group reads as one voice in the text, so reading those cuts takes the
audio or a diarization, not the text alone.

Three more facts beside the verdict, 2026-12-16:

- even as counted, the margin rests on two long videos: without `g12XptqbrVU` and `GDN3mPqJdvo`
  (221 of the 1462, 532.7 min) the counted-units rate is 0.97 per 10 minutes. `GDN3mPqJdvo` is a
  multi-voice panel without diarization, where a turn change read as one voice counts as a length
  cut (see the sample above);
- over the counted units each group alone is over the rate bar (single 1.09, multi 1.16,
  undiarized 1.07), so the rate does not come from one group;
- the class is where `truncated` lives: 1462 of the 2008 `truncated` units (72.8%) sit on a length
  cut, while length cuts are 5.3% of the units.

Ten videos with the most truncated units on length cuts:

| video | group | units | min | truncated | length cuts | truncated on cuts |
|---|---|---|---|---|---|---|
| `g12XptqbrVU` | undiarized | 2650 | 254.4 | 149 (5.6%) | 329 (12.4%) | 135 (41.0%) |
| `GDN3mPqJdvo` | undiarized | 3171 | 278.3 | 121 (3.8%) | 275 (8.7%) | 86 (31.3%) |
| `_1f-o0nqpEI` | multi | 1998 | 159.8 | 70 (3.5%) | 109 (5.5%) | 62 (56.9%) |
| `vagyIcmIGOQ` | multi | 3078 | 250.8 | 73 (2.4%) | 86 (2.8%) | 59 (68.6%) |
| `5t1vTLU7s40` | multi | 786 | 90.6 | 57 (7.3%) | 134 (17.0%) | 57 (42.5%) |
| `h7PMmsUb5w0` | undiarized | 5000 | 339.7 | 157 (3.1%) | 261 (5.2%) | 55 (21.1%) |
| `HUkBz-cdB-k` | multi | 1262 | 112.7 | 44 (3.5%) | 70 (5.5%) | 41 (58.6%) |
| `69lmLakvDdE` | multi | 1118 | 109.4 | 43 (3.8%) | 106 (9.5%) | 32 (30.2%) |
| `4G8Ov9ZN6Rs` | undiarized | 3608 | 342.5 | 35 (1.0%) | 354 (9.8%) | 31 (8.8%) |
| `v0gjI__RyCY` | multi | 443 | 52.5 | 33 (7.4%) | 67 (15.1%) | 31 (46.3%) |

Skipped workdirs:

- `20p5-kQXF_Q` — transcript route, dub kept (transcript_view.json)
- `21EYKqUsPfg` — transcript route, dub kept (transcript_view.json)
- `bJD1NpdMY5s` — transcript route, dub kept (transcript_view.json)
- `frYSOKvNiiE` — transcript route, dub kept (transcript_view.json)
- `iewm45atodE` — transcript route, dub kept (transcript_view.json)
- `KBPOTklFTiU` — transcript route, dub kept (transcript_view.json)
- `kWcPg8t1kJ4` — transcript route, dub kept (transcript_view.json)
- `nyvmYnz6EAg` — transcript route, dub kept (transcript_view.json)
- `u15N3l4RT80` — transcript route, dub kept (transcript_view.json)
- `uFYLIdYXntk` — 150 sentences, 149 translation records
- `XLaRfZ4AHn8` — transcript route, dub kept (transcript_view.json)

Per video, 2026-12-16:

| video | group | units | min | truncated | length cuts | truncated on cuts |
|---|---|---|---|---|---|---|
| `-0UD2WI36XU` | undiarized | 147 | 10.4 | 1 (0.7%) | 6 (4.1%) | 1 (16.7%) |
| `-HzgcbRXUK8` | multi | 675 | 70.0 | 3 (0.4%) | 83 (12.3%) | 1 (1.2%) |
| `-j5CIaQQaTA` | undiarized | 75 | 7.2 | 1 (1.3%) | 10 (13.3%) | 1 (10.0%) |
| `-JGYgr4pezA` | undiarized | 241 | 21.6 | 1 (0.4%) | 1 (0.4%) | 1 (100.0%) |
| `-mU2GiEB7XA` | undiarized | 55 | 3.6 | 0 (0.0%) | 0 (0.0%) | 0 |
| `-OH1y7CjIew` | undiarized | 45 | 3.9 | 0 (0.0%) | 0 (0.0%) | 0 |
| `-RXD4bTuFTo` | multi | 854 | 84.0 | 2 (0.2%) | 127 (14.9%) | 0 (0.0%) |
| `-SsM65uwvpg` | undiarized | 88 | 6.7 | 1 (1.1%) | 1 (1.1%) | 0 (0.0%) |
| `-zzmfjIiC3M` | undiarized | 38 | 3.5 | 0 (0.0%) | 1 (2.6%) | 0 (0.0%) |
| `0aBy8wLnpQ8` | undiarized | 135 | 10.7 | 0 (0.0%) | 1 (0.7%) | 0 (0.0%) |
| `0DOFr-Hv1JY` | undiarized | 46 | 3.7 | 0 (0.0%) | 0 (0.0%) | 0 |
| `0FsmP9vF7ws` | undiarized | 14 | 1.4 | 0 (0.0%) | 0 (0.0%) | 0 |
| `0kNF4-nYd1o` | undiarized | 215 | 15.9 | 1 (0.5%) | 5 (2.3%) | 1 (20.0%) |
| `0Kyd7yEEAPE` | undiarized | 81 | 6.6 | 0 (0.0%) | 3 (3.7%) | 0 (0.0%) |
| `0m60QbT85Tc` | undiarized | 260 | 25.8 | 0 (0.0%) | 6 (2.3%) | 0 (0.0%) |
| `0M8cxx0FQlY` | undiarized | 78 | 5.6 | 0 (0.0%) | 0 (0.0%) | 0 |
| `0MDu2W0cldQ` | undiarized | 223 | 19.8 | 0 (0.0%) | 4 (1.8%) | 0 (0.0%) |
| `0O6rXzSpIwU` | undiarized | 154 | 15.2 | 3 (1.9%) | 31 (20.1%) | 3 (9.7%) |
| `0pe4xJbouhE` | undiarized | 28 | 1.1 | 0 (0.0%) | 0 (0.0%) | 0 |
| `19An-DP-bHM` | undiarized | 18 | 0.8 | 0 (0.0%) | 0 (0.0%) | 0 |
| `1agSNKuAfTM` | undiarized | 280 | 24.1 | 16 (5.7%) | 15 (5.4%) | 15 (100.0%) |
| `1E_aUPivw1c` | undiarized | 73 | 2.8 | 2 (2.7%) | 0 (0.0%) | 0 |
| `1fmcdz2EO_c` | undiarized | 44 | 5.4 | 3 (6.8%) | 7 (15.9%) | 3 (42.9%) |
| `1KEvpgu77V8` | undiarized | 2244 | 126.9 | 13 (0.6%) | 60 (2.7%) | 0 (0.0%) |
| `1n0T2Y18hOQ` | undiarized | 100 | 9.3 | 1 (1.0%) | 1 (1.0%) | 0 (0.0%) |
| `1R35AUQMJvI` | undiarized | 172 | 18.4 | 4 (2.3%) | 4 (2.3%) | 4 (100.0%) |
| `1S7ke6F8sV4` | undiarized | 47 | 4.0 | 1 (2.1%) | 1 (2.1%) | 1 (100.0%) |
| `1ThOtTPm7pQ` | undiarized | 193 | 19.6 | 0 (0.0%) | 2 (1.0%) | 0 (0.0%) |
| `1XgvnwCs2Cw` | undiarized | 49 | 5.1 | 2 (4.1%) | 1 (2.0%) | 1 (100.0%) |
| `1xw8-y4duDQ` | undiarized | 0 | 0.0 | 0 | 0 | 0 |
| `247cXLkYt2M` | undiarized | 109 | 9.2 | 0 (0.0%) | 2 (1.8%) | 0 (0.0%) |
| `27uKJvOpdYw` | undiarized | 117 | 11.2 | 5 (4.3%) | 3 (2.6%) | 3 (100.0%) |
| `2_P9gnr_hn0` | undiarized | 56 | 3.6 | 1 (1.8%) | 1 (1.8%) | 1 (100.0%) |
| `2BdBfsXbST8` | multi | 337 | 43.5 | 10 (3.0%) | 105 (31.2%) | 10 (9.5%) |
| `2dTENijF30c` | undiarized | 236 | 19.6 | 0 (0.0%) | 4 (1.7%) | 0 (0.0%) |
| `2nt9lR9S6e0` | undiarized | 45 | 3.6 | 0 (0.0%) | 0 (0.0%) | 0 |
| `34ky600VTN0` | undiarized | 100 | 8.9 | 1 (1.0%) | 1 (1.0%) | 1 (100.0%) |
| `3DMZETkPieI` | undiarized | 100 | 7.8 | 0 (0.0%) | 0 (0.0%) | 0 |
| `3kxD-vWPIJY` | undiarized | 104 | 8.3 | 0 (0.0%) | 4 (3.8%) | 0 (0.0%) |
| `3owcMLGx0NQ` | undiarized | 159 | 12.0 | 0 (0.0%) | 0 (0.0%) | 0 |
| `3so7xdZHKxw` | undiarized | 161 | 14.3 | 1 (0.6%) | 2 (1.2%) | 1 (50.0%) |
| `43hDutnQigY` | undiarized | 95 | 7.7 | 0 (0.0%) | 0 (0.0%) | 0 |
| `48pxVdmkMIE` | multi | 445 | 43.9 | 0 (0.0%) | 42 (9.4%) | 0 (0.0%) |
| `49AMhhzVJiw` | undiarized | 367 | 28.5 | 4 (1.1%) | 4 (1.1%) | 4 (100.0%) |
| `49gHWuepxxE` | undiarized | 21 | 1.8 | 0 (0.0%) | 0 (0.0%) | 0 |
| `4G8Ov9ZN6Rs` | undiarized | 3608 | 342.5 | 35 (1.0%) | 354 (9.8%) | 31 (8.8%) |
| `4GLSzuYXh6w` | multi | 467 | 46.4 | 4 (0.9%) | 32 (6.9%) | 1 (3.1%) |
| `4pG3SJQPAwk` | single | 122 | 11.6 | 0 (0.0%) | 6 (4.9%) | 0 (0.0%) |
| `4WMusTf6m40` | undiarized | 299 | 23.5 | 1 (0.3%) | 8 (2.7%) | 0 (0.0%) |
| `56I72m5wDj4` | undiarized | 261 | 21.2 | 0 (0.0%) | 10 (3.8%) | 0 (0.0%) |
| `5a5O8yQpQu8` | undiarized | 245 | 17.7 | 1 (0.4%) | 1 (0.4%) | 1 (100.0%) |
| `5d-shXKoRl8` | undiarized | 8 | 0.7 | 0 (0.0%) | 0 (0.0%) | 0 |
| `5deI6eLUdlw` | undiarized | 15 | 1.2 | 0 (0.0%) | 0 (0.0%) | 0 |
| `5epxvUlBRgs` | undiarized | 2401 | 215.0 | 25 (1.0%) | 173 (7.2%) | 19 (11.0%) |
| `5oyaHqiKhSU` | undiarized | 159 | 13.3 | 0 (0.0%) | 0 (0.0%) | 0 |
| `5PxdpblUd0s` | undiarized | 595 | 56.4 | 1 (0.2%) | 27 (4.5%) | 1 (3.7%) |
| `5t1vTLU7s40` | multi | 786 | 90.6 | 57 (7.3%) | 134 (17.0%) | 57 (42.5%) |
| `5wiGIAz07w8` | undiarized | 155 | 11.8 | 0 (0.0%) | 1 (0.6%) | 0 (0.0%) |
| `5ymw0v7Wz3A` | undiarized | 198 | 14.2 | 1 (0.5%) | 0 (0.0%) | 0 |
| `69lmLakvDdE` | multi | 1118 | 109.4 | 43 (3.8%) | 106 (9.5%) | 32 (30.2%) |
| `69mQPj-c77M` | undiarized | 362 | 22.2 | 0 (0.0%) | 0 (0.0%) | 0 |
| `6csUPwluBYI` | undiarized | 109 | 10.1 | 3 (2.8%) | 9 (8.3%) | 3 (33.3%) |
| `6h89MMlbuWM` | undiarized | 70 | 5.4 | 0 (0.0%) | 0 (0.0%) | 0 |
| `6Hj56GdFpgs` | undiarized | 38 | 2.7 | 0 (0.0%) | 0 (0.0%) | 0 |
| `6IwthvMnIkc` | undiarized | 93 | 6.9 | 0 (0.0%) | 0 (0.0%) | 0 |
| `6kMkP1YqKW8` | undiarized | 0 | 0.0 | 0 | 0 | 0 |
| `6TcD-sMgW0Q` | undiarized | 79 | 7.9 | 0 (0.0%) | 2 (2.5%) | 0 (0.0%) |
| `6uXaO4AjRJA` | undiarized | 176 | 15.4 | 11 (6.2%) | 11 (6.2%) | 11 (100.0%) |
| `6yQEA18C-XI` | multi | 270 | 26.2 | 0 (0.0%) | 28 (10.4%) | 0 (0.0%) |
| `6z4ePR7YYa8` | undiarized | 182 | 14.5 | 2 (1.1%) | 2 (1.1%) | 2 (100.0%) |
| `8-boBsWcr5A` | multi | 614 | 55.0 | 8 (1.3%) | 37 (6.0%) | 4 (10.8%) |
| `8Aoq6mJeAXI` | multi | 65 | 6.5 | 1 (1.5%) | 4 (6.2%) | 1 (25.0%) |
| `8bRS9RRWfSs` | undiarized | 67 | 5.8 | 0 (0.0%) | 0 (0.0%) | 0 |
| `8n_v1aJmLmc` | undiarized | 73 | 5.2 | 0 (0.0%) | 0 (0.0%) | 0 |
| `90GPXUZWscM` | undiarized | 0 | 0.0 | 0 | 0 | 0 |
| `921e0SXKl2U` | undiarized | 181 | 15.2 | 3 (1.7%) | 3 (1.7%) | 3 (100.0%) |
| `92AHZdnOGik` | undiarized | 0 | 0.0 | 0 | 0 | 0 |
| `9GtcbnmldcY` | multi | 59 | 6.4 | 5 (8.5%) | 6 (10.2%) | 5 (83.3%) |
| `9ihdqQ2lJB4` | single | 51 | 5.2 | 4 (7.8%) | 4 (7.8%) | 3 (75.0%) |
| `9jgR-Ih_wGs` | undiarized | 101 | 7.9 | 3 (3.0%) | 3 (3.0%) | 3 (100.0%) |
| `9ODI3wMPZIw` | undiarized | 76 | 5.6 | 1 (1.3%) | 2 (2.6%) | 1 (50.0%) |
| `9RtywbN--QE` | undiarized | 215 | 17.1 | 4 (1.9%) | 5 (2.3%) | 2 (40.0%) |
| `9TU0XjJqpOg` | undiarized | 37 | 3.9 | 3 (8.1%) | 2 (5.4%) | 2 (100.0%) |
| `9V6tWC4CdFQ` | multi | 777 | 67.9 | 10 (1.3%) | 33 (4.2%) | 4 (12.1%) |
| `9vv6Y5aQ_Is` | undiarized | 246 | 17.8 | 0 (0.0%) | 6 (2.4%) | 0 (0.0%) |
| `_1f-o0nqpEI` | multi | 1998 | 159.8 | 70 (3.5%) | 109 (5.5%) | 62 (56.9%) |
| `_9V_Hbe-N1A` | multi | 652 | 59.8 | 10 (1.5%) | 36 (5.5%) | 9 (25.0%) |
| `_da8WNeZZ4w` | undiarized | 134 | 10.3 | 0 (0.0%) | 2 (1.5%) | 0 (0.0%) |
| `_F_mlSV0Gxs` | undiarized | 179 | 17.7 | 1 (0.6%) | 5 (2.8%) | 1 (20.0%) |
| `_f_rtbW_uFM` | undiarized | 27 | 2.5 | 0 (0.0%) | 1 (3.7%) | 0 (0.0%) |
| `_GYbeYDq-ug` | undiarized | 40 | 3.1 | 0 (0.0%) | 0 (0.0%) | 0 |
| `_Rq-6FDxids` | undiarized | 144 | 13.5 | 1 (0.7%) | 12 (8.3%) | 1 (8.3%) |
| `_S_pcncg2YI` | undiarized | 81 | 8.1 | 0 (0.0%) | 0 (0.0%) | 0 |
| `_VjyPShDsjo` | undiarized | 32 | 3.2 | 3 (9.4%) | 3 (9.4%) | 3 (100.0%) |
| `_zgnSbu5GqE` | single | 117 | 11.9 | 1 (0.9%) | 10 (8.5%) | 0 (0.0%) |
| `_Zy43YofawY` | undiarized | 1572 | 93.3 | 10 (0.6%) | 17 (1.1%) | 0 (0.0%) |
| `A0Qin_J_8Bc` | undiarized | 13 | 1.4 | 1 (7.7%) | 1 (7.7%) | 1 (100.0%) |
| `a1L7k35EHIc` | undiarized | 138 | 11.1 | 1 (0.7%) | 1 (0.7%) | 1 (100.0%) |
| `A51O6t4M92M` | undiarized | 23 | 1.5 | 0 (0.0%) | 0 (0.0%) | 0 |
| `a93pxtoSTcc` | undiarized | 173 | 14.9 | 2 (1.2%) | 7 (4.0%) | 0 (0.0%) |
| `AaTRHFaaPG8` | multi | 707 | 76.6 | 1 (0.1%) | 113 (16.0%) | 1 (0.9%) |
| `AAY2ymq5QRs` | undiarized | 114 | 11.5 | 3 (2.6%) | 14 (12.3%) | 3 (21.4%) |
| `adxNn3Jgpg0` | undiarized | 44 | 5.8 | 2 (4.5%) | 2 (4.5%) | 2 (100.0%) |
| `AgT7tS8Hudc` | undiarized | 46 | 2.2 | 0 (0.0%) | 0 (0.0%) | 0 |
| `AKSSEDgoexY` | undiarized | 63 | 4.9 | 0 (0.0%) | 0 (0.0%) | 0 |
| `AmNVQQ-YOoE` | undiarized | 220 | 15.7 | 2 (0.9%) | 4 (1.8%) | 1 (25.0%) |
| `aN5nqkGBQDY` | undiarized | 91 | 7.9 | 1 (1.1%) | 1 (1.1%) | 1 (100.0%) |
| `ANmTVYkEtLw` | undiarized | 125 | 10.8 | 1 (0.8%) | 5 (4.0%) | 1 (20.0%) |
| `apbkPwf9xJw` | undiarized | 142 | 13.1 | 4 (2.8%) | 4 (2.8%) | 4 (100.0%) |
| `aR20FWCCjAs` | multi | 521 | 47.8 | 6 (1.2%) | 29 (5.6%) | 2 (6.9%) |
| `arn_3WzCJQ8` | undiarized | 100 | 8.7 | 1 (1.0%) | 1 (1.0%) | 1 (100.0%) |
| `at6aeXHF1gg` | undiarized | 104 | 9.7 | 2 (1.9%) | 2 (1.9%) | 2 (100.0%) |
| `AUF15I3sy6s` | undiarized | 101 | 8.2 | 0 (0.0%) | 1 (1.0%) | 0 (0.0%) |
| `AvgCkHrcj90` | undiarized | 112 | 8.4 | 0 (0.0%) | 4 (3.6%) | 0 (0.0%) |
| `AxMzEQwPP5M` | multi | 25 | 1.3 | 0 (0.0%) | 0 (0.0%) | 0 |
| `AxopC4yW4uY` | undiarized | 96 | 8.3 | 1 (1.0%) | 0 (0.0%) | 0 |
| `b29ExPgFNpI` | undiarized | 119 | 8.8 | 12 (10.1%) | 12 (10.1%) | 12 (100.0%) |
| `B7_RcXqOOWM` | undiarized | 30 | 2.3 | 0 (0.0%) | 0 (0.0%) | 0 |
| `ba4Tc_OUpNg` | undiarized | 71 | 5.9 | 5 (7.0%) | 5 (7.0%) | 5 (100.0%) |
| `BAT4P-Tkc7U` | undiarized | 142 | 8.3 | 0 (0.0%) | 4 (2.8%) | 0 (0.0%) |
| `bc6uFV9CJGg` | multi | 481 | 49.2 | 3 (0.6%) | 46 (9.6%) | 2 (4.3%) |
| `Bd4CQIjGVpc` | undiarized | 114 | 7.1 | 3 (2.6%) | 3 (2.6%) | 3 (100.0%) |
| `BF9Z5NglvdE` | undiarized | 89 | 7.9 | 0 (0.0%) | 5 (5.6%) | 0 (0.0%) |
| `bHkUurqEX10` | undiarized | 41 | 2.8 | 0 (0.0%) | 0 (0.0%) | 0 |
| `bIEivGo2Ybw` | undiarized | 3469 | 297.3 | 5 (0.1%) | 246 (7.1%) | 4 (1.6%) |
| `Bkwa6d1YzVw` | undiarized | 108 | 9.8 | 2 (1.9%) | 13 (12.0%) | 2 (15.4%) |
| `bnFHLkkgl3o` | undiarized | 138 | 11.7 | 13 (9.4%) | 13 (9.4%) | 13 (100.0%) |
| `BNZtUB7yhX4` | undiarized | 72 | 6.1 | 1 (1.4%) | 1 (1.4%) | 1 (100.0%) |
| `bp7REZBV4P4` | undiarized | 106 | 9.1 | 0 (0.0%) | 0 (0.0%) | 0 |
| `bPaDuGiSHFg` | undiarized | 180 | 14.2 | 1 (0.6%) | 9 (5.0%) | 0 (0.0%) |
| `BPNr_txi6TU` | undiarized | 279 | 23.3 | 1 (0.4%) | 10 (3.6%) | 0 (0.0%) |
| `BqAEE4VIfQU` | undiarized | 95 | 7.5 | 5 (5.3%) | 3 (3.2%) | 3 (100.0%) |
| `bRFLE9qi3t8` | undiarized | 123 | 12.5 | 2 (1.6%) | 6 (4.9%) | 2 (33.3%) |
| `BtexfEcmdts` | undiarized | 220 | 18.2 | 1 (0.5%) | 9 (4.1%) | 0 (0.0%) |
| `bVXiNb9RyyI` | undiarized | 21 | 1.4 | 0 (0.0%) | 0 (0.0%) | 0 |
| `BwAV0L9wuUQ` | undiarized | 2874 | 264.2 | 10 (0.3%) | 190 (6.6%) | 8 (4.2%) |
| `C8Cuwq1eqDw` | undiarized | 156 | 12.0 | 0 (0.0%) | 3 (1.9%) | 0 (0.0%) |
| `cDdGGthGA6M` | undiarized | 26 | 2.3 | 1 (3.8%) | 1 (3.8%) | 1 (100.0%) |
| `cdiD-9MMpb0` | multi | 820 | 63.7 | 4 (0.5%) | 28 (3.4%) | 0 (0.0%) |
| `CfGBh06x7rI` | undiarized | 96 | 6.6 | 1 (1.0%) | 1 (1.0%) | 1 (100.0%) |
| `ChNLgVLm5xg` | undiarized | 163 | 11.5 | 1 (0.6%) | 1 (0.6%) | 1 (100.0%) |
| `CHYxjpYep_M` | undiarized | 232 | 22.8 | 0 (0.0%) | 4 (1.7%) | 0 (0.0%) |
| `cJQQizjl7eo` | undiarized | 22 | 1.4 | 1 (4.5%) | 1 (4.5%) | 1 (100.0%) |
| `cJWKuvZftPI` | undiarized | 88 | 10.0 | 5 (5.7%) | 6 (6.8%) | 5 (83.3%) |
| `CkozJ6YOhKU` | undiarized | 226 | 15.3 | 0 (0.0%) | 0 (0.0%) | 0 |
| `CMFjgWQCGC8` | undiarized | 222 | 21.0 | 2 (0.9%) | 7 (3.2%) | 2 (28.6%) |
| `COJAZQM1aeQ` | undiarized | 21 | 1.4 | 0 (0.0%) | 0 (0.0%) | 0 |
| `cpJ0I_HX8W8` | undiarized | 12 | 1.2 | 0 (0.0%) | 0 (0.0%) | 0 |
| `ctsHqR2vtWQ` | undiarized | 654 | 52.9 | 22 (3.4%) | 56 (8.6%) | 16 (28.6%) |
| `D2yH_UNiGqE` | undiarized | 0 | 0.0 | 0 | 0 | 0 |
| `db7vp5860tU` | undiarized | 183 | 8.2 | 0 (0.0%) | 0 (0.0%) | 0 |
| `dDCC70W9vr0` | undiarized | 189 | 16.1 | 2 (1.1%) | 2 (1.1%) | 2 (100.0%) |
| `DeiYgv35VCo` | undiarized | 14 | 1.4 | 0 (0.0%) | 0 (0.0%) | 0 |
| `dJt5HgVmB6g` | undiarized | 677 | 34.8 | 2 (0.3%) | 5 (0.7%) | 0 (0.0%) |
| `djwPvJG602E` | undiarized | 403 | 33.6 | 0 (0.0%) | 9 (2.2%) | 0 (0.0%) |
| `dkITChVXii0` | multi | 357 | 23.0 | 2 (0.6%) | 1 (0.3%) | 0 (0.0%) |
| `DMJ7i4nuMVA` | undiarized | 140 | 12.4 | 1 (0.7%) | 1 (0.7%) | 1 (100.0%) |
| `Dn8fCuaL-RA` | undiarized | 84 | 7.4 | 0 (0.0%) | 4 (4.8%) | 0 (0.0%) |
| `dNrTrx42DGQ` | multi | 497 | 31.0 | 8 (1.6%) | 10 (2.0%) | 2 (20.0%) |
| `DO9GI4gxUOw` | undiarized | 247 | 24.4 | 1 (0.4%) | 20 (8.1%) | 0 (0.0%) |
| `dORGO8kTc4U` | undiarized | 2433 | 198.9 | 9 (0.4%) | 165 (6.8%) | 7 (4.2%) |
| `dPmAUNjpmNM` | undiarized | 0 | 0.0 | 0 | 0 | 0 |
| `DPZ4eB0kT1Y` | undiarized | 79 | 6.6 | 0 (0.0%) | 0 (0.0%) | 0 |
| `dy111JFU6hY` | single | 45 | 6.7 | 1 (2.2%) | 10 (22.2%) | 1 (10.0%) |
| `e-hTTVr_pDI` | undiarized | 125 | 8.6 | 0 (0.0%) | 6 (4.8%) | 0 (0.0%) |
| `E4PHFnvMzFc` | multi | 2168 | 182.0 | 13 (0.6%) | 71 (3.3%) | 1 (1.4%) |
| `easvMCCBFkQ` | undiarized | 147 | 13.2 | 2 (1.4%) | 2 (1.4%) | 2 (100.0%) |
| `EE1R8FYUJm0` | multi | 392 | 49.2 | 2 (0.5%) | 109 (27.8%) | 2 (1.8%) |
| `EGiY_Q5mu64` | undiarized | 2204 | 185.4 | 29 (1.3%) | 167 (7.6%) | 27 (16.2%) |
| `EGV79NQS7O0` | single | 21 | 1.0 | 0 (0.0%) | 0 (0.0%) | 0 |
| `EkPfhzIbp2g` | undiarized | 114 | 9.6 | 0 (0.0%) | 1 (0.9%) | 0 (0.0%) |
| `eLUR4UXDR3M` | undiarized | 20 | 1.7 | 0 (0.0%) | 2 (10.0%) | 0 (0.0%) |
| `en0GuyhieQk` | undiarized | 17 | 1.1 | 0 (0.0%) | 0 (0.0%) | 0 |
| `ena8YlxHK5A` | undiarized | 107 | 11.3 | 0 (0.0%) | 5 (4.7%) | 0 (0.0%) |
| `eog15BLdmh4` | multi | 59 | 4.6 | 2 (3.4%) | 4 (6.8%) | 1 (25.0%) |
| `eP6Mti85HeQ` | undiarized | 66 | 5.0 | 0 (0.0%) | 5 (7.6%) | 0 (0.0%) |
| `EP75gPFlJdk` | undiarized | 96 | 9.9 | 8 (8.3%) | 8 (8.3%) | 8 (100.0%) |
| `EqmOsEK5DCg` | undiarized | 24 | 2.0 | 0 (0.0%) | 2 (8.3%) | 0 (0.0%) |
| `ERg0j1fSyJE` | undiarized | 212 | 22.0 | 2 (0.9%) | 9 (4.2%) | 2 (22.2%) |
| `ERpNuLzKmJY` | undiarized | 64 | 7.2 | 3 (4.7%) | 4 (6.2%) | 2 (50.0%) |
| `eRVRioN4GwA` | undiarized | 210 | 18.9 | 1 (0.5%) | 1 (0.5%) | 1 (100.0%) |
| `EuOg5f_Egns` | single | 53 | 4.2 | 1 (1.9%) | 0 (0.0%) | 0 |
| `EV7WhVT270Q` | multi | 1494 | 140.5 | 23 (1.5%) | 108 (7.2%) | 16 (14.8%) |
| `EwJFSZE2kws` | undiarized | 46 | 3.7 | 2 (4.3%) | 2 (4.3%) | 2 (100.0%) |
| `eZ5VpPJjddA` | undiarized | 101 | 8.7 | 0 (0.0%) | 3 (3.0%) | 0 (0.0%) |
| `f-D4266zN_U` | multi | 188 | 22.8 | 1 (0.5%) | 22 (11.7%) | 0 (0.0%) |
| `F3v4lJGj2nI` | undiarized | 160 | 12.4 | 0 (0.0%) | 4 (2.5%) | 0 (0.0%) |
| `F4yn-rPqCiQ` | undiarized | 253 | 22.6 | 0 (0.0%) | 9 (3.6%) | 0 (0.0%) |
| `fCUkvL0mbxI` | undiarized | 108 | 10.1 | 8 (7.4%) | 8 (7.4%) | 8 (100.0%) |
| `feNVBEPXAcE` | undiarized | 71 | 6.8 | 0 (0.0%) | 2 (2.8%) | 0 (0.0%) |
| `ffnW8UWl0ok` | undiarized | 20 | 1.6 | 1 (5.0%) | 1 (5.0%) | 1 (100.0%) |
| `FfrrigefdiY` | undiarized | 27 | 2.4 | 0 (0.0%) | 1 (3.7%) | 0 (0.0%) |
| `FGCP2F_7rQk` | multi | 383 | 22.7 | 10 (2.6%) | 13 (3.4%) | 8 (61.5%) |
| `fGEqxHurxZM` | undiarized | 279 | 18.7 | 0 (0.0%) | 1 (0.4%) | 0 (0.0%) |
| `fkB3tK6zZSo` | undiarized | 154 | 11.8 | 0 (0.0%) | 9 (5.8%) | 0 (0.0%) |
| `Fmg0jikmvi0` | undiarized | 112 | 13.3 | 3 (2.7%) | 2 (1.8%) | 2 (100.0%) |
| `FonM27L5ssA` | undiarized | 326 | 33.8 | 11 (3.4%) | 18 (5.5%) | 10 (55.6%) |
| `Fp-4GmRpnDI` | undiarized | 375 | 27.4 | 5 (1.3%) | 4 (1.1%) | 4 (100.0%) |
| `FV3079hBPnU` | undiarized | 1573 | 127.6 | 1 (0.1%) | 63 (4.0%) | 1 (1.6%) |
| `fV8rxPt-QeU` | undiarized | 210 | 16.3 | 3 (1.4%) | 0 (0.0%) | 0 |
| `FwcXultcBl4` | undiarized | 87 | 7.9 | 0 (0.0%) | 0 (0.0%) | 0 |
| `fwFYPgLVBAk` | undiarized | 182 | 15.5 | 8 (4.4%) | 8 (4.4%) | 8 (100.0%) |
| `FXjf9OQGAlY` | undiarized | 81 | 7.8 | 0 (0.0%) | 5 (6.2%) | 0 (0.0%) |
| `Fxq1Iqh8xpA` | undiarized | 62 | 7.8 | 1 (1.6%) | 5 (8.1%) | 1 (20.0%) |
| `FzLIWW3eDlQ` | undiarized | 54 | 3.7 | 0 (0.0%) | 1 (1.9%) | 0 (0.0%) |
| `g-geVoA8Xr4` | undiarized | 204 | 17.7 | 1 (0.5%) | 15 (7.4%) | 1 (6.7%) |
| `g12XptqbrVU` | undiarized | 2650 | 254.4 | 149 (5.6%) | 329 (12.4%) | 135 (41.0%) |
| `G3TZpA0Mi_A` | undiarized | 23 | 2.3 | 1 (4.3%) | 1 (4.3%) | 1 (100.0%) |
| `GAX_G2Sv5Ec` | undiarized | 219 | 9.8 | 0 (0.0%) | 0 (0.0%) | 0 |
| `gC0XyX229jI` | undiarized | 75 | 5.1 | 0 (0.0%) | 2 (2.7%) | 0 (0.0%) |
| `gCzOhZ_LUps` | undiarized | 108 | 10.3 | 0 (0.0%) | 5 (4.6%) | 0 (0.0%) |
| `gdJfUqrEUe8` | undiarized | 37 | 2.9 | 3 (8.1%) | 1 (2.7%) | 1 (100.0%) |
| `GDN3mPqJdvo` | undiarized | 3171 | 278.3 | 121 (3.8%) | 275 (8.7%) | 86 (31.3%) |
| `GfeQozIm0r8` | undiarized | 35 | 2.4 | 0 (0.0%) | 2 (5.7%) | 0 (0.0%) |
| `gfgeHXk6BJY` | undiarized | 67 | 6.5 | 0 (0.0%) | 2 (3.0%) | 0 (0.0%) |
| `Gfr50f6ZBvo` | multi | 685 | 69.1 | 1 (0.1%) | 62 (9.1%) | 1 (1.6%) |
| `ghg9q7ptPtg` | multi | 32 | 2.5 | 1 (3.1%) | 1 (3.1%) | 1 (100.0%) |
| `ghYilg9cq-I` | undiarized | 46 | 4.8 | 0 (0.0%) | 3 (6.5%) | 0 (0.0%) |
| `giWGOtAPWHk` | undiarized | 136 | 11.1 | 0 (0.0%) | 0 (0.0%) | 0 |
| `gRGtk8oF9hI` | undiarized | 155 | 13.4 | 2 (1.3%) | 2 (1.3%) | 2 (100.0%) |
| `gU-mkuMU428` | multi | 253 | 29.1 | 7 (2.8%) | 34 (13.4%) | 4 (11.8%) |
| `gWw-DsSZVrQ` | undiarized | 108 | 8.4 | 0 (0.0%) | 0 (0.0%) | 0 |
| `H0q-n3_Ks9I` | undiarized | 0 | 0.0 | 0 | 0 | 0 |
| `H5fUvZys0Gs` | undiarized | 100 | 6.8 | 2 (2.0%) | 5 (5.0%) | 1 (20.0%) |
| `h7PMmsUb5w0` | undiarized | 5000 | 339.7 | 157 (3.1%) | 261 (5.2%) | 55 (21.1%) |
| `H9AAnV59ddE` | multi | 679 | 58.8 | 32 (4.7%) | 47 (6.9%) | 29 (61.7%) |
| `hAh2eOtQmiI` | undiarized | 104 | 8.4 | 0 (0.0%) | 0 (0.0%) | 0 |
| `hC-TMjeG1EU` | undiarized | 184 | 13.9 | 3 (1.6%) | 2 (1.1%) | 2 (100.0%) |
| `hcd_qK9tIzg` | single | 155 | 16.7 | 8 (5.2%) | 12 (7.7%) | 8 (66.7%) |
| `hdi8PmeKlbw` | undiarized | 11 | 1.1 | 0 (0.0%) | 0 (0.0%) | 0 |
| `hf27qsQPRLQ` | undiarized | 206 | 21.5 | 0 (0.0%) | 2 (1.0%) | 0 (0.0%) |
| `hHGshzIXFWY` | undiarized | 84 | 8.5 | 0 (0.0%) | 1 (1.2%) | 0 (0.0%) |
| `HIYs7Hoq2yQ` | undiarized | 73 | 7.3 | 4 (5.5%) | 4 (5.5%) | 4 (100.0%) |
| `hjzHusey0_4` | undiarized | 27 | 1.8 | 0 (0.0%) | 0 (0.0%) | 0 |
| `hm8NzEd5io0` | multi | 188 | 15.4 | 5 (2.7%) | 12 (6.4%) | 3 (25.0%) |
| `Hrbq66XqtCo` | multi | 684 | 64.7 | 6 (0.9%) | 57 (8.3%) | 3 (5.3%) |
| `htL_2T9QdzQ` | undiarized | 133 | 11.9 | 1 (0.8%) | 3 (2.3%) | 1 (33.3%) |
| `htOvH12T7mU` | multi | 964 | 92.0 | 0 (0.0%) | 79 (8.2%) | 0 (0.0%) |
| `hubQQ3F337A` | undiarized | 61 | 5.6 | 4 (6.6%) | 4 (6.6%) | 4 (100.0%) |
| `HUjmVLXhNCw` | undiarized | 370 | 45.0 | 1 (0.3%) | 35 (9.5%) | 1 (2.9%) |
| `HUkBz-cdB-k` | multi | 1262 | 112.7 | 44 (3.5%) | 70 (5.5%) | 41 (58.6%) |
| `i-o5YbNfmh0` | multi | 28 | 3.1 | 1 (3.6%) | 2 (7.1%) | 1 (50.0%) |
| `I845O57ZSy4` | multi | 1778 | 183.7 | 28 (1.6%) | 176 (9.9%) | 22 (12.5%) |
| `i9hOCvBDMMg` | undiarized | 14 | 1.1 | 0 (0.0%) | 0 (0.0%) | 0 |
| `ICGS7LlRfpI` | undiarized | 34 | 2.5 | 0 (0.0%) | 0 (0.0%) | 0 |
| `idJQMJwHtyM` | undiarized | 0 | 0.0 | 0 | 0 | 0 |
| `iF5IWjOWcA4` | undiarized | 72 | 5.2 | 0 (0.0%) | 0 (0.0%) | 0 |
| `ig1ktjed6Yg` | undiarized | 38 | 2.8 | 0 (0.0%) | 0 (0.0%) | 0 |
| `IgKNWCB98Gc` | undiarized | 107 | 7.8 | 2 (1.9%) | 2 (1.9%) | 2 (100.0%) |
| `IkcK7aeMw5A` | undiarized | 0 | 0.0 | 0 | 0 | 0 |
| `iKTC0ftxNuY` | undiarized | 232 | 13.5 | 2 (0.9%) | 2 (0.9%) | 2 (100.0%) |
| `ILPX1oy7gFo` | undiarized | 97 | 8.7 | 4 (4.1%) | 4 (4.1%) | 4 (100.0%) |
| `IOMCDpzpNaQ` | undiarized | 94 | 9.5 | 0 (0.0%) | 0 (0.0%) | 0 |
| `IptkgFOoci0` | undiarized | 203 | 16.0 | 5 (2.5%) | 5 (2.5%) | 5 (100.0%) |
| `irff-W1A2vo` | undiarized | 124 | 11.6 | 0 (0.0%) | 18 (14.5%) | 0 (0.0%) |
| `ISz3VuTwQqk` | undiarized | 99 | 8.0 | 0 (0.0%) | 4 (4.0%) | 0 (0.0%) |
| `iSZ4_1ZMIJc` | undiarized | 208 | 18.1 | 10 (4.8%) | 10 (4.8%) | 10 (100.0%) |
| `itH_1HnlVsc` | undiarized | 125 | 9.9 | 0 (0.0%) | 2 (1.6%) | 0 (0.0%) |
| `itkvrQUSJC0` | undiarized | 58 | 5.7 | 8 (13.8%) | 7 (12.1%) | 7 (100.0%) |
| `IuuKUaZQiSU` | undiarized | 289 | 24.6 | 0 (0.0%) | 1 (0.3%) | 0 (0.0%) |
| `IVbm2a6lVBo` | undiarized | 68 | 6.3 | 1 (1.5%) | 1 (1.5%) | 1 (100.0%) |
| `IVhwW1JkULo` | undiarized | 499 | 31.2 | 12 (2.4%) | 5 (1.0%) | 5 (100.0%) |
| `ix0RlejjMos` | undiarized | 44 | 3.4 | 1 (2.3%) | 1 (2.3%) | 1 (100.0%) |
| `Ix_dchQ2XAQ` | undiarized | 109 | 8.0 | 1 (0.9%) | 1 (0.9%) | 1 (100.0%) |
| `j3wT3vOT0DU` | undiarized | 114 | 8.4 | 0 (0.0%) | 6 (5.3%) | 0 (0.0%) |
| `j5czAPoByVE` | undiarized | 162 | 10.2 | 1 (0.6%) | 1 (0.6%) | 1 (100.0%) |
| `J6j7DW7oUpU` | undiarized | 125 | 9.2 | 2 (1.6%) | 9 (7.2%) | 2 (22.2%) |
| `JclnqKZBTUU` | undiarized | 37 | 4.8 | 1 (2.7%) | 7 (18.9%) | 1 (14.3%) |
| `Je1QUx062ds` | undiarized | 211 | 17.6 | 6 (2.8%) | 6 (2.8%) | 6 (100.0%) |
| `JfBZ7qUc954` | undiarized | 215 | 14.9 | 2 (0.9%) | 2 (0.9%) | 2 (100.0%) |
| `Jj-kBHzUohs` | multi | 331 | 32.4 | 1 (0.3%) | 34 (10.3%) | 1 (2.9%) |
| `jkli3IlZw-4` | undiarized | 53 | 3.9 | 0 (0.0%) | 1 (1.9%) | 0 (0.0%) |
| `jm8INMCg4VU` | undiarized | 108 | 11.1 | 0 (0.0%) | 11 (10.2%) | 0 (0.0%) |
| `JMUtQcJE2Pw` | undiarized | 66 | 6.3 | 4 (6.1%) | 4 (6.1%) | 4 (100.0%) |
| `JMwwm9m3fHk` | undiarized | 103 | 9.3 | 1 (1.0%) | 0 (0.0%) | 0 |
| `jmz_TH4rNVA` | undiarized | 418 | 27.5 | 0 (0.0%) | 0 (0.0%) | 0 |
| `JNEye7DuW8E` | undiarized | 22 | 1.9 | 0 (0.0%) | 0 (0.0%) | 0 |
| `JnIfHM6_gSc` | undiarized | 123 | 11.2 | 0 (0.0%) | 10 (8.1%) | 0 (0.0%) |
| `jPgVTBLGZP4` | undiarized | 1701 | 97.2 | 6 (0.4%) | 17 (1.0%) | 4 (23.5%) |
| `JqHApIc3PfI` | undiarized | 143 | 11.7 | 0 (0.0%) | 1 (0.7%) | 0 (0.0%) |
| `jqtsWPAPETg` | undiarized | 26 | 2.1 | 1 (3.8%) | 1 (3.8%) | 1 (100.0%) |
| `jvqFAi7vkBc` | multi | 375 | 34.5 | 17 (4.5%) | 24 (6.4%) | 14 (58.3%) |
| `jWJLcI7DRDw` | undiarized | 341 | 27.2 | 0 (0.0%) | 3 (0.9%) | 0 (0.0%) |
| `JySZhgMiU6E` | undiarized | 124 | 8.5 | 0 (0.0%) | 0 (0.0%) | 0 |
| `k1zGz55EqfU` | undiarized | 105 | 8.6 | 0 (0.0%) | 0 (0.0%) | 0 |
| `kEJYLAhejfs` | single | 92 | 8.7 | 1 (1.1%) | 0 (0.0%) | 0 |
| `KEK_WcSTiuE` | undiarized | 93 | 6.7 | 2 (2.2%) | 2 (2.2%) | 2 (100.0%) |
| `KJ38qCwFdy8` | undiarized | 115 | 7.0 | 0 (0.0%) | 0 (0.0%) | 0 |
| `kkMt4lrJzs8` | undiarized | 77 | 7.3 | 2 (2.6%) | 1 (1.3%) | 1 (100.0%) |
| `Kle_KzN-q8w` | undiarized | 2305 | 153.1 | 17 (0.7%) | 39 (1.7%) | 3 (7.7%) |
| `Km6DaNnC-ho` | undiarized | 331 | 22.3 | 3 (0.9%) | 3 (0.9%) | 3 (100.0%) |
| `kn9vAuwRTKI` | undiarized | 67 | 6.2 | 5 (7.5%) | 5 (7.5%) | 5 (100.0%) |
| `kpb2Ab8x7Zg` | undiarized | 220 | 15.4 | 0 (0.0%) | 5 (2.3%) | 0 (0.0%) |
| `krXjSmyLUC0` | undiarized | 2690 | 220.1 | 4 (0.1%) | 232 (8.6%) | 2 (0.9%) |
| `kuy17LVDESk` | undiarized | 83 | 7.3 | 0 (0.0%) | 0 (0.0%) | 0 |
| `kzBz9PFb4G8` | undiarized | 97 | 9.0 | 0 (0.0%) | 0 (0.0%) | 0 |
| `L0nBN6ME7VQ` | undiarized | 164 | 11.3 | 2 (1.2%) | 2 (1.2%) | 2 (100.0%) |
| `L_Guz73e6fw` | multi | 411 | 40.0 | 2 (0.5%) | 41 (10.0%) | 1 (2.4%) |
| `l_ZKlhOhJpg` | undiarized | 207 | 20.4 | 2 (1.0%) | 2 (1.0%) | 2 (100.0%) |
| `LDLldTZzsXg` | undiarized | 223 | 18.1 | 0 (0.0%) | 0 (0.0%) | 0 |
| `Lh6euzByUD0` | undiarized | 61 | 4.7 | 1 (1.6%) | 4 (6.6%) | 1 (25.0%) |
| `LIKxkSzHqeo` | undiarized | 47 | 3.7 | 0 (0.0%) | 4 (8.5%) | 0 (0.0%) |
| `liVQ0wn9QSM` | undiarized | 100 | 7.3 | 2 (2.0%) | 2 (2.0%) | 2 (100.0%) |
| `LjLBHSU_yic` | undiarized | 127 | 11.3 | 4 (3.1%) | 3 (2.4%) | 3 (100.0%) |
| `LkvKWIk6MoY` | undiarized | 213 | 8.9 | 0 (0.0%) | 0 (0.0%) | 0 |
| `LltugBg4dtk` | undiarized | 111 | 9.8 | 1 (0.9%) | 1 (0.9%) | 1 (100.0%) |
| `lMjnjDiN3vE` | undiarized | 298 | 20.0 | 5 (1.7%) | 6 (2.0%) | 4 (66.7%) |
| `LnKMspNwzmc` | undiarized | 119 | 10.4 | 0 (0.0%) | 7 (5.9%) | 0 (0.0%) |
| `lpBIbmTPDQc` | undiarized | 103 | 8.8 | 4 (3.9%) | 4 (3.9%) | 4 (100.0%) |
| `LR9stGLhkSM` | undiarized | 128 | 10.3 | 0 (0.0%) | 7 (5.5%) | 0 (0.0%) |
| `lwg8fbrs4Xo` | undiarized | 21 | 1.6 | 0 (0.0%) | 0 (0.0%) | 0 |
| `lXDDNM5rZQI` | undiarized | 44 | 3.5 | 2 (4.5%) | 2 (4.5%) | 2 (100.0%) |
| `lXUZvyajciY` | multi | 930 | 66.8 | 1 (0.1%) | 33 (3.5%) | 1 (3.0%) |
| `m2CDStGTXr8` | undiarized | 316 | 24.5 | 1 (0.3%) | 4 (1.3%) | 0 (0.0%) |
| `M3FFGkvOvgM` | undiarized | 136 | 18.9 | 1 (0.7%) | 22 (16.2%) | 1 (4.5%) |
| `m4hs3rDaBpo` | undiarized | 73 | 7.3 | 1 (1.4%) | 1 (1.4%) | 1 (100.0%) |
| `M7pGx2iozvU` | single | 72 | 6.2 | 0 (0.0%) | 0 (0.0%) | 0 |
| `M7wWKo9lNNo` | undiarized | 59 | 4.7 | 0 (0.0%) | 0 (0.0%) | 0 |
| `m_CFCyc2Shs` | multi | 1212 | 104.6 | 0 (0.0%) | 46 (3.8%) | 0 (0.0%) |
| `me3uSQiPl_I` | undiarized | 23 | 1.8 | 0 (0.0%) | 0 (0.0%) | 0 |
| `mHEOzCJxgzc` | undiarized | 74 | 6.4 | 0 (0.0%) | 1 (1.4%) | 0 (0.0%) |
| `MHQLPjFT6JE` | undiarized | 0 | 0.0 | 0 | 0 | 0 |
| `MI6vwl_ZHN8` | undiarized | 253 | 17.1 | 1 (0.4%) | 0 (0.0%) | 0 |
| `MJ4d0-Wi1z8` | undiarized | 351 | 26.1 | 1 (0.3%) | 12 (3.4%) | 0 (0.0%) |
| `ml-5OGZC7vE` | undiarized | 133 | 12.8 | 0 (0.0%) | 2 (1.5%) | 0 (0.0%) |
| `mL8U8tIiRRg` | single | 2206 | 191.7 | 19 (0.9%) | 52 (2.4%) | 17 (32.7%) |
| `MnF2Fq_VnzA` | undiarized | 65 | 5.1 | 1 (1.5%) | 1 (1.5%) | 0 (0.0%) |
| `MQt0exToUEY` | undiarized | 123 | 9.8 | 0 (0.0%) | 0 (0.0%) | 0 |
| `Ms1vvo45Wi8` | undiarized | 171 | 14.3 | 4 (2.3%) | 5 (2.9%) | 4 (80.0%) |
| `myP8UjAM1pk` | multi | 753 | 75.8 | 0 (0.0%) | 81 (10.8%) | 0 (0.0%) |
| `mZ_o4Er00tA` | undiarized | 85 | 8.4 | 0 (0.0%) | 6 (7.1%) | 0 (0.0%) |
| `mZmzQuaNRxs` | undiarized | 72 | 4.7 | 0 (0.0%) | 0 (0.0%) | 0 |
| `mZPd-kHIP0Y` | undiarized | 54 | 5.1 | 0 (0.0%) | 0 (0.0%) | 0 |
| `N-BqaCIS92k` | undiarized | 95 | 6.1 | 1 (1.1%) | 3 (3.2%) | 1 (33.3%) |
| `n1cd1FhVAWY` | undiarized | 110 | 11.9 | 6 (5.5%) | 6 (5.5%) | 6 (100.0%) |
| `n1E9IZfvGMA` | multi | 932 | 89.5 | 3 (0.3%) | 73 (7.8%) | 0 (0.0%) |
| `N6FkmdL0Lg0` | multi | 61 | 4.8 | 3 (4.9%) | 2 (3.3%) | 2 (100.0%) |
| `n6uhqo8mSJ8` | undiarized | 40 | 3.1 | 0 (0.0%) | 3 (7.5%) | 0 (0.0%) |
| `n7iT5r0Sl_Y` | undiarized | 182 | 12.3 | 1 (0.5%) | 2 (1.1%) | 1 (50.0%) |
| `nA0HQGXSSoY` | undiarized | 145 | 11.7 | 2 (1.4%) | 4 (2.8%) | 2 (50.0%) |
| `NE0aBuQF0HA` | undiarized | 58 | 4.3 | 0 (0.0%) | 3 (5.2%) | 0 (0.0%) |
| `neavdf1NA38` | undiarized | 1599 | 94.5 | 10 (0.6%) | 38 (2.4%) | 3 (7.9%) |
| `nfHRMqqO578` | undiarized | 131 | 11.4 | 7 (5.3%) | 7 (5.3%) | 7 (100.0%) |
| `NgoZ5A17HTY` | multi | 26 | 1.0 | 0 (0.0%) | 0 (0.0%) | 0 |
| `nhoiguyT1rU` | undiarized | 0 | 0.0 | 0 | 0 | 0 |
| `NMsl1tB49a4` | undiarized | 54 | 5.1 | 0 (0.0%) | 0 (0.0%) | 0 |
| `NNr6gPelJ3E` | multi | 510 | 42.2 | 2 (0.4%) | 12 (2.4%) | 1 (8.3%) |
| `nPYoQ09q-xw` | undiarized | 44 | 4.2 | 1 (2.3%) | 1 (2.3%) | 1 (100.0%) |
| `nszvQSS9UHY` | undiarized | 11 | 1.1 | 0 (0.0%) | 2 (18.2%) | 0 (0.0%) |
| `nTqDhv447GA` | undiarized | 18 | 1.5 | 0 (0.0%) | 0 (0.0%) | 0 |
| `NuK13vADiog` | undiarized | 114 | 8.5 | 1 (0.9%) | 0 (0.0%) | 0 |
| `nXvL_2dHaHU` | undiarized | 119 | 8.9 | 2 (1.7%) | 9 (7.6%) | 2 (22.2%) |
| `NYFGCESmikA` | multi | 2126 | 179.0 | 12 (0.6%) | 82 (3.9%) | 3 (3.7%) |
| `nYio7SRwN9Y` | undiarized | 168 | 15.8 | 11 (6.5%) | 11 (6.5%) | 11 (100.0%) |
| `o4SSoURPODY` | undiarized | 139 | 10.6 | 0 (0.0%) | 2 (1.4%) | 0 (0.0%) |
| `o6-kQDYrqCI` | undiarized | 22 | 2.0 | 0 (0.0%) | 1 (4.5%) | 0 (0.0%) |
| `o8Q6iuN3XRk` | undiarized | 158 | 13.7 | 0 (0.0%) | 0 (0.0%) | 0 |
| `oaaOwLnuyPU` | undiarized | 156 | 13.5 | 0 (0.0%) | 8 (5.1%) | 0 (0.0%) |
| `oblqGaOy_qI` | undiarized | 68 | 6.2 | 0 (0.0%) | 4 (5.9%) | 0 (0.0%) |
| `Obpz44ECV-A` | undiarized | 29 | 2.2 | 2 (6.9%) | 2 (6.9%) | 2 (100.0%) |
| `oBYPJ9x9Qdc` | undiarized | 169 | 13.7 | 0 (0.0%) | 7 (4.1%) | 0 (0.0%) |
| `OCa6c445rhU` | undiarized | 5 | 0.2 | 0 (0.0%) | 0 (0.0%) | 0 |
| `oewDaISQpw0` | undiarized | 232 | 19.6 | 5 (2.2%) | 5 (2.2%) | 5 (100.0%) |
| `OfNpwY-680w` | undiarized | 46 | 3.8 | 1 (2.2%) | 2 (4.3%) | 1 (50.0%) |
| `OFqENgtqRAY` | undiarized | 113 | 9.4 | 1 (0.9%) | 1 (0.9%) | 1 (100.0%) |
| `oG-H-IfXUqI` | undiarized | 195 | 18.1 | 0 (0.0%) | 4 (2.1%) | 0 (0.0%) |
| `oh3d80o9fAY` | undiarized | 179 | 7.1 | 3 (1.7%) | 0 (0.0%) | 0 |
| `omihvjf0A2k` | undiarized | 53 | 4.3 | 0 (0.0%) | 0 (0.0%) | 0 |
| `oMXhA-nVEnc` | undiarized | 8 | 0.5 | 0 (0.0%) | 0 (0.0%) | 0 |
| `Oo89kOv9pVk` | undiarized | 170 | 15.0 | 6 (3.5%) | 6 (3.5%) | 6 (100.0%) |
| `oqKzxPMLWxo` | undiarized | 104 | 8.8 | 1 (1.0%) | 1 (1.0%) | 1 (100.0%) |
| `OtQqwLZlJLQ` | undiarized | 171 | 8.9 | 1 (0.6%) | 1 (0.6%) | 0 (0.0%) |
| `oU-on7YUtes` | undiarized | 137 | 13.4 | 0 (0.0%) | 0 (0.0%) | 0 |
| `oU3H581uCsA` | undiarized | 126 | 9.0 | 3 (2.4%) | 3 (2.4%) | 3 (100.0%) |
| `ovo-cuEvx2Y` | undiarized | 64 | 4.8 | 0 (0.0%) | 0 (0.0%) | 0 |
| `owqH_L5e84g` | undiarized | 38 | 3.0 | 3 (7.9%) | 3 (7.9%) | 3 (100.0%) |
| `OYbzN8EVf98` | undiarized | 23 | 2.2 | 4 (17.4%) | 4 (17.4%) | 4 (100.0%) |
| `oZBGAuANX6I` | single | 115 | 10.9 | 3 (2.6%) | 8 (7.0%) | 3 (37.5%) |
| `P-9aKENx17o` | undiarized | 218 | 13.7 | 0 (0.0%) | 3 (1.4%) | 0 (0.0%) |
| `P03bQlczlK0` | multi | 226 | 11.7 | 6 (2.7%) | 4 (1.8%) | 2 (50.0%) |
| `PcbYvD77opA` | undiarized | 258 | 22.7 | 1 (0.4%) | 9 (3.5%) | 1 (11.1%) |
| `pfc3fShLD5s` | undiarized | 15 | 1.2 | 0 (0.0%) | 0 (0.0%) | 0 |
| `phAFroaq17s` | undiarized | 115 | 10.6 | 0 (0.0%) | 0 (0.0%) | 0 |
| `phbaxNPJxss` | undiarized | 253 | 19.4 | 0 (0.0%) | 0 (0.0%) | 0 |
| `pMoL2URoqhI` | undiarized | 58 | 4.2 | 1 (1.7%) | 1 (1.7%) | 1 (100.0%) |
| `PPwR7h5SnOE` | undiarized | 46 | 3.6 | 0 (0.0%) | 0 (0.0%) | 0 |
| `pQPqhZRUz3U` | undiarized | 131 | 11.3 | 1 (0.8%) | 0 (0.0%) | 0 |
| `PrSf7IOYu-I` | multi | 391 | 38.3 | 1 (0.3%) | 54 (13.8%) | 0 (0.0%) |
| `PSDjomv7RxA` | undiarized | 96 | 6.4 | 0 (0.0%) | 5 (5.2%) | 0 (0.0%) |
| `pTOTZDZArFs` | undiarized | 19 | 1.2 | 0 (0.0%) | 0 (0.0%) | 0 |
| `puDiCbrjIzc` | undiarized | 94 | 7.4 | 0 (0.0%) | 0 (0.0%) | 0 |
| `qdYNYsV9_08` | undiarized | 19 | 1.7 | 0 (0.0%) | 0 (0.0%) | 0 |
| `qEs7UHZSfrg` | undiarized | 126 | 7.9 | 0 (0.0%) | 2 (1.6%) | 0 (0.0%) |
| `Qj_tK_mdRcA` | undiarized | 110 | 10.2 | 1 (0.9%) | 1 (0.9%) | 1 (100.0%) |
| `Qk_O-q_9YIQ` | undiarized | 152 | 13.6 | 0 (0.0%) | 0 (0.0%) | 0 |
| `QmPopAPmPcM` | undiarized | 44 | 3.9 | 1 (2.3%) | 6 (13.6%) | 1 (16.7%) |
| `quDL3JKdml0` | undiarized | 121 | 9.7 | 1 (0.8%) | 1 (0.8%) | 1 (100.0%) |
| `qwLtuksSpTE` | undiarized | 133 | 12.0 | 2 (1.5%) | 13 (9.8%) | 1 (7.7%) |
| `Qxb_QapqlvU` | undiarized | 78 | 6.3 | 0 (0.0%) | 0 (0.0%) | 0 |
| `qYdcynW94vM` | undiarized | 132 | 11.3 | 0 (0.0%) | 0 (0.0%) | 0 |
| `R2At9dr_XDQ` | undiarized | 166 | 15.0 | 1 (0.6%) | 6 (3.6%) | 1 (16.7%) |
| `RCNywe9PeXI` | undiarized | 167 | 13.1 | 2 (1.2%) | 3 (1.8%) | 2 (66.7%) |
| `rEvIF0FpioM` | undiarized | 106 | 8.7 | 3 (2.8%) | 3 (2.8%) | 3 (100.0%) |
| `RFpc_JsMIDU` | undiarized | 150 | 11.1 | 0 (0.0%) | 8 (5.3%) | 0 (0.0%) |
| `RgXOg5SzkWM` | multi | 34 | 2.8 | 0 (0.0%) | 1 (2.9%) | 0 (0.0%) |
| `rj26JlAstls` | undiarized | 184 | 13.5 | 6 (3.3%) | 6 (3.3%) | 6 (100.0%) |
| `rlgSzrPHocE` | undiarized | 85 | 6.9 | 0 (0.0%) | 3 (3.5%) | 0 (0.0%) |
| `rM_rDBWQTBk` | undiarized | 1892 | 114.3 | 1 (0.1%) | 34 (1.8%) | 0 (0.0%) |
| `Rmk30Nyhtc4` | single | 208 | 20.3 | 6 (2.9%) | 25 (12.0%) | 3 (12.0%) |
| `RMZ7Sa83GQc` | single | 90 | 9.4 | 2 (2.2%) | 1 (1.1%) | 0 (0.0%) |
| `RneCRMTv1ig` | undiarized | 112 | 7.6 | 1 (0.9%) | 1 (0.9%) | 1 (100.0%) |
| `rNuDkDhadfU` | undiarized | 77 | 7.1 | 0 (0.0%) | 0 (0.0%) | 0 |
| `Rt5kRkJM7wM` | undiarized | 67 | 4.9 | 0 (0.0%) | 2 (3.0%) | 0 (0.0%) |
| `RvZxPgU0sRU` | undiarized | 55 | 4.0 | 1 (1.8%) | 1 (1.8%) | 1 (100.0%) |
| `rw-INgtAQ9w` | undiarized | 93 | 7.7 | 1 (1.1%) | 3 (3.2%) | 0 (0.0%) |
| `rWaPSX6v8-4` | undiarized | 32 | 2.0 | 1 (3.1%) | 1 (3.1%) | 1 (100.0%) |
| `rwvNvCH91kg` | undiarized | 104 | 7.6 | 2 (1.9%) | 3 (2.9%) | 2 (66.7%) |
| `rYXeQbTuVl0` | multi | 570 | 58.7 | 10 (1.8%) | 55 (9.6%) | 6 (10.9%) |
| `s4k7yDfYx24` | undiarized | 193 | 15.2 | 3 (1.6%) | 5 (2.6%) | 2 (40.0%) |
| `s5nkj-L2vAw` | undiarized | 0 | 0.0 | 0 | 0 | 0 |
| `S5NY1fqisSY` | undiarized | 138 | 12.2 | 7 (5.1%) | 7 (5.1%) | 7 (100.0%) |
| `s6DIlyJ49RQ` | undiarized | 23 | 2.0 | 0 (0.0%) | 1 (4.3%) | 0 (0.0%) |
| `SBfZAVzbhCg` | undiarized | 183 | 13.6 | 0 (0.0%) | 0 (0.0%) | 0 |
| `sChQCdbLdHE` | undiarized | 99 | 8.6 | 2 (2.0%) | 2 (2.0%) | 2 (100.0%) |
| `sg5RtXNxs1o` | undiarized | 45 | 2.9 | 0 (0.0%) | 1 (2.2%) | 0 (0.0%) |
| `Sll06gaCYhY` | undiarized | 0 | 0.0 | 0 | 0 | 0 |
| `sm_bf6xzQLM` | undiarized | 19 | 1.1 | 0 (0.0%) | 0 (0.0%) | 0 |
| `sof3vW4mHTs` | multi | 9 | 0.9 | 0 (0.0%) | 0 (0.0%) | 0 |
| `sPwG1q4auGg` | undiarized | 23 | 2.2 | 0 (0.0%) | 1 (4.3%) | 0 (0.0%) |
| `sRd1ZwXoHb4` | undiarized | 129 | 6.6 | 1 (0.8%) | 1 (0.8%) | 1 (100.0%) |
| `SWPxW1zE-tQ` | undiarized | 268 | 20.1 | 8 (3.0%) | 8 (3.0%) | 8 (100.0%) |
| `sx4IIQL0x7c` | undiarized | 214 | 18.3 | 0 (0.0%) | 1 (0.5%) | 0 (0.0%) |
| `sXFxfqGPR-c` | undiarized | 99 | 8.2 | 1 (1.0%) | 1 (1.0%) | 1 (100.0%) |
| `SyHM5hNPAEo` | multi | 656 | 57.5 | 5 (0.8%) | 58 (8.8%) | 0 (0.0%) |
| `sZ2jZAMMGk0` | undiarized | 43 | 1.8 | 0 (0.0%) | 0 (0.0%) | 0 |
| `T6PhV4Hz0u4` | undiarized | 82 | 6.5 | 0 (0.0%) | 0 (0.0%) | 0 |
| `t8RPRP0ckKM` | undiarized | 20 | 1.8 | 3 (15.0%) | 2 (10.0%) | 2 (100.0%) |
| `tC3IXHiaegw` | undiarized | 1293 | 95.5 | 4 (0.3%) | 33 (2.6%) | 0 (0.0%) |
| `TcfhrThp1OU` | multi | 519 | 49.4 | 2 (0.4%) | 29 (5.6%) | 1 (3.4%) |
| `tfg_Ay1FSe4` | undiarized | 228 | 17.2 | 0 (0.0%) | 0 (0.0%) | 0 |
| `tFRfxvg0yPM` | undiarized | 90 | 7.3 | 6 (6.7%) | 5 (5.6%) | 5 (100.0%) |
| `TG3WN426mOI` | undiarized | 147 | 12.0 | 2 (1.4%) | 10 (6.8%) | 2 (20.0%) |
| `TmbBHwcJ6vg` | undiarized | 60 | 4.6 | 3 (5.0%) | 1 (1.7%) | 0 (0.0%) |
| `Tn5hyJfC3i8` | undiarized | 38 | 2.9 | 1 (2.6%) | 1 (2.6%) | 1 (100.0%) |
| `tNZnLkRBYA8` | multi | 2163 | 163.2 | 24 (1.1%) | 106 (4.9%) | 17 (16.0%) |
| `TpF82Il-kXI` | undiarized | 142 | 13.1 | 1 (0.7%) | 3 (2.1%) | 0 (0.0%) |
| `tq96qECayJE` | undiarized | 181 | 12.5 | 0 (0.0%) | 4 (2.2%) | 0 (0.0%) |
| `TyOUIdovl-E` | undiarized | 197 | 15.0 | 0 (0.0%) | 4 (2.0%) | 0 (0.0%) |
| `u2KH9wYX7TM` | undiarized | 67 | 6.4 | 0 (0.0%) | 3 (4.5%) | 0 (0.0%) |
| `u3HBJVjpXuw` | single | 125 | 11.2 | 1 (0.8%) | 1 (0.8%) | 1 (100.0%) |
| `u5mWkfP97dQ` | undiarized | 148 | 12.0 | 0 (0.0%) | 0 (0.0%) | 0 |
| `U9q-jM3-Phc` | undiarized | 98 | 8.0 | 0 (0.0%) | 1 (1.0%) | 0 (0.0%) |
| `ub1von_WE_w` | undiarized | 103 | 8.4 | 1 (1.0%) | 10 (9.7%) | 1 (10.0%) |
| `UC1f9q_Y7wo` | undiarized | 0 | 0.0 | 0 | 0 | 0 |
| `ugvHCXCOmm4` | multi | 2105 | 197.6 | 24 (1.1%) | 155 (7.4%) | 11 (7.1%) |
| `UhaXcolcFfM` | undiarized | 72 | 5.3 | 3 (4.2%) | 3 (4.2%) | 3 (100.0%) |
| `UiTq9Z0Q8ww` | undiarized | 157 | 14.3 | 5 (3.2%) | 12 (7.6%) | 2 (16.7%) |
| `uJimjSDio_Y` | undiarized | 774 | 34.8 | 0 (0.0%) | 1 (0.1%) | 0 (0.0%) |
| `ul0WwD1Jjac` | undiarized | 145 | 8.8 | 2 (1.4%) | 0 (0.0%) | 0 |
| `uNCCS6DjebA` | undiarized | 117 | 10.9 | 1 (0.9%) | 10 (8.5%) | 1 (10.0%) |
| `US2S-JFT5XE` | undiarized | 95 | 9.5 | 1 (1.1%) | 1 (1.1%) | 1 (100.0%) |
| `us5K42KeD-E` | undiarized | 206 | 17.4 | 1 (0.5%) | 4 (1.9%) | 0 (0.0%) |
| `uSICevFOhy4` | undiarized | 320 | 31.5 | 0 (0.0%) | 14 (4.4%) | 0 (0.0%) |
| `uTxRF5ag27A` | multi | 506 | 56.1 | 5 (1.0%) | 52 (10.3%) | 5 (9.6%) |
| `UU9jbImVsNY` | single | 210 | 17.9 | 2 (1.0%) | 3 (1.4%) | 1 (33.3%) |
| `UUAjkIrE7U4` | undiarized | 1 | 0.1 | 0 (0.0%) | 0 (0.0%) | 0 |
| `UuNPHOJ_V5o` | undiarized | 144 | 12.4 | 2 (1.4%) | 2 (1.4%) | 2 (100.0%) |
| `UwN-ZKrk4-U` | undiarized | 89 | 8.4 | 2 (2.2%) | 4 (4.5%) | 2 (50.0%) |
| `UzzWiu-5HiE` | undiarized | 204 | 14.3 | 1 (0.5%) | 6 (2.9%) | 1 (16.7%) |
| `v0gjI__RyCY` | multi | 443 | 52.5 | 33 (7.4%) | 67 (15.1%) | 31 (46.3%) |
| `V2k0_bXULhY` | undiarized | 82 | 7.7 | 0 (0.0%) | 5 (6.1%) | 0 (0.0%) |
| `v2RHAHFHsyc` | undiarized | 60 | 4.4 | 0 (0.0%) | 1 (1.7%) | 0 (0.0%) |
| `V3uiKM2TXNY` | undiarized | 106 | 7.8 | 4 (3.8%) | 3 (2.8%) | 3 (100.0%) |
| `V6X_tLCxsZk` | undiarized | 33 | 4.2 | 3 (9.1%) | 5 (15.2%) | 3 (60.0%) |
| `vagyIcmIGOQ` | multi | 3078 | 250.8 | 73 (2.4%) | 86 (2.8%) | 59 (68.6%) |
| `vcgr6oXBihs` | undiarized | 322 | 40.7 | 1 (0.3%) | 24 (7.5%) | 0 (0.0%) |
| `VcVfceTsD0A` | multi | 816 | 88.8 | 9 (1.1%) | 106 (13.0%) | 9 (8.5%) |
| `Vfai49qhluA` | undiarized | 203 | 15.2 | 3 (1.5%) | 2 (1.0%) | 1 (50.0%) |
| `VMTOVgSAfdk` | single | 21 | 1.8 | 0 (0.0%) | 0 (0.0%) | 0 |
| `VmY9nPrxEY8` | undiarized | 0 | 0.0 | 0 | 0 | 0 |
| `vQvaxURS1S0` | undiarized | 0 | 0.0 | 0 | 0 | 0 |
| `vx4PATD81cQ` | multi | 686 | 52.7 | 0 (0.0%) | 22 (3.2%) | 0 (0.0%) |
| `VyKrUYNbT2M` | undiarized | 38 | 3.5 | 0 (0.0%) | 0 (0.0%) | 0 |
| `w49kVuda5tk` | undiarized | 116 | 10.3 | 1 (0.9%) | 1 (0.9%) | 0 (0.0%) |
| `w58P_TpWgRA` | undiarized | 16 | 1.3 | 0 (0.0%) | 1 (6.2%) | 0 (0.0%) |
| `wE8bYdOrzbw` | undiarized | 86 | 6.6 | 0 (0.0%) | 1 (1.2%) | 0 (0.0%) |
| `WFzoiq84AdY` | undiarized | 299 | 26.6 | 1 (0.3%) | 13 (4.3%) | 1 (7.7%) |
| `WHEoo5z7NXQ` | undiarized | 58 | 5.3 | 2 (3.4%) | 0 (0.0%) | 0 |
| `wiKIoy5sxLU` | undiarized | 134 | 14.5 | 2 (1.5%) | 3 (2.2%) | 1 (33.3%) |
| `Wl44OMJBXWw` | undiarized | 64 | 5.8 | 4 (6.2%) | 4 (6.2%) | 4 (100.0%) |
| `Wl5NJVieiBM` | undiarized | 116 | 7.2 | 1 (0.9%) | 1 (0.9%) | 1 (100.0%) |
| `WLBsUarvWTw` | multi | 758 | 79.3 | 0 (0.0%) | 75 (9.9%) | 0 (0.0%) |
| `WLwTlC1R2sY` | undiarized | 108 | 9.6 | 0 (0.0%) | 2 (1.9%) | 0 (0.0%) |
| `wnwhU7LAJ10` | undiarized | 15 | 1.6 | 0 (0.0%) | 0 (0.0%) | 0 |
| `Wo95ob_s_NI` | multi | 373 | 47.0 | 8 (2.1%) | 98 (26.3%) | 5 (5.1%) |
| `WPCj2sfw7ws` | undiarized | 58 | 5.7 | 0 (0.0%) | 2 (3.4%) | 0 (0.0%) |
| `WPdaWUnm2ik` | undiarized | 313 | 15.3 | 2 (0.6%) | 2 (0.6%) | 2 (100.0%) |
| `WpGqsKR26Cw` | undiarized | 38 | 4.2 | 2 (5.3%) | 4 (10.5%) | 2 (50.0%) |
| `Wr_N6yM4cQE` | undiarized | 118 | 10.0 | 0 (0.0%) | 5 (4.2%) | 0 (0.0%) |
| `wRbYPf_2X2A` | undiarized | 112 | 16.0 | 0 (0.0%) | 21 (18.8%) | 0 (0.0%) |
| `WsQfLYvCuEY` | undiarized | 68 | 5.2 | 0 (0.0%) | 0 (0.0%) | 0 |
| `Wxlhtubs2FU` | undiarized | 31 | 2.2 | 0 (0.0%) | 0 (0.0%) | 0 |
| `x4hLyM_aGhM` | undiarized | 4032 | 353.0 | 12 (0.3%) | 263 (6.5%) | 5 (1.9%) |
| `X4NRyFM2AR4` | undiarized | 66 | 6.5 | 0 (0.0%) | 4 (6.1%) | 0 (0.0%) |
| `x4UHVeLk3b4` | undiarized | 181 | 12.0 | 1 (0.6%) | 1 (0.6%) | 1 (100.0%) |
| `X5kiJIEcBUw` | undiarized | 57 | 5.5 | 0 (0.0%) | 0 (0.0%) | 0 |
| `xAfdSak2fs8` | multi | 438 | 56.1 | 1 (0.2%) | 84 (19.2%) | 0 (0.0%) |
| `XAREKtxKFW4` | single | 28 | 3.0 | 0 (0.0%) | 1 (3.6%) | 0 (0.0%) |
| `xcFBqTyRyNw` | undiarized | 22 | 1.8 | 1 (4.5%) | 1 (4.5%) | 1 (100.0%) |
| `XCLODgdCmKA` | multi | 849 | 73.7 | 2 (0.2%) | 80 (9.4%) | 0 (0.0%) |
| `XkvH7z4GxHM` | undiarized | 129 | 9.8 | 1 (0.8%) | 1 (0.8%) | 1 (100.0%) |
| `xKxiOsXC1m0` | undiarized | 197 | 18.3 | 1 (0.5%) | 15 (7.6%) | 0 (0.0%) |
| `xlzwI2vXQGs` | undiarized | 88 | 7.9 | 0 (0.0%) | 2 (2.3%) | 0 (0.0%) |
| `XMY1AijGbz0` | undiarized | 21 | 1.6 | 0 (0.0%) | 0 (0.0%) | 0 |
| `xNBCEuxD3gU` | undiarized | 50 | 4.7 | 3 (6.0%) | 3 (6.0%) | 3 (100.0%) |
| `xnbZ0F-FiXg` | undiarized | 14 | 1.0 | 0 (0.0%) | 0 (0.0%) | 0 |
| `xOCScMQIxrU` | undiarized | 69 | 6.4 | 0 (0.0%) | 2 (2.9%) | 0 (0.0%) |
| `xp2HJot6kDw` | undiarized | 88 | 6.2 | 0 (0.0%) | 4 (4.5%) | 0 (0.0%) |
| `xPhGANCF6Pc` | undiarized | 14 | 1.3 | 0 (0.0%) | 0 (0.0%) | 0 |
| `XQIuv34-K_8` | undiarized | 30 | 2.6 | 0 (0.0%) | 0 (0.0%) | 0 |
| `XttCF9pfxDk` | undiarized | 1494 | 97.9 | 14 (0.9%) | 44 (2.9%) | 5 (11.4%) |
| `xyQSRy0XsPM` | undiarized | 29 | 1.8 | 1 (3.4%) | 0 (0.0%) | 0 |
| `Y6IUB5DxGN4` | undiarized | 23 | 1.5 | 1 (4.3%) | 0 (0.0%) | 0 |
| `y93xVa9lT6M` | undiarized | 2097 | 133.4 | 27 (1.3%) | 25 (1.2%) | 17 (68.0%) |
| `Y_ZHGak4U-o` | undiarized | 2564 | 214.2 | 12 (0.5%) | 170 (6.6%) | 12 (7.1%) |
| `YBkvuXpc_wo` | undiarized | 17 | 1.3 | 0 (0.0%) | 0 (0.0%) | 0 |
| `YDyJYgd442Q` | undiarized | 1167 | 69.5 | 3 (0.3%) | 11 (0.9%) | 1 (9.1%) |
| `YFjfBk8HI5o` | multi | 981 | 89.6 | 18 (1.8%) | 48 (4.9%) | 9 (18.8%) |
| `yh1g7fARGjc` | multi | 324 | 34.9 | 0 (0.0%) | 20 (6.2%) | 0 (0.0%) |
| `YJB1QnEmlTs` | undiarized | 103 | 8.3 | 0 (0.0%) | 3 (2.9%) | 0 (0.0%) |
| `YMFuQufWWU4` | undiarized | 202 | 16.8 | 0 (0.0%) | 5 (2.5%) | 0 (0.0%) |
| `YO_A5w_fxRQ` | undiarized | 70 | 6.7 | 0 (0.0%) | 3 (4.3%) | 0 (0.0%) |
| `YQcGPbyWJYs` | undiarized | 36 | 2.9 | 0 (0.0%) | 2 (5.6%) | 0 (0.0%) |
| `Yu-0bi0yXhc` | undiarized | 77 | 4.8 | 0 (0.0%) | 0 (0.0%) | 0 |
| `yu-N6LMybmA` | undiarized | 103 | 7.6 | 2 (1.9%) | 3 (2.9%) | 2 (66.7%) |
| `yUuFvL1lK4k` | undiarized | 50 | 3.1 | 1 (2.0%) | 0 (0.0%) | 0 |
| `YVwO9gxqpb0` | undiarized | 91 | 8.0 | 3 (3.3%) | 4 (4.4%) | 0 (0.0%) |
| `z7cNbsr3b5s` | multi | 191 | 16.4 | 1 (0.5%) | 13 (6.8%) | 1 (7.7%) |
| `Zdhh63ycoNw` | undiarized | 24 | 2.5 | 0 (0.0%) | 1 (4.2%) | 0 (0.0%) |
| `ZFA1e5ltai4` | undiarized | 39 | 2.7 | 0 (0.0%) | 3 (7.7%) | 0 (0.0%) |
| `zG2OqbCzGww` | undiarized | 85 | 6.8 | 0 (0.0%) | 4 (4.7%) | 0 (0.0%) |
| `Zh2orBVWOXk` | undiarized | 10 | 1.2 | 0 (0.0%) | 0 (0.0%) | 0 |
| `zMFgitTchcE` | undiarized | 152 | 9.9 | 1 (0.7%) | 2 (1.3%) | 0 (0.0%) |
| `zO23erGpzOc` | undiarized | 483 | 27.3 | 5 (1.0%) | 3 (0.6%) | 3 (100.0%) |
| `ZOXuifeDsnI` | undiarized | 17 | 1.3 | 1 (5.9%) | 0 (0.0%) | 0 |
| `zpTcXky_8yo` | undiarized | 94 | 9.9 | 1 (1.1%) | 4 (4.3%) | 0 (0.0%) |
| `zQFDUUPXxBU` | undiarized | 127 | 11.4 | 0 (0.0%) | 4 (3.1%) | 0 (0.0%) |
| `ZSTgk7JT668` | undiarized | 87 | 7.2 | 2 (2.3%) | 1 (1.1%) | 1 (100.0%) |
| `ZTkvearTewE` | undiarized | 701 | 69.4 | 20 (2.9%) | 16 (2.3%) | 16 (100.0%) |

## Diarization and multi-speaker

### Multi-speaker dubbing — closed 2026-10-28 (DECISIONS 2026-10-27, 2026-10-28)

Test videos (user, 2026-10-27): 2 speakers — `i-o5YbNfmh0`, `N6FkmdL0Lg0`, `9GtcbnmldcY`;
3 speakers — `z7cNbsr3b5s`; 4 speakers — `hm8NzEd5io0`.

**Source-anomaly rate on a multi-speaker panel, 2026-09-19** (moved here from the retired
detector task): `GDN3mPqJdvo` ("joining an AI doom panel discussion oh boy"), 392 of 3171
sentences (12.4%), all 3171 scanned. By kind: garbled 211, truncated 121, dup_neighbour 53,
context_contradiction 7. The missing diarization shows in the last kind: id 136 "No" against the
same speaker's "Now, yes" in id 134, id 239 "300 feet" against "300 miles" in id 210 — turns of
different speakers read as one. No corpus baseline was computed, so 12.4% is not comparable to a
single-voice video.

**Voice-palette spike, 2026-10-27** (30 `text_tts` sentences of `aVwxzDHniEw`, Silero v5_5_ru,
TitaNet-large cosine; every figure compares DIFFERENT-text pairs — same-text pairing inflates the
cross cosine and was discarded):

- **Silero levers.** `<prosody pitch>` works and keeps the duration sample-exact (eugene F0
  97 Hz → 76/79/115/128 Hz at x-low/low/high/x-high; kseniya 245 → 183/207/279/300 Hz).
  `intensity` 1/5 renders byte-identical to the default — no lever. `speaker="random"` is
  rejected by v5_5_ru. rubberband formant shift keeps F0 and duration. Consequence: every variant
  of a base voice inherits its `_VOICE_RATE` entry — no new rate measurement per variant.
- **Distance to the model.** Same-variant baseline 0.82-0.89. Two different stock voices:
  0.18-0.28 — strangers. Variants of one base, distance from the base: prosody pitch alone
  0.76-0.83, formant ±12% alone 0.67-0.72, pitch + formant stacked ("bigger"/"smaller")
  0.60-0.66. Post-processing makes a RELATIVE of the base voice, never a stranger: the strongest
  combo covers about a third of the gap to a different stock voice.
- **Palette consequence.** Two female speakers are covered by stock voices already (`kseniya` +
  `xenia`, both inside the ear ranking's acceptable set). Two male speakers is the real choice:
  `aidar` (a stranger, ear-rejected for accent) vs a eugene variant (a relative). kseniya's
  formant-shifted variants drift toward `baya` (0.37-0.40 vs 0.28 unshifted).
- **TitaNet is not a perceptual distance.** The user hears `baya` and `kseniya` as one voice;
  TitaNet puts them at 0.28, as far apart as eugene and aidar. It separates IDENTITIES, it does
  not rank how alike two voices sound — so it must not be the timbre metric of the assignment.

**Diarization probe, 2026-10-27** (`nvidia/diar_streaming_sortformer_4spk-v2.1`, the model card's
highest-latency streaming setting, the 5 test videos at 16 kHz mono, idle GPU; scripts and
outputs in `work-exp/diar-probe/`):

- **Speaker counts match the user's on all five** (2/2/2/3/4) once one artifact is merged:
  `N6FkmdL0Lg0` grows a third "speaker" of 0 s / 1 turn — the false-split case the merge rule
  exists for, met on the first multi-speaker video. `i-o5YbNfmh0`'s second speaker holds 7 s over
  6 turns: a real short-line speaker or a split, unresolved until the ear pass.
- **Cost:** 3.9-17.7 s wall per video (3.6-34.7 min of audio, model already loaded), peak
  allocated VRAM 0.90-2.07 GiB, growing with length. The 2 GiB matters: `transcribe` and
  `separate` already co-reside at 9930 of 12282 MiB (DECISIONS 2026-08-06), so diarization in the
  Parakeet worker must be measured in that co-residence, not alone.
- Audacity label tracks (`fixtures/diar-probe/<id>/labels.txt`) are the fixture's starting point; the densest
  5-minute window of `z7cNbsr3b5s` (20 speaker changes) starts at 2:18.

**Pipeline run on the five test videos, 2026-10-27** (`--transcribe-only`, then `--only diarize
--force` after the island rule):

- **A re-download changes what the diarizer sees.** The pipeline's `source.wav` of `z7cNbsr3b5s` is
  not byte-identical to the probe's, and on it Sortformer grew a 4th label: 0 s, one segment, one
  word ("minis."). Same wav twice through the bridge reproduced the probe exactly (2 videos), so
  this is input drift, not nondeterminism.
- **Raw word assignment fragments sentences at overlaps.** Before the island rule: ≤2-word
  sentences 16 (`z7cNbsr3b5s`) and 57 (`hm8NzEd5io0`), most of them the speaker's own word handed
  to the listener whose "right" overlapped it ("correct all the | time.", "Mac | minis.",
  "does not look | like the"). Every false island started inside an UNFINISHED sentence; every
  real backchannel followed a finished one — the asymmetry `smooth_islands` keys on.
- **After the rule:** speaker counts 2/2/2/3/4 — all five match the user's; ≤2-word sentences
  0/0/2/6/11, and the 11 of `hm8NzEd5io0` read as real reactions ("Nice.", "Yeah.", "I see.",
  "Likewise.", "Thank you."). Diarize stage wall 2.4-10.4 s per video, worker load included on the
  first.

**Timbre measurement, 2026-10-27** (`overdub/timbre.py`; scripts `work-exp/voice-palette/
timbre_*.py`, `work-exp/diar-probe/timbre_videos.py`):

- **Validated on an exact scaling** (the same audio read at ×0.88 / ×1.12 its sample rate): F0
  within 1%; ΔF within 1-5% male, 2-3% female once the LPC ceiling follows the pool (5000 / 5500
  Hz). A single 5000 Hz ceiling read kseniya's ×1.12 as ×1.027. The first F0 version read
  eugene at x-low pitch (76 Hz) as 156 Hz — an octave error fixed by the window-autocorrelation
  correction and a 3-period frame.
- **rubberband's formant shift is about half its name** on this scale: eugene ×0.990 / ×1.059,
  kseniya ×0.968 / ×1.052, and for aidar / xenia the ×0.88 variant even measures ABOVE its base
  (×1.033 / ×1.032). Within one voice family ΔF differences sit inside the estimator's error, so
  matching among a base and its formant variants is effectively arbitrary (deterministic). Across
  bases ΔF carries signal: xenia 1085 vs kseniya 1252 Hz.
- **Palette** (F0 / ΔF Hz): eugene 95 / 953, aidar 129 / 943, xenia 203 / 1085, kseniya 254 / 1252.
- **Test videos:** every speaker lands in a pool; `9GtcbnmldcY` speaker 0 reads 176 Hz — female
  pool, `unknown` grammatical gender (inside the 155-185 band). `hm8NzEd5io0` is four male
  speakers (110-142 Hz), i.e. it needs four voices of the male palette.
- **F0 alone misplaces a high male voice.** User, 2026-10-27: `9GtcbnmldcY` speaker 0 is a man;
  he measures 176 Hz (autocorrelation) and 172 Hz (cepstrum, independent) — real, not an octave
  error — while his ΔF, 922 Hz, is the most male of all. Male ΔF over the test videos 922-1037,
  the one real female 1169, palette female 1085-1312: ΔF separates where F0 overlaps.

**False-split run over the corpus, 2026-10-27** (122 videos with words, 163.9 h, read-only;
`work-exp/diar-probe/false-split-2026-10-27.jsonl` + raw segments beside it):

- **91 of 122 "single-speaker" videos come out multi-speaker after smoothing**, 72 of them with a
  minority of ≥10% of the words. By length: 0-15 min 26/45 (17 ≥10%), 15-60 min 10/14 (2),
  60-120 min 24/30 (23), 120-240 min 24/26 (23), >240 min 7/7 (7). A word-share threshold cannot
  be the merge rule: false and real minorities both reach 25-45%.
- **The corpus is NOT single-speaker — it holds two interview channels.** Lex Fridman 27 of 27
  multi-speaker, Dwarkesh Patel 36 of 39: 63 of the 91. The single-voice channels are the real
  negative set and stay low: GOG Classics Vault 0/6, Claude 1/8, Steve (Builder.io) 3/12.
- **Similar timbre does not mean one person** (retracted the same day). Near-identical F0/ΔF
  across a split was read as "one voice split after an intro"; the user's ear put a real second
  speaker at every one of the four places checked — `9TU0XjJqpOg` @1:27, `1fmcdz2EO_c` @0:44 (a
  short line over the first speaker's monologue), `NNr6gPelJ3E` @0:54, `frYSOKvNiiE` @0:06 (an
  inserted news clip). Two men at 108 and 110 Hz are two men.
- **The real false split is over-counting in long interviews.** A two-person interview comes out
  with 3-4 speakers — 4 on 14 of the 27 Lex Fridman videos — i.e. streaming Sortformer loses a
  voice's identity over hours and opens a new label for it. Identity linking (TitaNet across
  windows) is the fix, not a size threshold.
- **Calibration set** (`fixtures/diar-probe/calibration.tsv`, built by `calibration_template.py`):
  the interview and single-voice channels with an expected count — host + guests named in the
  title, solo essays 1 — every prefilled value confirmed by the user, the unreadable ones settled
  by ear; 3 videos have no single right count (a crowd, distorted voices, inserted clips) and are
  not scored. **Raw diarization on the 85 first scored: exact 40, over 45, under 0** — the error
  runs one way, so an identity merge, which can only lower a count, aims straight at it.
- **Identity merge, whole-file segments, 2026-10-27** (`identity_embed.py` on CPU → 
  `identity_sweep.py`; per smoothed speaker up to 12 × 3 s TitaNet chunks spread over the whole
  video, agglomerative merge on centroid cosine): of 89 scored videos, **exact 41 → 73**. Plateau
  at 0.45-0.55 (73 exact, 13-14 over, 2-3 under); recall drops on both sides (0.30: 64 exact, 16
  under; 0.85: 62 exact, 26 over). **0.45 chosen**: same score as 0.50, and the costs are not
  symmetric — an over-split changes one person's voice mid-video, an under-merge gives two people
  one voice, which is what the pipeline did before.
- **Counting only main voices (user: inserts are short) moves it to 85 of 89.** The table counts
  participants; a news clip or a quoted guest is a real voice but not one. Counting a merged
  group only at ≥3% of the video's words: thr 0.55-0.70 → **85 exact, 2 over, 2 under** — a wider
  plateau than without the share, so **0.60 / 3% supersedes 0.45**.
- **Two of those four misses were the table's** (user, by ear: `8-boBsWcr5A` 3, `ctsHqR2vtWQ`
  2). Rescored: **87 of 89 exact, 0 over, 2 under** at 0.55-0.70 / 3%; the setting does not move.
  The over-split class — the costly one — is gone on this set. What is left is under-merging in
  the two longest panels (~5 h, the user's counts are lower bounds): `_1f-o0nqpEI` 83/17%
  (≥3 expected), `ugvHCXCOmm4` 52/24/24% (≥4). No threshold buys them back for free — 0.80
  recovers one and reopens two over-splits.
- **Cost: 12.4 s of diarizer per audio hour** (33.8 min over 163.9 h) — negligible beside
  transcribe, which answers the Q3 cost question.
- **VRAM grows ~5 GB per audio hour and has no ceiling**: peak 1.2 GB (<15 min), 6.2 GB (<2 h),
  10.8 GB (<4 h), **20.2 GB on a >4 h video — past the 12 GB card**, i.e. the WDDM spill-to-RAM
  regime the Parakeet worker documents (no OOM, a twentieth of the throughput). Long audio needs
  chunking before this stage can run unattended on the corpus.

**Windowed diarization + identity linking in the worker, 2026-10-27** (`scripts/parakeet_worker.py`:
equal windows of ≤1200 s, labels `w<k>:<spk>`, TitaNet linking at 0.60; then the stage's own
assign → smooth → renumber and `MAIN_SHARE` 3%; `work-exp/diar-probe/calibrate_windowed.py`, output
`calibrate-windowed-2026-10-27.jsonl`, idle GPU):

- **88 of 89 exact, 0 over, 1 under** (with the table fix below) — the whole-file + merge baseline
  was 87 / 0 / 2. Both
  long-panel under-merges (`_1f-o0nqpEI`, `ugvHCXCOmm4`) now come out right at the same 0.60 / 3%;
  why was not isolated.
- **The one miss was the table's, and turned into an under-count.** `9V6tWC4CdFQ` (table 2) gets a
  third main voice at 7.7% of the words, 12 runs between 1:52:01 and 2:09:04, the first opening
  "Hey Lex, my name is Andrew. I lead the Google Beam team". User, by ear: 4 or more participants,
  a 4th from 2:02 — table corrected to 4. The 2:02-2:09 runs sit in the same group as Andrew's, so
  rescored the set is **88 exact, 0 over, 1 under**: two guests sharing one voice, the cheap error
  direction.
- **Re-run on the five test videos** (`--only diarize --force`): speaker counts still 2/2/2/3/4;
  `z7cNbsr3b5s` and `hm8NzEd5io0` were re-cut (untranslated, nothing lost).
- **VRAM is bounded: peak 1.6 GB** over the set (whole-file: 20.2 GB). **Cost 14.1 s per audio
  hour** (whole-file 12.4 s; the difference is the TitaNet pass and per-window model state).

**Per-unit voice, 2026-10-27:**

- **A real Silero render keeps duration sample-exact through the formant shift** (one sentence,
  v5_5_ru, 48 kHz): eugene and eugene+formant=1.12 both 250200 samples, F0 95.6 / 95.9 Hz, ΔF
  931 → 995 Hz; xenia and xenia+formant=0.88 both 291600 samples, ΔF 1055 → 1175 Hz — the 0.88
  variant reads ABOVE its base again, as in the spike.
- **Assignment on the five test videos** (F0/ΔF Hz, word share → voice):
  `i-o5YbNfmh0` 108/951 97% → eugene, 130/979 insert → aidar;
  `N6FkmdL0Lg0` 103/989 84% → eugene, 120/1000 16% → aidar;
  `9GtcbnmldcY` 176/923 81% → aidar (the high male voice), 108/1037 19% → eugene;
  `z7cNbsr3b5s` 191/1170 16% → xenia, 105/943 57% → aidar, 101/944 27% → eugene — the two men
  are 4 Hz apart, so which of them gets eugene is decided by noise;
  `hm8NzEd5io0` 110/967 → eugene, 136/936 → aidar, 142/1043 → eugene+formant=1.12,
  124/944 → aidar+formant=1.12.

**Boundary accuracy, 2026-10-28** (pipeline `sentences.json` speakers vs the ear-approved
`fixtures/diar-probe/<id>/labels.txt`, a sentence scored by the reference speaker covering most
of it, labels mapped one-to-one; the two wavs differ by 0.04 s in length):

- `z7cNbsr3b5s` (394 sentences, 3 speakers): **98.5% of words** (384 sentences) carry the right
  speaker; 1 sentence holds a second reference speaker for ≥ 1 s; of 56 reference turns
  (segments ≥ 1 s) 50 have a pipeline speaker change within 0.5 s. `i-o5YbNfmh0`: 100%, 2 of 2
  turns.
- **The miss is the windowed diarizer, not the cut:** 6 of the 10 wrong sentences are one
  stretch, 386-408 s, where window 0 labels the second man as the first (`w0:speaker_1`) and
  switches to him only at 408 s; the whole-file probe has him from 386.6 s. The two men are 4 Hz
  apart (Findings above).
- The script of this score was not kept; `scripts/diarize_ear_accuracy.py` (2026-12-13) scores
  the same way and gives the on-disk `sentences.json` of `z7cNbsr3b5s` the same 7340 of 7450
  words and 50 of 56 turns. Its scores after the boundary snap are in the
  `diarize-boundary-snap` section below.

**Route B on the five test videos, 2026-10-28** (translate-batch workflow + drain; 5 of 5 muxed,
markers 4.5 s apart):

- **Every speaker got its assigned voice** in the manifests, as in the assignment table above.
- **Rule 9 holds on a crude check** (regex over «я + past tense» and short adjectives): the woman
  in `z7cNbsr3b5s` speaks feminine in all 7 hits («Очень рада», «я уже говорила», «я работала»),
  no male speaker of the four translated videos has a feminine form.
- **The translator now reports diarization errors as source anomalies**: trailing words handed
  to the previous speaker (`hm8NzEd5io0` 196 "How", 317 "You", 119/148 dangling turns "by the
  other speaker") and two lines attributed to the wrong speaker (241-242,
  `context_contradiction`).
- **Short turns are the new speed offenders**: units ≥ 1.8× — 0 / 2 / 0 / 5 / 7 in the test-video order —
  are mostly one- or two-word backchannels in their own unit ("Right." 4.38×, "But" 4.69×,
  "Got it." 2.30×): a turn is a hard boundary, so a reply no longer borrows its neighbour's slot.

**Turn dashes, 2026-10-28:** on `z7cNbsr3b5s` (394 sentences) the English degraded track gets
65 dashes for 65 speaker changes.

**Single-speaker identity run, 2026-10-28** (`work-exp/identity-2026-10-28/`: two arms over
copies of one decode — same `source.wav`, `words.json`, `sentences.json`, `translation.json` —
`--only diarize synthesize assemble`, `dub_mix = "replace"` since the fixture has no bed; 6
fixture + 5 GOG Classics Vault videos, 85 min of audio):

- **Male pool: 9 of 9 byte-identical** in `sentences.json`, `translation.json`, `dub_ru.wav`, both
  srt, the manifest and every unit wav (4 fixture + 5 GOG, F0 125-155 Hz). One pair first
  differed in every unit wav at ≤ 5.5e-4: Silero run-to-run rounding, not diarization — a fresh
  render of each arm matched the other byte for byte (INBOX 2026-10-28).
- **The fixture is not a male single-speaker set.** `2YCaBqP8muw` is one woman (F0 208-225 Hz
  in every minute, ΔF ~1140) and got the first female voice with transcript and translation
  unchanged — the single-female-narrator AC on real media. `ytEN_iAk09c` came out as 2 male
  speakers (F0 128 / 136 Hz, ΔF equal, TitaNet did not merge them), one clean handover at 219.9 s
  on a paragraph break and no return — a real second presenter (ear, user 2026-10-28), so the
  diarizer was right and the fixture was wrong to call the video single-speaker. Accordingly the cut and translation were retired, as designed.
- **Diarize cost:** 2.4-4.7 s per video (the stage's own work, worker loaded), plus ~60 s once per
  sweep for the worker's start (the first video's stage read 63.8 s; the models themselves load in
  4.3 s, so the rest is the NeMo import). GPU peak 896 MB on `ytEN_iAk09c`.

**Speaker count moved on a byte-identical wav, 2026-10-31** (routed from INBOX 2026-11-24):
`EwJFSZE2kws` read 3 speakers as the third video of an 11-video pass and 2 as the first of a
2-video pass, same day. Queue position, state carried across videos in one worker and GPU
nondeterminism are not separated.

### Phrase cuts at a speaker change — `diarize-turn-cuts` (OVD-5)

**Population, 2026-12-13** (`scripts/diarize_turn_audit.py --root work`, read-only over the
`sentences.json` and `translation.json` on disk; nothing re-cut or re-diarized): 80 workdirs whose
`diar.json` names 2+ speakers and whose `sentences.json` carries `speaker`; 73 still hold
`source.wav`. Two more workdirs, `_R6uW4eH65o` and `nPSwiARbeRQ`, have `meta.n_speakers` 2 but
one main speaker and no `speaker` on any sentence, so they have no change to count. The denominator is the 79 workdirs without `P03bQlczlK0`,
which has its own row (a host interrupted by generated voices of inserted clips). Russian
workdirs are in it too (`8YeTA1Ua_Ys`, `Ei57tuaHbJc`, `KSf_ZjhMX78` among them); the text rules
apply to them unchanged.

The class definitions are the script's docstring. Every share is over the changes, including the
sentence-level classes (`shard`, `one_word`, `one_word_turn`), which count sentences.
`one_word` counts every one-word sentence under 1 s wherever it stands, so on a video with a
handful of changes it passes 100% (`E4PHFnvMzFc`, `h1LWWd5aQyQ`); `one_word_turn` keeps only those
on a side of a change. `truncated` is n/a on the 14 workdirs with no `translation.json`; its total
is over the 18448 changes of the other 65, and no `translation.json` on disk disagreed with its
`sentences.json`.

**Totals, 79 videos, 2026-12-13:** 102883 sentences, 20121 changes. Unfinished before the change
4859 (24.1%); long reply after an unfinished sentence 4859 (24.1%); late cut 1477 (7.3%); early
cut 446 (2.2%); late or early 1797 (8.9%); `truncated` on both sides 275 (1.5% of 18448); shard
1225 (6.1%); one-word sentence 1867 (9.3%), of them on a change 1782 (8.9%).
`P03bQlczlK0`: 32 changes, unfinished 11, late 6, early 2, truncated 5, no shard.

- **Every reply after an unfinished sentence is long, on every video.** `long_reply` equals
  `unfinished` row by row: `smooth_islands` already hands a run of up to `ISLAND_MAX_WORDS` words
  after an unfinished word back to the previous speaker, so what reaches `sentences.json` after
  an unfinished sentence is 4+ words by construction.
- **Phantom speaker names inflate `unfinished`.** 343 of the 4859 unfinished sentences
  (2026-12-13) end in a name of `PHANTOM_NAMES` ("…set things up. Aaron Powell"): transcripts
  decoded before `drop_phantom_names` still carry the name Parakeet writes at a speaker change,
  and it hides the terminator before it. Of the late cuts they are 7 of 1477, of the early ones
  none, so the OVD-94 figure below barely moves.
- **The OVD-94 rule fires.** Late and early cuts together are 1797 of 20121 changes (8.9%,
  2026-12-13), against the 1% bar; the boundary pull-up (OVD-94) opens.

Per video, 2026-12-13 (`n (share of the video's changes)`):

| video | sentences | changes | unfinished | long_reply | late | early | late_or_early | truncated | shard | one_word | one_word_turn |
|---|---|---|---|---|---|---|---|---|---|---|---|
| `-HzgcbRXUK8` | 1410 | 270 | 68 (25.2%) | 68 (25.2%) | 15 (5.6%) | 6 (2.2%) | 20 (7.4%) | 22 (8.1%) | 18 (6.7%) | 24 (8.9%) | 24 (8.9%) |
| `-RXD4bTuFTo` | 1354 | 170 | 47 (27.6%) | 47 (27.6%) | 19 (11.2%) | 6 (3.5%) | 23 (13.5%) | 6 (3.5%) | 15 (8.8%) | 16 (9.4%) | 16 (9.4%) |
| `1pGNxIwm4Qo` | 429 | 133 | 30 (22.6%) | 30 (22.6%) | 10 (7.5%) | 6 (4.5%) | 16 (12.0%) | n/a | 1 (0.8%) | 11 (8.3%) | 11 (8.3%) |
| `2BdBfsXbST8` | 848 | 238 | 111 (46.6%) | 111 (46.6%) | 15 (6.3%) | 1 (0.4%) | 16 (6.7%) | 0 (0.0%) | 7 (2.9%) | 12 (5.0%) | 11 (4.6%) |
| `2hJkprFnzhY` | 1783 | 179 | 34 (19.0%) | 34 (19.0%) | 4 (2.2%) | 2 (1.1%) | 5 (2.8%) | n/a | 5 (2.8%) | 7 (3.9%) | 6 (3.4%) |
| `48pxVdmkMIE` | 937 | 176 | 89 (50.6%) | 89 (50.6%) | 8 (4.5%) | 4 (2.3%) | 11 (6.2%) | 0 (0.0%) | 17 (9.7%) | 17 (9.7%) | 17 (9.7%) |
| `4GLSzuYXh6w` | 788 | 100 | 23 (23.0%) | 23 (23.0%) | 4 (4.0%) | 3 (3.0%) | 7 (7.0%) | 0 (0.0%) | 5 (5.0%) | 5 (5.0%) | 5 (5.0%) |
| `5QKeYse5GF8` | 216 | 115 | 7 (6.1%) | 7 (6.1%) | 3 (2.6%) | 1 (0.9%) | 4 (3.5%) | n/a | 0 (0.0%) | 7 (6.1%) | 5 (4.3%) |
| `5t1vTLU7s40` | 1494 | 303 | 46 (15.2%) | 46 (15.2%) | 7 (2.3%) | 5 (1.7%) | 11 (3.6%) | 3 (1.0%) | 21 (6.9%) | 40 (13.2%) | 39 (12.9%) |
| `6yQEA18C-XI` | 1131 | 410 | 104 (25.4%) | 104 (25.4%) | 27 (6.6%) | 6 (1.5%) | 31 (7.6%) | 0 (0.0%) | 12 (2.9%) | 31 (7.6%) | 30 (7.3%) |
| `8-boBsWcr5A` | 964 | 117 | 24 (20.5%) | 24 (20.5%) | 4 (3.4%) | 2 (1.7%) | 6 (5.1%) | 0 (0.0%) | 8 (6.8%) | 4 (3.4%) | 4 (3.4%) |
| `8Aoq6mJeAXI` | 152 | 27 | 2 (7.4%) | 2 (7.4%) | 1 (3.7%) | 0 (0.0%) | 1 (3.7%) | 0 (0.0%) | 1 (3.7%) | 1 (3.7%) | 1 (3.7%) |
| `8YeTA1Ua_Ys` | 2235 | 323 | 74 (22.9%) | 74 (22.9%) | 28 (8.7%) | 11 (3.4%) | 36 (11.1%) | n/a | 13 (4.0%) | 32 (9.9%) | 27 (8.4%) |
| `9GtcbnmldcY` | 117 | 20 | 1 (5.0%) | 1 (5.0%) | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) |
| `9V6tWC4CdFQ` | 1473 | 240 | 55 (22.9%) | 55 (22.9%) | 14 (5.8%) | 4 (1.7%) | 16 (6.7%) | 2 (0.8%) | 7 (2.9%) | 8 (3.3%) | 8 (3.3%) |
| `_1f-o0nqpEI` | 3809 | 730 | 252 (34.5%) | 252 (34.5%) | 83 (11.4%) | 24 (3.3%) | 102 (14.0%) | 10 (1.4%) | 23 (3.2%) | 30 (4.1%) | 30 (4.1%) |
| `_9V_Hbe-N1A` | 1236 | 250 | 77 (30.8%) | 77 (30.8%) | 30 (12.0%) | 10 (4.0%) | 39 (15.6%) | 1 (0.4%) | 34 (13.6%) | 38 (15.2%) | 38 (15.2%) |
| `AaTRHFaaPG8` | 1937 | 507 | 101 (19.9%) | 101 (19.9%) | 33 (6.5%) | 13 (2.6%) | 45 (8.9%) | 0 (0.0%) | 10 (2.0%) | 28 (5.5%) | 26 (5.1%) |
| `aR20FWCCjAs` | 1047 | 222 | 20 (9.0%) | 20 (9.0%) | 3 (1.4%) | 0 (0.0%) | 3 (1.4%) | 0 (0.0%) | 35 (15.8%) | 51 (23.0%) | 51 (23.0%) |
| `AxMzEQwPP5M` | 70 | 19 | 1 (5.3%) | 1 (5.3%) | 1 (5.3%) | 0 (0.0%) | 1 (5.3%) | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) |
| `bc6uFV9CJGg` | 834 | 129 | 42 (32.6%) | 42 (32.6%) | 19 (14.7%) | 5 (3.9%) | 21 (16.3%) | 3 (2.3%) | 8 (6.2%) | 11 (8.5%) | 11 (8.5%) |
| `c_IN9KUWpWY` | 1260 | 351 | 82 (23.4%) | 82 (23.4%) | 25 (7.1%) | 19 (5.4%) | 41 (11.7%) | n/a | 7 (2.0%) | 32 (9.1%) | 30 (8.5%) |
| `cdiD-9MMpb0` | 2679 | 767 | 232 (30.2%) | 232 (30.2%) | 109 (14.2%) | 20 (2.6%) | 123 (16.0%) | 19 (2.5%) | 40 (5.2%) | 64 (8.3%) | 64 (8.3%) |
| `dkITChVXii0` | 363 | 2 | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) |
| `dNrTrx42DGQ` | 3024 | 1279 | 249 (19.5%) | 249 (19.5%) | 88 (6.9%) | 30 (2.3%) | 111 (8.7%) | 11 (0.9%) | 83 (6.5%) | 132 (10.3%) | 129 (10.1%) |
| `E4PHFnvMzFc` | 2173 | 2 | 1 (50.0%) | 1 (50.0%) | 1 (50.0%) | 0 (0.0%) | 1 (50.0%) | 0 (0.0%) | 0 (0.0%) | 8 (400.0%) | 0 (0.0%) |
| `EE1R8FYUJm0` | 1261 | 436 | 186 (42.7%) | 186 (42.7%) | 24 (5.5%) | 8 (1.8%) | 31 (7.1%) | 2 (0.5%) | 27 (6.2%) | 38 (8.7%) | 38 (8.7%) |
| `Ei57tuaHbJc` | 300 | 4 | 2 (50.0%) | 2 (50.0%) | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) | n/a | 2 (50.0%) | 2 (50.0%) | 2 (50.0%) |
| `eog15BLdmh4` | 382 | 163 | 24 (14.7%) | 24 (14.7%) | 9 (5.5%) | 4 (2.5%) | 13 (8.0%) | 3 (1.8%) | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) |
| `EV7WhVT270Q` | 2778 | 442 | 73 (16.5%) | 73 (16.5%) | 29 (6.6%) | 5 (1.1%) | 32 (7.2%) | 14 (3.2%) | 9 (2.0%) | 10 (2.3%) | 9 (2.0%) |
| `f-D4266zN_U` | 196 | 2 | 2 (100.0%) | 2 (100.0%) | 1 (50.0%) | 0 (0.0%) | 1 (50.0%) | 1 (50.0%) | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) |
| `FGCP2F_7rQk` | 1137 | 367 | 78 (21.3%) | 78 (21.3%) | 17 (4.6%) | 21 (5.7%) | 35 (9.5%) | 4 (1.1%) | 20 (5.4%) | 55 (15.0%) | 43 (11.7%) |
| `Gfr50f6ZBvo` | 1298 | 223 | 54 (24.2%) | 54 (24.2%) | 19 (8.5%) | 5 (2.2%) | 22 (9.9%) | 0 (0.0%) | 13 (5.8%) | 15 (6.7%) | 15 (6.7%) |
| `GHEBkhT1K7A` | 626 | 1 | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) | n/a | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) |
| `ghg9q7ptPtg` | 79 | 14 | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) |
| `gU-mkuMU428` | 668 | 162 | 45 (27.8%) | 45 (27.8%) | 10 (6.2%) | 4 (2.5%) | 12 (7.4%) | 1 (0.6%) | 8 (4.9%) | 13 (8.0%) | 13 (8.0%) |
| `gyorKJJsatg` | 275 | 13 | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) | n/a | 2 (15.4%) | 0 (0.0%) | 0 (0.0%) |
| `h1LWWd5aQyQ` | 1434 | 8 | 2 (25.0%) | 2 (25.0%) | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) | n/a | 2 (25.0%) | 34 (425.0%) | 3 (37.5%) |
| `H9AAnV59ddE` | 1923 | 528 | 151 (28.6%) | 151 (28.6%) | 48 (9.1%) | 12 (2.3%) | 56 (10.6%) | 13 (2.5%) | 11 (2.1%) | 23 (4.4%) | 22 (4.2%) |
| `hm8NzEd5io0` | 437 | 92 | 25 (27.2%) | 25 (27.2%) | 10 (10.9%) | 1 (1.1%) | 11 (12.0%) | 0 (0.0%) | 9 (9.8%) | 8 (8.7%) | 8 (8.7%) |
| `Hrbq66XqtCo` | 1146 | 202 | 44 (21.8%) | 44 (21.8%) | 9 (4.5%) | 2 (1.0%) | 11 (5.4%) | 1 (0.5%) | 17 (8.4%) | 22 (10.9%) | 18 (8.9%) |
| `htOvH12T7mU` | 1975 | 358 | 89 (24.9%) | 89 (24.9%) | 30 (8.4%) | 4 (1.1%) | 34 (9.5%) | 1 (0.3%) | 38 (10.6%) | 40 (11.2%) | 40 (11.2%) |
| `HUkBz-cdB-k` | 2194 | 376 | 87 (23.1%) | 87 (23.1%) | 27 (7.2%) | 8 (2.1%) | 34 (9.0%) | 20 (5.3%) | 21 (5.6%) | 26 (6.9%) | 26 (6.9%) |
| `i-o5YbNfmh0` | 34 | 2 | 2 (100.0%) | 2 (100.0%) | 1 (50.0%) | 1 (50.0%) | 1 (50.0%) | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) |
| `I845O57ZSy4` | 3043 | 445 | 196 (44.0%) | 196 (44.0%) | 85 (19.1%) | 16 (3.6%) | 98 (22.0%) | 33 (7.4%) | 9 (2.0%) | 12 (2.7%) | 12 (2.7%) |
| `Jj-kBHzUohs` | 824 | 216 | 53 (24.5%) | 53 (24.5%) | 22 (10.2%) | 4 (1.9%) | 24 (11.1%) | 1 (0.5%) | 34 (15.7%) | 40 (18.5%) | 40 (18.5%) |
| `jvqFAi7vkBc` | 1390 | 431 | 130 (30.2%) | 130 (30.2%) | 29 (6.7%) | 4 (0.9%) | 32 (7.4%) | 5 (1.2%) | 10 (2.3%) | 21 (4.9%) | 21 (4.9%) |
| `KSf_ZjhMX78` | 1460 | 170 | 29 (17.1%) | 29 (17.1%) | 8 (4.7%) | 5 (2.9%) | 12 (7.1%) | n/a | 7 (4.1%) | 19 (11.2%) | 16 (9.4%) |
| `L_Guz73e6fw` | 1590 | 517 | 82 (15.9%) | 82 (15.9%) | 27 (5.2%) | 6 (1.2%) | 32 (6.2%) | 41 (7.9%) | 14 (2.7%) | 32 (6.2%) | 32 (6.2%) |
| `lXUZvyajciY` | 1993 | 435 | 126 (29.0%) | 126 (29.0%) | 37 (8.5%) | 12 (2.8%) | 46 (10.6%) | 5 (1.1%) | 86 (19.8%) | 85 (19.5%) | 85 (19.5%) |
| `m4py3JSYH1k` | 338 | 54 | 3 (5.6%) | 3 (5.6%) | 1 (1.9%) | 0 (0.0%) | 1 (1.9%) | n/a | 0 (0.0%) | 6 (11.1%) | 6 (11.1%) |
| `m_CFCyc2Shs` | 1738 | 168 | 14 (8.3%) | 14 (8.3%) | 5 (3.0%) | 2 (1.2%) | 6 (3.6%) | 0 (0.0%) | 3 (1.8%) | 5 (3.0%) | 5 (3.0%) |
| `myP8UjAM1pk` | 1250 | 188 | 65 (34.6%) | 65 (34.6%) | 19 (10.1%) | 6 (3.2%) | 21 (11.2%) | 0 (0.0%) | 25 (13.3%) | 29 (15.4%) | 29 (15.4%) |
| `n1E9IZfvGMA` | 1482 | 185 | 62 (33.5%) | 62 (33.5%) | 22 (11.9%) | 7 (3.8%) | 25 (13.5%) | 1 (0.5%) | 11 (5.9%) | 13 (7.0%) | 13 (7.0%) |
| `N6FkmdL0Lg0` | 140 | 28 | 5 (17.9%) | 5 (17.9%) | 4 (14.3%) | 1 (3.6%) | 4 (14.3%) | 1 (3.6%) | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) |
| `NgoZ5A17HTY` | 94 | 31 | 1 (3.2%) | 1 (3.2%) | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) | 1 (3.2%) | 1 (3.2%) |
| `NNr6gPelJ3E` | 1568 | 389 | 23 (5.9%) | 23 (5.9%) | 8 (2.1%) | 3 (0.8%) | 10 (2.6%) | 0 (0.0%) | 9 (2.3%) | 16 (4.1%) | 13 (3.3%) |
| `NYFGCESmikA` | 3701 | 680 | 108 (15.9%) | 108 (15.9%) | 27 (4.0%) | 13 (1.9%) | 38 (5.6%) | 8 (1.2%) | 69 (10.1%) | 95 (14.0%) | 95 (14.0%) |
| `oAiO9SpSUQ0` | 1559 | 242 | 44 (18.2%) | 44 (18.2%) | 17 (7.0%) | 8 (3.3%) | 21 (8.7%) | n/a | 13 (5.4%) | 28 (11.6%) | 27 (11.2%) |
| `ofdey1ielb4` | 250 | 22 | 2 (9.1%) | 2 (9.1%) | 1 (4.5%) | 0 (0.0%) | 1 (4.5%) | n/a | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) |
| `p2xvJAbF-i4` | 231 | 58 | 11 (19.0%) | 11 (19.0%) | 7 (12.1%) | 0 (0.0%) | 7 (12.1%) | n/a | 6 (10.3%) | 6 (10.3%) | 6 (10.3%) |
| `PrSf7IOYu-I` | 1059 | 265 | 73 (27.5%) | 73 (27.5%) | 14 (5.3%) | 5 (1.9%) | 17 (6.4%) | 0 (0.0%) | 21 (7.9%) | 27 (10.2%) | 27 (10.2%) |
| `RgXOg5SzkWM` | 91 | 28 | 1 (3.6%) | 1 (3.6%) | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) |
| `sof3vW4mHTs` | 173 | 92 | 20 (21.7%) | 20 (21.7%) | 11 (12.0%) | 0 (0.0%) | 11 (12.0%) | 1 (1.1%) | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) |
| `SyHM5hNPAEo` | 1101 | 157 | 35 (22.3%) | 35 (22.3%) | 18 (11.5%) | 2 (1.3%) | 18 (11.5%) | 0 (0.0%) | 10 (6.4%) | 14 (8.9%) | 13 (8.3%) |
| `TcfhrThp1OU` | 1187 | 226 | 78 (34.5%) | 78 (34.5%) | 5 (2.2%) | 1 (0.4%) | 5 (2.2%) | 4 (1.8%) | 18 (8.0%) | 23 (10.2%) | 23 (10.2%) |
| `tNZnLkRBYA8` | 4214 | 904 | 221 (24.4%) | 221 (24.4%) | 74 (8.2%) | 22 (2.4%) | 86 (9.5%) | 11 (1.2%) | 75 (8.3%) | 105 (11.6%) | 105 (11.6%) |
| `ugvHCXCOmm4` | 3370 | 481 | 87 (18.1%) | 87 (18.1%) | 32 (6.7%) | 6 (1.2%) | 34 (7.1%) | 3 (0.6%) | 20 (4.2%) | 35 (7.3%) | 35 (7.3%) |
| `uTxRF5ag27A` | 992 | 200 | 22 (11.0%) | 22 (11.0%) | 2 (1.0%) | 2 (1.0%) | 3 (1.5%) | 0 (0.0%) | 20 (10.0%) | 31 (15.5%) | 31 (15.5%) |
| `v0gjI__RyCY` | 1269 | 330 | 108 (32.7%) | 108 (32.7%) | 36 (10.9%) | 13 (3.9%) | 47 (14.2%) | 10 (3.0%) | 22 (6.7%) | 35 (10.6%) | 35 (10.6%) |
| `vagyIcmIGOQ` | 4434 | 511 | 78 (15.3%) | 78 (15.3%) | 30 (5.9%) | 6 (1.2%) | 34 (6.7%) | 3 (0.6%) | 35 (6.8%) | 44 (8.6%) | 44 (8.6%) |
| `VcVfceTsD0A` | 1531 | 287 | 65 (22.6%) | 65 (22.6%) | 20 (7.0%) | 3 (1.0%) | 22 (7.7%) | 4 (1.4%) | 21 (7.3%) | 41 (14.3%) | 41 (14.3%) |
| `vx4PATD81cQ` | 1404 | 326 | 81 (24.8%) | 81 (24.8%) | 31 (9.5%) | 18 (5.5%) | 40 (12.3%) | 0 (0.0%) | 26 (8.0%) | 36 (11.0%) | 35 (10.7%) |
| `WLBsUarvWTw` | 1941 | 481 | 176 (36.6%) | 176 (36.6%) | 44 (9.1%) | 11 (2.3%) | 51 (10.6%) | 0 (0.0%) | 45 (9.4%) | 53 (11.0%) | 53 (11.0%) |
| `xAfdSak2fs8` | 1420 | 430 | 114 (26.5%) | 114 (26.5%) | 26 (6.0%) | 6 (1.4%) | 32 (7.4%) | 4 (0.9%) | 31 (7.2%) | 51 (11.9%) | 51 (11.9%) |
| `XCLODgdCmKA` | 1204 | 115 | 32 (27.8%) | 32 (27.8%) | 9 (7.8%) | 4 (3.5%) | 11 (9.6%) | 1 (0.9%) | 2 (1.7%) | 3 (2.6%) | 3 (2.6%) |
| `YFjfBk8HI5o` | 2144 | 469 | 63 (13.4%) | 63 (13.4%) | 13 (2.8%) | 4 (0.9%) | 15 (3.2%) | 1 (0.2%) | 31 (6.6%) | 59 (12.6%) | 59 (12.6%) |
| `yh1g7fARGjc` | 398 | 23 | 3 (13.0%) | 3 (13.0%) | 2 (8.7%) | 0 (0.0%) | 2 (8.7%) | 0 (0.0%) | 0 (0.0%) | 2 (8.7%) | 1 (4.3%) |
| `z7cNbsr3b5s` | 394 | 65 | 12 (18.5%) | 12 (18.5%) | 6 (9.2%) | 3 (4.6%) | 8 (12.3%) | 1 (1.5%) | 3 (4.6%) | 5 (7.7%) | 5 (7.7%) |
| **total, 79 videos** | 102883 | 20121 | 4859 (24.1%) | 4859 (24.1%) | 1477 (7.3%) | 446 (2.2%) | 1797 (8.9%) | 275 (1.5%) of 18448 | 1225 (6.1%) | 1867 (9.3%) | 1782 (8.9%) |
| `P03bQlczlK0` (apart) | 302 | 32 | 11 (34.4%) | 11 (34.4%) | 6 (18.8%) | 2 (6.2%) | 6 (18.8%) | 5 (15.6%) | 0 (0.0%) | 2 (6.2%) | 1 (3.1%) |

**Ear sheet** (`fixtures/diarize-turn-cuts/ear-sample.tsv`, written by the same run with
`--sample`, 2026-12-13): 30 shards and 30 long replies after an unfinished sentence, seed 0,
shards drawn first, at most 3 rows per video across the sheet, only from the 73 workdirs of the
denominator that still hold `source.wav`; 60 rows from 35 videos. `classes` lists every class
the row's change and its `after` sentence fall into, and for a shard also those of the change
out of it, prefixed `out:`. None of the 30 shards follows an unfinished sentence, 29 are one-word
sentences, and 8 are themselves unfinished («And», «But», «Я», «Во», «I think», «Ну», «Um»,
«You»), so the change out of them is `out:unfinished,out:long_reply` and none of them a late or
early cut. 11 of the 30 long replies are also late or early
cuts (late 8, early 3), so the ear verdict on long replies covers OVD-94's class too unless it is
read per `classes`. `before` / `after` are the two
sentences of the change (for a shard, the one before it and the shard itself), `next` the one
after; `time` is the start of `after`, `ss` three seconds earlier, the clip start:
`ffmpeg -ss <ss> -t 8 -i work/<id>/source.wav clip.wav`. The `verdict` column is the ear's.

### Turn boundary snap — `diarize-boundary-snap` (OVD-94)

`snap_turns` (`overdub/stages/diarize.py`) runs between `assign_speakers` and `smooth_islands`
and moves each speaker change to the nearest junction within two that ends a phrase: a
terminator by `_ends_sentence`, or a pause of `MIN_PAUSE_SEC` (0.20 s) or more between the word
times. A change already on such a junction stays; a terminator beats a pause at equal distance,
the longer gap breaks the next tie, then the earlier junction. **The edges of an island are left
to `smooth_islands`:** a change into or out of a run it hands back whole (`_island`: at most
`ISLAND_MAX_WORDS` words entered after a word that does not end a sentence, and a bare pause does
not end one) stays where the diarizer put it. A junction is not a candidate when it would hand
one side's whole run to the other, or shorten a run `smooth_islands` keeps into an island. All
figures are read-only over `work/` (`words.json` + `diar.json`, nothing re-diarized, no workdir
written), at hash seed 0, and from 2026-12-16 at the rule above unless dated otherwise.

**The six cut phrases of 2026-12-11, rebuilt offline.** `f-D4266zN_U` 108/109 and
`P03bQlczlK0` 141/142, 149/150 now cut at the terminator one word before the old change
(«…extremely difficult.» / «I agree with that…», «…Let's hear it.» / «Tired of Earth?»).
152/153 moves one word back too, but onto the pause after «X.», not a terminator: «X.» is an
initial to `_ends_sentence` («…Introducing Mars X.» / «You see, even the pause.»). 144/145 moves
one word later, onto the 0.24 s pause after the same «X.», which is nearer than «can.» two
junctions back: «Introducing Mars X.» / «It's a little pitchy…». 224/225 does not move and is
the known miss: the real change, before «We sold the house.», is three words away, outside the
window, and no pause or terminator lies inside it. The five moves come out the same at seeds
0-7, under the rule of 2026-12-14 and under the rule above (2026-12-16).

**The rebuilt cut moves with the hash seed.** `assign_speakers` gives a word with an equal
overlap of two speakers to the first label of a set, and set order follows the string hash
seed, so one `words.json` + `diar.json` cuts differently in different processes:
`N6FkmdL0Lg0` rebuilds its on-disk `sentences.json` under `PYTHONHASHSEED` 2, 3, 4 and not under
0, 1, 5 (2026-12-13). Of the 80 workdirs whose `diar.json` names two or more speakers, the cut on
disk is rebuilt on 34 at seed 0 and on 41 in one unseeded run (2026-12-13); the card's 36 is a
third draw. On 2026-12-16 `work/` holds 83 such workdirs and the cut of 36 is rebuilt at seed 0
(`rYXeQbTuVl0` and `Wo95ob_s_NI` are the two new ones). All the figures here are at seed 0
(`$env:PYTHONHASHSEED = "0"`). On `N6FkmdL0Lg0` 7 of 2390 words have two speakers at the same,
largest overlap (2026-12-14, again 2026-12-16).

**Corpus effect** (`scripts/diarize_snap_effect.py`, seed 0, 2026-12-16): the 36 workdirs whose
cut the current code rebuilds, re-cut without and with `snap_turns` and classified by
`diarize_turn_audit.classify` (OVD-5 definitions; `truncated` left out, a new cut has no
translation). Totals over 35 videos, `P03bQlczlK0` apart as in OVD-5:

- moved: 431 of 4676 changes (9.2%);
- late cuts 294 → 80 (6.3% → 1.7% of the changes), early 117 → 34 (2.5% → 0.7%), late or
  early 381 → 114 (8.1% → 2.4%); unfinished before a change 1077 → 728 (23.0% → 15.6%);
- the number of changes stays 4676, and one-word sentences on a change stay 399 in total
  (`_9V_Hbe-N1A` 38 → 44, `FGCP2F_7rQk` 43 → 33). Shards grow 276 → 288, and not by new
  fragments: of the 24 shards after the snap that no sentence before it matches, 20 are a short
  reply that gave the next speaker's first word back («Yeah. And» → «Yeah.», «Okay. So the» →
  «Okay.») and so fell under `SHARD_MAX_SEC`, one is a reply cut out of a sentence that held
  both speakers' words («the past? Huh? It has» → «Huh?», `bc6uFV9CJGg`), and three were shards
  already, one word longer or shorter («So» → «So like»);
- `P03bQlczlK0`: 6 of 32 changes moved, late 6 → 3, early 2 → 0, changes 32 → 32;
- no run is erased by the two passes together: of 4708 speaker runs after `smooth_islands`
  without the snap, every one still has a word under its speaker after `snap_turns` +
  `smooth_islands`;
- the guard against shortening a run into an island costs 2 moves: without it 433 move and
  late or early end at 113;
- the rule of 2026-12-14, which also moved island edges, gives on the same corpus and seed:
  605 moved, late or early 381 → 110, **changes 4676 → 4851**, shards 276 → 312, one-word
  sentences on a change 399 → 409. Run before `smooth_islands`, it pulled the edge of a short
  run started a word late inside an unfinished sentence back onto the phrase end before it, and
  `smooth_islands`, which leaves a run after a finished sentence alone, no longer handed it back.
  That kept backchannels the old cut swallowed («fascinating. | Yeah, yeah, yeah.» on
  `HUkBz-cdB-k`) and also fragments of the main speaker under the other label («Like we»,
  «It just» on `hm8NzEd5io0`, below). Leaving island edges costs 4 late or early cuts of 114
  and keeps neither;
- the look-ahead that rule needed (the shortened run's far end taken where the next change
  leaves it) is gone: under the skip the next change sees the shortened run as an island and
  leaves its edge alone. A look-ahead kept beside the skip, run over the corpus, was called once
  and returned the run's own end.

**Speaker accuracy against the ear labels** (`scripts/diarize_ear_accuracy.py`, seed 0,
2026-12-16; words on the right speaker, the scoring of the 2026-10-28 entry above; turns found
within 0.5 s of a reference turn; "before" and "after" are the rebuilt cuts without and with
`snap_turns`):

| video | moved | words before | words after | turns before | turns after |
|---|---|---|---|---|---|
| `z7cNbsr3b5s` | 6 | 7336 / 7450 (98.5%) | 7336 / 7450 (98.5%) | 47 / 56 | 47 / 56 |
| `hm8NzEd5io0` | 9 | 7608 / 7664 (99.3%) | 7608 / 7664 (99.3%) | 55 / 70 | 54 / 70 |
| `9GtcbnmldcY` | 0 | 2129 / 2134 (99.8%) | 2129 / 2134 (99.8%) | 18 / 21 | 18 / 21 |
| `N6FkmdL0Lg0` | 4 | 2390 / 2390 | 2390 / 2390 | 24 / 28 | 24 / 28 |
| `i-o5YbNfmh0` | 1 | 701 / 701 | 701 / 701 | 2 / 2 | 1 / 2 |

- On `z7cNbsr3b5s`, over 40 seeds (0-39), after is never worse than before: 7330 → 7330 words
  on 8 seeds, 7336 → 7336 on 12, 7340 → 7341 on 16, 7346 → 7347 on 4; turns found never drop
  (49 → 49, 47 → 47, 50 → 51, 48 → 49). The 98.5% and 50 of 56 of 2026-10-28 are the cut then
  on disk, context only.
- `hm8NzEd5io0`: the same 7 wrong sentences before and after.
- What the rule of 2026-12-14 scored and this one gives up (2026-12-14, seed 0): `z7cNbsr3b5s`
  7336 → 7339 words and 47 → 50 turns, `9GtcbnmldcY` 2129 → 2134 words and 18 → 20 turns,
  `N6FkmdL0Lg0` turns 24 → 27, every one an island edge moved. It also cost `hm8NzEd5io0`
  7608 → 7589 words (wrong sentences 7 → 15 on 2026-12-13, before the guard), and on 4 of 40
  seeds of `z7cNbsr3b5s` it scored below the cut without it, 7346 → 7341.

Per video (`n (share of the changes before | after)`):

| video | changes | moved | unfinished before | unfinished after | late before | late after | early before | early after | late_or_early before | late_or_early after | shard before | shard after | one_word_turn before | one_word_turn after |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| `-HzgcbRXUK8` | 270 | 22 (8.1%) | 68 (25.2%) | 53 (19.6%) | 15 (5.6%) | 6 (2.2%) | 6 (2.2%) | 2 (0.7%) | 20 (7.4%) | 8 (3.0%) | 18 (6.7%) | 19 (7.0%) | 24 (8.9%) | 23 (8.5%) |
| `-RXD4bTuFTo` | 170 | 25 (14.7%) | 47 (27.6%) | 25 (14.7%) | 19 (11.2%) | 4 (2.4%) | 6 (3.5%) | 2 (1.2%) | 23 (13.5%) | 6 (3.5%) | 15 (8.8%) | 15 (8.8%) | 16 (9.4%) | 14 (8.2%) |
| `1pGNxIwm4Qo` | 133 | 14 (10.5%) | 30 (22.6%) | 18 (13.5%) | 10 (7.5%) | 1 (0.8%) | 6 (4.5%) | 5 (3.8%) | 16 (12.0%) | 6 (4.5%) | 1 (0.8%) | 1 (0.8%) | 11 (8.3%) | 10 (7.5%) |
| `48pxVdmkMIE` | 176 | 23 (13.1%) | 89 (50.6%) | 68 (38.6%) | 8 (4.5%) | 1 (0.6%) | 4 (2.3%) | 0 (0.0%) | 11 (6.2%) | 1 (0.6%) | 17 (9.7%) | 17 (9.7%) | 17 (9.7%) | 17 (9.7%) |
| `4GLSzuYXh6w` | 100 | 9 (9.0%) | 23 (23.0%) | 15 (15.0%) | 4 (4.0%) | 2 (2.0%) | 3 (3.0%) | 1 (1.0%) | 7 (7.0%) | 3 (3.0%) | 5 (5.0%) | 6 (6.0%) | 5 (5.0%) | 6 (6.0%) |
| `5QKeYse5GF8` | 115 | 6 (5.2%) | 7 (6.1%) | 2 (1.7%) | 3 (2.6%) | 0 (0.0%) | 1 (0.9%) | 0 (0.0%) | 4 (3.5%) | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) | 5 (4.3%) | 5 (4.3%) |
| `5t1vTLU7s40` | 303 | 8 (2.6%) | 46 (15.2%) | 39 (12.9%) | 7 (2.3%) | 3 (1.0%) | 5 (1.7%) | 3 (1.0%) | 11 (3.6%) | 6 (2.0%) | 21 (6.9%) | 22 (7.3%) | 39 (12.9%) | 39 (12.9%) |
| `9GtcbnmldcY` | 20 | 0 (0.0%) | 1 (5.0%) | 1 (5.0%) | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) |
| `9V6tWC4CdFQ` | 240 | 26 (10.8%) | 55 (22.9%) | 36 (15.0%) | 14 (5.8%) | 2 (0.8%) | 4 (1.7%) | 0 (0.0%) | 16 (6.7%) | 2 (0.8%) | 7 (2.9%) | 7 (2.9%) | 8 (3.3%) | 8 (3.3%) |
| `_9V_Hbe-N1A` | 250 | 34 (13.6%) | 77 (30.8%) | 49 (19.6%) | 30 (12.0%) | 8 (3.2%) | 10 (4.0%) | 3 (1.2%) | 39 (15.6%) | 11 (4.4%) | 34 (13.6%) | 40 (16.0%) | 38 (15.2%) | 44 (17.6%) |
| `AaTRHFaaPG8` | 507 | 45 (8.9%) | 101 (19.9%) | 69 (13.6%) | 33 (6.5%) | 17 (3.4%) | 13 (2.6%) | 5 (1.0%) | 45 (8.9%) | 22 (4.3%) | 10 (2.0%) | 12 (2.4%) | 26 (5.1%) | 28 (5.5%) |
| `aR20FWCCjAs` | 222 | 6 (2.7%) | 20 (9.0%) | 15 (6.8%) | 3 (1.4%) | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) | 3 (1.4%) | 0 (0.0%) | 35 (15.8%) | 37 (16.7%) | 51 (23.0%) | 53 (23.9%) |
| `bc6uFV9CJGg` | 129 | 23 (17.8%) | 42 (32.6%) | 23 (17.8%) | 19 (14.7%) | 3 (2.3%) | 5 (3.9%) | 0 (0.0%) | 21 (16.3%) | 3 (2.3%) | 8 (6.2%) | 9 (7.0%) | 11 (8.5%) | 14 (10.9%) |
| `dkITChVXii0` | 2 | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) |
| `E4PHFnvMzFc` | 2 | 0 (0.0%) | 1 (50.0%) | 1 (50.0%) | 1 (50.0%) | 1 (50.0%) | 0 (0.0%) | 0 (0.0%) | 1 (50.0%) | 1 (50.0%) | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) |
| `Ei57tuaHbJc` | 4 | 0 (0.0%) | 2 (50.0%) | 2 (50.0%) | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) | 2 (50.0%) | 2 (50.0%) | 2 (50.0%) | 2 (50.0%) |
| `eog15BLdmh4` | 163 | 13 (8.0%) | 24 (14.7%) | 12 (7.4%) | 9 (5.5%) | 1 (0.6%) | 4 (2.5%) | 1 (0.6%) | 13 (8.0%) | 2 (1.2%) | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) |
| `f-D4266zN_U` | 2 | 1 (50.0%) | 2 (100.0%) | 1 (50.0%) | 1 (50.0%) | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) | 1 (50.0%) | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) |
| `FGCP2F_7rQk` | 367 | 35 (9.5%) | 78 (21.3%) | 51 (13.9%) | 17 (4.6%) | 4 (1.1%) | 21 (5.7%) | 9 (2.5%) | 35 (9.5%) | 13 (3.5%) | 20 (5.4%) | 16 (4.4%) | 43 (11.7%) | 33 (9.0%) |
| `Gfr50f6ZBvo` | 223 | 19 (8.5%) | 54 (24.2%) | 40 (17.9%) | 19 (8.5%) | 7 (3.1%) | 5 (2.2%) | 2 (0.9%) | 22 (9.9%) | 9 (4.0%) | 13 (5.8%) | 13 (5.8%) | 15 (6.7%) | 15 (6.7%) |
| `GHEBkhT1K7A` | 1 | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) |
| `ghg9q7ptPtg` | 14 | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) |
| `gyorKJJsatg` | 13 | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) | 2 (15.4%) | 2 (15.4%) | 0 (0.0%) | 0 (0.0%) |
| `h1LWWd5aQyQ` | 8 | 0 (0.0%) | 2 (25.0%) | 2 (25.0%) | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) | 2 (25.0%) | 2 (25.0%) | 3 (37.5%) | 3 (37.5%) |
| `m_CFCyc2Shs` | 168 | 8 (4.8%) | 14 (8.3%) | 6 (3.6%) | 5 (3.0%) | 0 (0.0%) | 2 (1.2%) | 0 (0.0%) | 6 (3.6%) | 0 (0.0%) | 3 (1.8%) | 5 (3.0%) | 5 (3.0%) | 7 (4.2%) |
| `myP8UjAM1pk` | 188 | 26 (13.8%) | 65 (34.6%) | 43 (22.9%) | 19 (10.1%) | 4 (2.1%) | 6 (3.2%) | 0 (0.0%) | 21 (11.2%) | 4 (2.1%) | 25 (13.3%) | 25 (13.3%) | 29 (15.4%) | 29 (15.4%) |
| `n1E9IZfvGMA` | 185 | 31 (16.8%) | 62 (33.5%) | 38 (20.5%) | 22 (11.9%) | 6 (3.2%) | 7 (3.8%) | 1 (0.5%) | 25 (13.5%) | 7 (3.8%) | 11 (5.9%) | 11 (5.9%) | 13 (7.0%) | 11 (5.9%) |
| `NgoZ5A17HTY` | 31 | 1 (3.2%) | 1 (3.2%) | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) | 1 (3.2%) | 1 (3.2%) |
| `RgXOg5SzkWM` | 28 | 0 (0.0%) | 1 (3.6%) | 1 (3.6%) | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) |
| `rYXeQbTuVl0` | 59 | 7 (11.9%) | 10 (16.9%) | 4 (6.8%) | 4 (6.8%) | 2 (3.4%) | 3 (5.1%) | 0 (0.0%) | 6 (10.2%) | 2 (3.4%) | 1 (1.7%) | 1 (1.7%) | 1 (1.7%) | 1 (1.7%) |
| `sof3vW4mHTs` | 92 | 11 (12.0%) | 20 (21.7%) | 9 (9.8%) | 11 (12.0%) | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) | 11 (12.0%) | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) | 0 (0.0%) |
| `TcfhrThp1OU` | 226 | 17 (7.5%) | 78 (34.5%) | 67 (29.6%) | 5 (2.2%) | 3 (1.3%) | 1 (0.4%) | 0 (0.0%) | 5 (2.2%) | 3 (1.3%) | 18 (8.0%) | 18 (8.0%) | 23 (10.2%) | 23 (10.2%) |
| `Wo95ob_s_NI` | 127 | 4 (3.1%) | 22 (17.3%) | 18 (14.2%) | 5 (3.9%) | 3 (2.4%) | 1 (0.8%) | 0 (0.0%) | 6 (4.7%) | 3 (2.4%) | 6 (4.7%) | 6 (4.7%) | 9 (7.1%) | 9 (7.1%) |
| `XCLODgdCmKA` | 115 | 15 (13.0%) | 32 (27.8%) | 18 (15.7%) | 9 (7.8%) | 1 (0.9%) | 4 (3.5%) | 0 (0.0%) | 11 (9.6%) | 1 (0.9%) | 2 (1.7%) | 2 (1.7%) | 3 (2.6%) | 3 (2.6%) |
| `yh1g7fARGjc` | 23 | 2 (8.7%) | 3 (13.0%) | 2 (8.7%) | 2 (8.7%) | 1 (4.3%) | 0 (0.0%) | 0 (0.0%) | 2 (8.7%) | 1 (4.3%) | 0 (0.0%) | 0 (0.0%) | 1 (4.3%) | 1 (4.3%) |
| **total, 35 videos** | 4676 | 431 (9.2%) | 1077 (23.0%) | 728 (15.6%) | 294 (6.3%) | 80 (1.7%) | 117 (2.5%) | 34 (0.7%) | 381 (8.1%) | 114 (2.4%) | 276 (5.9%) | 288 (6.2%) | 399 (8.5%) | 399 (8.5%) |
| `P03bQlczlK0` (apart) | 32 | 6 (18.8%) | 11 (34.4%) | 6 (18.8%) | 6 (18.8%) | 3 (9.4%) | 2 (6.2%) | 0 (0.0%) | 6 (18.8%) | 3 (9.4%) | 0 (0.0%) | 0 (0.0%) | 1 (3.1%) | 0 (0.0%) |

## Translate seam

### Chunked-translate threshold — `chunk-threshold-on-chars` (OVD-15)

Route B decides two things by the size of a transcript — how a video is cut into chunks, and
whether it is tried with one agent at all — and both are keyed on the volume of SOURCE TEXT in
characters: the sum of `len(text)` over `sentences.json`, which
`scripts/build_translation.py --volume` prints. Until the owner's decisions of 2026-12-08 both
were in SENTENCES (400 per chunk, ~2000 for the line), a grain that cannot see what binds the
agent, the volume it has to write back: a transcript of long sentences hits the wall sooner than
one of clipped speech at the same count.

**The rule, owner decisions 2026-12-08.**

- One agent per video stays the default. Cutting every video in advance was declined: 3427
  agents over the 933 transcripts on disk instead of close to one per video, for a speed gain
  nobody has measured.
- A video goes to the chunked path on the FIRST of these, with no second wave by one agent: an
  `INCOMPLETE`; an agent that ended with
  `API Error: Claude's response exceeded the 64000 output token maximum` and left no draft.
- At 190 000 characters or more the per-video attempt is skipped.
- A chunk takes as many whole sentences as fit 10 000 characters (`--chunk-chars`,
  `plan_by_chars`); a sentence longer than the budget is a chunk by itself. `--join` refuses a
  folder that also holds chunk files or markers of another cut.

**Measured 2026-12-08 over the 933 `sentences.json` in `work/`:** the median video runs 93
characters per sentence and 1014 characters per minute of video. The four videos that died on
the output limit (2026-09-14, below) hold 23 039 to 32 732 characters, 20-28 minutes each. Size
does not order that failure in sentences or in characters: 23 039 died, 38 071 (`vcgr6oXBihs`)
passed, 239 013 (`cc5l66FwpQ4`) passed, and 101 videos of the corpus sit in the 20 000-35 000
band. 10 000 is the only chunk size with a recorded full success: the chunks of 100 sentences
those four were re-cut into, 8 000 to 11 000 characters each, 12 of 12 on one batch.

**Counted again 2026-12-09 with the shipped measure**, over the same folder: 1000
`sentences.json`, 933 of them with speech; the 101 in the band reproduce, and so do the per-video
figures (92.9 characters per sentence, 1015 per minute to the last sentence's end). The grain of
the 93 matters: it is the median over VIDEOS of a video's mean, and the median over all sentences
pooled is 74. 21 transcripts are at or above 190 000. The default cut makes 3440 chunks of the
933, none over the budget, and no single sentence in the corpus is longer than 10 000. The 3427
of the rule above is the same corpus counted as volume / 10 000 rounded up per video (it
reproduces); the cut makes 13 more because a chunk holds whole sentences and closes short of
the budget.

The only count of OUTCOMES by size is the one the old ~2000 sentences came from (2026-08-05,
227 drafts, before the dual-form markup of DECISIONS 2026-08-11 grew the output): one partial in
the corpus (`477qF6QNSvc`, 1550/2514), zero partial at or below 2004, two
failures among the four videos above it. What must NOT be carried over is the 2-in-4 rate — it
is a FLOOR, because a video that failed once and passed on a retry leaves a complete draft
behind and reads as a clean success; recovering the real rate needs a record the pipeline does
not keep (the draft is overwritten).

**And the line is not a failure threshold** — the outcomes interleave in both grains (2259
sentences / 214 207 characters failed, 2379 / 239 013 passed, 2514 / 267 032 failed, 2829 /
199 312 passed; characters counted 2026-12-09) and the largest transcript of the 2026-08-05
corpus by sentences is a single-agent success. It is a "stop paying for the attempt" line
resting on the clean lower half. Anything quoting it as "videos over the line fail" is wrong.

**The stall signature, 2026-08-04** (5-video WL batch): `7xTGNNLPyMI` (2258 sentences) stopped at
1200 records and `477qF6QNSvc` (2514) at 1550 in BOTH waves; in wave 2 each wrote its
`translate.started` marker and produced zero new records — the drafts were byte-for-byte the
wave-1 partials. Both stalls near a round number, second attempt did no work: reads as a
turn/tool-use budget rather than a context overflow, unconfirmed. Same run: `kfM-yu0iQBk`
returned `OK` with a draft one id short (2828 of 2829) — an agent's status line is uncorrelated
with completeness; `build_translation.py`'s hard exit is the guardrail and must not be relaxed.

**A second failure signature, far below any threshold, 2026-09-14:** 4 of 38 videos failed with
`API Error: Claude's response exceeded the 64000 output token maximum` and wrote NO draft —
`Fp-4GmRpnDI` (375 sentences), `WFzoiq84AdY` (299), `lMjnjDiN3vE` (298), `ERg0j1fSyJE` (212). All
under the cut of that day, 400 sentences per chunk, so `--plan` gave one chunk covering the whole
video and fixed nothing. Not monotonic: `vcgr6oXBihs` (322) passed as a single agent. Likely
carriers: verbose `src` anomaly notes on garbled ASR — output volume, not sentence count. Fixed
ad hoc by re-cutting those four at 100 sentences per chunk (12 chunks, all succeeded). The choice
this left open — a smaller default cut, or the chunked path as the retry of a hard-errored
single-agent attempt — was closed on 2026-12-08 by taking both (the rule above).

### Translation-layer audit, 2026-07-28 — `translation-audit-remainders` (OVD-29, OVD-30, OVD-31)

Shared context for three cards born from the 2026-07-28 translation-layer audit
(9 `translation.json`, ~2090 segments). Semantic translation quality and ASR-repair metadata
came back clean; every finding is in the TTS normalization layer or cross-segment consistency.

**Provenance caveat: the audit read files named `translation__N_.json` and no video ids, so not
one of its counts is traceable to a workdir — get the id mapping before quoting any number from
it.** A `translation.json` is engine-neutral EXCEPT where a figure is measured against the slot
(there the F5-era corpus boundary applies — `overdub/CLAUDE.md`).

**Approach notes.**

- **URL / domain branch in the normalizer.** The audit found `claude.ai` → "клод.ей": the dot
  SURVIVED, so Silero read it as a sentence end (spurious pause + falling contour mid-phrase),
  and `.ai` voiced as "ей" instead of "эй-ай"; likewise `anthropic.com` → "антропик.ком" and
  `importai.substack.com`. `pronounce.speak_dots` owns the shape since OVD-29 ("клод точка
  эй-ай"); the protocol, path and query of a URL have no rule of their own. The ear-audible
  half was the dot, not the TLD.
- **Terminology drifts INSIDE one file, not only across a series.** One file renders
  "alignment" three ways — 93× left in Latin, 23× "согласова-", 9× "выравнива-", sometimes in
  adjacent segments — and produced "фейковать выравнивание". Different grain from the per-SERIES
  glossary (OVD-27): the fix is a file-scoped glossary carried across segments instead of
  re-derived per sentence, i.e. a route-B prompt/`build_translation` change, not a `terms.tsv`.
- **`english_echo` marks deliberately preserved terms as `failed`** — 7 segments, all on
  "alignment faking", translations correct. Not a new class: the comment above
  `translate._latin_prose_chars` records that 13 of 28 fires on the 2026-07-25 batch were the
  technical-token shape and the remaining 15 were set phrases the translator kept on purpose
  (`runreport`'s `_ADVISORY_TRANSLATE` comment scores all 28 as correct Sonnet behaviour). But
  the STATUS written into `translation.json` is still `failed`, which is what the audit read —
  decide whether the term-preservation exemption belongs in `_is_bad` beside the three that are
  there, or whether the status is simply the wrong field for an advisory.

The audit's four
OTHER findings were routed into existing items at the time and are deliberately not duplicated
here: anglicisms → `cmudict-transliteration`; ch/s over the slot → `slot-fit`;
the inert `src` detector → a task cut on 2026-11-24 (its seeds fed `--repair-asr`, which
refuses on Parakeet); numeral case → the accepted PoC loss in
`normalize.py`'s module docstring, whose proposed LLM fix is rejected by DECISIONS 2026-07-17
F1/F2 (an LLM-spelled `text_tts` diverges from the Python normalizer verify applies and silently
depresses similarity on correct numeric dubs — case-aware numerals are a `num2words` +
syntactic-context pass inside `normalize.py`, never an LLM field).

**`english_echo` on the 2026-10-30 queue** (routed from INBOX 2026-11-24): 22 lines, and 6 of 6
sampled were correctly marked Latin (`hello world`, `Homo sapiens`, `git clone`, `y = x²`, a
Dante quote), with 9797 `[[written|spoken]]` spans and 0 records of Latin outside a span across
all 19 drafts. All 22 are voiced from a Cyrillic `text_tts`, yet ship as `status:"failed"` and
count in `translate.n_failed` — not in `flags_actionable`, `runreport._ADVISORY_TRANSLATE`
subtracts them. The 12 `runaway` flags of the same queue are voiced too; 3 sampled were one-word
"So" units at ×4.2-4.3.

#### Term drift per file and per channel — OVD-27 `translation-audit-remainders`, `series-glossary`

**2026-12-13, `scripts/term_drift.py --root work`** over the 934 `work/*/translation.json` on
disk. 55 are counted: 36 chunked (a `translate/<from>-<to>.json` exists) and 19 one-agent (a
`translate.done` exists); the other 879 carry neither, are the local route with no draft, and are
left out. 51 of the 55 have a `source.info.json`, giving 20 channels (8 among the chunked, 12
among the one-agent); 7 channels have two files or more, Freya Holmér (15) and Lex Fridman (11)
the largest. The other 4 count at the file grain only. The series is the channel because no
`source.info.json` records a playlist.

The terms: «alignment», the one term the audit above names, plus the 20 most frequent technical
nouns of `--candidates` (word forms of 6+ letters in 3+ of the 55 videos). The list and the
variants of each term are in `scripts/term_drift_map.json`. A variant counts only in the `text_ru`
of a sentence whose `src_en` holds the term, at most once per occurrence of the term there, and
Latin left in `text_ru` is a variant of its own.
A file drifts on a term when the term occurs 3+ times and gives 2+ variants. Drift is found when
some term drifts in 20%+ of the files (channels) where it occurs 3+ times.

Share of files that drift, both classes together (drifting / eligible), with an example:

| term | files | example (`vid` #id per variant) |
|---|---|---|
| learning | 24/25 96.0% | `477qF6QNSvc`: «уч-» #70 (verb «is learning»), «обуч-» #68 |
| vertex | 8/10 80.0% | `5epxvUlBRgs`: Latin #751 (code name `get vertex arc`), «вершин-» #41 |
| software | 18/24 75.0% | `vagyIcmIGOQ`: «софт» 43 #123, «программ-» 19 #117 |
| selection | 5/8 62.5% | `4G8Ov9ZN6Rs`: «выдел-» 31 #113, «выбор» 4 #3510 |
| memory | 11/20 55.0% | `8Aoq6mJeAXI`: «памят-» 20 #99, «воспоминани-» 11 #0 |
| prompt | 11/21 52.4% | `7xTGNNLPyMI`: «промпт-» 46 #550, «запрос-» 7 #619 |
| shader | 5/12 41.7% | `bIEivGo2Ybw`: Latin 9 #61, «шейдер-» 9 #79 |
| training | 7/18 38.9% | `GDN3mPqJdvo`: «обуч-» 28 #343, «трениров-» 1 #345 |
| distance | 6/18 33.3% | `5epxvUlBRgs`: «расстояни-» 9 #184, «дистанци-» 10 #449 |
| compute | 6/22 27.3% | `4G8Ov9ZN6Rs`: «вычисл-» 18 #393, Latin 3 #176 |
| agent | 4/17 23.5% | `8Aoq6mJeAXI`: «агент-» 20 #1, Latin 15 #2 |
| alignment | 1/5 20.0% | `SyHM5hNPAEo`: Latin #1 (Alignment Research Center), «согласова-» 9 #4 |
| programming | 4/23 17.4% | `g12XptqbrVU`: «программирова-» 20 #319, «кодинг» 1 #319 |
| vector | 3/18 16.7% | `EGiY_Q5mu64`: «вектор-» 14 #410, Latin 2 #1400 |
| matrix | 2/16 12.5% | `dORGO8kTc4U`: «матриц-» 152 #138, Latin 15 #1105 |
| computer | 2/28 7.1% | `BwAV0L9wuUQ`: «компьютер-» 6 #236, Latin 1 #912 |
| function | 2/29 6.9% | `krXjSmyLUC0`: «функци-» 21 #193, Latin 2 #2375 |
| token, context, surface, internet | 0/11, 0/24, 0/15, 0/20 | — |

By class: chunked and one-agent agree on the verdict. The one-agent files are fewer, and most
terms have 0-3 eligible files there; its drifting terms are alignment 1/2, distance 1/3, learning
1/1, memory 1/2 and agent 2/6, and software is 0/3 against 18/21 among the chunked. Terms at 20%+,
both classes: 12 of 21 at the file grain, 17 at the channel grain (the files of a channel
pooled), 18 over the 7 channels with 2+ files.

**Verdict, by the 20% rule: a per-file glossary is NEEDED; a per-series (per-channel) glossary is
NEEDED.** The same for each class taken alone. The rule counts one stray rendering as drift, so
the script also prints `minor` as a reading aid: only drift whose variants other than the most
frequent one take 10%+ of the matches. The verdict holds under it too: software 17/24, selection
5/8, memory 10/20, prompt 7/21, vertex 4/10. What the drift is made of, by the examples: a second
Russian word for the same thing (софт / программное обеспечение, промпт / запрос, расстояние /
дистанция), Latin left for a UI or code name and for a proper name, and senses the English word
merges (learning as a verb, memory against memories, selection as the UI selection against a
choice). The last kind is not drift a glossary fixes, and learning is all of it.

**The per-channel verdict follows from the per-file one and says little about a series.** A pooled
channel drifts as soon as one of its files does. The drift that lies between the files of a channel
alone (`ch2+ between`: the channel drifts, none of its files does) reaches 20% on 3 of 21 terms,
each on one channel and on a handful of words: alignment on Freya Holmér (6 occurrences over 4
files, «railway alignment» among them), surface on Freya Holmér (1 Latin against 262
«поверхност-»), prompt on Claude (3 «промпт-» against 1 «запрос-»). The one clean split between
the files of a series is «alignment» on Dwarkesh Patel: `f-D4266zN_U` says «выравнива-» 7 times,
`SyHM5hNPAEo` «согласова-» 9 times; the column misses it because `SyHM5hNPAEo` also keeps one
Latin «Alignment» for a proper name. Lex Fridman's three eligible files (`_1f-o0nqpEI`,
`dNrTrx42DGQ`, `ugvHCXCOmm4`) all say «выравнива-». «alignment» alone does not reproduce the
audit: it reaches 3 occurrences in 5 of the 55 files, the largest has 10 (the audit's file had
125), and no file mixes two Russian renderings of it.

### The length_short share at the build — `translation-completeness-tail` (OVD-40)

**The share per video, 2026-12-13.** Every `work/*/translation.json` holding a non-empty list
(892 videos, 313 201 sentences) put through `completeness.check()` on `text_ru` at
`completeness_len_ratio_min` 0.45 — the input `build_translation.py` now counts. 836 lines are
`length_short`, on 117 videos. The 936 videos of the grooming count came from `report.json`; the
line and video counts agree.

| share of the video's lines | videos |
|---|---|
| 0 | 775 |
| above 0, under 1% | 102 |
| 1% to under 2% | 9 |
| 2% to under 3% | 2 |
| 3% to under 5% | 2 |
| 5% to under 15% (`[warn]`) | 0 |
| 15% and more (refusal) | 2 |

The two refused are the drafts that carried another video's lines on 2026-10-28: `Wo95ob_s_NI`
175/770 (22.7%) and `rYXeQbTuVl0` 141/749 (18.8%). The highest clean ones: `Zdhh63ycoNw` 1/24
(4.2%), `cc5l66FwpQ4` 86/2379 (3.6%), `UiTq9Z0Q8ww` 4/157 (2.5%), `n1E9IZfvGMA` 37/1482 (2.5%).
On a video of 20 lines or fewer one short line is 5% and warns, and on one of 6 lines or fewer it
refuses; `Zdhh63ycoNw` is the only video under 40 lines with any.

A scratch copy of `Wo95ob_s_NI`'s `sentences.json` and draft, built with a fresh `translate.done`:
refused at 22.7% (175/770), nothing written.

**The cross-folder check, 2026-12-13**, over the 1018 folders of `work/`: lines of 30+ characters
of a video's `translation.json`, found in another folder's `translation.json` or
`translation.draft.json`, warned from 10% of the video's lines. Seven videos would be warned:

| video | lines | shared with |
|---|---|---|
| `Wo95ob_s_NI` | 770 | `rYXeQbTuVl0` 320, `XCLODgdCmKA` 182, `aR20FWCCjAs` 176, `bc6uFV9CJGg` 155 |
| `rYXeQbTuVl0` | 749 | `XCLODgdCmKA` 365, `Wo95ob_s_NI` 321, `bc6uFV9CJGg` 122 |
| `XCLODgdCmKA` | 1204 | `rYXeQbTuVl0` 365, `Wo95ob_s_NI` 183 |
| `bc6uFV9CJGg` | 834 | `Wo95ob_s_NI` 156, `rYXeQbTuVl0` 123 |
| `aR20FWCCjAs` | 1047 | `Wo95ob_s_NI` 176 |
| `0pe4xJbouhE` | 28 | `P03bQlczlK0` 5 |
| `xatyxfEevZA` | 13 | `qrhPJNbRT-Q` 2 |

The grooming count for `XCLODgdCmKA` was 405 and 206 lines; this rule finds 365 and 183, and the
same comparison with no length floor finds 408 and 205 — the 30-character floor is the difference.
None of the five large pairs shares its ENGLISH (0 to 10 lines of 30+ characters), only its
Russian: `Wo95ob_s_NI` shares 182 + 176 + 155 lines with `XCLODgdCmKA`, `aR20FWCCjAs` and
`bc6uFV9CJGg` (a line held by two of them counted twice), against the 175 lines `length_short`
sees. Which side of the `aR20FWCCjAs` and `bc6uFV9CJGg` pairs copied is not settled here (OVD-89);
both stand under 1.2% `length_short`.

**Cost**, with the files in the OS cache: 3.0-3.6 s per build over those 1018 folders, against
4.0 s before the loop stopped resolving markup on lines without `[[`. The one cold read, 11.4 s,
was on that earlier loop; the shipped one has no cold figure. The drain pays it once per video it
builds.

### Lines from another video's draft — `cross-video-contamination` (OVD-89)

**The mechanism, established 2026-12-13** from the session transcripts of the 2026-10-28 wave
(`wf_55037280-2a7`, 20 per-video translators; times UTC, an hour behind the card's local times).
The prompt of the day asked a translator to split a write above ~400 sentences into batches of
~200 and did not say where the batches go. All 20 put them into the session's scratchpad
(`%TEMP%\claude\<project>\<session>\scratchpad`), which every sub-agent of a session shares, and 18
of them under a name another agent of the wave also wrote (`p1.json`…, `b1.json`…). A `Write` over
a file another agent had written went through ("has been updated successfully"). Then each merged
`p1..pN` into its draft:

- `Wo95ob_s_NI` wrote `p1` at 20:46:54; `XCLODgdCmKA` wrote its `p1` at 20:49:07; `Wo95ob_s_NI`
  merged at 20:50:51, and its ids 0-199 are `XCLODgdCmKA`'s.
- `rYXeQbTuVl0` wrote `p1` and `p2` at 20:47:16 and 20:48:21; `XCLODgdCmKA` wrote its own at
  20:49:07 and 20:50:56; `rYXeQbTuVl0` merged at 20:51:24, and its ids 0-399 are `XCLODgdCmKA`'s.
  Its edit of its own `p3` at 20:50:02 had failed with "File has been modified since read", and it
  merged anyway.
- Both merges passed the agents' own check (count, contiguity, `src` on every record): a foreign
  batch carries the right ids. The build then took them for the same reason.
- `XCLODgdCmKA`'s merge check at 20:59:37 found 1225 records with gaps; it moved its parts into a
  private subfolder and wrote the overwritten ones again, so its own draft is clean. The folder
  listing it took at 20:59:57 shows at least six such private folders of other agents.

Ruled out: carryover between chunks (neither victim has `translate/`), two agents on one id (the
three ids are distinct), and a race in the build or the drain (the foreign lines are already in
the agent's own draft, which the build only reads).

**What reached the two drafts**, 2026-12-13: each draft's Russian against every wave video's
English (length correlation per 15-line block) and against the other drafts (same id, equal line).

| video | lines | not its own | where they came from |
|---|---|---|---|
| `Wo95ob_s_NI` | 770 | ids 0-604 (605) | 0-199 `XCLODgdCmKA`, 200-399 `aR20FWCCjAs`, 400-459 `bc6uFV9CJGg`, 460-504 equal only to `rYXeQbTuVl0`'s, 505-604 equal to no draft on disk |
| `rYXeQbTuVl0` | 749 | ids 0-559 (560) | 0-399 `XCLODgdCmKA`, 400-459 `bc6uFV9CJGg`, 460-504 as above, 505-559 equal to no draft on disk |

Whose lines 460-604 are is not established: no draft on disk holds them, and the two victims part
at id 505 although both merged a `p3` whose last writer was `bc6uFV9CJGg`. This settles the question the OVD-40 entry leaves open: `aR20FWCCjAs` and
`bc6uFV9CJGg` are sources, not copies. The grooming counts (206, 405) were the `XCLODgdCmKA` lines
alone, and `length_short` sees 175 and 141 of the foreign lines.

**How often**, 2026-12-13, over every translate wave in this project's transcripts (73 waves,
2026-07-28 to 2026-12-07): 134 translators wrote into the shared scratchpad, and 12 waves had a
file name there written by two or more of their agents — all 12 between 2026-10-22 and 2026-10-31,
none earlier. The transcripts do not show why agents began to use the scratchpad then. On disk the
damage is the two drafts above: of 733 `translation.json` with 50 lines or more (5835 full 50-line
blocks), three have a block whose `text_ru` lengths correlate with their `src_en` lengths under 0.5
— these two (12 and 11 blocks) and `cc5l66FwpQ4` (6 blocks, ids 350-699), which is no other
video's text but its own one id late: the Russian at id N translates id N+1 (draft of 2026-08-04).

**The guard.** The cause was the prompt, so the prompts now send every batch into the agent's own
draft or chunk file and forbid the scratchpad. That still rests on the agent, so the build checks
the result: every record carries `en`, the first three words of the English it translates. A line
matches when all three of its echo's words (fewer only when the echo or the English is shorter)
are found in order within as many first words of its English as the echo has plus three, spoken
shortenings spelled out on both sides; an echo of more words must also have 60% of them, rounded
up, found so (since 2026-12-16, below). Every mismatch is warned; the build refuses when 7 fall within 10 lines in a row (a
video under 10 lines is held to the same share), or when they are 20% of the video, never on fewer
than 3 lines, and the refusal names every mismatched id. The echo travels with the line it was written beside, so a batch
filed under the wrong video brings the wrong video's words, and a shift like `cc5l66FwpQ4`'s moves
every line after it. Three words rather than the sentence: the whole English would double what an
agent writes, and the chunk budget was set by the 64000-token output limit.

The rule against the corpus, 2026-12-13. None of the 1159 draft and chunk files in `work/` carries
`en`, so the echoes were built from the 942 real `sentences.json` (347 545 lines), each kind applied
to EVERY line of every video. The honest kinds are a model of what a translator may do to an echo,
not observed behaviour. "Before" is the rule the guard first shipped with: the echo's words a
prefix of the English, at least two of them, refused from 3 mismatched lines that are also 1% of
the video.

| echo | lines that miss | largest share in one video | videos refused | before |
|---|---|---|---|---|
| the first three words as they stand | 0 | 0% | 0 | 0 |
| fillers dropped from the start ("Um, so", "Yeah,") | 648 | 3.1% | 0 | 846 |
| shortenings spelled out ("I am going to" for "I'm gonna") | 0 | 0% | 0 | 835 |
| both | 1 055 | 3.1% | 0 | 877 |
| both, and 3% of the lines another line's echo | — | 17.4% | 0 | — |

The worst ten lines in a row of an honest video hold 3 mismatches ("both") and 4 ("both" with 3%
noise), against the 7 that refuse. A line of fillers alone is echoed as it stands, and a line
that drops four fillers ("And um and and that's hard") misses.

What it catches, on the 187 videos of 400+ lines, faithful echoes put in the wrong place:

| foreign lines | refused | a shift of the same length, refused |
|---|---|---|
| a block of 50 | 187 | 187 |
| a block of 20 | 187 | 187 |
| a block of 10 | 187 | 186 |
| a block of 7 | 187 | 161 |
| a block of 5 | 0 | 0 |
| one line in 2, all through the video | 187 | — |
| one line in 3 | 187 | — |
| one line in 5 | 100 | — |

A foreign block under 7 lines, and foreign lines under 20% of the video, are warned with their ids
and not refused. Line by line, over all 346 603 lines with a word: the next line's echo passes as
this line's on 2.16% of them and a random line of another video's on 0.15%; the rule before this
one, two echo words in order among the first six, passed 8.44% and 1.91%. `XCLODgdCmKA`'s echoes
put under `Wo95ob_s_NI` ids 0-199 miss on 200 of 200 lines, under `rYXeQbTuVl0` ids 0-399 on 398
of 400. Before the "before" rule, an exact three-word match with the same bar refused 9 videos on
the faithful copier alone: a bare symbol among the three words ("With 10 %") leaves fewer than
three words to compare.

**A long echo, 2026-12-16.** The window the echo is looked for in grows with the echo, and three
words in order were the bar for an echo of any length, so a translator who echoed a whole sentence
of another video passed on its common words ("i", "the", "that"): over all 349 320 lines with a
word, another video's whole line passed as this line's echo on 12.95% of them. The bar now grows
too: an echo must also have 60% of its words, rounded up, found in order in the window. Up to five
words that is three at most, so only an echo longer than its whole English is held to more than
before. Over the 945 `sentences.json` of `work/` that day (350 265 lines), the rule at `5b60015`
against this one:

| echo | at `5b60015` | now |
|---|---|---|
| another video's whole line passes, line by line | 12.95% | 0.01% |
| another video's three words pass | 0.12% | 0.11% |
| the next line's three words pass | 2.17% | 2.12% |
| a foreign 10-line block of whole lines, refused (videos of 400+ lines) | 175/188 | 188/188 |
| a foreign 50-line block of whole lines, refused | 187/188 | 188/188 |
| honest three words as they stand / fillers dropped / spelled out / both: lines that miss | 0 / 649 / 0 / 775 | 0 / 649 / 0 / 775 |
| honest whole sentence, fillers dropped and shortenings spelled out: lines that miss | 54 | 58 |
| honest whole sentence, every filler dropped: lines that miss | 93 | 112 |
| videos refused on an honest echo of any kind, 3% noise included | 0 | 0 |

The three-word rows can move in two ways: the English is shorter than the echo, or the shortenings
spelled out make the three words six ("We're gonna wanna"); which of them moved these lines was
not counted. The honest kinds
here are built differently from the table above (fillers dropped before the shortenings are
spelled out), so their counts of missed lines are not comparable with it.

### `effort: 'low'` for the route-B translator — `translator-effort-low` (OVD-20)

**The option exists.** The Workflow tool's script reference (the `agent()` signature in the
`workflow-authoring` skill, read 2026-12-16) lists `effort` among `agent()`'s options, taking
`'low' | 'medium' | 'high' | 'xhigh' | 'max'`, and says that leaving it out inherits the session's
effort. That is the documentation, not a trial call: a sub-agent has no Workflow tool, so the
arms below could not run through `translate-batch.js` itself.

**How the arms ran, 2026-12-16.** Each translator was a sub-agent of the Agent tool with what
`translate-batch.js` passes to `agent()`: type `general-purpose`, model `sonnet` (the transcripts
name `claude-sonnet-5-5`), and the prompt `translatorPrompt(id)` rendered from the script
verbatim, its work dir pointed at a copy in `work-exp/effort-ab/<arm>/<id>/` holding
`sentences.json` and `diar.json`. The agent read the prompt from a file, so every arm carries one
extra `Read`, and it ended on a hand-back tool call, so its last turn has a tool call where a
workflow agent's has none. The base arm set `effort: 'medium'` explicitly: that was the session's
effort that day, which a workflow agent would have inherited. Arms ran one after another in the
order base, low, base2 (a repeat of base), the three videos of an arm in parallel. The originals
in `work/<id>` were never written: the hashes and mtimes of their 44 small files matched before
and after, and nothing under them changed. Turns and tokens come from the sub-agents' jsonl
transcripts (a turn is one assistant message, by message id); wall runs from `translate.started`
to the draft's mtime; the build is `scripts/build_translation.py` on the copy; `_is_bad` is its
`flagged` count; an anomaly is a record whose `src` is not `ok`; the length ratio is the
characters of `text_ru`, `[[w|s]]` taken on its written side, over the characters of the English.

| arm | video | sentences | turns | tokens | cache-read | cache-write | output | cache share | wall s | build | `_is_bad` | anomalies | length ratio, median |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| base | `4pG3SJQPAwk` | 122 | 8 | 994 762 | 845 736 | 136 721 | 12 289 | 0.861 | 70 | ok | 0 | 13 | 0.904 |
| base | `N6FkmdL0Lg0` | 140 | 8 | 1 040 813 | 876 494 | 145 903 | 18 400 | 0.857 | 98 | ok | 0 | 12 | 0.808 |
| base | `UU9jbImVsNY` | 210 | 10 | 1 365 872 | 1 195 506 | 151 244 | 19 102 | 0.888 | 108 | ok | 0 | 24 | 0.963 |
| low | `4pG3SJQPAwk` | 122 | 8 | 992 012 | 880 608 | 99 611 | 11 777 | 0.898 | 65 | ok | 0 | 12 | 0.869 |
| low | `N6FkmdL0Lg0` | 140 | 8 | 1 009 407 | 894 119 | 103 148 | 12 124 | 0.897 | 69 | ok | 0 | 13 | 0.861 |
| low | `UU9jbImVsNY` | 210 | 8 | 1 060 806 | 928 981 | 113 705 | 18 104 | 0.891 | 115 | ok | 0 | 23 | 0.952 |
| base2 | `4pG3SJQPAwk` | 122 | 8 | 1 029 543 | 903 184 | 107 116 | 19 227 | 0.894 | 104 | ok | 0 | 12 | 0.887 |
| base2 | `N6FkmdL0Lg0` | 140 | 8 | 1 008 607 | 893 754 | 102 893 | 11 944 | 0.897 | 66 | ok | 0 | 12 | 0.856 |
| base2 | `UU9jbImVsNY` | 210 | 9 | 1 228 517 | 1 090 851 | 116 619 | 21 029 | 0.903 | 130 | ok | 0 | 28 | 0.952 |

Over the three videos, base / low / base2: turns 26 / 24 / 25, tokens 3.40M / 3.06M / 3.27M,
output 49.8k / 42.0k / 52.2k, wall 276 / 249 / 300 s.

- Low saved 2 turns against base, and base differed from its repeat by 1. All of the saving is
  `UU9jbImVsNY` (10 → 8, the repeat 9): on three videos that is one video's difference, the same
  size as the noise measured beside it.
- The effort reached the agents: every assistant record of a transcript carries `effort` and
  `perTurnEffort`, `"medium"` in the base arms and `"low"` in the low one.
- A turn counted by message id holds its thinking, its text and its tool calls together, and every
  one of the 75 such turns called a tool. The transcript writes a message as one record per
  content block, and counted by record a thinking block is a tool-less turn of its own; which unit
  the 2026-08-20 median of 11 used is not established. By record, base / low / base2:

  | arm | records | tool-less records | thinking, s |
  |---|---|---|---|
  | base | 12 / 12 / 15 | 2 / 2 / 3 | 7.8 / 52.5 / 12.1 |
  | low | 12 / 13 / 13 | 2 / 2 / 3 | 4.1 / 8.9 / 7.6 |
  | base2 | 12 / 12 / 14 | 2 / 2 / 2 | 54.2 / 7.7 / 31.6 |

  Videos in the table's order; thinking is the sum of the records' `thinkingDurationMs`. Low cut
  the thinking time (20.6 s against 72.4 s and 93.5 s) and not the tool-less records (7 against
  7 and 6). Either way the ~5 tool-less turns of 2026-08-20 were 2-3 here, with a hand-back call
  in place of the final status text a workflow agent writes.
- Tokens: low was 10% under base and 6% under the repeat, which was itself 4% under base. Output,
  where the reasoning lands, was 16% under base and 20% under the repeat, at 1.5% of all tokens.
- The cache share is confounded by the arm order, not by `effort`: the base arm ran first and
  wrote 137k-151k cache tokens per agent, the two later arms 100k-117k, so base reads lower.
- Three of the nine agents returned an `anom=` count that differed from their own draft (15 for
  13, 15 for 13, 34 for 23); the table counts the drafts. The status line's count is a claim.

## Pronunciation and TTS input

### Dotted tokens, ranges after a unit, decades — `normalize-polish` (OVD-29)

**Corpus diff, 2026-12-08.** `normalize_for_tts` before and after the card over every distinct
`text_ru` of the 928 `work/*/translation.json` (the spoken side of `[[written|spoken]]`; the
corpus mixes eras): 302784 sentences, 2166 changed. Every changed sentence holds one of the three
shapes the card names — 1881 a dotted Latin token, 233 a decade, 50 a range before `%` or a unit,
2 hold two of them — and no output keeps an ASCII letter or digit. Every count below is over
those distinct sentences too. What it showed beside the criteria:

- **The acronym case gate is lifted inside a dotted token**, and that is most of what changes
  beyond the dot itself. Parts it reads as acronyms that were not already upper-case: `io` 270
  (`builder.io`, `itch.io`), `ai` 66, `json` 23, `tv` 8, `ok` 8 (`res.ok`), `id` 7, `url` 1,
  `it` 1. The `it` is the one wrong lift: "build it.io", an ASR split of a domain.
- **A token whose parts are all single letters is left as it was** — 24 occurrences, 10 of them
  `a.m` / `p.m`, the rest initials and abbreviations (`I.O`, `N.L`, `M.E.T`) and two field
  accesses (`p.x`, `p.y`). Their dots still reach the engine.
- **`2000-х` is the third most frequent of 289 `<number>-х` / `-е` occurrences** (24, after `90-х`
  at 64 and `80-х` at 27), which is why it has a stem of its own. The round hundreds (`1800-х`,
  `1700-х`, `1600-е`, `1400-х`, `1900-х`: 8 together) have none and keep the tail, as do the
  ordinals the rule must not touch (`51-е`, `14-е`, `300-е место`). The hyphenless `90х` form
  does not occur in `text_ru` at all. The four-digit decades run from `1830-х` to `2040-х`, all
  inside the 1710-2050 window the rule reads as years; a range of decades (`80-90-х`) and a
  model number with a case ending (`3080-х`), the two shapes that window and the range reading
  exist for, do not occur either. Nor does a number glued to a letter in front of a decade
  ending (`S20-е`, `A50-х`), which the rule leaves to the letter-digit split as a model name:
  0 sentences.
- **A dash set off by spaces in front of a percentage is punctuation, 2 of 2**: "у Pixel 11 —
  34%" and "У 11 799 — 2%". Read as a range of percents both come out "от … до …", which is
  why `normalize._range` leaves that one shape alone. Without the percent sign the range rule
  takes a spaced dash as it did before the card: 7 sentences, 2 of them ranges ("в 1980 — 2014
  годах") and 5 not ("Cyberpunk 2077 — 73 кадра в секунду").

### Phoneme transliteration from CMUdict — `cmudict-transliteration` (OVD-12)

**Approach notes.**

- ARPAbet→Cyrillic table: ~39 phonemes against ~55 letter rules — smaller AND more accurate.
- Keep the letter rules as the out-of-dictionary fallback (brands and neologisms: `mcp`,
  `anthropic`, `vercel`, `shadcn`, `tmux` are absent from CMUdict).
- Ear check on the measured offender classes below.

Partly DEFUSED
2026-08-11 by the dual-form markup (DECISIONS 08-11): the translator now supplies the reading,
so the fallback saw 2 tokens on `L0nBN6ME7VQ` instead of 90 — the task is no longer about the
DUB being wrong, it is about how much the translator has to mark, i.e. the seam's cost. Fixing
it makes the markup optional for ordinary words.

The letter rules guess from spelling what the dictionary knows phonetically: `buy → буи` vs
`B AY1`, `fields → фиелдс` vs `F IY1 L D Z`, `update → упдейт` vs `AH0 P D EY1 T`, `execute →
эксекют` vs `EH1 K S AH0 K Y UW2 T`. Coverage over the corpus's invented tokens: 79% of types,
77% of occurrences; the absent tail is brands and neologisms, so the letter rules STAY as the
fallback.

**The 2026-07-28 translation-layer audit measured the same class from the other end and named
its frequency peak: `alignment → алигнмент`, 91 occurrences.** `data/cmudict.dict` has it
(`AH0 L AY1 N M AH0 N T`) and 6 of the audit's other 7 examples — `deceptive`, `language`,
`research`, `reduce`, `hero`, `models` — each giving roughly the pronunciation the audit asked
for; only `OpenAI` sits in the brand tail. So the dictionary route already reaches the top
offender, and the audit's own proposal (a hand-built 50-100 entry transliteration list) is the
same fix at more maintenance for less coverage. This also closes the open-class residue the
~55-rule ceiling made awkward: `execute → эксекют` (18 hits), `adventures → адвентурс`,
`fields → фиелдс`, `open → опен`, `waters → вейтерс`, `buy → буи`. A rule on `ex-`/`ie`/`-ute`
is ambiguous in English ("exit" wants экс, "execute" wants эгз) — hence the dictionary, not
another rule.

**Confirmed from a third angle 2026-08-11.** Four more spelling failures off `L0nBN6ME7VQ`:
`button → буттон`, `changes → чанджс`, `breaking → брикинг`, and `alchemy → алчеми` where the
`ch` is /k/ — the last being the clean argument that no rule over letters can reach this class.
Compounds are the sharper case: `AlchemySerializeField` came out as one glued
«алчемисериалайзфиелд».

**Do not reach for espeak-ng for this** (proposed 2026-08-11, the worse option):
`data/cmudict.dict` is already in-repo and covers the measured class, while espeak would be a
third external binary against the two the stack rule allows, and it answers only the
brand/neologism tail the letter rules already own.

**The shipped table over the whole dictionary, 2026-11-24** (`pronounce._from_phonemes`).
`data/cmudict.dict` holds 126052 first-listing entries. 8 have no vowel phoneme (`hmm`, `shh`,
`mm`, `fs`) and fall through to the letter rules; 1518 carry two or more primary stresses
(`baseball`, `bitcoins`) and 55 polysyllabic ones carry none, so those get no stress mark.
Four outputs depend on a neighbouring PHONEME (AA before R, NG before G/K, Y before a vowel,
«е» turning «э» word-initially and after a vowel) and none on the spelling, so three classes
of reading are decided by the table alone — what an ear check should listen for: AH0 is
always «а» (`model → м+одал`, `token → т+оукан`), AA is «о» outside R and «а» before it
(`father → ф+озер`, `java → дж+ова`, `sorry → с+ари`), ER is «ер» (`workflow → в+еркфлоу`,
`framework → фр+еймверк`). Inflected forms the dictionary lacks stay with the letter rules
while their stems do not (`tokens` is listed, `embeddings`, `refactoring` are not). A token
that is a case-gated acronym in capitals never reaches the dictionary: `ok` is listed as
`OW1 K EY1` → «оукей», a third reading beside `OK` → «окей» and `Ok` → «ок». Neither does
the plural of one (`ids` is listed as «айдиз») nor a token with a capital past its first
letter (`iOS` matches the entry `ios` → «+иоус»; `McDonald`, `eBay`, `iPad` are listed too).

**Shader lectures, 2026-08-09** (routed from INBOX 2026-10-27): 236 (`E4PHFnvMzFc`) and 193
(`mL8U8tIiRRg`) distinct Latin tokens through the fallback, 1266 and 693 invented readings. The
`fallback` bucket letter-maps (`albedo → албедо`, `alpha → алфа`, `analysis → аналисис`,
`aliasing → алиейсинг`, `angle → англ`); the `letters` bucket spells whole WORDS
(`coords → си-оу-оу-ар-ди-эс`). Both buckets also hold correct output (`ambient → амбиент`,
`brdf → би-ар-ди-эф`). The examples are the first dozen per bucket alphabetically — **not an
error rate**. No detector sees the class: `english_echo` proxies "Latin survived", not "the
reading is wrong", and verify is off. The corpus for a real rate is the per-video
`pronounce_audit.json` (`via` and `count` per token — weight by occurrences, not types).

### Stresses of frequent CMUdict words by ear — `stress-audit` (OVD-13)

**The listening list, 2026-12-13** (`scripts/stress_audit.py`): the tokens of every
`work/*/pronounce_audit.json`, their case put back from `translation.json`, resolved by the
current `overdub.pronounce`. 2305 distinct words read through CMUdict with a «+», 14 888
occurrences; the 100 most frequent went into the mp3, each as our reading and then the same
text without «+», where Silero `v5_5_ru` (`eugene`) places the stress itself.

**The owner's verdict, 2026-12-16: 100 heard, 25 named, 25 pinned in `WORDS`.** The other 75
were not marked. The named ones fall into three classes:

- **Ours right, Silero's own stress or vowel wrong — 20:** engine, quantum, survivors,
  selection, manus, position, direction, battle, fusion, gemini, center, vertices, bevel,
  system, subdivisions, native, between, plasma, darkest, collision. These keep CMUdict's
  reading; the pin holds the «+» that carries them.
- **Silero right, ours wrong — 1:** bedrock (б+едрок), pinned unmarked as «бедрок».
- **Both wrong — 4**, given new readings that were not heard afterwards: photon (ф+оутон, an
  extra vowel → ф+отон), studio (ст+удиоу, an extra vowel → ст+удио), fantasy (ф+энтаси, the
  last consonant → ф+энтази), android (+эндройд, no direction given → андр+оид, the Russian
  name). The «оу» of the first two was not named on the other «оу» words of the list (open,
  Opus, local, info, Photoshop), so it is not a class verdict.

So on these 100 the marked CMUdict stress was wrong once, and Silero's own placement was
wrong on at least 20: the «+» the table writes is doing work.

### Input prosody — `input-prosody` (OVD-11)

**Approach notes.**

- Punctuation quality first — `docs/russian-tts-guide.md` attributes ~70% of prosody quality
  to the INPUT and names flat ASR+MT punctuation as the main cause of monotony, exactly our input
  shape. This is not a markup question at all — it is what the translator writes.
- `<p>`/`<s>` (and possibly `<prosody>`): Silero accepts SSML
  (`<speak> <p> <s> <prosody> <break>`) while the adapter sends plain `text=`; `<p>`/`<s>` alone
  give pauses and a contour reset.
- Prove markup does not trip the Latin-deletion contract: `text_tts` is Cyrillic-by-contract
  because Silero DELETES Latin script.
- Strip tags on the verify comparison side exactly as stress marks already are (verify
  compares against `text_tts`).

**`<break>` is NOT part of this task — it was built, measured and REJECTED by ear (DECISIONS
2026-07-25), and it stays in the code at `silero_ssml_breaks = False`.** Recorded here because
the mechanism is still wired and reads as available: it was the right mechanism on the wrong
problem, the holes being made by ASSEMBLY rather than by swallowed pauses. The forensics that
killed it are the comment at that config key (`overdub/config.py`, the ONLY copy); do not
re-derive them here. It comes back onto the list only if units with genuinely long INTERNAL
pauses start appearing — the condition it was the right mechanism for and never met.

**Punctuation rule, before / after — OVD-11 `input-prosody`, measured 2026-12-13.** The rule
(tried as contract rule 10, «Punctuate for the ear»: a question keeps its `?`, a long sentence
is split by commas, a dash for a pause, an ellipsis for a trail-off) on three videos translated after the
2026-10-28 prompt change, each with `?` in the source and under `DEFAULT_CHUNK_CHARS`:
`9ihdqQ2lJB4` (51 sentences, one speaker), `ghg9q7ptPtg` (79, two), `AxMzEQwPP5M` (70, four).
"Before" is the shipped `work/<id>/translation.json` (drafts of 2026-12-07, 2026-12-11 and
2026-11-13); "after" is ONE Sonnet run per video with the rule, in `work-exp/input-prosody/`,
built by `scripts/build_translation.py`. One run per arm, so the translator's run-to-run spread is
not separated from the rule's effect. All three are measured on `text_tts`:
`?` kept — sentences with `?` in `src_en` that keep a `?`; pauses — `, — – … ; :` (and `...` as one
mark) per 100 words; run — the longest stretch of words with none of `. , ! ? : ; … — –`, a hyphen
inside a word not counting. No spaced ` - ` occurs in either arm.

| video | `?` kept | pauses / 100 words | longest run, words | dashes | `text_tts` chars |
|---|---|---|---|---|---|
| `9ihdqQ2lJB4` | 9/9 → 9/9 | 11.4 → 15.4 | 18 → 17 | 0 → 26 | 5385 → 5238 |
| `ghg9q7ptPtg` | 6/6 → 6/6 | 13.3 → 12.8 | 23 → 23 | 11 → 4 | 6832 → 6734 |
| `AxMzEQwPP5M` | 8/8 → 8/8 | 9.7 → 10.5 | 13 → 13 | 6 → 4 | 2784 → 2813 |

- The question half of the rule has nothing to fix on this sample: every source question was
  already a question before it.
- Density rose on one video only, and there the whole gain is 26 new dashes. On the other two it
  moved by under one mark per 100 words in opposite directions, and the longest run did not move
  on any video.
- The ear sample is `work-exp/input-prosody/ab.mp3` (9:17, Silero `eugene`): five windows of
  three consecutive ids per video, each spoken «Было» then «Стало» by `scripts/narrate.py`.
  Windows were picked on `src_en` alone — around the longest sentences, moved to the nearest
  neighbour when it overlapped a chosen one or `narrate.py` refused either arm:
  `9ihdqQ2lJB4` 0-2, 5-7, 13-15, 41-43, 46-48; `ghg9q7ptPtg` 20-22, 24-26, 30-32, 42-44, 71-73;
  `AxMzEQwPP5M` 6-8, 12-14, 43-45, 54-56, 58-60. The two arms differ in punctuation in 10 of the 15
  windows. A first pick around the `?` sentences differed in 8 of 15, one of them only `...`
  against `…`, because no question had lost its `?`. Its text is `ab.narration.txt` beside it.

**Ear verdict, 2026-12-13 (owner, on `ab.mp3`): «не стало»** — "if there is a difference, it is
minimal". The rule was removed from all four places it stood: the route-B contract,
`translate-batch.js`, `translate-chunks.js` and `SYSTEM` in `overdub/stages/translate.py`.

### What `narrate.py` refuses before synthesis — `narrate-refusals` (OVD-51)

**Measured 2026-12-08.** Silero `v5_5_ru`, voice `eugene` (`tts_voice`), through
`SileroEngine.synthesize` → `apply_tts`, every render of a series in one process. No video ids:
the inputs are synthetic sentences.

**Length.** One sentence with no `.!?…`, cut to the exact length from running Russian text.
Seconds of audio, or "raised" for `Model couldn't generate your text, probably it's too long`:

| text | 600 | 900 | 1000 | 1200 | 1250 | first length that raised |
|---|---|---|---|---|---|---|
| A, clauses with commas | 29.95 | 44.79 | 49.60 | 59.62 | 62.26 | 1260 |
| B, words with no punctuation | 29.25 | 43.55 | 48.31 | 57.99 | 60.40 | 1300 (1260-1290 not probed) |
| P, a dash, a colon or a semicolon every few words | 39.69 | 59.85 | raised | | | 1000 |
| A in the voice `baya` | 40.84 | 60.99 | raised | | | 1000 |
| letters only, no space | 24.80 | 36.98 | | 49.00 | | none up to 1500 (61.15 s) |

- The three lengths the card named, 600, 900 and 1200, all render in `eugene` on running text.
  The exception first comes at 1260 characters there, and at 1000 in a slow sentence or a slow
  voice.
- **The ceiling is a length of AUDIO, about 62 s per call, not a number of characters.** The
  longest render that succeeded is 62.26 s (A, 1250). Every text that raised would have run to
  62.6 s or more at its own pace (A at 1260, P at 1000, `baya` at 1000), and 1500 letters with no space
  render because they take 61.15 s. Forty-character sentences packed into one call hit the same
  ceiling: 1039 characters render in 58.70 s, 1119 raise.
- Nothing is lost below the ceiling: text A keeps 20.0-20.2 characters a second from 600 to
  1250. Past 1000 characters the model warns `Text string is longer than 1000 symbols` and
  renders all the same.
- The slowest pace measured is 15 characters a second: 15.04-15.12 for P in `eugene`, 14.69-14.82
  for A in `baya`.

**Limit chosen: 600 characters per sentence** (`MAX_SENTENCE_CHARS`, `scripts/narrate.py`). At
15 characters a second that is 40 s, a third under the ceiling, and 400 characters below the
shortest text that raised. Not rendered: a sentence like P in `baya`; the two slow paces
multiplied give about 11 characters a second, 54 s at the limit. `split_chunks` packs whole
sentences up to 450 characters, so only a single sentence can exceed the limit. The 8
`digests/*.narration.txt` written 2026-11-24 to 2026-11-27 (135 chunks) have no chunk over 447.

**Symbols.** A phrase with the symbol against the same phrase without it; "deleted" means the
two wavs are byte-identical. Phrases: «Скидка доходит до сорока % от цены.», «Это записано в
приказе № семь от мая.», «Длина равна двум π на радиус.», «Площадь равна десяти метрам ² по
плану.», «Смотри § пять этого договора.», «Скорость равна ста километрам / час на трассе.»,
each also with the symbol glued to the word before or after it.

| symbol | between spaces | glued to a word |
|---|---|---|
| `%` | deleted | deleted |
| `№` | deleted | deleted |
| `π` | deleted | deleted |
| `²` | deleted | deleted |
| `§` | deleted | deleted |
| `/` | deleted | deleted, and the words fuse: «и/или» is byte-identical to «иили», not to «и или» (1.925 s against 2.150 s) |

- Controls in the same process: the first phrase rendered again after all the others is
  byte-identical to its first render, and a comma changes the render (2.425 s → 2.5125 s).
- Deleted in the same run: `"`, «» and parentheses (the 2026-11-24 result again) and the
  Ukrainian `і`: «мій» renders as «мй», so Cyrillic outside the Russian alphabet is not spoken
  either.
- The mechanism is a closed table: `model.symbols` is
  `_~|!+,-.:;?абвгдежзийклмнопрстуфхцчшщъыьэюяё–… `, and the model strips every other character
  before synthesis. The em dash is the one measured exception (2026-11-24). **This rules out a
  list of forbidden symbols**: `unspeakable` checks against the table instead. The 8 narrations
  above hold no character outside it.

### The longest dub unit against the `apply_tts` ceiling — OVD-85

**Measured 2026-12-13** over every `work/*/segments/manifest.json` on disk: 683 manifests, all
Silero, 92463 units; `work-exp/` and `work-silero-v5/` not read. Length is the character count of
the unit's `text_tts`, seconds are `samples / sample_rate`, all voices together.

- Longest by characters: 599 (`h7PMmsUb5w0`, ids 2303-2309, 30.51 s). Longest by audio: 40.44 s,
  599 characters, voice `aidar` (`Wo95ob_s_NI`, ids 495-501). Both are glued units at the
  600-character `group_chars_max`.
- Longest single-sentence unit: 325 characters, 21.07 s (`_9V_Hbe-N1A`, id 644, `aidar`).
- So no unit on disk came within 21 s of the ~62 s ceiling above. The 4 `synth_error` units on
  disk are 76-303 characters, i.e. not the ceiling.

## Slot fit and compression

### Slot fit — `slot-fit` (OVD-25)

The translation is sized to its slot (target chars = slot ÷ the voice's rate, `tts.target_chars`)
so the residual slot silence and the audible floor-pinned stretches go away. **The fit is
TWO-SIDED** (re-framed 2026-07-25, user call) — see Findings for why the original "Silero
under-fills, translate longer" framing did not survive the corpus.

**Approach notes.**

- Compute the per-sentence target in a shared helper that `translate.py` and
  `scripts/build_translation.py` both call; enforce/report it in the latter, or route-B
  compliance is unverifiable. (Route B's prompt is a STATIC template in
  `.claude/workflows/translate-batch.js` — it can carry a rule change without a model in the
  loop, but the per-sentence target has to travel with the data.)
- Re-anchor the `runaway` gate: `_is_bad` caps `text_ru` at
  `translate_max_len_ratio=3.0 × len(src_en)`, so for any source slower than ~6.3 en ch/s the
  CORRECT length is flagged, costing up to 4 reseeds and in the limit shipping `src_en`, i.e.
  English into the dub. Anchor on the target, not on the source length.
- Re-derive the inventory of the length rule's hand-synced copies before touching any of
  them (see Findings — the list was wrong in both directions until 2026-08-03).

Two thirds already shipped 2026-07-25 (ru.srt follows the dub; `atempo_floor` = 0.75 cut slot
silence 283 → 84 s on `8zJlKmgMT44` in assembly alone). Ranked below the top three because the
ear passed the shipped config twice (2026-07-26/27) without it. What is left is the polish that
removes the 84 s residue and the audible stretch on the 42-of-69 units pinned at the floor.

**Two-sided fit.** On 3 of the 5 videos in `work-silero-v5` Silero **over**-runs its slots
(raw/slot medians 1.023, 1.145, 1.017; 16/30, 19/31, 21/37 units under atempo), on 2 it
under-fills (0.791, 0.816), and 0.73 was one video's SOURCE pace, not an engine property. What is
missing is a duration model in either direction. The engine side is a usable constant because
Silero's rate is stable (CV 5.5%), but it is **per VOICE, not per engine**: eugene runs ~1.4×
baya; the shipped per-voice rates live in `overdub/tts/__init__.py` `_VOICE_RATE` (with their
provenance) — the knob keys on `tts_voice`.

**Sized from the TEXT side 2026-07-28** (translation-layer audit, 9 files): median 18-22 ch/s
against the slot, p90 25-31, 631 of 988 segments over 20 ch/s in the worst file — and ru/en
length ratio **0.97**, so the pressure is the SOURCE speaker's pace, not RU expansion (same
conclusion the 0.73 reached from the audio side). Two cautions: the audit's "comfortable Russian
TTS is 14-16 ch/s" is not our number and sits against a measured eugene rate of 19.85 ru ch/s;
and at that rate a 22 ch/s slot needs cf ≈ 1.11, inside the 1.22 the shipped-config batches
already reached and the ear already passed twice. The figures SIZE this task; they do not reopen
it as a defect.

**Obstacles, status as of 2026-08-24:** (i) ~~`atempo` <1 does not exist~~ BUILT
(`assemble._tempo_for`); (ii) the `runaway` gate fights the target (see Plan); (iii) the length
rule lives in FOUR hand-synced copies — the inventory is worth re-deriving before touching any
of them; it was wrong in both directions until 2026-08-03:

| where | what it is |
|---|---|
| `translate.py` `SYSTEM` | the stated source of truth — and NOT imported by anything: `build_translation.py` imports `_is_bad` from this module, never `SYSTEM`, so nothing enforces the other three against it |
| `skills/overdub-sonnet-batch/references/translate-contract.md` rule 2 | what the route-B sub-agent reads off disk |
| **`.claude/workflows/translate-batch.js`** | the route-B prompt itself — **the copy that decides the output**, and the one the old inventory missed |
| `CLAUDE.md` (Design rules) | prose — states WHY the prompt must carry the rule, not the rule's text |

~~`README.md`~~ — removed 2026-08-21: it had drifted to the pre-08-11 wording (the inverse of the
shipped dual-form rule) while the old inventory listed it as a synced copy. README now points at
`translate-contract.md` instead of restating anything. Do not re-add a fifth copy by summarising
the rules there again.

(iv) ~~the resume key ignores timings, so after `--repair-asr` a translation sized for a slot
that no longer exists is silently kept~~ GONE with route A: the resume key is now
`translation.json` existing (`stages/translate.py` `done()`), and `invalidate_downstream` deletes
that file plus `translation.jsonl` and `translation.draft.json` on every repair.

**"Keep length" is being replaced, not tuned** (was PLAN "Open questions"). The SYSTEM prompt
asks the LLM to keep RU close in length to the EN; this task replaces that with an explicit
target character count, and the engine-side slot-fill stretch — the other half of the old
trade — no longer exists. The measured translator-tightness comparison from that era (508 segs)
is evidence about a knob that is going away. Do not tune the old prompt; land this task.

**Current valid reading of `8zJlKmgMT44`** (shipped grouping 1.2/20/600, measured 2026-07-25 —
was PLAN "Numbers to re-measure" (A)): fill median 0.7104, slot silence 283.1 s of a 1058.8 s dub
(`in_span_silence` reads 241.8 s on the same run and understates by 41 s — it excludes the
inter-unit gap). Quote these; every earlier pair on this video was measured at grouping
0.4/12/300 and is history, not a comparison arm. **Retired, do not re-quote: "17 units at
cf ≥ 1.8, up to ×12.5"** — recomputed over all of `work/` 2026-07-25: 7 units of 3575, worst
2.63 (12 SENTENCE rows — the two counts were being mixed, and the ×12.5 was one sentence's
pre-repair `speed_factor`).

**`slot_silence_sec` and `fill_median` overstate the dub's hole — measured 2026-08-01** (19-video
batch, routed from INBOX 2026-10-27). Both are measured against the SLOT (span plus the following
inter-unit gap), so every pause the SOURCE speaker left counts as dub silence; `in_span_silence`
does not fix it, because a unit groups several sentences. At the only grain that isolates the dub
— sum of per-SENTENCE spans vs sum of per-UNIT `placed_sec`, deduped by `group_id` — source
speech 1348.8 m, dub voiced 1397.1 m, real hole 7.5 m (0.6%); **15 of 19 videos voice more time
than the source spoke.** `slot_silence` reported 87.8 m, 11.7× the real hole, and ranked wrong
(`_xbGK_5wlfs` looked 3rd-worst at 9.1 m with no hole at all). The report should headline the
sentence-grain figure and demote slot_silence to a source-pacing stat, or drop it. Re-derive from
`report.json` (`segments[].placed_sec`, `group_id`) + `translation.json` spans.

**The one real under-fill on that batch:** `s30pjYV8aBM` (Terra Nil), 44.5 m of source speech
against 38.1 m voiced = 14.4% hole; next worst `9j3I3owY8a8` at 1.6%, nothing else above 0.2%.
Diffuse, not a few broken units (worst half of 225 units hold 93% of it; typical offender a
2-sentence unit, ~17 s span, ~10 s of speech). Worth one listen: if 14% is audible as dead air,
it is the only evidence so far that this task has a real target. Do not generalise it to the
batch.

**The Silero corpus, measured 2026-12-13 (OVD-25)** by `scripts/slot_fit_probe.py` (its
docstring is the runbook: what a unit is, what it leaves out, what it skips):

    .venv-asr\Scripts\python.exe -X utf8 scripts\slot_fit_probe.py --root work

Corpus: the 872 workdirs of `work/` whose `report.json` `assemble.synth_key` names `v5_5_ru`;
`work-exp/` and `work-silero-v5/` not read. 804 measured, 68 skipped: 51 whose `translation.json`
may not be the one assemble read (no `assemble.translation_sha256` and the file is newer than
`ru.srt`; no workdir with that stamp disagreed with it, nor with
`assemble.manifest_translation_sha256`), 8 with no unit before the last that has
both audio and text, 8 with one unit only, 1 with a unit that has no slot before the last. A unit
is the rows of one `group_id`; the last unit of a video is out of every figure, its speech
included. Hole = max(0, speech − `placed_sec`), speech being the unit's sentence spans in
`translation.json`; over-run = max(0, `raw_sec` − `slot_sec`). **Both definitions are new: no
figure here compares with the 2026-08-01 one above.**

- Corpus, 101286 units: `raw/slot` p10 0.541 · p50 0.834 · p90 1.131; on the floor 34.9%;
  `speed_factor` ≥ 1.3 3.6%, ≥ 1.8 0.7%; hole 4.17% of 1354701.7 s of speech; over-run 38352.1 s.
- Per-video medians of `raw/slot`: p10 0.721 · p50 0.887 · p90 1.065.
- Left out, audio never reached the dub (`assemble_flag` `assemble_error` / `missing_audio`,
  `placed_sec` 0): 9906 units in 14 videos, 96907.0 s of speech, 73.7 s of over-run. Left out,
  nothing to say (`raw_sec` 0 with no flag: the empty wav synthesize writes for an empty text):
  4 units in 1 video, 14.6 s of speech. Counted in, as the hole definition read literally does, they put
  the hole at 153432.0 s (56510.4 + 96907.0 + 14.6) of 1451623.3 s of speech, 10.57%, against
  38425.8 s (38352.1 + 73.7) of over-run, ratio 3.99: a missing-audio defect, not a fit figure.
- Spread: hole over 5% of speech in 84 of 804 videos, over 1% in 287. Three long videos sit at
  ~26% each (`x4hLyM_aGhM`, `4G8Ov9ZN6Rs`, `bIEivGo2Ybw`: `raw/slot` medians 0.420-0.444,
  92.9-95.2% of units on the floor).
- Grouping check against the report's own stamps (`n_sped`, `n_stretched`): 1 of 804 videos
  disagrees (`MnF2Fq_VnzA`: `n_stretched` 16, counted 14, 5 lost units).

Hole 56510.4 s against over-run 38352.1 s over the corpus, ratio 1.47.

### Pre-synthesis bar on the compression factor, parked — `presynthesis-cf-bar` (OVD-50)

PARKED 2026-07-27: a gate that flags units whose compression factor will exceed the 1.8 bar
BEFORE synthesis. **Trigger to reopen: a batch that actually produces units over the bar.**
There is currently nothing to catch: the two shipped-config batches top out at cf 1.22 and
`work-silero-v5` at 1.790 — ZERO units at or over 1.8. Do not build on those numbers without
re-measuring — they are the reason the gate is parked, not a design input.

Build constraints kept so a revival does not re-derive them:

- Merging cannot fix an offender anyway — every candidate needed a merged span of 20.1-36.6 s
  against `group_span_max` 20.0, so the lever is the CAP.
- A constant-rate predictor is too coarse to gate on: worst-case predicted/actual 0.715 forces a
  1.29 threshold → ~8.4 flags per 24-video batch against ~0.65 real ones — the bar mostly flags
  its own error.
- Dropping a unit is forbidden by four never-drop invariants; merging self-heals (units keyed by
  id-tuple); and `done()` compares the manifest's own units rather than a fresh partition, so a
  regroup returns True and never applies without a partition check.

## Batch latency, mux and drain

### Batch latency and mux — `pipeline-batch-latency` (OVD-8)

Shorten the time until the FIRST video reaches its post-translate tail, so that tail overlaps the
translation of the next video. **The objective is a LATENCY, not a stage speed-up** (user,
2026-08-06): no stage on this list is being optimized — translate is the longest and is
deliberately out of scope, and the rest are near their practical ceilings.

**Approach notes.**

What is left, in order:

- **A clean end-to-end batch figure.** Every phase has been measured on its own; the batch
  total has not, because transcribe's wall varies 35× on identical work
  (`transcribe-wall-variance`) and pollutes any total it appears in. That task gates this
  step.
- **Acceptance — the artifacts must not move.** Closed 2026-12-17: measured per artifact and
  re-phrased in «Tail bit-stability on a frozen transcription, 2026-12-17» below.
- **Per-video dispatch of the TRANSLATORS** — the trigger's other half, deliberately not
  built. The wave ends on its slowest agent, which starts when ITS transcript exists either way,
  so the win is bounded by the spread of the transcribe phase (151.4 s over 10 videos,
  2026-08-07) and not by the wave. It also cannot use `Workflow` as it stands: the whole queue
  goes in one call by contract (`docs/queue-contract.md` §6). Do the arithmetic on a real batch
  before building it.
- **A GPU mutex and LONGEST-first ordering — PARTS of a future scheduler, not steps toward
  one.** No two GPU stages can meet inside one process today, so a mutex would guard nothing; the
  live hazard is two PROCESSES, which an in-process lock cannot see. Ordering is inert for the
  same structural reason: every sweep stage is a full barrier. When a scheduler does arrive, the
  ordering argument is transcribe at RTF 0.0103 against a tail at 0.0777 (2026-08-07) — 7.5×
  apart — so the long pole goes first. Check rather than assume that the tail scales with
  duration per video, and that a long video's CHUNKED translation is not itself the slowest agent.

**Standing constraints for any work here live in `overdub/CLAUDE.md`** (GPU co-residency,
verify_roundtrip as a third consumer, the `timings.json` read-modify-write hazard, and the two
rules about summing/attributing batch numbers). Read them before touching the sweep.

**What shipped**: the instrument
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
  difference negligible. Shipped; old exports are not re-muxed for it. Since 2026-12-13 it is a
  value of the `dub_codec` / `dub_bitrate` keys, and since 2026-12-16 it is the fallback, not the
  default: the default is Opus 128k (OVD-91, below).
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

**Tail bit-stability on a frozen transcription, 2026-12-17** (`scripts/tail_stability.py`,
`work-exp/tail-stability/`, `summary.json` there): `XAREKtxKFW4` (195 s, one speaker),
`kEJYLAhejfs` (546 s, one speaker), `AxMzEQwPP5M` (258 s, four speakers), `dub_mix = "bed"`.
Every run started from a fresh copy of `source.mkv`, `sentences.json`, `translation.json`,
`diar.json` and `timings.json` with no `segments/`, and ran `separate synthesize assemble mux`
with `--force`; 3 runs, each its own process, so 6 comparisons per artifact against run 1. The
card was held by a game and four Unity Editors (7834 MiB, `--allow-busy-gpu`); no timing from
this run is quoted.

| artifact | verdict | max-abs against run 1 |
|---|---|---|
| `segments/*.wav` (76 units) | побитово | 0 |
| `dub_ru.wav` | побитово | 0 |
| `en.srt`, `ru.srt` | побитово | — |
| `segments/manifest.json` | побитово, raw bytes too | — |
| `source_bed.wav` | нестабилен | 0.039–0.177, length and sample rate equal |
| `_mix_ru.wav` | нестабилен | 0.034–0.129, length and sample rate equal |

- **The bed moves because htdemucs shifts its input at random.** The `demucs.separate` CLI
  defaults to `--shifts 1`: `apply_model` offsets the input by `random.randint(0, 0.5 s)` and
  undoes it on the output, unseeded (`demucs/apply.py`). With `--shifts 0`, two processes on
  `XAREKtxKFW4` wrote byte-identical `no_vocals.wav` (same day). `separate` was not changed:
  whether the shift earns its randomness is a quality question for the ear. The mix inherits the
  bed's difference; mux's own determinism over one bed is not measured.
- **Silero repeated itself to the byte across 3 processes on all 76 units.** The ≤ 5.5e-4
  difference between processes on `DmgujoZ1mmk` (2026-10-28) did not reproduce on these three
  videos; three runs do not make Silero deterministic.
- **Compared form.** The srt files and the manifest carry no wall-clock field. The manifest is
  compared without the fields of a render attempt — `attempts`, `seed`, `synth_sim` per unit
  and `n_retried` — and here it matched before that too.
- **Not measured:** the stitched bed of a video longer than `separate_chunk_sec` (3600 s), the
  `replace` and `duck` mixes, verify, and everything before the translate seam.

**The acceptance criterion, re-phrased.** "The same queue gives the same artifacts" is checked on
a frozen transcription — `sentences.json` and `translation.json` copied, transcribe not run,
since Parakeet does not repeat itself (OVD-86) — by `scripts/tail_stability.py` or the same
comparison:

- equal sha256: `segments/*.wav`, `dub_ru.wav`, `en.srt`, `ru.srt`, and `segments/manifest.json`
  without `attempts`, `seed`, `synth_sim` and `n_retried`. A unit wav or `dub_ru.wav` that differs
  by at most 1e-3 PCM max-abs, with equal length and sample rate, passes as Silero rounding;
  anything more, or another length, is a regression;
- `source_bed.wav` and `_mix_ru.wav`: equal length and sample rate only, while `separate` runs
  htdemucs with a random shift;
- `output.mkv`: never compared, its RU track is a lossy encode.

### `drain.py` — `drain-deadline` (OVD-7)

**Measured on the 25-video queue of 2026-10-25** (20 translated, 5 already built): started
21:38 with `--timeout 3600`, last log write 01:04 — 3.4 h. It exited `18 drained, 0 failed,
7 pending` although all 7 were ready well before it quit: 3 per-video drafts complete at
21:52-21:54 (full id coverage, `build_translation.py` exits 0 on them), 4 chunked videos joined
22:03-22:19.

Mechanism: the loop is sweeps over the queue, `drain_one` blocks for a video's whole tail, and
the deadline is checked only BETWEEN sweeps. Each of the 7 was unready when the final sweep
reached it (early in queue order), became ready while the sweep was inside later tails, and the
deadline ended the loop before another sweep.

Cost: the pipeline sat idle 01:04 -> 06:40 until the step-3 resume was started by hand. The
process was a `Start-Process` child with no completion notification, so nothing told the
orchestrator it was over.

**The default timeout is shorter than a chunked wave, 2026-10-31** (routed from INBOX
2026-11-24): the route-B runbook's drain line carries no `--timeout`, and the default 3600 s
loses to a chunked wave — the 38-chunk chains ran 7296 s and the last join landed 2 h 03 min
after the start, so a default drain would have stopped watching with those videos pending. Run
that day with `--timeout 28800`.

**Single-video form — `--url` since 2026-11-24:** until then `drain.py` took only `--queue`, so on
2026-11-13 a single-URL route-B run could not drain and fell back to the older `--only separate`
path (`AxMzEQwPP5M`: separate 22 s under a 117 s wave). `--url <URL>` (OVD-7, 95851f5) drains
that one video and reads no queue file.

### Silent dub — closed 2026-10-27 (DECISIONS 2026-10-27)

**The bar has 60 dB of margin on both sides:** the 2026-08-04 silence peaked at -91.0 dBFS; the
six most recent real dubs in `work/` peak at -0.0 dBFS (measured 2026-10-27).

**Measured 2026-08-04** on `54BdUqMQUMI` / `dcmPV-Fa3GA` / `16zrEPOsIcI`: per-segment wavs gone
(manifest the only survivor), `synthesize` fast-skipped, `assemble` hit `FileNotFoundError` per
unit and set `assemble_error` + `placed_sec: 0.0` on 100% of 472 units, then wrote a full-length
`dub_ru.wav` of digital silence (`max_volume: -91.0 dB`, ffmpeg `volumedetect`). `MuxStage.done()`
is make-style freshness on `dub_audio` mtime, so the fresh silence (01:24) was NEWER than
`output.mkv` (2026-07-25) and the next plain `--batch` would have re-muxed silence over three good
exports. Caught only because the run was halted before step 3. 2 of the 3 videos still read
`[clean]` in the report.

The level check is the only one of the three that is a detector rather than a patch: it fires
for every silent-dub cause (all-empty `text_tts`, a broken mix, a wrong-path regression), and it
settled both the breakage and the repair in one second each (`-91.0 dB` broken; mean -21.9 /
-22.7 / -22.0 dB on the re-synthesized batch).

Fixture: the three `report.json` + `segments/manifest.json` pairs were copied out before the
re-synthesis and are tracked in `fixtures/silent-dub/<id>/` (moved there from the disposable
`work/` on 2026-11-24) — that state is not reproducible afterwards, and those six files are the
whole evidence base.

### Track lengths inside `output.mkv` — rebuild through download (OVD-63)

**Measured 2026-12-08** with ffprobe over the 143 `work/*/output.mkv` that carry two audio
tracks: `format=duration` equals the DUB track's length in 143 of 143 (to 1 ms), and the dub is
longer than the original track in all 143. The gap is 0.02 s at the minimum and 0.021 s at the
median, over 0.1 s in 18 files, over 1 s in 10, over 5 s in 1 (`rM_rDBWQTBk`, 5.802 s).

What it ruled out:

- **`format=duration` of `output.mkv` as the video's length.** It is the dub's. A bed whose
  chunk plan and stitched length are cut to it carries that much silence past the end of the
  original, and a duration read from it into `run.json` is long by the same amount.
- **`stream=duration` as the replacement.** It is `N/A` for the video and both audio streams
  in every one of the 143 files; Matroska keeps a per-stream length only in the `DURATION` tag,
  as `HH:MM:SS.nnnnnnnnn` text.

**The `DURATION` tag of stream a:0 is the original's length** (same day, the 136 workdirs that
hold `output.mkv` beside both sources; all 147 `output.mkv` carry the tag): it differs from
`format=duration` of `source.wav` by at most 0.001 s in 136 of 136, and from that of
`source.mkv` by at most 0.001 s in 136 of 136. That is what `runreport._ffprobe_duration` reads
on a cleaned workdir whose sidecar names no duration, so `video_sec` stays what the sources gave.
Run with the real ffprobe over the 11 workdirs that hold `output.mkv` and neither source, it
lands within 0.5 s of the sidecar's whole-second `duration` in 11 of 11.

### Dub loudness against the original — `dub-track-polish` (OVD-90)

**Measured 2026-12-13**, integrated loudness of `output.mkv` a:0 (original) and a:1 (RU dub,
`dub_mix = bed`) by ffmpeg `ebur128` (`-map 0:a:N -af ebur128 -f null -`, the summary's `I:`).
Every workdir was copied out of `work/` into a scratch work root and re-muxed there with
`--only mux --force` on the mux of `next` at 26a2507 (RMS alignment, ±6 dB cap, 0.99 peak guard),
`clean_after_mux = false`; the re-muxed a:0/a:1 read the same to 0.1 LU as the shipped copies.
The three named first were picked off the shipped exports' a:1 − a:0 alone, out of 15 small
workdirs that still hold every mux input: one with almost no gap, one with a large gap and an
uncapped gain, one whose stamp shows the ±6 dB cap. The other two were the first sample.

| video | a:0 LUFS | a:1 LUFS | a:1 − a:0 | `dub_gain_db` (RMS) |
|---|---|---|---|---|
| `EwJFSZE2kws` | −19.9 | −20.2 | −0.3 | 1.68 |
| `6h89MMlbuWM` | −17.0 | −20.4 | −3.4 | 3.69 |
| `_f_rtbW_uFM` | −14.0 | −19.1 | −5.1 | 6.0 (cap) |
| `kEJYLAhejfs` | −17.8 | −19.2 | −1.4 | 3.94 |
| `Bkwa6d1YzVw` | −19.1 | −19.0 | +0.1 | 3.13 |

Over the 12 small shipped exports scanned for the pick (same day), a:1 − a:0 ran from −5.1 to
−0.1 LU; the dub was never the louder track by more than 0.1 LU in any of the 15.

**After the loudness match** (same day, same scratch copies, `--only mux --force` with the dub
brought to the original's integrated loudness before the bed, ±6 dB cap, 0.99 peak guard kept):

| video | a:0 LUFS | a:1 LUFS | a:1 − a:0 | `dub_lufs` | gain dB | cap | `peak_limit_db` |
|---|---|---|---|---|---|---|---|
| `EwJFSZE2kws` | −19.9 | −19.9 | +0.0 | −21.9 | +2.0 | no | 0.0 |
| `6h89MMlbuWM` | −17.0 | −20.5 | −3.5 | −21.9 | +4.9 | no | −3.4 |
| `_f_rtbW_uFM` | −14.0 | −19.1 | −5.1 | −21.8 | +6.0 | yes | −3.35 |
| `kEJYLAhejfs` | −17.8 | −19.2 | −1.4 | −22.0 | +4.2 | no | −1.4 |
| `Bkwa6d1YzVw` | −19.1 | −19.1 | +0.0 | −21.9 | +2.8 | no | 0.0 |

Where the peak guard did not fire, the RU track lands on the original (0.0 LU on 2 of 2). Where
it fired (3 of 5) the gap is the same as on the RMS mux to 0.1 LU: the guard scales the whole mix
down by the dB the gain added, so it, not the gain, sets the level. The dub reads −21.8 to −22.0
LUFS on all five with its peaks near full scale, so the louder the original, the more gain the
guard takes back: it fired on every original at −17.8 LUFS or louder and on none at −19.1 or
quieter, and 9 of the 15 originals scanned for the pick are louder than −18.
Closing that gap needs a limiter other than one linear scale; the card ruled a true-peak limiter
out, so the gap stays and is recorded in `report.json` as `peak_limit_db`.

### Dub track codec, aac-fast against Opus — `dub-track-polish` (OVD-91)

**Measured 2026-12-13.** One PCM mix per video, the one mux builds (`MuxStage.run` on a scratch
copy of the workdir, `dub_mix = bed`, `clean_after_mux = false`, `_mix_ru.wav` copied out before
the encode). Then mux's own final ffmpeg (`mux_args`, video copied, original copied, no
subtitles) over `source.mkv` and that mix, pinned to the P-cores as mux pins it, in the order
aac, opus, opus, aac. Wall is that one process; it includes the video and original-audio copy.
aac is `-aac_coder fast -b:a 192k`, opus is `libopus -application audio -b:a 128k` (VBR).

| video | length | aac-fast 192k, s | opus 128k, s |
|---|---|---|---|
| `MI6vwl_ZHN8` | 20.3 min | 12.8, 11.5 | 10.8, 9.3 |
| `rM_rDBWQTBk` | 122.4 min | 89.5, 125.7 | 96.0, 99.5 |

**The machine was not free.** Other sessions' agents were running test suites beside it; the
whole machine's CPU was 25-34% busy during the 20-min runs and 29-48% during the 2-h runs
(GetSystemTimes over each run). On the 2-h video the two aac runs differ by 36 s, more than any
gap between the codecs, so that video does not say which codec is faster. On the 20-min video
opus came out faster in both mirrored pairs, by 2.0 and 2.2 s, against a same-codec spread of
1.3 s (aac) and 1.5 s (opus). The exports are 10 MB (20-min) and 66 MB (2-h) smaller with opus
128k.

**Re-measured the same evening on a free host** (2026-12-13, same mixes — same sha256 — same
script, same order). No other measurement and no pipeline process ran; the desktop apps stayed
open. Before the runs `scripts/host_guard.py` read GPU 33% util, 1095/12282 MiB, SM clock
1080 MHz (desktop composition, just over its 1000 MHz bar; the encode does not use the GPU), and
the CPU was 13% busy. During the runs the whole machine read 18-29% busy, the encode included.

| video | length | aac-fast 192k, s | opus 128k, s |
|---|---|---|---|
| `MI6vwl_ZHN8` | 20.3 min | 20.8, 19.8 | 14.6, 16.8 |
| `rM_rDBWQTBk` | 122.4 min | 91.0, 86.5 | 62.3, 64.5 |

Opus is faster on both videos in both mirrored pairs: ×1.40 on the 2-h video (mean 63.4 s
against 88.8 s, same-codec spread 2.2 s for opus and 4.5 s for aac) and ×1.29 on the 20-min one
(15.7 s against 20.3 s). The 20-min walls of both codecs are slower than in the busy series
above; the cause was not looked into.

**Ear verdict** (user, 2026-12-13): opus 128k and aac-fast 192k sound the same. 60 s of the RU
track from 600 s of each export above (`ffmpeg -ss 600 -t 60 -i <export> -map 0:a:1`).

**Shipped 2026-12-16** (DECISIONS 2026-12-16): the default is `dub_codec = "libopus"`,
`dub_bitrate = "128k"`; aac-fast 192k stays the fallback for an ffmpeg without libopus. Old
exports keep their AAC track until rebuilt with `--force`.

### EQ and compression on the dub track — `dub-track-polish` (OVD-14)

**Ear A/B, 2026-12-17.** Three chains run through the `dub_filter_chain` pass
(`assemble.dub_filter_args`) over three finished dubs, each against the same dub without a chain
(`base`). The dubs are `dub_ru.wav` of `XAREKtxKFW4`, `kEJYLAhejfs` and `AxMzEQwPP5M` from one
run of the OVD-8 tail-stability series (Silero `eugene`, 48 kHz, `dub_lowpass_hz = 11000` already
applied, so each branch ran the chain alone). One 30 s excerpt per video, at 153 s, 369 s and
37 s, picked as the window with the most 100 ms frames above −40 dBFS; the pairs were spliced
"A then B" in the order comp, eq, speechnorm.

| branch | chain | B − A RMS, dB (3 videos) | full-scale samples, B / A |
|---|---|---|---|
| `comp` | `acompressor=threshold=-18dB:ratio=3:attack=5:release=100` | −3.8, −3.5, −4.9 | 0 / 6-14 |
| `eq` | `equalizer=f=3000:t=q:w=1:g=3` | +0.2, +0.3, +0.1 | 52-127 / 6-14 |
| `speechnorm` | `speechnorm` | +4.8, +5.1, +4.0 | 0 / 6-14 |

The compressor has no makeup gain and `speechnorm` raises the level, so the excerpts were
listened to with each B gained to its A's RMS: the verdict is about the processing, not the
level. The `eq` boost lands on a track that already peaks near −0.7 dBFS and clips; the sample
counts are over each whole dub.

**Ear verdict** (user, 2026-12-17, level-matched): none of the three is better than `base`.
`dub_filter_chain` stays `""`.

### Promotion from the transcript route to route B — `promotion-to-dub` (OVD-10)

What `docs/queue-contract.md` §4 promises a promoted video: transcribe and diarize are not run
again, and download is, in full. The evidence is the `run_id` of each stage's span in
`timings.json` (`spans.<stage>.run_id`): only a stage that ran writes its span. `run.json` →
`timings.stages.transcribe` is no evidence either way: `record_stage_timing` upserts, so a
skipped stage keeps the wall of the last run that did it, here the transcript pass. Neither is a
console `[skip] download` line, which the download pre-pass can print over a fetch that happened.

**`hm8NzEd5io0`, read 2026-12-13, nothing run on it** (transcript pass 2026-10-27, dub
2026-10-28): `spans.transcribe.run_id` is `2026-10-27T14:01:55.851+00:00#53128`,
`spans.diarize.run_id` is `2026-10-27T18:12:49.155+00:00#42508`, `spans.download.run_id` is
`2026-10-28T06:24:43.725+00:00#5104`. Three processes: transcribe and diarize came from two
earlier ones, both other than the dub's download. Gaps in that evidence: `timings.json` has no
`detail.download` (no client recorded), `run.json` has no `download` key (no picture size),
`run.json.degraded` is the old bool (`false`), and no hash of `sentences.json` or `diar.json` was
taken before the promotion, so that the files were not rewritten rests on the spans and the mtimes
alone (`sentences.json` 2026-10-27 18:13:39 UTC, `diar.json` 18:13:41 UTC, both before the
download span).

**`nvbq39yVYRk`, never fetched before, 2026-12-13** ("What is sycophancy in AI models?", 6:08,
one speaker, 57 sentences; queued from a scratch queue file, `diarize` on, commit `2402778`):

- The transcript pass (`--batch <file> --transcribe-only`, exit 0, 115 s) ran as
  `2026-12-13T20:40:22.059+00:00#10452`: download, transcribe and diarize spans all carry it.
  The audio-only fetch failed on `web_embedded` and came from the `default` chain on the retry.
- sha256 after that pass: `sentences.json`
  `5A8D46987BAC22752EC0B1BAF1F6F35C27132C7B58FA43B3EAF0692E3CD535E3`, `diar.json`
  `31EA6A0A058DF7D1205C3D123DBEBF04C11B613F5B197123B3124D3B9835B2F9` (PowerShell `Get-FileHash`).
- Route B step 1 (`--only download transcribe diarize`, exit 0, 16 s) ran as
  `2026-12-13T20:42:27.515+00:00#8672`: it fetched `source.mkv` in full (1920x1080, ffprobe;
  `detail.download.client` `web_embedded`), printed `[skip]` for transcribe and diarize, and both
  their spans still carry the transcript pass's `run_id`. Both hashes after it are the same as
  above.
- The rest of route B ran 2026-12-17 on commit `078ce88`: `build_translation.py --respawn`, the
  `translate-batch` workflow, then `scripts/drain.py --url` (its pipeline call
  `--only download transcribe diarize translate synthesize verify assemble separate` ran as
  `2026-12-17T14:05:58.682+00:00#114188`, mux as `2026-12-17T14:08:01.543+00:00#45648`). The
  download, transcribe and diarize spans are unchanged: download still carries step 1's `run_id`,
  transcribe and diarize the transcript pass's. Both hashes after the dub shipped are the same as
  above. `run.json`: `download` 1920x1080 (`ffprobe`), `mux.tracks` dub, `en_srt` and `ru_srt`
  all `true`, `degraded` `[]`, `needs_triage` `false`.

The promotion keeps its contract on this video: the transcript and the diarization were made
once, by the transcript pass, and the picture was fetched in full by route B.

## Triage and reporting

### `needs_triage` — `needs-triage-recalibration` (OVD-6)

**Approach notes.**

- Site `holes_unrecovered` by ear: listen to ~10 unrecovered spans across videos, decide
  whether it needs a minimum span length or stays as is.
- Re-score the corpus after each step and record the before/after rate in DECISIONS.

**Measured 2026-10-27** over the 198 `run.json` in `work/` with mtime on or after 2026-09-01
(mtime is a proxy for "written by the current pipeline", 189.3 h of video): `needs_triage` true
on **106 (54%)**. The driver is `num_loss`, the only completeness flag still actionable: 382
units out of 124840 segments, on 79 videos.

`num_loss` sample, 25 random flagged units: **0 real losses.** Every one is the translator doing
the right thing — a number rendered as a Russian word (`1,000 → тысячу`, `10,000 year →
десятитысячелетнюю`, `3D → трёхмерный` ×10), an ASR garble corrected (`04 Mini → o4-mini`,
`Claude 35 Sonic → Claude 3.5 Sonnet`, `18, 24, flop → 10^24 флопс`, `Opus 30 → Opus 3`) or an
idiom (`AI 101 → азы ИИ`). One arguable case: `Hamachi 4 Quattro → Omarchy Quattro`. The same
shape as `entity_loss` at 11 of 12 (DECISIONS 2026-08-01).

Re-scored with `num_loss` advisory: **48 of 198 (24%)** — `holes_unrecovered` 32, degraded 9
(all nine `no_transcript`), other actionable flags 7. Dropping `no_transcript` too leaves ~39
(~20%), dominated by holes.

**`holes_unrecovered` is not rare.** The comment at its use in `runreport.py` calls it "RARE by
construction" off the 2026-08-06 measurement; on this corpus it fires on 32 of 198 videos
(median 1 span per video, max 108). Its precision has never been measured — music or singing
the VAD hears as speech would land here too. Do not demote it blind: it is the one flag that
names a stretch of the MKV with no dub under it.

The INBOX entry of 2026-08-04 (@9fingergames batch: 18 of 26 flagged, 16 of them empty
transcripts, 2 of 10 among videos with speech) is the first sighting of the `no_transcript`
half.

**Interview queues, 2026-10-30 and 2026-10-31** (routed from INBOX 2026-11-24): `needs_triage`
true on 18 of 19 videos of the first queue and 10 of 10 of the second, all by
`speed_factor > 1.8` — 212 and 190 units. On the second queue 97 of the 190 are 1-2 English
words (worst "I" and "It" at ×5.94), against 5 actionable flags and 2 unrecovered-speech videos;
on the first the worst rows were "I mean" ×8.12, "The" ×6.72, "It" ×5.62, "So" ×4.30. The units
are one-word turns that diarization cut into sub-second slots (OVD-5, the diarized-interview
line), so on an interview queue the marker carries no information.

**`holes_unrecovered` outlier, 2026-10-31:** `FGCP2F_7rQk` kept 108 spans / 1201.2 s of VAD
speech unrecovered after the hole re-read, against 0-7 s on the other 18 videos of the queue,
and 18.1 min of it plays the original. A non-English stretch and a recovery failure on English
look the same in the artifacts; the cause is not established.

**Re-scored 2026-12-09, before and after the no-speech exemption and the 30-second hole
threshold** (owner decisions 2026-12-08). Population: every `work/<id>` holding a `run.json`,
928 workdirs. Each was rolled up again from its artifacts by `runreport._build_run_report`
with the `run.json` write stubbed out, and one rebuilt record scored both rules. The stored
`needs_triage` values are not a baseline: 783 of the 928 files still carry `degraded` as a
bool and 127 carry none, so they were written under several older rules. The population is
also not the 198 of 2026-10-27, which was cut by mtime.

| rule | `needs_triage` true |
|---|---|
| before: any degradation, any unrecovered hole | **241 of 928 (26%)** |
| after: no speech exempt, holes from 30 s in total | **154 of 928 (17%)** |

The 87 videos that left the flag: 44 with no speech and 43 whose holes sum to under 30 s. All
44 `no_transcript` runs on disk met the exemption (empty `sentences.json`, no reason beyond
the missing tracks, no unrecovered span recorded); none had an absent transcript. 41 of the
44 carry hole data and report zero; the other 3 carry none, so nothing checked them for
unread speech, and they are exempt on the empty transcript alone. What sets the flag
after the change: actionable flags or units sped up ×1.8 or more on 141 videos, a
low-resolution source with neither on 11, holes of 30 s or more with nothing else on 2.

Holes over the same 928 (900 carry hole data): 71 videos have an unrecovered span, the median
sum is 7.0 s, and four reach the threshold — 39.5, 43.1, 263.0 and 1201.2 s. No run has a hole
count above zero with a zero sum, so judging by the sum loses no video the count would name.

What it ruled out: the count as the trigger. It flagged 71 videos, 67 of them for under 30 s
in total, and the "RARE by construction" comment that justified it is gone from
`runreport.py` — the threshold and these figures stand in its place.

### Low-resolution sources — `download-client-sabr` (OVD-2)

**Measured 2026-11-24**, heights read from the yt-dlp sidecars in `work/` — not from rebuilt
`run.json` files. Two bases, because the workdirs that still hold a `source.mkv` are whatever a
disk cleanup left:

- **All sidecars that name a height: 39 of 934 (4.2%) are below 720.** All 25
  `source.mkv.info.json` sidecars are format 18 (20 at 360, 5 at 320); the 14 on the merge path
  are 480 ×11, and 558, 694 and 700 once each. The last two are 1280x694 and 1280x700, formats
  298 and 136 — 720p-class renditions of a video wider than 16:9; the 558 is 480x558, format 135,
  a 480p-class one. That pair is why the reason is decided by CLASS (long side at least 1280 or
  short side at least 720) and not by 720 lines: **37 of 934 (4.0%) are below the 720p class.**
  No sidecar is the reverse case, 720 lines or more and still below the class.
- **The 138 workdirs that hold a `source.mkv`: 16 (11.6%) are below 720**, by either rule — all
  640x360 or 644x480. Only these can carry `low_resolution_<h>p`: the reason is not computed for
  a workdir without the container, so the other 23 sub-720 sidecars report no size.

The 16:

- **11 at 360p, format 18** — the single progressive format, sidecar `source.mkv.info.json`:
  `21EYKqUsPfg`, `48pxVdmkMIE`, `_zgnSbu5GqE`, `Bkwa6d1YzVw`, `cdiD-9MMpb0`, `ERpNuLzKmJY`,
  `Jj-kBHzUohs`, `n1E9IZfvGMA`, `u15N3l4RT80`, `vx4PATD81cQ`, `yu-N6LMybmA`. By `source.mkv`
  mtime ten of them were fetched 2026-10-11…10-25, i.e. BEFORE the 2026-11-06…11-23 window in
  which the SABR warning was first read off a log; only `vx4PATD81cQ` (2026-11-20) falls inside
  it. The exit-0 downgrade is older than its first sighting.
- **5 at 480p on the merge path** (format `397+140`): `0pe4xJbouhE`, `19An-DP-bHM`,
  `1E_aUPivw1c`, `AxMzEQwPP5M`, `sZ2jZAMMGk0`. 480 is also the tallest entry in each sidecar's
  own `formats` list — the client was offered nothing better.

Not measured: precision. Whether any of the 16 has a 720p+ rendition that another client would
have fetched was not checked, so the split between "downgraded" and "the video is that small"
is unknown — the same question `holes_unrecovered` leaves open above.

The sidecar and ffprobe agree on the two files probed (`vx4PATD81cQ` 360, `0pe4xJbouhE` 480).
None of the 984 workdirs with a sidecar has both sidecar names on disk.

### Unit duration against the voice's rate — `babble-heuristic` (OVD-43)

**Measured 2026-12-13** by `scripts/duration_flag_corpus.py` over every
`work/<id>/segments/manifest.json` whose `synth_key` names `v5_5_ru` and `breaks=0` (683
manifests, all of `work/`; 19 of them hold no unit). The ratio is a unit's `duration` over
`chars / rate + fixed`, with the rate of the unit's own voice from `overdub.tts._VOICE_RATE` (a
formant variant takes its base voice's rate) and `+` not counted. Left out: `work-exp/`, whose 21
such manifests are 11 videos of `work/`, 10 of them rendered twice for an identity experiment
(on/off), so they would count more than once; and `work-silero-v5/`, 5 manifests of a voice comparison whose key names
no `breaks=`.

- **92459 units of 664 videos**, 4 skipped (`synth_error`; no unit lacked a rate). Voices: eugene
  66059, aidar 20391, eugene+formant=1.12 2945, xenia 2871, aidar+formant=1.12 167, eugene+formant=0.88
  21, kseniya 3, aidar+formant=0.88 2.
- **p0.1 0.878 · p1 0.911 · p50 1.025 · p99 1.593 · p99.9 1.882 · min 0.822 · max 2.544.**
- **The long tail is the model's error on short units, not broken audio.** By unit length
  (characters, p0.1 / p50 / p99.9 / max): 1-10 (3099 units) 0.977 / 1.472 / 2.373 / 2.544;
  11-20 (1629) 0.918 / 1.173 / 1.935 / 1.975; 21-40 (4058) 0.867 / 1.073 / 1.857 / 1.942; 41-80
  (7834) 0.856 / 1.047 / 1.654 / 1.962; 81+ (75839) 0.883 / 1.018 / 1.374 / 1.639. The fixed 163 ms
  undercounts Silero's edge padding on a unit of a word or two — every one of the 58 units above
  2.0 has at most 15 characters, and the 30 units "Я" alone run 1.757-2.063. Above that, the
  outliers are units dense in sentence breaks ("пи энд джи. Где пи энд джи? Вот так. Вот так.
  Так.", 1.962), where the voice pauses at each mark. A flat upper bound inside the 1-10 tail
  flags only interjections on that side: at 0.85 / 2.0, 62 units of 36 videos (33 distinct
  texts) — the 4 short ones and those 58.
- **The shipped bounds** (`overdub/tts/__init__.py`): short below 0.85, long above 1.9 on units of
  at least 11 characters. On this corpus they flag 14 units, 0.15 per 1000 — 4 short, 10 long.
  Per side and length floor: long above 1.8 / 1.9 / 2.0 flags 30 / 10 / 0 units at 11+ characters,
  12 / 4 / 0 at 21+; short below 0.85 / 0.86 / 0.87 flags 4 / 20 / 47.
- The `presynthesis-cf-bar` figure (predicted/actual down to 0.715, i.e. actual/predicted 1.40) came
  from the constant-rate predictor; the two-parameter model here puts p99.9 at 1.88, so the two
  are not the same spread.

The 14 flagged units; the 5 with a wav on disk were copied to `work-exp/duration-flag/` (index in
`index.tsv` there), the other 9 manifests outlived their wavs:

| unit | flag | ratio | text | wav |
|---|---|---|---|---|
| `H9AAnV59ddE` u619 | short | 0.822 | То есть они правда привязываются к... О | yes |
| `h7PMmsUb5w0` u239 | short | 0.841 | Что ты имеешь в виду под «алгоритм не думает об этом»? | no |
| `5t1vTLU7s40` u134 | short | 0.843 | придумать реакцию, которую хочешь вызвать, а потом придумать, как это сказать, да? | yes |
| `krXjSmyLUC0` u234 | short | 0.845 | Кажется, был один конкретный низкополигональный случай, который мы рассматривали. | no |
| `tNZnLkRBYA8` u3037 | long | 1.905 | Да. То есть, | yes |
| `dORGO8kTc4U` u2035 | long | 1.917 | Ага. Круто. | no |
| `Y_ZHGak4U-o` u1720 | long | 1.917 | Ага. Круто. | no |
| `BwAV0L9wuUQ` u1294 | long | 1.925 | Нет? Что? Правда? | no |
| `dORGO8kTc4U` u828 | long | 1.933 | кустом. кустом? кустом? ю-ви ноль плюс? Так. | no |
| `bc6uFV9CJGg` u61 | long | 1.937 | скажешь когда. Да. Ну, | yes |
| `dORGO8kTc4U` u657 | long | 1.942 | Ещё пара... о чёрт. Чёрт. | no |
| `4G8Ov9ZN6Rs` u3361 | long | 1.952 | Нет. Ладно. | no |
| `bIEivGo2Ybw` u640 | long | 1.962 | пи энд джи. Где пи энд джи? Вот так. Вот так. Так. | no |
| `E4PHFnvMzFc` u1987 | long | 1.975 | Да. Вот сюда. | yes |

## Route E

### Diagnostics — `route-e-diagnostics` (OVD-24)

**Approach notes.**

- **Cancelled by OVD-24** (owner decision 2026-12-13): entity detector (`_missing_tokens` over
  `_ENTITY_RE`): suppress a reported term when a SIMILAR token appears in the same id's cleaned
  text (difflib ratio over the pair). Site the threshold on the five pairs in Findings before
  picking a number. The detector is not repaired; it became an `[info]` reference list.
- `--stats`: min/p10/median/max of the chunk ratio plus the lowest few chunks — the join
  already computes every number, `report()` discards them. Shipped by OVD-24.
- **Cancelled by OVD-24**: re-site `_RATIO_WARN_CHUNK` / `_RATIO_WARN_DOC` after 3-4 videos of
  different genres. They were re-sited once on all 18 videos instead (2026-12-13, below).
- Hand each cleaner agent its own range file (`clean/<from>-<to>.src.json`, range plus a few
  context lines) from `--plan`, instead of the complete `sentences.json`. Shipped by OVD-88:
  5 context sentences each side, the agent reads that file only.

**Entity detector, first real run** (`nVA0ASqbBhY`, 2690 sentences): 5 fires, **all 5 spelling
CORRECTIONS**, 0/5 precision — Chroniker→Kronecker, Kotan→cotan, Jacoby→Jacobi,
Lazenby→Lasenby, "Keane and Crane"→"Keenan Crane" (ASR had split one name into two people).

**Ratio floors are inert** against the only measurement: `nVA0ASqbBhY` came out at min 0.83 /
p10 0.86 / median 0.91 / max 0.97 over 34 chunks; the chunk floor (0.60) sits 0.23 below the
observed minimum. Candidate 0.70 — but do NOT move it on this sample: ratio tracks the FILLER
SHARE of the source, i.e. the genre (this video is a technical conversation, 165 lines emptied).
On the same run 43% of sentences came back byte-identical, 74% at similarity >= 0.90, and every
one of the 6 most-changed lines was pure filler — no paraphrasing observed. On a 20-char line,
dropping two words scores 0.4 mechanically.

**Range file.** On this run (before OVD-88) `cleanerPrompt` pointed every agent at the COMPLETE
`sentences.json` (16142 lines on `nVA0ASqbBhY`; Read defaults to 2000 lines), so all 34 agents
located their range by offset.

#### `--stats` over every `clean.json`, 2026-12-16

`build_clean.py work/<id> --stats` on each of the 18 videos with a `clean.json` (185 chunks, 14606
sentences; every video's cut read from its own chunk files). The thresholds set from the
2026-12-13 count of this same set — chunk 0.75 (was 0.60), document 0.80 (was 0.65), emptied share
0.15 (was 0.25) — are fired by none of them. **No summarised chunk exists in the set**, so only the
healthy side is measured.

Pooled over the 185 chunks: chunk ratio min 0.84, p10 0.91 (nearest rank), median 0.96, max 1.00.
Document ratio 0.91-1.00. Highest emptied share 0.06 (`nVA0ASqbBhY`, 165/2690).

| video | chunks | min | p10 | median | max | lowest three (id range ratio) | emptied | doc |
|---|---|---|---|---|---|---|---|---|
| `1M3Vdl6DRkU` | 22 | 0.92 | 0.95 | 0.97 | 0.99 | 1677-1779 0.92, 725-805 0.95, 1371-1448 0.95 | 1/1780 | 0.97 |
| `2BsC1ywTHKU` | 10 | 0.92 | 0.92 | 0.94 | 0.96 | 631-699 0.92, 319-388 0.93, 72-146 0.93 | 0/791 | 0.95 |
| `4pdPFhI9DF4` | 4 | 0.97 | 0.97 | 0.98 | 1.00 | 81-149 0.97, 150-223 0.97, 0-80 0.99 | 0/272 | 0.98 |
| `7aBy_ft4Hkk` | 2 | 0.98 | 0.98 | 0.98 | 0.98 | 90-167 0.98, 0-89 0.98 | 2/168 | 0.98 |
| `8W90QQYWNJ4` | 3 | 0.97 | 0.97 | 0.98 | 0.98 | 148-254 0.97, 74-147 0.98, 0-73 0.98 | 0/255 | 0.97 |
| `DB1MtT5ceZY` | 12 | 0.96 | 0.97 | 0.98 | 0.99 | 722-802 0.96, 421-493 0.97, 173-263 0.97 | 3/952 | 0.98 |
| `efqX2N4KJ04` | 4 | 0.98 | 0.98 | 0.99 | 1.00 | 150-234 0.98, 71-149 0.99, 235-301 0.99 | 0/302 | 0.99 |
| `GH7c22Q2QMw` | 3 | 0.98 | 0.98 | 0.99 | 0.99 | 158-237 0.98, 0-84 0.99, 85-157 0.99 | 0/238 | 0.99 |
| `M-lhm11KsjU` | 10 | 0.91 | 0.91 | 0.95 | 0.97 | 89-156 0.91, 572-650 0.93, 0-88 0.95 | 1/856 | 0.95 |
| `MiJa5axnw1g` | 26 | 0.92 | 0.93 | 0.96 | 0.99 | 0-67 0.92, 1507-1575 0.93, 1956-2010 0.93 | 25/2011 | 0.96 |
| `nVA0ASqbBhY` | 34 | 0.84 | 0.86 | 0.91 | 0.97 | 1990-2070 0.84, 387-454 0.85, 1271-1362 0.85 | 165/2690 | 0.91 |
| `OAu3jkX8dK4` | 23 | 0.92 | 0.95 | 0.97 | 0.98 | 1281-1360 0.92, 1438-1519 0.94, 468-555 0.95 | 21/1808 | 0.96 |
| `OxuOGLAmuyo` | 1 | 1.00 | 1.00 | 1.00 | 1.00 | 0-28 1.00 | 0/29 | 1.00 |
| `P9U4WcXJ15I` | 3 | 0.97 | 0.97 | 0.99 | 1.00 | 158-209 0.97, 0-68 0.99, 69-157 1.00 | 0/210 | 0.99 |
| `u3gbL1cEEUs` | 2 | 1.00 | 1.00 | 1.00 | 1.00 | 75-160 1.00, 0-74 1.00 | 0/161 | 1.00 |
| `wxDJKxLQ7mk` | 16 | 0.91 | 0.94 | 0.96 | 0.99 | 347-426 0.91, 1066-1137 0.94, 0-87 0.95 | 3/1303 | 0.96 |
| `z3FS2MjdwuA` | 8 | 0.92 | 0.92 | 0.95 | 0.97 | 0-90 0.92, 574-625 0.92, 339-418 0.93 | 1/626 | 0.95 |
| `ZTfbYkwwXiw` | 2 | 1.00 | 1.00 | 1.00 | 1.00 | 75-153 1.00, 0-74 1.00 | 0/154 | 1.00 |

**Entity detector, recount 2026-12-13** (same 18 videos): 99 source terms absent from the output,
nearly every one a spelling the cleaner corrected (Chroniker→Kronecker, Plerex→Playrix,
C-sharp→C#, Friedman→Fridman), not one confirmed loss. OVD-24 turned it from a `[warn]` into an
`[info]` reference list (`missing_entities` stays in the join's stats); with no true positive there
is no recall to measure.

### Triggered routing — `route-e-triggered-routing` (OVD-41)

**Approach notes.** A/B one video: route only triggered sentences (stoplist hit, adjacent dup,
Latin on ru) to agents plus a per-video glossary agent, against the shipped full fan-out.

**Measured 2026-09-04** over every `clean.json` on disk (13 videos, 10078 sentences, `src` vs
`text`): 54.5% byte-identical, 4.5% punctuation/case only, 30.7% pure deletion, 2.1% emptied,
8.1% substitution. "Precision" below means "agrees with Sonnet" — there is no human reference
for route E.

Stoplist precision is BIMODAL: um/uh 100%, ну 99%, короче 99%, собственно 100%, i mean 98%,
как бы 93%, в общем 93%, типа 92%, you know 92% — together 2505 of 4300 stoplist deletions
(58%); вот 59%, like 60%, right 41%, понимаете 41%, okay 39%, kind of 36%, да 35% are context
reads; so 8%, just 5%, actually 0%, то есть 0%, просто 2%, значит 1%, там 12% are correctly
KEPT. Adjacent-dup stutters are only 7% of non-filler deletions — false starts are not
regex-shaped. 41% of substituted tokens are a mapping repeated ≥2× inside one video
(fermulab→fermilab ×4, динамик→dynamic ×10, бачинг→batching ×9, все→всё ×21) — glossary-shaped.

42% of sentences carry NO trigger, and the agent still changed 15.2% of those (649), mostly
commas and name spellings — the miss rate of any "skip untriggered sentences" routing.

Consequences: a deterministic pre-pass on the ≥92% words cuts ZERO spawns (every id must come
back, chunks are cut by count). The spawn-cutting lever is triggered-only routing (~40% fewer
chunks) plus a glossary agent, at the price of the 649. The measurement scripts were
scratchpad-only; re-derive from `clean.json` `src`/`text`.
