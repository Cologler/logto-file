from compression import zstd
from datetime import date
from pathlib import Path

import pytest

from logto_file.storage import LogFile, OpenedLogFile, OutputDir

DAY = date(2026, 11, 27)


def test_output_dir_init_has_no_filesystem_side_effects(tmp_path: Path) -> None:
    missing = tmp_path / 'missing'
    output_dir = OutputDir(missing, max_files=5, compress_after=2)
    assert output_dir.path == missing
    assert output_dir.max_files == 5
    assert output_dir.compress_after == 2
    assert not missing.exists()


@pytest.mark.parametrize('max_files', [0, -1])
def test_output_dir_rejects_non_positive_max_files_without_creating_directory(
        tmp_path: Path,
        max_files: int,
    ) -> None:  # fmt: skip  # Preserve the project's multiline parameter indentation.
    missing = tmp_path / 'missing'

    with pytest.raises(ValueError, match='must be positive'):
        OutputDir(missing, max_files=max_files)

    assert not missing.exists()


def test_output_dir_rejects_negative_compress_after_without_creating_directory(tmp_path: Path) -> None:
    missing = tmp_path / 'missing'

    with pytest.raises(ValueError, match='must be non-negative'):
        OutputDir(missing, compress_after=-1)

    assert not missing.exists()


def test_list_log_files_ignores_unrelated_malformed_non_ascii_and_symlinks(tmp_path: Path) -> None:
    valid = tmp_path / '2026-11-27.000001.log'
    valid.write_bytes(b'ok')
    archive = tmp_path / '2026-11-27.000002.log.zst'

    with zstd.open(archive, 'wb') as stream:
        stream.write(b'zst')

    (tmp_path / 'notes.log').write_bytes(b'skip')
    (tmp_path / '2026-99-99.000001.log').write_bytes(b'skip')
    (tmp_path / '2026-11-27.000000.log').write_bytes(b'skip')
    (tmp_path / '2026-11-27.0000001.log').write_bytes(b'skip')
    (tmp_path / '2026-11-27.00000\u0661.log').write_bytes(b'skip')

    outside = tmp_path / 'outside.log'
    outside.write_bytes(b'skip')
    alias = tmp_path / '2026-11-27.000003.log'

    try:
        alias.symlink_to(outside)
    except OSError:
        pass

    assert sorted(OutputDir(tmp_path).list_log_files()) == [
        LogFile(DAY, 1, valid),
        LogFile(DAY, 2, archive),
    ]


def test_list_log_files_returns_empty_for_missing_directory(tmp_path: Path) -> None:
    assert OutputDir(tmp_path / 'missing').list_log_files() == []


def test_cleanup_compressed_duplicates_returns_none_and_removes_uncompressed_duplicate(tmp_path: Path) -> None:
    duplicate = tmp_path / '2026-11-27.000001.log'
    duplicate.write_bytes(b'dup')
    archive = tmp_path / '2026-11-27.000001.log.zst'

    with zstd.open(archive, 'wb') as stream:
        stream.write(b'archive')

    kept = tmp_path / '2026-11-27.000002.log'
    kept.write_bytes(b'kept')

    result = OutputDir(tmp_path).cleanup_compressed_duplicates()
    assert result is None
    assert not duplicate.exists()
    assert archive.exists()
    assert kept.read_bytes() == b'kept'


def test_prune_log_files_returns_none_and_retains_current_even_if_clock_moves_backward(tmp_path: Path) -> None:
    future = tmp_path / '2026-11-28.000001.log'
    future.write_bytes(b'future')
    current = tmp_path / '2026-11-27.000001.log'
    current.write_bytes(b'current')

    result = OutputDir(tmp_path, max_files=1).prune_log_files(current=current)
    assert result is None
    assert not future.exists()
    assert current.read_bytes() == b'current'


def test_open_log_file_only_opens_file_without_cleanup_or_pruning(tmp_path: Path) -> None:
    duplicate = tmp_path / '2026-11-27.000001.log'
    duplicate.write_bytes(b'dup')
    archive = tmp_path / '2026-11-27.000001.log.zst'

    with zstd.open(archive, 'wb') as stream:
        stream.write(b'archive')

    opened = OutputDir(tmp_path).open_log_file(DAY, max_size=1024)

    try:
        assert isinstance(opened, OpenedLogFile)
        assert opened.path == tmp_path / '2026-11-27.000002.log'
        assert opened.size == 0
        assert opened.is_new is True
    finally:
        opened.stream.close()

    assert duplicate.read_bytes() == b'dup'
    assert archive.exists()


@pytest.mark.parametrize('max_size', [0, -1])
def test_open_log_file_rejects_non_positive_size_without_creating_directory(
        tmp_path: Path,
        max_size: int,
    ) -> None:  # fmt: skip  # Preserve the project's multiline parameter indentation.
    output = tmp_path / 'missing'

    with pytest.raises(ValueError, match='must be positive'):
        OutputDir(output).open_log_file(DAY, max_size=max_size)

    assert not output.exists()


def test_open_log_file_refuses_symlink_target_outside_directory(tmp_path: Path) -> None:
    outside = tmp_path / 'outside.txt'
    outside.write_bytes(b'protected')
    output = tmp_path / 'logs'
    output.mkdir()
    alias = output / '2026-11-27.000001.log'

    try:
        alias.symlink_to(outside)
    except OSError as error:
        pytest.skip(f'Symlink creation unavailable: {error}')

    with pytest.raises(FileExistsError):
        OutputDir(output).open_log_file(DAY, max_size=1024)

    assert outside.read_bytes() == b'protected'


def test_open_log_file_create_new_skips_underfull_latest_file(tmp_path: Path) -> None:
    existing = tmp_path / '2026-11-27.000001.log'
    existing.write_bytes(b'1234567\n')

    opened = OutputDir(tmp_path).open_log_file(DAY, max_size=1024, create_new=True)

    try:
        assert opened.path == tmp_path / '2026-11-27.000002.log'
        assert opened.size == 0
        assert opened.is_new is True
    finally:
        opened.stream.close()

    assert existing.read_bytes() == b'1234567\n'
