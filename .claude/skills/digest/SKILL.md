---
name: digest
description: "One or more sources → one Russian digest: videos and audio (YouTube URLs, video and audio links from other sites such as Vimeo, a podcast episode or a direct .mp3 link, local media files) and texts (pasted text, a .txt / .md / .pdf file, a link to an article). A short top saying what the material is and its main points, then the complete list of its ideas grouped by meaning, each with what it rests on and where it stands (a timecode, a page, a heading), with the strongest checkable claims and due forecasts checked against today's date. Several sources make one aggregated report, not a digest each. Videos and audio go through the transcript pass, texts are read directly; applies the digest prompt, saves digests/<date>-<id>.md for a YouTube video or digests/<date>-<slug>.md for anything else. Trigger on '/digest <URL, file or text> ...', 'сделай выжимку видео', 'выжимка по ссылке', 'выжимка статьи', 'выжимка этого pdf', 'общий отчёт по этим видео', 'что нового в этом видео', 'digest this video', 'digest this article'. For the bare transcript use transcript; for the digest read aloud use audio-digest; for a dub use overdub-sonnet-batch."
---

# digest — videos and texts → one digest

Arguments: one or more inputs, each one of:
- a YouTube URL;
- a URL of a video or audio on another site: Vimeo, a podcast episode, a direct link to an `.mp3`;
- a path to a local media file;
- a path to a `.txt`, `.md` or `.pdf` file;
- a URL of an article;
- pasted text.

Every input keeps its position in the arguments as its number `<n>`: the scratchpad file names and
the lines under the digest use it, and so does the source list of a digest of several sources.

## Steps

1. **Resolve each input.** The same id given twice counts once.
   - **What an input is.** An argument that starts with `http://` or `https://` is a URL. A
     single-line argument that names a file on disk, or ends in a file extension, is a path. Anything
     else, a paragraph, several or a whole pasted article, is pasted text; one pasted block is one
     input.
   - A URL whose host is `youtube.com` or `youtube-nocookie.com` (any subdomain: `www.`, `m.`,
     `music.`) or `youtu.be` is YouTube. The regex of `docs/queue-contract.md` §1 is applied to
     these URLs only: its `v=` and `/embed/` forms match other sites too, and would turn their
     pages into made-up YouTube ids.
     A match becomes `https://www.youtube.com/watch?v=<id>`, the id taken with that regex, so no
     `&list=`, timestamp or tracking tail reaches the queue file. A YouTube URL the regex misses
     (a channel, a playlist, a `/@name/live` page) is dropped and named in the final report, with
     no yt-dlp call.
   - Any other URL is asked of yt-dlp, from the repo root, with the tool's timeout at 60 s.
     `yt-dlp` is `.venv-asr\Scripts\yt-dlp.exe` when it exists, else the one on PATH; with
     neither, the URL is dropped and named in the final report.

     ```powershell
     & <yt-dlp> --simulate --dump-json "<url>" 2>&1
     ```

     A JSON line came back (the first one counts when several do) and the URL is media in two
     cases. Its `extractor` is neither `generic` nor `html5`, and its `webpage_url` is on the same
     site as the URL given: the same registrable domain, so a short link or a redirect inside one
     site (`vm.tiktok.com` → `www.tiktok.com`) counts. Or its `extractor` is `generic` with
     `"direct": true`, a direct link to a media file (`https://…/episode.mp3`). A media URL goes to
     step 2 as it was given.

     yt-dlp answered with an `ERROR:` that says the media cannot be fetched: it names `DRM`, says
     `No video formats found`, or asks for a login (`logged-in`, `--cookies`), as a `vimeo.com`
     page does. That URL is media that cannot be downloaded: it gets no WebFetch, and the final
     report names it with the next step: download the file by hand and give its path, which goes
     to step 3 and through `--transcribe-file`. One exception comes first: a `vimeo.com/<id>` page
     that asks for a login is asked of yt-dlp once more as `https://player.vimeo.com/video/<id>`,
     which extracts without one (measured 2026-12-13, yt-dlp 2026.12.06). When that answers as
     media, the player link goes to step 2 in its place; when it fails too, the page is media
     that cannot be downloaded.

     Everything else is an article, read in step 4:
     - any other failed extraction, whatever extractor its error names: `ERROR: [Substack] …` and
       the like come from text posts on Substack, Reddit or X;
     - `html5`, and `generic` without `"direct": true`: a player embedded in the page. A page with
       its own audio reading (`https://sive.rs/hellyeah`) answers `html5`;
     - another site's player embedded in the page, which answers with a `webpage_url` on that
       site's domain;
     - the timeout.
   - A path to a `.txt`, `.md` or `.pdf` file is a text, read in step 4. One that does not exist, or
     is empty (zero bytes, or a text file with nothing but whitespace), is rejected: the final
     report names it, it gets no digest, and the other inputs carry on.
   - A local media file with a YouTube id in its name (`Title [<11 chars>].mkv`, the name yt-dlp
     and overdub give) becomes `https://www.youtube.com/watch?v=<id>`. An existing `work/<id>/` is
     reused: its `sentences.json` spares the ASR pass, but only its `source.wav` spares the network
     — a workdir whose `source.wav` a `work/` cleanup took fetches the audio from YouTube again.
     Without a workdir, the audio comes from YouTube. The file's path is kept beside the URL: the
     frames of step 4 come from it, while the digest is still named by the id.
   - A local media file with no id goes to step 3.
   - Pasted text is a text, read in step 4.
2. **Transcripts for every YouTube video and every media URL**, in one pass, so the models load
   once. From the repo root, with the URLs in a queue file in the scratchpad:

   ```powershell
   .venv-asr\Scripts\python.exe -X utf8 -m overdub --batch <queue file> --transcribe-only
   ```

   Each video gets `work/<id>/transcript.md`. A media URL off YouTube has no YouTube id: its
   `<id>` is what `overdub.workdir.video_id` makes of the queue line, usually a hash of the URL.
   Take it from the code, never by eye, because a URL with `v=` or `/embed/` and 11 characters
   after it gets an id from those:

   ```powershell
   .venv-asr\Scripts\python.exe -X utf8 -c "import sys; from overdub.workdir import video_id; print(video_id(sys.argv[1]))" "<url>"
   ```

   A finished dub stays intact: the run adds
   `transcript_view.json` beside it and leaves the translation and the MKV alone. Do not add
   `--force`: a dubbed video refuses it and fails. Collect every
   `[warn]`; off YouTube, one after the `[audio]` line says the host had no audio-only format and
   a video stream was fetched for its audio. If a local file's video is gone from YouTube, treat
   that file as having no id. A media URL off YouTube whose download fails (no format, DRM, a
   login) goes into the final report with the next step of step 1: download the file by hand and
   give its path. Any other failure goes into the final report and the rest carry on.
3. **Transcripts for files with no id**, one command per file. First, any video whose download
   failed in step 2 but whose `work/<id>/transcript.md` is on disk from an earlier run keeps that
   transcript, URL or file alike: use it as it is and name the failed download in the final report.
   Only a file without one comes here.

   ```powershell
   .venv-asr\Scripts\python.exe -X utf8 -m overdub --transcribe-file "<path>" --out "<scratchpad>\<n>-<stem>.transcript.md"
   ```

   `<n>` is the input's position in the arguments, so two files with one name from different
   folders do not overwrite each other.

   This route reads the first audio track and gives no speaker labels. Its header carries what the
   container says about itself: `Title:`, `Artist:`, `Album:`, `Date:` and `Comment:` lines from
   the format tags (a long comment under `## Comment` instead), and the container's chapters
   become `### [t] title` headings in the text. The date is whatever the tagger wrote. A file
   with no tags gets none of these lines, and a `[warn]` says when ffprobe could not read the file
   at all. For a file whose id has a workdir, take the title, channel and date from `work/<id>/source.info.json` or
   `work/<id>/source.mkv.info.json`, whichever exists. A date the user stated counts; the date the
   file has on disk does not, it says nothing about publication.
4. **Read** every transcript and every text in full, paging with `offset`/`limit` where needed.
   - A transcript's header gives the title, duration, speakers, channel, publication date,
     popularity and link; the description and chapters follow it. A transcript that says
     `_No speech detected._` drops out and is named in the final report, unless it belongs to a
     local video file whose frames step below returns frames (slides under music): that source
     stays and is digested from its frames alone.
   - Pasted text is already here. A `.txt` or `.md` file is read with Read.
   - A `.pdf` is read with Read, never with `pdftotext` or another outside tool. Read without
     `pages` returns a PDF of up to 10 pages whole; a longer one comes back as pages 1–10 with a
     line saying how many pages it has. The rest is read with `pages`, at most 20 per call, up to
     page 100. A PDF of more than 100 pages: ask the user how to proceed and wait for the answer,
     cutting nothing on your own. Read hands over a scan's pages as images too; ask the user for
     the text only when the pages cannot be read. The page of a `[с. N]` is the page as Read
     counts it, from 1, not the number printed on the page.
   - An article is fetched with WebFetch, asking for every claim, argument and example of the
     article paragraph by paragraph in its order, its headings as Markdown headings, and its title,
     author and publication date. WebFetch's model retells a page and refuses to copy it verbatim,
     so a request for the unchanged text comes back as a short summary. A page that gives
     no article (a paywall, a page built by JavaScript, an error) drops out: the final report names
     it and asks for the text to be pasted. There is no browser automation.
   - A text's title, author and date come from the text itself: its title page, byline or first
     heading. A date the user stated counts; the date a file has on disk does not.
   - A PDF's place is its page, whatever headings its pages show. Another text's headings, for
     `[§ …]`, are its Markdown headings (lines opening with `#`), in a file, in pasted text or in
     the article as WebFetch returns it; such a text without them gets no place marks.

   **Frames of a local video.** What a talk shows and does not say (a slide, code, a chart on
   screen) is read off its frames. Every local media file gets this step, the ones with a
   YouTube id in their name included; a YouTube URL and a media URL off YouTube do not, their
   pass fetches the audio only. One command per file, from the repo root:

   ```powershell
   .venv-asr\Scripts\python.exe -X utf8 scripts\frames.py "<path>" --out "<scratchpad>\<n>-<stem>"
   ```

   - The script picks the frames itself: the scene changes ffmpeg finds, no two kept frames
     closer than 20 s (the higher scene score wins), at most 30, the best scores kept. Fewer than
     5 after that: an even grid instead, a frame every `max(duration / 20, 20 s)`. Each frame is a
     JPEG at most 1280 px wide.
   - `frames.json` in that folder lists them: `t_sec`, `clock`, `file`, `score` (`null` for a
     grid frame). Read the files it lists with Read, not every JPEG in the folder: an earlier run
     into the same folder may have left others.
   - An empty list with exit code 0 means the file has no picture (audio only, or a cover image
     alone): the step is skipped for it. A frame ffmpeg could not cut is left out with a `[warn]`,
     the rest are kept. An error exit (no ffmpeg, or a video stream that gave no frame at all)
     goes into the final report, and that source is digested from its speech alone.
   - Who reads them: with a single input, this session reads the frames itself. With several,
     one `Agent` per file with frames, the same model, given the folder; it returns one text note
     per frame, opening with the frame's `clock`: what is on screen that the reader needs, text
     on a slide written out. No outside vision service is used.
   - The frames stay in the scratchpad: never copied to `work/` or `digests/`.

   If no transcript, no text and no frames remain, write no digest.
5. **Apply the prompt** in `prompt.md` beside this file, treating the transcripts and texts as the
   attached text. Read `prompt.md` fresh each run: it is the one place the wording lives. Today's
   date comes from the session environment. Speaker labels are navigation, not content: the digest
   names a person, never `Speaker 2`.

   The prompt's first step, the working list of everything the talk holds in its own order, is a
   file: write it with Write to `<scratchpad>\<n>-<id, stem or slug>.ideas.md`, one line per idea,
   support or other stretch, each with its place (timecode, page or heading) when the source has
   one, before grouping anything. What a frame shows goes into the same file in its place in
   time, marked as a frame (`кадр 12:34`), so the reconciliation does not lose it.
   The reconciliation step reads that file back line by line.
   A working list kept only in the head is how a grouped digest loses ideas without anyone seeing.
   When the transcripts and texts together will not fit in the session, give each to its own
   `Agent` to write that file and return its path with the claims and forecasts worth checking;
   the grouping, the checks of step 6 and the reconciliation happen here, once. A source with
   frames hands its `Agent` the frame notes of step 4 with its transcript (the notes the frames
   `Agent` returned, or, when this session read the frames, notes it writes the same way), and
   the `Agent` puts them into the file as `кадр` lines in their place in time.
6. **The checks use WebSearch**, within the prompt's cap. A check line carries a link only when a
   search was actually run for it; otherwise it says «(по памяти)».
   A claim about biological or chemical weapons is never searched: its check is written from
   memory and marked «(по памяти)». WebSearch refuses such queries anyway, and the owner prefers an
   answer from memory to a search on the topic.
7. **Save** with Write, then print the same text in the chat:
   - one YouTube video: `digests/<YYYY-MM-DD>-<id>.md`;
   - anything else: `digests/<YYYY-MM-DD>-<slug>.md`, with today's date and a short Latin slug.
     For one media URL off YouTube the slug comes from the title in its transcript header, never
     from the hash its workdir is named by. For one text the slug comes from its title, else from
     its file name; pasted text with no title, and a digest of several sources, get a slug naming the topic. When that file exists
     already, the name gets `-2` (then `-3`, and so on); look with Glob right before the Write,
     because Write overwrites without a word. Glob's `path` is the `digests` folder itself: from
     the repo root Glob skips gitignored paths and finds nothing there.

   `digests/` is at the repo root, never under `work/`: a cleanup may empty `work/` at any moment,
   and a digest judged as of its date cannot be regenerated later.

## After the run

The digest itself is the answer. Under it, one line each, in Russian: the path to the digest (or
that none was written), then one line per source, opening with its number `<n>` when the run had
several inputs:
- a video: the duration and speaker count from its transcript header and any `[warn]`; for a
  local video file also how many frames were read, «кадров: N», or that it had none;
- a text: what it is (pasted text, the file's path, the article's URL); for a PDF of more than 10
  pages, how many of its pages were read, «прочитано N из M стр.»;
- an article: also that its text came through WebFetch and may have been shortened, and, for a
  long article, the offer to paste its text for a full reading.

Then every input that was dropped or rejected, with the reason.

## Limits

- The digest is written in Russian whatever the source's language; quotes and terms stay as said
  or written.
- The transcript is ASR output without cleanup: a name or a number may be misheard, and a
  dropped «not» can turn a sentence around. The prompt says what to do with such a spot.
- Timecodes come from the transcript's speaker turns and section headings, so a long turn places
  an idea only roughly. A frame's timecode is the frame's own.
- Frames are read for local video files only: a YouTube video or another media URL is digested
  from its speech alone. At most 30 frames per video, so a talk with more slides than that is
  read only in part.
- A text has no timecodes and no speakers: its places are pages and headings, and a text with
  neither has none.
- WebFetch hands over a retelling of an article, not its text, and may shorten it: a digest of a
  long one may miss ideas the page holds.
- A PDF is read to page 100 at most; more needs the user's separate consent.
- Several speakers (interview, panel): the diarizer's ids are not names. Name a speaker only when
  the title or description names the guests and the transcript makes the match plain; otherwise do
  not attribute the claim. The description is the uploader's text, not a checked source: its
  timecodes and names can be wrong too.
- Views, likes and comments are the figures from the day the video was fetched, not today's.
