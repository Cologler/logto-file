import re
from collections.abc import Callable
from datetime import date
from pathlib import Path
from typing import BinaryIO

CHUNK_SIZE = 64 * 1024


def _log_files(directory: Path) -> list[tuple[date, int, Path]]:
    pattern = re.compile(r'(\d{4}-\d{2}-\d{2})\.(\d{6}|[1-9]\d{6,})\.log(?:\.zst)?', re.ASCII)
    files: list[tuple[date, int, Path]] = []

    for path in directory.iterdir():
        match = pattern.fullmatch(path.name)

        if match is None or path.is_symlink() or not path.is_file():
            continue

        try:
            log_day = date.fromisoformat(match[1])
        except ValueError:
            continue

        index = int(match[2])

        if index > 0:
            files.append((log_day, index, path))

    return files


def _cleanup_compressed_duplicates(files: list[tuple[date, int, Path]]) -> list[tuple[date, int, Path]]:
    compressed_keys = {(day, index) for day, index, path in files if path.suffix == '.zst'}

    if not compressed_keys:
        return files

    retained: list[tuple[date, int, Path]] = []

    for entry in sorted(files):
        day, index, path = entry

        if path.suffix == '.log' and (day, index) in compressed_keys:
            path.unlink()
            continue

        retained.append(entry)

    return retained


def _prune(files: list[tuple[date, int, Path]], max_files: int, current: Path | None = None) -> None:
    candidates = sorted(entry for entry in files if entry[2] != current)

    # Always retain the open file, including when the local clock moves backward.
    for _, _, path in candidates[: max(0, len(files) - max_files)]:
        path.unlink()


def _open_file(
        directory: Path,
        day: date,
        max_size: int,
        max_files: int,
    ) -> tuple[BinaryIO, int]:  # fmt: skip  # Preserve the project's multiline parameter indentation.
    files = _cleanup_compressed_duplicates(_log_files(directory))
    daily_files = sorted(entry for entry in files if entry[0] == day)
    index = 1
    size = 0

    if daily_files:
        _, index, path = daily_files[-1]
        size = path.stat().st_size

        # Compressed sequences remain reserved and are never reopened for appending.
        if path.suffix == '.zst' or size >= max_size:
            index += 1
            size = 0

    path = directory / f'{day.isoformat()}.{index:06d}.log'

    existing = any(entry[2] == path for entry in files)

    if not existing:
        files.append((day, index, path))

    # Exclusive creation refuses occupied names that discovery did not recognize,
    # including symlinks that would redirect writes outside the log directory.
    # Unbuffered output makes each received chunk visible immediately.
    stream = path.open('ab' if existing else 'xb', buffering=0)

    try:
        _prune(files, max_files, path)
    except BaseException as error:
        try:
            stream.close()
        except OSError as cleanup_error:
            error.add_note(f'Closing {path.name} also failed: {cleanup_error}')

        # Retention may fail on Windows when a reader holds an old file open.
        # Do not leave an empty new sequence behind, or remove an existing log.
        if not existing:
            try:
                path.unlink(missing_ok=True)
            except OSError as cleanup_error:
                error.add_note(f'Removing empty {path.name} also failed: {cleanup_error}')

        raise

    return stream, size


def copy_stream(
        read_chunk: Callable[[int], bytes],
        output: Path,
        max_size: int,
        max_files: int,
        today: Callable[[], date] = date.today,
        *,
        on_chunk: Callable[[bytes], None] | None = None,
    ) -> None:  # fmt: skip  # Preserve the project's multiline parameter indentation.
    """Copy bytes with bounded memory and retain at most max_files files."""

    if max_size < 1 or max_files < 1:
        raise ValueError('max_size and max_files must be positive.')

    output.mkdir(parents=True, exist_ok=True)
    _prune(_cleanup_compressed_duplicates(_log_files(output)), max_files)
    active_day: date | None = None
    size = 0
    stream: BinaryIO | None = None

    try:
        while chunk := read_chunk(CHUNK_SIZE):
            offset = 0

            while offset < len(chunk):
                current_day = today()

                if stream is None or current_day != active_day or size >= max_size:
                    if stream is not None:
                        stream.close()

                    stream, size = _open_file(output, current_day, max_size, max_files)

                active_day = current_day
                count = min(len(chunk) - offset, max_size - size)
                written = stream.write(memoryview(chunk)[offset : offset + count])

                if written is None or written <= 0:
                    raise OSError('Unable to write input to the output file.')

                offset += written
                size += written

            # A secondary output must not discard a chunk already consumed from stdin.
            if on_chunk is not None:
                on_chunk(chunk)

    finally:
        if stream is not None:
            stream.close()
