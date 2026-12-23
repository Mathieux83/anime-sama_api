from collections.abc import Sequence
from logging import LogRecord
from typing import Literal

from ..site_http import _redact_urls

Reaction = Literal["continue", "retry", ""]

how_to_react: dict[Reaction, Sequence[str]] = {
    "continue": (
        "[Errno 61] Connection refused",
        "Remote end closed connection without response",
        "HTTPError 404: Not Found",
        "Unsupported URL",
        "[Errno 7] No address associated with hostname",
        "[Errno 11002] getaddrinfo failed",
    ),
    "retry": (
        "Unable to download webpage: HTTP Error 522",
        "unable to download video data: HTTP Error 416",
        "HTTPError 500: Internal Server Error",
        "The read operation timed out",
        "Waiting for vidmoly",  # Custom error msg to tell the downloader to retry
        "TransportError('timed out')",
        "[Errno 54] Connection reset by peer",
        "[Errno 104] Connection reset by peer",
        "HTTPError 503: Service Temporarily Unavailable",
        "[Errno 32] Broken pipe",
        "[Errno 101] Network is unreachable",
        "[Errno 51] Network is unreachable",
        "[Errno 2] No such file or directory",
    ),
}


def reaction_to(msg: str | None) -> Reaction:
    if msg is None:
        return "continue"

    for reaction, error_msgs in how_to_react.items():
        for error_msg in error_msgs:
            if error_msg in msg:
                return reaction
    return ""


def _redact_value(value: object) -> object:
    text = str(value)
    redacted = _redact_urls(text)
    return redacted if redacted != text else value


def _redact_record_urls(record: LogRecord) -> None:
    """Strip userinfo/query/fragment from URLs in a yt-dlp record.

    yt-dlp logs the player URL verbatim (``Extracting URL: ...``), so
    this filter is the last gate before its INFO/WARNING/ERROR lines
    reach a handler. ``msg`` may be a non-str and the URL may ride in
    ``args`` instead of the format string; both are redacted in
    place, only when they actually change.
    """
    if not isinstance(record.msg, str):
        redacted = _redact_value(record.msg)
        if redacted is not record.msg:
            record.msg = redacted
            record.args = ()
        return
    record.msg = _redact_urls(record.msg)
    if isinstance(record.args, dict):
        record.args = {key: _redact_value(value) for key, value in record.args.items()}
    elif record.args:
        record.args = tuple(_redact_value(arg) for arg in record.args)


def ydl_log_filter(record: LogRecord) -> bool:
    if record.filename != "YoutubeDL.py":
        return True
    text = str(record.msg)

    match record.levelname:
        case "WARNING":
            keep = all(
                msg not in text
                for msg in (
                    "Falling back on generic information extractor",
                    "Live HLS streams are not supported by the native downloader.",
                )
            )
        case "ERROR":
            keep = not reaction_to(text)
        case _:
            keep = True
    if keep:
        _redact_record_urls(record)
    return keep


# Compatibility alias: the pre-rename name keeps working.
YDL_log_filter = ydl_log_filter
