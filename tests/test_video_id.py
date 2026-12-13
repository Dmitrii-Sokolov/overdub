"""video_id over every YouTube URL shape a queue line takes, and the copies of its pattern.

Run: .venv-asr/Scripts/python.exe -X utf8 tests/test_video_id.py   (or via pytest)

The id names the workdir, keys the queue's dedupe and is what the route skills address artifacts
by, so one video reaching the pipeline under two spellings must come out as ONE id everywhere:
`workdir.video_id` (the workdir, `cli._read_queue`), `queueview.queue_ids` (the run report)
and the `$ids` block of docs/queue-contract.md (the route skills' gates). A shape only some of
them know splits a video in two without an error anywhere.
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import re
import sys
import tempfile
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_ROOT))

from overdub import queueview, workdir  # noqa: E402
from overdub.cli import _read_queue  # noqa: E402
from overdub.workdir import video_id  # noqa: E402

VID = "a-B_c0D1e2f"          # 11 chars, with both non-alphanumerics a real id may carry

# (url, how a further query parameter joins it)
_SHAPES = [
    (f"https://www.youtube.com/watch?v={VID}", "&"),
    (f"https://www.youtube.com/watch?feature=share&v={VID}", "&"),
    (f"https://youtu.be/{VID}", "?"),
    (f"https://youtu.be/{VID}?t=42", "&"),
    (f"https://www.youtube.com/shorts/{VID}", "?"),
    (f"https://www.youtube.com/embed/{VID}", "?"),
    (f"https://www.youtube.com/live/{VID}", "?"),
    (f"https://www.youtube.com/v/{VID}", "?"),
    (f"https://m.youtube.com/watch?v={VID}", "&"),
    (f"https://music.youtube.com/watch?v={VID}", "&"),
    (f"https://www.youtube-nocookie.com/embed/{VID}", "?"),
    # /live/ and /v/ read the host, and a host is the same host in any letter case, with or
    # without a subdomain or a scheme
    (f"https://www.YouTube.com/live/{VID}", "?"),
    (f"https://WWW.YOUTUBE.COM/v/{VID}", "?"),
    (f"https://youtube.com/live/{VID}", "?"),
    (f"https://www.youtube-nocookie.com/v/{VID}", "?"),
    (f"www.youtube.com/live/{VID}", "?"),
    (f"https://www.youtube.com/live/{VID}/", "?"),
]
URLS = [u for url, sep in _SHAPES for u in (url, f"{url}{sep}list=PLrAXtmErZgOe")]

# No YouTube id to find: other sites, and YouTube pages that are not one video. The two /live/
# and the two /v/ lines of example.com share their first 11 characters after the prefix — read as
# ids they would land in one workdir and the queue would drop the second as a duplicate of the
# first.
NOT_A_VIDEO = [
    "https://vimeo.com/123456789",
    "https://example.com/talks/keynote.mp4",
    "https://example.com/live/conference-2026",
    "https://example.com/live/conference-2027",
    "https://example.com/v/release-notes-1",
    "https://example.com/v/release-notes-2",
    "https://www.youtube.com/playlist?list=PLrAXtmErZgOe",
    "https://www.youtube.com/@somechannel/live",
    "https://www.youtube.com/live/short",
    "https://youtu.be/short",
    # a host that only ends in, starts with or mentions youtube.com is another site
    f"https://notyoutube.com/live/{VID}",
    f"https://my-youtube.com/v/{VID}",
    f"https://www.notyoutube-nocookie.com/live/{VID}",
    f"https://youtube.com.example.com/live/{VID}",
    f"https://example.com/youtube.com/live/{VID}",
    f"https://example.com/go?to=youtube.com/v/{VID}",
    f"https://example.com/go?to=https://www.youtube.com/live/{VID}",
    # a /live/ or /v/ segment longer than an id is a page name, not an id cut at 11 characters
    "https://www.youtube.com/live/streamname2026",
    "https://www.youtube.com/live/streamname2027",
    f"https://www.youtube.com/v/{VID}x",
    f"https://www.youtube.com/live/{VID}-2?feature=share",
]


@pytest.mark.parametrize("url", URLS)
def test_every_youtube_url_shape_gives_the_same_id(url: str) -> None:
    assert video_id(url) == VID


@pytest.mark.parametrize("url", NOT_A_VIDEO)
def test_a_url_without_a_youtube_id_is_hashed(url: str) -> None:
    assert video_id(url) == hashlib.sha1(url.encode("utf-8")).hexdigest()[:11]


def test_urls_without_an_id_keep_apart() -> None:
    assert len({video_id(u) for u in NOT_A_VIDEO}) == len(NOT_A_VIDEO)


# --- the queue ------------------------------------------------------------------
def _queue(tmp: str, lines: list[str]) -> Path:
    q = Path(tmp) / "queue.txt"
    q.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return q


def test_read_queue_takes_a_live_link_and_a_watch_link_as_one_video() -> None:
    live = f"https://www.youtube.com/live/{VID}"
    with tempfile.TemporaryDirectory() as d:
        q = _queue(d, [live, f"https://www.youtube.com/watch?v={VID}"])
        with contextlib.redirect_stdout(io.StringIO()):
            assert _read_queue(q) == [live]


def test_read_queue_takes_a_live_link_with_a_capitalised_host_as_the_same_video() -> None:
    live = f"https://www.YouTube.com/live/{VID}"
    with tempfile.TemporaryDirectory() as d:
        q = _queue(d, [live, f"https://www.youtube.com/watch?v={VID}"])
        with contextlib.redirect_stdout(io.StringIO()):
            assert _read_queue(q) == [live]


def test_queue_ids_drops_a_line_video_id_hashes() -> None:
    with tempfile.TemporaryDirectory() as d:
        assert queueview.queue_ids(_queue(d, [*NOT_A_VIDEO, URLS[0]])) == [VID]


def test_queue_ids_reads_every_shape_as_the_same_video() -> None:
    with tempfile.TemporaryDirectory() as d:
        assert queueview.queue_ids(_queue(d, URLS)) == [VID]
        for url in URLS:
            assert queueview.queue_ids(_queue(d, [url])) == [VID], url


def test_queue_order_dedupes_but_keeps_first_position() -> None:
    with tempfile.TemporaryDirectory() as d:
        q = _queue(d, ["https://youtu.be/vid00000001", "# comment", "",
                       "https://www.youtube.com/watch?v=vid00000002",
                       "https://www.youtube.com/watch?v=vid00000001"])
        assert queueview.queue_ids(q) == ["vid00000001", "vid00000002"]


def test_queueview_holds_no_pattern_of_its_own() -> None:
    # Read from the source: `re` caches compiled patterns, so two modules compiling the same
    # string hold the same object and an identity check passes on a copy.
    assert "{11}" not in Path(queueview.__file__).read_text(encoding="utf-8")


def test_the_ids_block_of_the_queue_contract_carries_the_same_pattern() -> None:
    doc = (_ROOT / "docs" / "queue-contract.md").read_text(encoding="utf-8")
    assert re.findall(r"^\$ytId = '([^']+)'$", doc, re.MULTILINE) == [workdir._YT_ID.pattern]
    # -cmatch, because -match ignores case and would read an id out of a line video_id hashes
    assert "$_ -cmatch $ytId" in doc


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
