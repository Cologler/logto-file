from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from rich.color import ColorSystem
from rich.console import Console
from rich.style import Style

TIMESTAMP_STYLE = Style(color='cyan')
_COLOR_SYSTEMS: dict[str, ColorSystem] = {
    'standard': ColorSystem.STANDARD,
    '256': ColorSystem.EIGHT_BIT,
    'truecolor': ColorSystem.TRUECOLOR,
    'windows': ColorSystem.WINDOWS,
}


@dataclass(frozen=True, slots=True)
class LineSegment:
    label: str | None
    body: bytes


def format_timestamp(moment: datetime) -> str:
    return f'[{moment:%H:%M:%S}.{moment.microsecond // 1000:03d}]'


def _split_lines(chunk: bytes) -> list[bytes]:
    lines: list[bytes] = []
    start = 0

    while start < len(chunk):
        newline = chunk.find(b'\n', start)

        if newline == -1:
            lines.append(chunk[start:])
            break

        lines.append(chunk[start : newline + 1])
        start = newline + 1

    return lines


class TimestampStream:
    """Prefix each LF-delimited line with a plain timestamp while capturing segments for echo."""

    def __init__(
            self,
            read_chunk: Callable[[int], bytes],
            now: Callable[[], datetime] = datetime.now,
            *,
            capture_segments: bool = False,
        ) -> None:  # fmt: skip  # Preserve the project's multiline parameter indentation.
        self._read_chunk = read_chunk
        self._now = now
        self._capture_segments = capture_segments
        self._at_line_start = True
        self._pending_segments: list[LineSegment] = []

    def read(self, size: int) -> bytes:
        chunk = self._read_chunk(size)

        if not chunk:
            self._pending_segments = []
            return b''

        segments: list[LineSegment] = []
        plain_parts: list[bytes] = []

        for part in _split_lines(chunk):
            if self._at_line_start:
                label = format_timestamp(self._now())
                segments.append(LineSegment(label, part))
                plain_parts.append(f'{label} '.encode('ascii'))
            else:
                segments.append(LineSegment(None, part))

            plain_parts.append(part)
            self._at_line_start = part.endswith(b'\n')

        if self._capture_segments:
            self._pending_segments = segments

        return b''.join(plain_parts)

    def take_segments(self) -> list[LineSegment]:
        segments = self._pending_segments
        self._pending_segments = []
        return segments


def echo_segments(
        segments: list[LineSegment],
        console: Console,
        write_bytes: Callable[[bytes], None],
    ) -> None:  # fmt: skip  # Preserve the project's multiline parameter indentation.
    """Write timestamped segments to stdout using Rich styling when color is enabled."""

    if not segments:
        return

    color_system = None if console.no_color else _COLOR_SYSTEMS.get(console.color_system or '')

    if color_system is not None and console.legacy_windows and console.file.isatty():
        for segment in segments:
            if segment.label is not None:
                console.print(segment.label, style=TIMESTAMP_STYLE, end='', soft_wrap=True)
                write_bytes(b' ' + segment.body)
            else:
                write_bytes(segment.body)

        return

    parts: list[bytes] = []

    for segment in segments:
        if segment.label is not None:
            rendered = (
                TIMESTAMP_STYLE.render(segment.label, color_system=color_system)
                if color_system is not None
                else segment.label
            )
            parts.append(f'{rendered} '.encode('ascii'))

        parts.append(segment.body)

    write_bytes(b''.join(parts))
