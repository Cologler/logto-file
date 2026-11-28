from collections.abc import Callable
from compression import zstd
from datetime import date
from io import BytesIO
from pathlib import Path
from typing import BinaryIO

import pytest
from typer.testing import CliRunner

from logto_file import cli, compression
from logto_file.rotation import copy_stream

DAY = date(2026, 11, 27)


def _write_log(
        directory: Path,
        index: int,
        data: bytes,
        compressed: bool = False,
        day: date = DAY,
    ) -> Path:  # fmt: skip  # Preserve the project's multiline parameter indentation.
    path = directory / f'{day.isoformat()}.{index:06d}.log'

    if compressed:
        path = path.with_suffix('.log.zst')

        with zstd.open(path, 'wb') as stream:
            stream.write(data)

    else:
        path.write_bytes(data)

    return path


def _read_log(path: Path) -> bytes:

    if path.suffix == '.zst':
        with zstd.open(path, 'rb') as stream:
            return stream.read()

    return path.read_bytes()


def test_compresses_only_logs_older_than_threshold(tmp_path: Path) -> None:
    logs = [_write_log(tmp_path, index, bytes([index, 0, 255]) * 100) for index in range(1, 5)]
    compression.compress_old_logs(tmp_path, 2)

    for index, path in enumerate(logs, start=1):
        retained = path.with_suffix('.log.zst') if index <= 2 else path
        assert _read_log(retained) == bytes([index, 0, 255]) * 100
        assert path.exists() == (index > 2)

    assert len(list(tmp_path.iterdir())) == 4


@pytest.mark.parametrize('threshold', [2, 3])
def test_threshold_not_exceeded_leaves_files_uncompressed(tmp_path: Path, threshold: int) -> None:
    logs = [_write_log(tmp_path, index, b'data') for index in (1, 2)]
    compression.compress_old_logs(tmp_path, threshold)
    assert sorted(tmp_path.iterdir()) == logs


def test_existing_zstd_files_are_not_recompressed(tmp_path: Path) -> None:
    oldest = _write_log(tmp_path, 1, b'oldest', compressed=True)
    original_archive = oldest.read_bytes()
    middle = _write_log(tmp_path, 2, b'middle')
    newest = _write_log(tmp_path, 3, b'newest')
    compression.compress_old_logs(tmp_path, 1)
    compression.compress_old_logs(tmp_path, 1)
    assert oldest.read_bytes() == original_archive
    assert _read_log(middle.with_suffix('.log.zst')) == b'middle'
    assert newest.read_bytes() == b'newest'
    assert len(list(tmp_path.iterdir())) == 3


def test_restart_does_not_reuse_compressed_sequence(tmp_path: Path) -> None:
    archive = _write_log(tmp_path, 7, b'previous', compressed=True)
    original_archive = archive.read_bytes()
    copy_stream(BytesIO(b'new').read1, tmp_path, 1024, 1000, lambda: DAY)
    assert archive.read_bytes() == original_archive
    assert not (tmp_path / '2026-11-27.000007.log').exists()
    assert (tmp_path / '2026-11-27.000008.log').read_bytes() == b'new'


def test_retention_counts_compressed_files_across_days(tmp_path: Path) -> None:
    oldest = _write_log(tmp_path, 1, b'oldest', compressed=True, day=date(2026, 11, 25))
    previous = _write_log(tmp_path, 1, b'previous', day=date(2026, 11, 26))
    copy_stream(BytesIO(b'new').read1, tmp_path, 1024, 2, lambda: DAY)
    assert not oldest.exists()
    assert previous.read_bytes() == b'previous'
    assert (tmp_path / '2026-11-27.000001.log').read_bytes() == b'new'
    assert len(list(tmp_path.iterdir())) == 2


@pytest.mark.parametrize('failure', [OSError, zstd.ZstdError])
def test_compression_failure_preserves_original_and_cleans_temporary_file(
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        failure: type[Exception],
    ) -> None:  # fmt: skip  # Preserve the project's multiline parameter indentation.
    original = _write_log(tmp_path, 1, b'original')
    newest = _write_log(tmp_path, 2, b'newest')

    def fail(source: BinaryIO, destination: BinaryIO, length: int) -> None:
        destination.write(b'partial')
        raise failure('compression failed')

    monkeypatch.setattr(compression.shutil, 'copyfileobj', fail)

    with pytest.raises(OSError, match='compression failed'):
        compression.compress_old_logs(tmp_path, 1)

    assert original.read_bytes() == b'original'
    assert sorted(tmp_path.iterdir()) == [original, newest]


def test_existing_destination_is_not_overwritten(tmp_path: Path) -> None:
    original = _write_log(tmp_path, 1, b'original')
    archive = _write_log(tmp_path, 1, b'existing archive', compressed=True)
    original_archive = archive.read_bytes()
    newest = _write_log(tmp_path, 2, b'newest')
    compression.compress_old_logs(tmp_path, 1)
    assert not original.exists()
    assert archive.read_bytes() == original_archive
    assert sorted(tmp_path.iterdir()) == [archive, newest]


@pytest.mark.parametrize('failure', [None, KeyboardInterrupt, OSError])
@pytest.mark.parametrize('compress_after', [1, 0])
def test_cli_compresses_only_after_streaming_stops(
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        failure: type[BaseException] | None,
        compress_after: int,
    ) -> None:  # fmt: skip  # Preserve the project's multiline parameter indentation.
    stopped = False
    compressed = False
    real_compress = compression.compress_old_logs

    def stream(
            read_chunk: Callable[[int], bytes],
            output: Path,
            max_size: int,
            max_files: int,
            *,
            on_chunk: Callable[[bytes], None] | None = None,
        ) -> None:  # fmt: skip  # Preserve the project's multiline parameter indentation.
        nonlocal stopped
        output.mkdir()
        _write_log(output, 1, read_chunk(100))
        _write_log(output, 2, b'newest')

        try:
            assert not list(output.glob('*.zst'))

            if failure is not None:
                raise failure('stream stopped')

        finally:
            stopped = True

    def compress(output: Path, compress_after: int) -> None:
        nonlocal compressed
        assert stopped
        real_compress(output, compress_after)
        compressed = True

    monkeypatch.setattr(cli, 'copy_stream', stream)
    monkeypatch.setattr(cli, 'compress_old_logs', compress)
    output = tmp_path / 'logs'
    arguments = [str(output), '--compress-after', str(compress_after)]
    result = CliRunner().invoke(cli.app, arguments, input=b'input')
    expected_exit = 0 if failure is None else 130 if failure is KeyboardInterrupt else 1
    assert result.exit_code == expected_exit, result.output
    assert compressed is (compress_after > 0)
    filename = '2026-11-27.000001.log' if compress_after == 0 else '2026-11-27.000001.log.zst'
    assert _read_log(output / filename) == b'input'


def test_cli_default_threshold_keeps_ten_newest_files(tmp_path: Path) -> None:
    output = tmp_path / 'logs'
    result = CliRunner().invoke(cli.app, [str(output), '--max-size', '1B'], input=b'abcdefghijk')
    assert result.exit_code == 0, result.output
    assert len(list(output.glob('*.log'))) == 10
    assert len(list(output.glob('*.log.zst'))) == 1
    assert b''.join(_read_log(path) for path in sorted(output.iterdir())) == b'abcdefghijk'


def test_threshold_at_least_max_files_does_not_compress(tmp_path: Path) -> None:
    output = tmp_path / 'logs'
    result = CliRunner().invoke(cli.app, [str(output), '--max-size', '1B', '--max-files', '2'], input=b'abcde')
    assert result.exit_code == 0, result.output
    assert len(list(output.iterdir())) == 2
    assert not list(output.glob('*.zst'))


def test_cli_echo_preserves_all_bytes_with_compression_and_retention(tmp_path: Path) -> None:
    output = tmp_path / 'logs'
    data = b'\x00\xffabcdefghij'
    result = CliRunner().invoke(
        cli.app,
        [str(output), '--max-size', '3B', '--max-files', '3', '--compress-after', '1', '--echo'],
        input=data,
    )
    assert result.exit_code == 0, result.output
    assert result.stdout_bytes == data
    files = sorted(output.iterdir())
    assert len(files) == 3
    assert sum(path.suffix == '.zst' for path in files) == 2
    assert b''.join(_read_log(path) for path in files) == data[3:]


def test_cli_rejects_negative_compression_threshold(tmp_path: Path) -> None:
    output = tmp_path / 'logs'
    result = CliRunner().invoke(cli.app, [str(output), '--compress-after', '-1'], input=b'data')
    assert result.exit_code == 2
    assert not output.exists()


def test_invalid_threshold_does_not_change_files(tmp_path: Path) -> None:
    original = _write_log(tmp_path, 1, b'original')

    with pytest.raises(ValueError, match='must be non-negative'):
        compression.compress_old_logs(tmp_path, -1)

    assert list(tmp_path.iterdir()) == [original]


def test_zero_threshold_skips_compression(tmp_path: Path) -> None:
    first = _write_log(tmp_path, 1, b'first')
    second = _write_log(tmp_path, 2, b'second')
    compression.compress_old_logs(tmp_path, 0)
    assert sorted(tmp_path.iterdir()) == [first, second]
    assert not list(tmp_path.glob('*.zst'))


def test_zero_compress_after_disables_compression_and_preserves_echo_and_retention(tmp_path: Path) -> None:
    output = tmp_path / 'logs'
    data = b'\x00\xffabcdefghij'
    result = CliRunner().invoke(
        cli.app,
        [str(output), '--max-size', '3B', '--max-files', '3', '--compress-after', '0', '--echo'],
        input=data,
    )
    assert result.exit_code == 0, result.output
    assert result.stdout_bytes == data
    files = sorted(output.iterdir())
    assert len(files) == 3
    assert all(path.suffix == '.log' for path in files)
    assert b''.join(path.read_bytes() for path in files) == data[3:]


def test_compresses_oldest_first_and_stops_on_error(
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:  # fmt: skip  # Preserve the project's multiline parameter indentation.
    oldest = _write_log(tmp_path, 1, b'oldest', day=date(2026, 11, 26))
    failing = _write_log(tmp_path, 1, b'failing', day=DAY)
    later = _write_log(tmp_path, 2, b'later', day=DAY)
    newest = _write_log(tmp_path, 3, b'newest', day=DAY)
    real_copyfileobj = compression.shutil.copyfileobj
    order: list[str] = []

    def copy_or_fail(source: BinaryIO, destination: BinaryIO, length: int) -> None:
        name = Path(str(source.name)).name
        order.append(name)

        if name == failing.name:
            destination.write(b'partial')
            raise OSError('compression failed')

        real_copyfileobj(source, destination, length)

    monkeypatch.setattr(compression.shutil, 'copyfileobj', copy_or_fail)

    with pytest.raises(OSError, match='compression failed'):
        compression.compress_old_logs(tmp_path, 1)

    assert order == [oldest.name, failing.name]
    archive = oldest.with_suffix('.log.zst')
    assert _read_log(archive) == b'oldest'
    assert failing.read_bytes() == b'failing'
    assert later.read_bytes() == b'later'
    assert newest.read_bytes() == b'newest'
    assert sorted(tmp_path.iterdir()) == [archive, failing, later, newest]


def test_duplicate_log_is_removed_even_within_compress_after_window(tmp_path: Path) -> None:
    oldest = _write_log(tmp_path, 1, b'oldest')
    duplicate = _write_log(tmp_path, 2, b'duplicate')
    archive = _write_log(tmp_path, 2, b'archive', compressed=True)
    archive_bytes = archive.read_bytes()
    compression.compress_old_logs(tmp_path, 2)
    assert not duplicate.exists()
    assert archive.read_bytes() == archive_bytes
    assert oldest.read_bytes() == b'oldest'
    assert sorted(tmp_path.iterdir()) == [oldest, archive]


def test_copy_stream_removes_duplicate_log_before_retention_pruning(tmp_path: Path) -> None:
    oldest = _write_log(tmp_path, 1, b'oldest')
    duplicate = _write_log(tmp_path, 2, b'duplicate')
    archive = _write_log(tmp_path, 2, b'archive', compressed=True)
    newest = _write_log(tmp_path, 3, b'newest')
    copy_stream(BytesIO().read1, tmp_path, 1024, 3, lambda: DAY)
    assert not duplicate.exists()
    assert oldest.read_bytes() == b'oldest'
    assert _read_log(archive) == b'archive'
    assert newest.read_bytes() == b'newest'
    assert sorted(tmp_path.iterdir()) == [oldest, archive, newest]


@pytest.mark.parametrize('target_exists', [False, True])
def test_symlink_destination_skips_compression_and_preserves_original(
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        target_exists: bool,
    ) -> None:  # fmt: skip  # Preserve the project's multiline parameter indentation.
    original = _write_log(tmp_path, 1, b'original')
    _write_log(tmp_path, 2, b'newest')
    outside = tmp_path / 'outside.zst'

    if target_exists:
        outside.write_bytes(b'protected')

    destination = original.with_suffix('.log.zst')

    try:
        destination.symlink_to(outside)
    except OSError as error:
        pytest.skip(f'Symlink creation unavailable: {error}')

    def fail_temp(*args: object, **kwargs: object) -> BinaryIO:
        raise AssertionError('NamedTemporaryFile should not be called for symlink destinations')

    monkeypatch.setattr(compression, 'NamedTemporaryFile', fail_temp)
    compression.compress_old_logs(tmp_path, 1)
    assert original.read_bytes() == b'original'
    assert destination.is_symlink()

    if target_exists:
        assert outside.read_bytes() == b'protected'
    else:
        assert not outside.exists()
