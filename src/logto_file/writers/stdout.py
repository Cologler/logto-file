import os
import sys
from collections.abc import Buffer, Sequence
from typing import IO, Protocol, TextIO

from rich.color import ColorSystem
from rich.console import Console
from rich.style import Style

from ..stream import Chunk, Newline, StreamBlock, Timestamp

TIMESTAMP_STYLE = Style(color='cyan')
_COLOR_SYSTEMS: dict[str, ColorSystem] = {
    'standard': ColorSystem.STANDARD,
    '256': ColorSystem.EIGHT_BIT,
    'truecolor': ColorSystem.TRUECOLOR,
    'windows': ColorSystem.WINDOWS,
}


class _BinaryBuffer(Protocol):
    def write(self, data: Buffer, /) -> int | None: ...

    def flush(self) -> None: ...


def _silence_failed_stdout(stdout: IO[str]) -> None:

    try:
        descriptor = stdout.fileno()

        # Python flushes stdout again at shutdown; redirect the failed descriptor
        # so that flush cannot replace our error exit with status 120.
        with open(os.devnull, 'wb') as sink:
            os.dup2(sink.fileno(), descriptor)

    except OSError, ValueError:
        # Cleanup is best-effort: streams without a usable descriptor must not
        # replace the original echo error with a secondary failure.
        pass


class StdoutWriter:
    """Peer stream writer that echoes typed blocks to stdout with Rich-colored timestamps."""

    def __init__(self, stdout: TextIO | None = None, console: Console | None = None) -> None:
        target = sys.stdout if stdout is None else stdout
        self._stdout: IO[str] = target
        self._buffer: _BinaryBuffer = target.buffer
        self._console = console

    def _get_console(self) -> Console:

        if self._console is None:
            self._console = Console(file=self._stdout, highlight=False, markup=False)

        return self._console

    def _write_raw(self, data: bytes) -> None:

        if not data:
            return

        remaining = memoryview(data)

        while remaining:
            written = self._buffer.write(remaining)

            if written is None or written <= 0:
                raise OSError('Unable to echo input to stdout.')

            remaining = remaining[written:]

        # Flush so downstream readers see live data before EOF, even under redirection.
        self._buffer.flush()

    def _write_timestamp(self, block: Timestamp, pending: list[bytes]) -> None:
        console = self._get_console()
        color_system = None if console.no_color else _COLOR_SYSTEMS.get(console.color_system or '')

        if color_system is not None and console.legacy_windows and console.file.isatty():
            if pending:
                self._write_raw(b''.join(pending))
                pending.clear()

            console.print(block.label, style=TIMESTAMP_STYLE, end='', soft_wrap=True)
            pending.append(b' ')
            return

        rendered = (
            TIMESTAMP_STYLE.render(block.label, color_system=color_system) if color_system is not None else block.label
        )
        pending.append(f'{rendered} '.encode('ascii'))

    def write(self, blocks: Sequence[StreamBlock]) -> None:

        if not blocks:
            return

        try:
            pending: list[bytes] = []

            for block in blocks:
                match block:
                    case Timestamp():
                        self._write_timestamp(block, pending)
                    case Chunk(data=data) | Newline(data=data):
                        pending.append(data)

            if pending:
                self._write_raw(b''.join(pending))

        except OSError:
            # Windows can report a closed pipe as a plain OSError rather than EPIPE.
            _silence_failed_stdout(self._stdout)
            raise

    def close(self) -> None:
        return
