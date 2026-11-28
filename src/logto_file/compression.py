import shutil
from compression import zstd
from pathlib import Path
from tempfile import NamedTemporaryFile

_COPY_BUFFER_SIZE = 64 * 1024


def compress_file(source: Path) -> None:
    """Atomically compress source to <source>.zst and unlink source only after publishing."""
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
                shutil.copyfileobj(original, compressed, _COPY_BUFFER_SIZE)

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
