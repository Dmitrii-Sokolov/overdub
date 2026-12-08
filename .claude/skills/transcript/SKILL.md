---
name: transcript
description: "Download a YouTube video and produce a plain-text transcript with paragraphs, rough timecodes and speaker labels: work/<id>/transcript.md. One command, no LLM: download (audio only) → Parakeet transcribe → diarize → render. The text stays in the video's own language and is not cleaned or translated. Trigger on '/transcript <URL>', 'расшифруй видео', 'скачай и сделай транскрипцию', 'транскрипт со спикерами', 'transcribe this video'. For filler-free readable text use overdub-clean (route E); for a dub use overdub-sonnet-batch."
---

# transcript — URL → `work/<id>/transcript.md`

Argument: a YouTube URL (several URLs: run once per URL, or put them in a queue file and use
`--batch FILE` instead of the URL).

```powershell
.venv-asr\Scripts\python.exe -X utf8 -m overdub <URL> --transcribe-only
```

Run it from the repo root. The tool is resumable: finished stages print `[skip]`, so re-running
only re-renders the file. On a video whose dub has shipped the audio is fetched again first — its
`source.wav` went with the cleanup after mux — and nothing else is redone. `--force` redoes the transcribe as well, except on a video that already
has a `translation.json`: there the run refuses that video and says why, because a re-decode would
make the next dubbing run discard the translation and the dub. Run without `--force` to
re-render; only if a fresh decode is worth the dub, delete `translation.json` first.

## What comes out

`work/<id>/transcript.md`: title, a line `Duration: H:MM:SS · N speakers`, a line `channel (N subscribers) · date ·
views · likes · comments` (each part only if the video has it), the video's link, then the uploader's description verbatim
under `## Description` (it usually carries chapter timecodes and the speaker list; absent when the
video has none), then `## Transcript` with the paragraphs. The video's chapters, when it has them,
are `### title [t]` headings inside the transcript. A paragraph breaks on a
pause of 1 s or more, on 900 characters, and always on a change of speaker. With several speakers
each change opens with `**Speaker N** [t]`; with one speaker there are no labels and a `**[t]**`
timecode appears every two minutes. `N` is the diarization id (from 0), not a name. The header's
count is of participants: a speaker under `MAIN_SHARE` of the words (`overdub/stages/diarize.py`;
a news clip, a quoted guest) keeps its label in the body and is not counted.

Next to it: `sentences.json` (every sentence with `speaker`, `start`, `end`), `diar.json` (raw
speaker segments) and `source.wav`. A video that already has a translation and more than one
speaker keeps its `sentences.json`, translation and dub: its cut goes to `transcript_view.json`
instead, and no `diar.json` appears.

## After the run

Report in Russian, briefly: the path to `transcript.md`, duration, number of speakers, and any
`[warn]` the run printed (for example uncovered speech spans). Do not paste the transcript into the
chat.

## Limits

- Speaker labels are whatever the diarizer returned; nothing here checks them against the audio.
  Say so if the user relies on them.
- A video without speech gets a document that says `_No speech detected._`.
- Not a dubbing route: the language is not forced to English, and nothing is translated.
