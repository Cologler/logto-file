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


def _encode(block: StreamBlock) -> tuple[bytes, bool]:
    """Return the bytes a block contributes to the file and whether it ends the line."""

    match block:
        case Timestamp():
            return f'{block.label} '.encode('ascii'), False
        case Chunk(data=data):
            return data, False
        case Newline(data=data):
            return data, True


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
        # Bytes in the active file plus bytes queued in _outbox for it; _pending_line is not counted.
        self._size = 0
        self._outbox = bytearray()
        self._directory_touched = False
        # Rotation is only decided at line starts. The current line is in exactly one state:
        #   - line start:  _streaming_line is False and _pending_line is empty.
        #   - undecided:   _pending_line holds the bytes received so far, because the half-line rule needs the
        #                  line length to choose between the active file and a new one.
        #   - streaming:   _streaming_line is True; the file is decided, so bytes are queued until the newline.
        self._streaming_line = False
        self._pending_line = bytearray()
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

    def _rotate(self, day: date, *, create_new: bool = False) -> None:
        self._flush()
        self._close_stream()
        self._prepare_directory()
        opened = self._output.open_log_file(day, self._max_size, create_new=create_new)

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

    def _enqueue(self, data: bytes | bytearray) -> None:
        self._outbox += data
        self._size += len(data)

    def _flush(self) -> None:

        if not self._outbox:
            return

        stream = self._stream

        if stream is None:
            raise RuntimeError('LogFileWriter stream is not open.')

        with memoryview(self._outbox) as view:
            offset = 0

            while offset < len(view):
                # Release the slice even when write() raises, or clearing _outbox later fails with BufferError.
                with view[offset:] as remaining:
                    written = stream.write(remaining)

                if written is None or written <= 0:
                    raise OSError('Unable to write input to the output file.')

                offset += written

        self._outbox.clear()

    def _commit_pending(self) -> None:
        self._enqueue(self._pending_line)
        self._pending_line.clear()

    def _exceeds_half_line_limit(self) -> bool:
        # Half-line rule in integers: size + line / 2 > max_size. An empty file always accepts a line.
        return self._size > 0 and self._size * 2 + len(self._pending_line) > self._max_size * 2

    def _resolve_pending(self, ends_line: bool) -> None:

        if self._exceeds_half_line_limit():
            # The line keeps the day it started on, even if midnight passed while it was arriving.
            if self._active_day is None:
                raise RuntimeError('LogFileWriter stream is not open.')

            self._rotate(self._active_day, create_new=True)
            self._commit_pending()
            self._streaming_line = not ends_line
        elif ends_line:
            self._commit_pending()

    def _begin_line(self, data: bytes, ends_line: bool) -> None:
        day = self._today()

        if self._stream is None or day != self._active_day:
            self._rotate(day)
        elif self._size >= self._max_size:
            self._rotate(day, create_new=True)

        if self._size == 0:
            self._enqueue(data)
            self._streaming_line = not ends_line
        else:
            self._pending_line += data
            self._resolve_pending(ends_line)

    def _accept(self, data: bytes, ends_line: bool) -> None:

        if self._streaming_line:
            self._enqueue(data)
            self._streaming_line = not ends_line
        elif self._pending_line:
            self._pending_line += data
            self._resolve_pending(ends_line)
        else:
            self._begin_line(data, ends_line)

    def write(self, blocks: Sequence[StreamBlock]) -> None:

        if self._closed:
            raise OSError('Cannot write to a closed log.')

        try:
            for block in blocks:
                data, ends_line = _encode(block)

                if data:
                    self._accept(data, ends_line)

            self._flush()
        except OSError as error:
            # A failed batch may be partly on disk. Shutdown must never replay it.
            try:
                self.close(flush=False)
            except OSError as close_error:
                _record_close_error(error, close_error)

            raise

    def close(self, *, flush: bool = True) -> None:

        if self._closed:
            return

        self._closed = True
        close_error: OSError | None = None

        # An unterminated trailing line that never crossed the half-line limit belongs to the active file.
        if flush and self._pending_line and self._stream is not None:
            try:
                self._commit_pending()
                self._flush()
            except OSError as error:
                close_error = _record_close_error(close_error, error)

        self._pending_line.clear()
        self._outbox.clear()
        self._streaming_line = False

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
