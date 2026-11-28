from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

CHUNK_SIZE = 64 * 1024


def format_timestamp(moment: datetime) -> str:
    return f'[{moment:%H:%M:%S}.{moment.microsecond // 1000:03d}]'


@dataclass(frozen=True, slots=True)
class Chunk:
    data: bytes


@dataclass(frozen=True, slots=True)
class Newline:
    data: bytes = b'\n'


@dataclass(frozen=True, slots=True)
class Timestamp:
    moment: datetime

    @property
    def label(self) -> str:
        return format_timestamp(self.moment)


type StreamBlock = Chunk | Newline | Timestamp


class StreamReader(Protocol):
    def read(self) -> list[StreamBlock]: ...


class StreamWriter(Protocol):
    def write(self, blocks: Sequence[StreamBlock]) -> None: ...

    def close(self) -> None: ...


class BlockStreamReader:
    """Read raw input bytes and split strictly on LF into Chunk and Newline blocks."""

    def __init__(self, read_input: Callable[[int], bytes], *, chunk_size: int = CHUNK_SIZE) -> None:

        if chunk_size < 1:
            raise ValueError('chunk_size must be positive.')

        self._read_input = read_input
        self._chunk_size = chunk_size

    def read(self) -> list[StreamBlock]:
        raw = self._read_input(self._chunk_size)

        if not raw:
            return []

        blocks: list[StreamBlock] = []
        start = 0

        while start < len(raw):
            newline_index = raw.find(b'\n', start)
            segment_end = len(raw) if newline_index == -1 else newline_index
            segment = raw[start:segment_end]

            if segment:
                blocks.append(Chunk(segment))

            if newline_index == -1:
                break

            blocks.append(Newline())
            start = newline_index + 1

        return blocks


class TimestampStreamReader:
    """Wrap a StreamReader to inject Timestamp blocks at LF-delimited line starts."""

    def __init__(self, source: StreamReader) -> None:
        self._source = source
        self._at_line_start = True
        self._last_moment = datetime.now()

    def _clamp_moment(self, moment: datetime) -> datetime:
        self._last_moment = max(self._last_moment, moment)
        return self._last_moment

    def read(self) -> list[StreamBlock]:

        while incoming := self._source.read():
            blocks: list[StreamBlock] = []

            for block in incoming:
                match block:
                    case Chunk(data=data):
                        if not data:
                            continue

                        if self._at_line_start:
                            blocks.append(Timestamp(self._clamp_moment(datetime.now())))
                            self._at_line_start = False

                        blocks.append(block)
                    case Newline():
                        if self._at_line_start:
                            blocks.append(Timestamp(self._clamp_moment(datetime.now())))

                        blocks.append(block)
                        self._at_line_start = True
                    case Timestamp(moment=moment):
                        clamped = self._clamp_moment(moment)
                        blocks.append(block if clamped == moment else Timestamp(clamped))
                        self._at_line_start = False

            if blocks:
                return blocks

        return []


def _attach_error_notes(target: BaseException, secondary: BaseException) -> None:
    message = str(secondary)

    if message:
        target.add_note(message)

    for note in getattr(secondary, '__notes__', ()):
        target.add_note(note)


def copy_stream(reader: StreamReader, writers: Sequence[StreamWriter]) -> None:
    """Read typed blocks from reader and dispatch each batch to all peer writers."""
    primary_error: BaseException | None = None

    try:
        while blocks := reader.read():
            for writer in writers:
                writer.write(blocks)

    except BaseException as error:
        primary_error = error
        raise
    finally:
        close_failure: OSError | None = None

        for writer in writers:
            try:
                writer.close()
            except OSError as close_error:
                if primary_error is not None:
                    _attach_error_notes(primary_error, close_error)
                elif close_failure is None:
                    close_failure = close_error
                else:
                    _attach_error_notes(close_failure, close_error)

        if primary_error is None and close_failure is not None:
            raise close_failure
