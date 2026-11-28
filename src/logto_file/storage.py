import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import BinaryIO

from .compression import compress_file

_LOG_FILE_PATTERN = re.compile(r'(\d{4}-\d{2}-\d{2})\.(\d{6}|[1-9]\d{6,})\.log(?:\.zst)?', re.ASCII)


@dataclass(frozen=True, order=True, slots=True)
class LogFile:
    day: date
    index: int
    path: Path

    @property
    def is_compressed(self) -> bool:
        return self.path.suffix == '.zst'


@dataclass(frozen=True, slots=True)
class OpenedLogFile:
    path: Path
    stream: BinaryIO
    size: int
    is_new: bool


class OutputDir:
    """Managed log directory encapsulating discovery, opening, cleanup, retention, and compression."""

    def __init__(
            self,
            path: Path,
            *,
            max_files: int = 1000,
            compress_after: int = 0,
        ) -> None:  # fmt: skip  # Preserve the project's multiline parameter indentation.

        if max_files < 1:
            raise ValueError('max_files must be positive.')

        if compress_after < 0:
            raise ValueError('compress_after must be non-negative.')

        self._path = path
        self._max_files = max_files
        self._compress_after = compress_after

    @property
    def path(self) -> Path:
        return self._path

    @property
    def max_files(self) -> int:
        return self._max_files

    @property
    def compress_after(self) -> int:
        return self._compress_after

    def __repr__(self) -> str:
        return (
            f'{type(self).__name__}({self._path!r}, max_files={self._max_files!r}, '
            f'compress_after={self._compress_after!r})'
        )

    def ensure(self) -> None:
        self._path.mkdir(parents=True, exist_ok=True)

    def list_log_files(self) -> list[LogFile]:
        """Return canonical managed log files in this directory without following symlinks."""

        if not self._path.is_dir():
            return []

        files: list[LogFile] = []

        for path in self._path.iterdir():
            match = _LOG_FILE_PATTERN.fullmatch(path.name)

            if match is None or path.is_symlink() or not path.is_file():
                continue

            try:
                log_day = date.fromisoformat(match[1])
            except ValueError:
                continue

            index = int(match[2])

            if index > 0:
                files.append(LogFile(log_day, index, path))

        return files

    def cleanup_compressed_duplicates(self) -> None:
        """Remove uncompressed .log files that already have a regular .log.zst archive."""
        files = self.list_log_files()
        compressed_keys = {(entry.day, entry.index) for entry in files if entry.is_compressed}

        if not compressed_keys:
            return

        for entry in sorted(files):
            if not entry.is_compressed and (entry.day, entry.index) in compressed_keys:
                entry.path.unlink()

    def prune_log_files(self, current: Path | None = None) -> None:
        """Delete oldest managed log files beyond max_files, always retaining current."""
        files = self.list_log_files()
        candidates = sorted(entry for entry in files if entry.path != current)

        # Always retain the open file, including when the local clock moves backward.
        for entry in candidates[: max(0, len(files) - self._max_files)]:
            entry.path.unlink()

    def compress_old_logs(self) -> None:
        """Compress older retained logs only after streaming has finished."""

        if self._compress_after == 0 or not self._path.is_dir():
            return

        self.cleanup_compressed_duplicates()
        files = sorted(self.list_log_files())

        for entry in files[: -self._compress_after]:
            if entry.is_compressed:
                continue

            compress_file(entry.path)

    def _next_log_target(
            self,
            files: list[LogFile],
            day: date,
            max_size: int,
            *,
            create_new: bool = False,
        ) -> tuple[Path, int, bool]:  # fmt: skip  # Preserve the project's multiline parameter indentation.
        daily_files = sorted(entry for entry in files if entry.day == day)

        if daily_files:
            latest = daily_files[-1]

            # Compressed sequences remain reserved and are never reopened for appending.
            if not create_new and not latest.is_compressed:
                size = latest.path.stat().st_size

                if size < max_size:
                    return latest.path, size, False

            next_index = latest.index + 1
        else:
            next_index = 1

        return self._path / f'{day.isoformat()}.{next_index:06d}.log', 0, True

    def open_log_file(self, day: date, max_size: int, *, create_new: bool = False) -> OpenedLogFile:
        """Open today's active log file for appending or exclusively create the next sequence."""

        if max_size < 1:
            raise ValueError('max_size must be positive.')

        self.ensure()
        path, size, is_new = self._next_log_target(self.list_log_files(), day, max_size, create_new=create_new)

        # Exclusive creation refuses occupied names that discovery did not recognize,
        # including symlinks that would redirect writes outside the log directory.
        # Unbuffered output makes each received chunk visible immediately.
        stream = path.open('xb' if is_new else 'ab', buffering=0)
        return OpenedLogFile(path, stream, size, is_new)
