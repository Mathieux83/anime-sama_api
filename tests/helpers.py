"""Shared test doubles: a sleep recorder and a fake YoutubeDL."""

from collections.abc import Awaitable, Callable, Iterable
from pathlib import Path
from typing import Any, ClassVar, Self

from yt_dlp.utils import DownloadError

FAKE_PAYLOAD = b"fake-video-bytes"


def make_sleep_recorder() -> tuple[list[float], Callable[[float], Awaitable[None]]]:
    """Return (delays, sleep): the sleep double records instead of waiting."""
    delays: list[float] = []

    async def fake_sleep(delay: float) -> None:
        delays.append(delay)

    return delays, fake_sleep


def make_fake_youtube_dl(
    *, payload: bytes = FAKE_PAYLOAD, failing_urls: Iterable[str] = ()
) -> type[Any]:
    """Fake YoutubeDL at the downloader module seam.

    Records the params it was constructed with, writes ``payload`` to the
    file named by ``outtmpl`` (``%(ext)s`` resolved to ``mp4``, like a real
    yt-dlp run) and returns exit code 0. URLs in ``failing_urls`` raise
    ``DownloadError("Unsupported URL: ...")`` instead, which the downloader
    treats as a non-retryable failure for that player.
    """
    failing = set(failing_urls)

    class FakeYoutubeDL:
        instances: ClassVar[list[Any]] = []

        def __init__(self, params: dict[str, Any]) -> None:
            self.params = params
            self.urls: list[str] = []
            FakeYoutubeDL.instances.append(self)

        def __enter__(self) -> Self:
            return self

        def __exit__(self, *exc_info: object) -> bool:
            return False

        def download(self, urls: list[str]) -> int:
            self.urls = list(urls)
            for url in self.urls:
                if url in failing:
                    raise DownloadError(f"Unsupported URL: {url}")
            target = Path(self.params["outtmpl"].replace("%(ext)s", "mp4"))
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(payload)
            for hook in self.params.get("progress_hooks", []):
                hook(
                    {
                        "status": "downloading",
                        "downloaded_bytes": len(payload),
                        "total_bytes": len(payload),
                    }
                )
            return 0

    return FakeYoutubeDL
