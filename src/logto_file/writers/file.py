from collections.abc import Callable, Sequence
from datetime import date
from typing import BinaryIO

from ..storage import OutputDir
from ..stream import Chunk, Newline, StreamBlock, Timestamp


def _record_close_error(current: OSError | None, error: OSError) -> OSError:

    if current is None:
        return error

    message = str(error)

    if message:
        current.add_note(message)

    for note in getattr(error, '__notes__', ()):
        current.add_note(note)

    return current


class LogFileWriter:
    """Peer stream writer persisting typed blocks to daily- and size-rotated files in OutputDir."""

    def __init__(
            self,
            output: OutputDir,
            max_size: int,
            today: Callable[[], date] = date.today,
        ) -> None:  # fmt: skip  # Preserve the project's multiline parameter indentation.

        if max_size < 1:
            raise ValueError('max_size must be positive.')

        self._output = output
        self._max_size = max_size
        self._today = today
        self._stream: BinaryIO | None = None
        self._active_day: date | None = None
        self._size = 0
        self._directory_touched = False
        self._closed = False

    def _prepare_directory(self) -> None:

        if self._directory_touched:
            return

        self._directory_touched = True
        self._output.ensure()
        self._output.cleanup_compressed_duplicates()

    def _close_stream(self) -> None:

        if self._stream is None:
            return

        stream = self._stream
        self._stream = None
        self._active_day = None
        self._size = 0
        stream.close()

    def _rotate(self, day: date) -> BinaryIO:
        self._close_stream()
        self._prepare_directory()
        opened = self._output.open_log_file(day, self._max_size)

        try:
            self._output.prune_log_files(current=opened.path)
        except BaseException as error:
            try:
                opened.stream.close()
            except OSError as cleanup_error:
                error.add_note(f'Closing {opened.path.name} also failed: {cleanup_error}')

            # Retention may fail on Windows when a reader holds an old file open.
            # Do not leave an empty new sequence behind, or remove an existing log.
            if opened.is_new:
                try:
                    opened.path.unlink(missing_ok=True)
                except OSError as cleanup_error:
                    error.add_note(f'Removing empty {opened.path.name} also failed: {cleanup_error}')

            raise

        self._stream = opened.stream
        self._active_day = day
        self._size = opened.size
        return opened.stream

    def _write_bytes(self, data: bytes) -> None:
        offset = 0
        stream = self._stream

        while offset < len(data):
            current_day = self._today()

            if stream is None or current_day != self._active_day or self._size >= self._max_size:
                stream = self._rotate(current_day)

            count = min(len(data) - offset, self._max_size - self._size)
            written = stream.write(memoryview(data)[offset : offset + count])

            if written is None or written <= 0:
                raise OSError('Unable to write input to the output file.')

            offset += written
            self._size += written

    def write(self, blocks: Sequence[StreamBlock]) -> None:

        if not blocks:
            return

        parts: list[bytes] = []

        for block in blocks:
            match block:
                case Timestamp():
                    parts.append(f'{block.label} '.encode('ascii'))
                case Chunk(data=data) | Newline(data=data):
                    parts.append(data)

        self._write_bytes(b''.join(parts))

    def close(self) -> None:

        if self._closed:
            return

        self._closed = True
        close_error: OSError | None = None

        try:
            self._close_stream()
        except OSError as error:
            close_error = _record_close_error(close_error, error)

        if not self._directory_touched:
            try:
                self._prepare_directory()
                self._output.prune_log_files()
            except OSError as error:
                close_error = _record_close_error(close_error, error)

        try:
            self._output.compress_old_logs()
        except OSError as error:
            close_error = _record_close_error(close_error, error)

        if close_error is not None:
            raise close_error
