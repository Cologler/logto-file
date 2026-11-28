import shutil
from compression import zstd
from pathlib import Path
from tempfile import NamedTemporaryFile

from .rotation import CHUNK_SIZE, _cleanup_compressed_duplicates, _log_files


def _compress_file(source: Path) -> None:
    destination = source.with_suffix('.log.zst')

    if not destination.is_symlink() and destination.is_file():
        source.unlink()
        return

    if destination.exists(follow_symlinks=False):
        return

    temporary: Path | None = None

    try:
        # Keep incomplete frames outside the recognized log namespace and retain
        # the original until the finished archive has been published.
        with NamedTemporaryFile(dir=source.parent, prefix=f'.{source.name}.', suffix='.tmp', delete=False) as raw:
            temporary = Path(raw.name)

            with source.open('rb') as original, zstd.open(raw, 'wb') as compressed:
                shutil.copyfileobj(original, compressed, CHUNK_SIZE)

        if not destination.is_symlink() and destination.is_file():
            source.unlink()
            return

        if destination.exists(follow_symlinks=False):
            return

        temporary.rename(destination)
        source.unlink()
    except zstd.ZstdError as error:
        raise OSError(f'Unable to compress {source.name}: {error}') from error
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def compress_old_logs(directory: Path, compress_after: int) -> None:
    """Compress older retained logs only after streaming has finished."""

    if compress_after < 0:
        raise ValueError('compress_after must be non-negative.')

    if compress_after == 0:
        return

    files = sorted(_cleanup_compressed_duplicates(_log_files(directory)))

    for entry in files[:-compress_after]:
        if entry.is_compressed:
            continue

        _compress_file(entry.path)
