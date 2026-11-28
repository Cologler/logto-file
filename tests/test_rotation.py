from datetime import date
from io import BytesIO
from pathlib import Path

import pytest
from typer.testing import CliRunner

from logto_file.cli import app
from logto_file.storage import OutputDir
from logto_file.stream import BlockStreamReader, copy_stream
from logto_file.writers import LogFileWriter

DAY = date(2026, 11, 27)


def test_preserves_binary_input_and_creates_directory(tmp_path: Path) -> None:
    data = b'first\r\n\x00\xff' + 'Unicode: 中文'.encode() + b'\nlast'
    output = tmp_path / 'nested' / 'logs'
    copy_stream(
        BlockStreamReader(BytesIO(data).read1),
        [LogFileWriter(OutputDir(output, max_files=1000), 1024, lambda: DAY)],
    )
    assert (output / '2026-11-27.000001.log').read_bytes() == data


def test_size_rotation_and_exact_boundary(tmp_path: Path) -> None:
    copy_stream(
        BlockStreamReader(BytesIO(b'abcdefghij').read1),
        [LogFileWriter(OutputDir(tmp_path, max_files=1000), 5, lambda: DAY)],
    )
    assert (tmp_path / '2026-11-27.000001.log').read_bytes() == b'abcde'
    assert (tmp_path / '2026-11-27.000002.log').read_bytes() == b'fghij'
    assert len(list(tmp_path.iterdir())) == 2


def test_retention_counts_current_file_and_preserves_other_files(tmp_path: Path) -> None:
    unrelated = tmp_path / 'notes.log'
    unrelated.write_bytes(b'keep')
    malformed = tmp_path / '2026-99-99.000001.log'
    malformed.write_bytes(b'keep')
    copy_stream(
        BlockStreamReader(BytesIO(b'abcdefghij').read1),
        [LogFileWriter(OutputDir(tmp_path, max_files=3), 2, lambda: DAY)],
    )
    assert (tmp_path / '2026-11-27.000003.log').read_bytes() == b'ef'
    assert (tmp_path / '2026-11-27.000004.log').read_bytes() == b'gh'
    assert (tmp_path / '2026-11-27.000005.log').read_bytes() == b'ij'
    assert not (tmp_path / '2026-11-27.000001.log').exists()
    assert not (tmp_path / '2026-11-27.000002.log').exists()
    assert unrelated.read_bytes() == malformed.read_bytes() == b'keep'


def test_max_files_one_keeps_only_current_file(tmp_path: Path) -> None:
    copy_stream(
        BlockStreamReader(BytesIO(b'abcdefg').read1),
        [LogFileWriter(OutputDir(tmp_path, max_files=1), 3, lambda: DAY)],
    )
    assert (tmp_path / '2026-11-27.000003.log').read_bytes() == b'g'
    assert len(list(tmp_path.iterdir())) == 1


def test_midnight_rotates_before_next_input(tmp_path: Path) -> None:
    days = iter([DAY, date(2026, 11, 28)])
    chunks = iter([b'before midnight\n', b'after midnight\n', b''])
    copy_stream(
        BlockStreamReader(lambda _: next(chunks)),
        [LogFileWriter(OutputDir(tmp_path, max_files=1000), 1024, lambda: next(days))],
    )
    assert (tmp_path / '2026-11-27.000001.log').read_bytes() == b'before midnight\n'
    assert (tmp_path / '2026-11-28.000001.log').read_bytes() == b'after midnight\n'


def test_restart_appends_to_latest_current_day_file(tmp_path: Path) -> None:
    older = tmp_path / '2026-11-27.000001.log'
    older.write_bytes(b'older')
    current = tmp_path / '2026-11-27.000002.log'
    current.write_bytes(b'abc')
    copy_stream(
        BlockStreamReader(BytesIO(b'def').read1),
        [LogFileWriter(OutputDir(tmp_path, max_files=1000), 5, lambda: DAY)],
    )
    assert older.read_bytes() == b'older'
    assert current.read_bytes() == b'abcde'
    assert (tmp_path / '2026-11-27.000003.log').read_bytes() == b'f'


def test_restart_on_new_day_creates_new_file(tmp_path: Path) -> None:
    previous = tmp_path / '2026-11-27.000001.log'
    previous.write_bytes(b'old')
    copy_stream(
        BlockStreamReader(BytesIO(b'new').read1),
        [LogFileWriter(OutputDir(tmp_path, max_files=1000), 1024, lambda: date(2026, 11, 28))],
    )
    assert previous.read_bytes() == b'old'
    assert (tmp_path / '2026-11-28.000001.log').read_bytes() == b'new'


def test_retention_applies_across_days_on_restart(tmp_path: Path) -> None:
    older = tmp_path / '2026-11-25.000001.log'
    older.write_bytes(b'oldest')
    newer = tmp_path / '2026-11-26.000001.log'
    newer.write_bytes(b'newer')
    copy_stream(
        BlockStreamReader(BytesIO(b'current').read1),
        [LogFileWriter(OutputDir(tmp_path, max_files=2), 1024, lambda: DAY)],
    )
    assert not older.exists()
    assert newer.read_bytes() == b'newer'
    assert (tmp_path / '2026-11-27.000001.log').read_bytes() == b'current'


@pytest.mark.parametrize(('max_size', 'max_files'), [(0, 1), (1, 0), (-1, 1), (1, -1)])
def test_invalid_limits_do_not_create_directory(tmp_path: Path, max_size: int, max_files: int) -> None:
    output = tmp_path / 'logs'

    with pytest.raises(ValueError, match='must be positive'):
        LogFileWriter(OutputDir(output, max_files=max_files), max_size)

    assert not output.exists()


def test_writes_received_chunks_before_reading_more(tmp_path: Path) -> None:
    chunks = iter([b'first', b'second', b''])
    expected = b''
    current = tmp_path / '2026-11-27.000001.log'

    def read_chunk(_: int) -> bytes:
        nonlocal expected

        if expected:
            assert current.read_bytes() == expected

        chunk = next(chunks)
        expected += chunk
        return chunk

    copy_stream(BlockStreamReader(read_chunk), [LogFileWriter(OutputDir(tmp_path, max_files=1000), 1024, lambda: DAY)])
    assert current.read_bytes() == b'firstsecond'


def test_empty_input_does_not_create_log_file(tmp_path: Path) -> None:
    copy_stream(
        BlockStreamReader(BytesIO().read1),
        [LogFileWriter(OutputDir(tmp_path, max_files=1000), 1024, lambda: DAY)],
    )
    assert not list(tmp_path.iterdir())


def test_first_write_prunes_only_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    output_dir = OutputDir(tmp_path, max_files=10)
    real_prune = output_dir.prune_log_files
    calls = 0

    def spy_prune(current: Path | None = None) -> None:
        nonlocal calls
        calls += 1
        real_prune(current=current)

    monkeypatch.setattr(output_dir, 'prune_log_files', spy_prune)
    copy_stream(BlockStreamReader(BytesIO(b'hello').read1), [LogFileWriter(output_dir, 1024, lambda: DAY)])
    assert calls == 1


def test_cli_uses_binary_stdin(tmp_path: Path) -> None:
    output = tmp_path / 'logs'
    result = CliRunner().invoke(app, [str(output)], input=b'hello\r\n\x00\xff')
    assert result.exit_code == 0, result.output
    assert result.stdout == ''
    assert len(list(output.iterdir())) == 1
    assert next(output.iterdir()).read_bytes() == b'hello\r\n\x00\xff'


def test_cli_rejects_zero_file_limit(tmp_path: Path) -> None:
    output = tmp_path / 'logs'
    result = CliRunner().invoke(app, [str(output), '--max-files', '0'], input=b'data')
    assert result.exit_code == 2
    assert not output.exists()


def test_cli_rejects_file_as_output(tmp_path: Path) -> None:
    output = tmp_path / 'existing.log'
    output.write_bytes(b'keep')
    result = CliRunner().invoke(app, [str(output)], input=b'data')
    assert result.exit_code == 2
    assert output.read_bytes() == b'keep'


@pytest.mark.parametrize(
    ('size', 'expected'),
    [
        ('1000', 1000),
        ('1KB', 1000),
        ('1 KB', 1000),
        ('1KiB', 1024),
        ('1.5KB', 1500),
        ('10MB', 10_000_000),
        ('10MiB', 10_485_760),
    ],
)
def test_cli_parses_size_units(tmp_path: Path, size: str, expected: int) -> None:
    output = tmp_path / 'logs'
    result = CliRunner().invoke(app, [str(output), '--max-size', size], input=b'x' * expected + b'y')
    assert result.exit_code == 0, result.output
    files = sorted(output.iterdir())
    assert len(files) == 2
    assert files[0].stat().st_size == expected
    assert files[1].read_bytes() == b'y'


@pytest.mark.parametrize('size', ['0', '0MB', '-1MiB', 'invalid', '1XB'])
def test_cli_rejects_invalid_sizes(tmp_path: Path, size: str) -> None:
    output = tmp_path / 'logs'
    result = CliRunner().invoke(app, [str(output), '--max-size', size], input=b'data')
    assert result.exit_code == 2, result.output
    assert not output.exists()


@pytest.mark.parametrize('data', [b'', b'first\r\n\x00\xfflast', b'x' * 70_000])
def test_cli_echoes_binary_input_while_rotating_files(tmp_path: Path, data: bytes) -> None:
    output = tmp_path / 'logs'
    result = CliRunner().invoke(
        app, [str(output), '--echo', '--max-size', '1KiB', '--compress-after', '1000'], input=data
    )
    assert result.exit_code == 0, result.output
    assert result.stdout_bytes == data
    assert b''.join(path.read_bytes() for path in sorted(output.iterdir())) == data
