import json
from collections.abc import Callable
from datetime import date
from io import BytesIO
from pathlib import Path

import pytest
from typer.testing import CliRunner

import logto_file.writers.file as file_writer
from logto_file.cli import app
from logto_file.storage import OutputDir
from logto_file.stream import BlockStreamReader, copy_stream
from logto_file.writers import LogFileWriter

DAY = date(2026, 11, 27)


def _set_today(monkeypatch: pytest.MonkeyPatch, today: Callable[[], date]) -> None:

    class FakeDate(date):
        @classmethod
        def today(cls) -> date:
            return today()

    monkeypatch.setattr(file_writer, 'date', FakeDate)


@pytest.fixture(autouse=True)
def _default_day(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_today(monkeypatch, lambda: DAY)


def test_preserves_binary_input_and_creates_directory(tmp_path: Path) -> None:
    data = b'first\r\n\x00\xff' + 'Unicode: 中文'.encode() + b'\nlast'
    output = tmp_path / 'nested' / 'logs'
    copy_stream(
        BlockStreamReader(BytesIO(data).read1),
        [LogFileWriter(OutputDir(output, max_files=1000), 1024)],
    )
    assert (output / '2026-11-27.000001.log').read_bytes() == data


def test_size_rotation_and_exact_boundary(tmp_path: Path) -> None:
    copy_stream(
        BlockStreamReader(BytesIO(b'abcd\nefgh\n').read1),
        [LogFileWriter(OutputDir(tmp_path, max_files=1000), 5)],
    )
    assert (tmp_path / '2026-11-27.000001.log').read_bytes() == b'abcd\n'
    assert (tmp_path / '2026-11-27.000002.log').read_bytes() == b'efgh\n'
    assert len(list(tmp_path.iterdir())) == 2


def test_retention_counts_current_file_and_preserves_other_files(tmp_path: Path) -> None:
    unrelated = tmp_path / 'notes.log'
    unrelated.write_bytes(b'keep')
    malformed = tmp_path / '2026-99-99.000001.log'
    malformed.write_bytes(b'keep')
    copy_stream(
        BlockStreamReader(BytesIO(b'a\nb\nc\nd\ne\n').read1),
        [LogFileWriter(OutputDir(tmp_path, max_files=3), 2)],
    )
    assert (tmp_path / '2026-11-27.000003.log').read_bytes() == b'c\n'
    assert (tmp_path / '2026-11-27.000004.log').read_bytes() == b'd\n'
    assert (tmp_path / '2026-11-27.000005.log').read_bytes() == b'e\n'
    assert not (tmp_path / '2026-11-27.000001.log').exists()
    assert not (tmp_path / '2026-11-27.000002.log').exists()
    assert unrelated.read_bytes() == malformed.read_bytes() == b'keep'


def test_max_files_one_keeps_only_current_file(tmp_path: Path) -> None:
    copy_stream(
        BlockStreamReader(BytesIO(b'ab\ncd\ne\n').read1),
        [LogFileWriter(OutputDir(tmp_path, max_files=1), 3)],
    )
    assert (tmp_path / '2026-11-27.000003.log').read_bytes() == b'e\n'
    assert len(list(tmp_path.iterdir())) == 1


def test_midnight_opens_next_sequence_for_new_day(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    existing = tmp_path / '2026-11-28.000001.log'
    existing.write_bytes(b'previous\n')
    days = iter([DAY, DAY, date(2026, 11, 28)])
    _set_today(monkeypatch, lambda: next(days))
    chunks = iter([b'before midnight\n', b'after midnight\n', b''])
    copy_stream(
        BlockStreamReader(lambda _: next(chunks)),
        [LogFileWriter(OutputDir(tmp_path, max_files=1000), 1024)],
    )
    assert (tmp_path / '2026-11-27.000001.log').read_bytes() == b'before midnight\n'
    assert existing.read_bytes() == b'previous\n'
    assert (tmp_path / '2026-11-28.000002.log').read_bytes() == b'after midnight\n'


@pytest.mark.parametrize('previous_data', [b'', b'ab\n', b'ab'])
def test_restart_opens_next_current_day_sequence(tmp_path: Path, previous_data: bytes) -> None:
    older = tmp_path / '2026-11-27.000001.log'
    older.write_bytes(b'older')
    previous = tmp_path / '2026-11-27.000002.log'
    previous.write_bytes(previous_data)
    copy_stream(
        BlockStreamReader(BytesIO(b'new\n').read1),
        [LogFileWriter(OutputDir(tmp_path), 5)],
    )
    assert older.read_bytes() == b'older'
    assert previous.read_bytes() == previous_data
    assert (tmp_path / '2026-11-27.000003.log').read_bytes() == b'new\n'


def test_restart_on_new_day_creates_new_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    previous = tmp_path / '2026-11-27.000001.log'
    previous.write_bytes(b'old')
    _set_today(monkeypatch, lambda: date(2026, 11, 28))
    copy_stream(
        BlockStreamReader(BytesIO(b'new').read1),
        [LogFileWriter(OutputDir(tmp_path, max_files=1000), 1024)],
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
        [LogFileWriter(OutputDir(tmp_path, max_files=2), 1024)],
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

    copy_stream(BlockStreamReader(read_chunk), [LogFileWriter(OutputDir(tmp_path, max_files=1000), 1024)])
    assert current.read_bytes() == b'firstsecond'


def test_empty_input_does_not_create_log_file(tmp_path: Path) -> None:
    copy_stream(
        BlockStreamReader(BytesIO().read1),
        [LogFileWriter(OutputDir(tmp_path, max_files=1000), 1024)],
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
    copy_stream(BlockStreamReader(BytesIO(b'hello').read1), [LogFileWriter(output_dir, 1024)])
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
    data = b'x' * (expected - 2) + b'\n\nb\n'
    result = CliRunner().invoke(app, [str(output), '--max-size', size], input=data)
    assert result.exit_code == 0, result.output
    files = sorted(output.iterdir())
    assert len(files) == 2
    assert files[0].stat().st_size == expected
    assert files[1].read_bytes() == b'b\n'


@pytest.mark.parametrize('size', ['0', '0MB', '-1MiB', 'invalid', '1XB'])
def test_cli_rejects_invalid_sizes(tmp_path: Path, size: str) -> None:
    output = tmp_path / 'logs'
    result = CliRunner().invoke(app, [str(output), '--max-size', size], input=b'data')
    assert result.exit_code == 2, result.output
    assert not output.exists()


@pytest.mark.parametrize('data', [b'', b'first\r\n\x00\xfflast', (b'x' * 99 + b'\n') * 700])
def test_cli_echoes_binary_input_while_rotating_files(tmp_path: Path, data: bytes) -> None:
    output = tmp_path / 'logs'
    result = CliRunner().invoke(
        app, [str(output), '--echo', '--max-size', '1KiB', '--compress-after', '1000'], input=data
    )
    assert result.exit_code == 0, result.output
    assert result.stdout_bytes == data
    assert b''.join(path.read_bytes() for path in sorted(output.iterdir())) == data


def test_jsonl_lines_never_split_across_rotated_files(tmp_path: Path) -> None:
    lines = [json.dumps({'id': index, 'payload': 'x' * 25}).encode() + b'\n' for index in range(20)]
    payload = b''.join(lines)
    chunks = [payload[offset : offset + 17] for offset in range(0, len(payload), 17)] + [b'']
    chunk_iter = iter(chunks)
    copy_stream(
        BlockStreamReader(lambda _: next(chunk_iter)),
        [LogFileWriter(OutputDir(tmp_path, max_files=1000), 120)],
    )
    files = sorted(tmp_path.iterdir())
    assert len(files) >= 4
    parsed_ids: list[int] = []

    for path in files:
        content = path.read_bytes()
        assert content.endswith(b'\n')

        for raw_line in content.splitlines():
            record = json.loads(raw_line)
            parsed_ids.append(record['id'])

    assert parsed_ids == list(range(20))
    assert b''.join(path.read_bytes() for path in files) == payload


def test_half_line_rule_keeps_line_at_tie_and_rotates_past_half(tmp_path: Path) -> None:
    tie_dir = tmp_path / 'tie'
    copy_stream(
        BlockStreamReader(BytesIO(b'1234567\nabc\nz\n').read1),
        [LogFileWriter(OutputDir(tie_dir, max_files=1000), 10)],
    )
    assert (tie_dir / '2026-11-27.000001.log').read_bytes() == b'1234567\nabc\n'
    assert (tie_dir / '2026-11-27.000002.log').read_bytes() == b'z\n'

    over_dir = tmp_path / 'over'
    copy_stream(
        BlockStreamReader(BytesIO(b'1234567\nabcd\n').read1),
        [LogFileWriter(OutputDir(over_dir, max_files=1000), 10)],
    )
    assert (over_dir / '2026-11-27.000001.log').read_bytes() == b'1234567\n'
    assert (over_dir / '2026-11-27.000002.log').read_bytes() == b'abcd\n'


def test_empty_current_file_never_rotates_for_oversized_line(tmp_path: Path) -> None:
    copy_stream(
        BlockStreamReader(BytesIO(b'0123456789\nnext\n').read1),
        [LogFileWriter(OutputDir(tmp_path, max_files=1000), 5)],
    )
    assert (tmp_path / '2026-11-27.000001.log').read_bytes() == b'0123456789\n'
    assert (tmp_path / '2026-11-27.000002.log').read_bytes() == b'next\n'


def test_half_line_rule_rotates_mid_chunk_once_threshold_exceeded(tmp_path: Path) -> None:
    chunks = [b'1234567\n', b'ab', b'cde', b'f\n', b'']
    step = 0
    first = tmp_path / '2026-11-27.000001.log'
    second = tmp_path / '2026-11-27.000002.log'

    def read_chunk(_: int) -> bytes:
        nonlocal step

        if step == 2:
            assert first.read_bytes() == b'1234567\n'
            assert not second.exists()
        elif step == 3:
            assert first.read_bytes() == b'1234567\n'
            assert second.read_bytes() == b'abcde'

        chunk = chunks[step]
        step += 1
        return chunk

    copy_stream(BlockStreamReader(read_chunk), [LogFileWriter(OutputDir(tmp_path, max_files=1000), 10)])
    assert first.read_bytes() == b'1234567\n'
    assert second.read_bytes() == b'abcdef\n'


def test_half_line_rule_flushes_unterminated_trailing_line_on_close(tmp_path: Path) -> None:
    chunks = iter([b'1234567\n', b'ab', b'cd', b''])
    copy_stream(
        BlockStreamReader(lambda _: next(chunks)),
        [LogFileWriter(OutputDir(tmp_path, max_files=1000), 10)],
    )
    files = sorted(tmp_path.iterdir())
    assert len(files) == 1
    assert files[0].read_bytes() == b'1234567\nabcd'


def test_stream_without_newline_never_rotates_mid_line(tmp_path: Path) -> None:
    chunks = iter([b'123456', b'789012', b''])
    copy_stream(
        BlockStreamReader(lambda _: next(chunks)),
        [LogFileWriter(OutputDir(tmp_path, max_files=1000), 5)],
    )
    files = sorted(tmp_path.iterdir())
    assert len(files) == 1
    assert files[0].read_bytes() == b'123456789012'


def test_midnight_change_mid_line_waits_for_newline(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    next_day = date(2026, 11, 28)

    direct_dir = tmp_path / 'direct'
    direct_days = iter([DAY, DAY, next_day])
    _set_today(monkeypatch, lambda: next(direct_days))
    direct_chunks = iter([b'part1-', b'part2\n', b'next day\n', b''])
    copy_stream(
        BlockStreamReader(lambda _: next(direct_chunks)),
        [LogFileWriter(OutputDir(direct_dir, max_files=1000), 1024)],
    )
    assert (direct_dir / '2026-11-27.000001.log').read_bytes() == b'part1-part2\n'
    assert (direct_dir / '2026-11-28.000001.log').read_bytes() == b'next day\n'

    pending_dir = tmp_path / 'pending'
    pending_days = iter([DAY, DAY, DAY, next_day])
    _set_today(monkeypatch, lambda: next(pending_days))
    pending_chunks = iter([b'1234567\n', b'ab', b'cde', b'f\n', b'next day\n', b''])
    copy_stream(
        BlockStreamReader(lambda _: next(pending_chunks)),
        [LogFileWriter(OutputDir(pending_dir, max_files=1000), 10)],
    )
    assert (pending_dir / '2026-11-27.000001.log').read_bytes() == b'1234567\n'
    assert (pending_dir / '2026-11-27.000002.log').read_bytes() == b'abcdef\n'
    assert (pending_dir / '2026-11-28.000001.log').read_bytes() == b'next day\n'


def test_empty_lines_rotate_cleanly_at_size_boundary(tmp_path: Path) -> None:
    copy_stream(
        BlockStreamReader(BytesIO(b'\n\n\n').read1),
        [LogFileWriter(OutputDir(tmp_path, max_files=1000), 2)],
    )
    assert (tmp_path / '2026-11-27.000001.log').read_bytes() == b'\n\n'
    assert (tmp_path / '2026-11-27.000002.log').read_bytes() == b'\n'


def test_backward_clock_does_not_rotate_to_earlier_day(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    days = iter([date(2026, 11, 28), date(2026, 11, 28), date(2026, 11, 27), date(2026, 11, 29)])
    _set_today(monkeypatch, lambda: next(days))
    chunks = iter([b'first\n', b'backward\n', b'forward\n', b''])
    copy_stream(
        BlockStreamReader(lambda _: next(chunks)),
        [LogFileWriter(OutputDir(tmp_path, max_files=1000), 1024)],
    )
    assert (tmp_path / '2026-11-28.000001.log').read_bytes() == b'first\nbackward\n'
    assert (tmp_path / '2026-11-29.000001.log').read_bytes() == b'forward\n'
    assert not (tmp_path / '2026-11-27.000001.log').exists()


def test_size_rotation_during_backward_clock_keeps_latest_day(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    days = iter([date(2026, 11, 28), date(2026, 11, 28), date(2026, 11, 27)])
    _set_today(monkeypatch, lambda: next(days))
    chunks = iter([b'abcd\n', b'efgh\n', b''])
    copy_stream(
        BlockStreamReader(lambda _: next(chunks)),
        [LogFileWriter(OutputDir(tmp_path, max_files=1000), 5)],
    )
    assert (tmp_path / '2026-11-28.000001.log').read_bytes() == b'abcd\n'
    assert (tmp_path / '2026-11-28.000002.log').read_bytes() == b'efgh\n'
    assert not (tmp_path / '2026-11-27.000001.log').exists()


def test_backward_clock_before_first_line_keeps_initial_day(
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:  # fmt: skip  # Preserve the project's multiline parameter indentation.
    days = iter([date(2026, 11, 28), date(2026, 11, 27)])
    _set_today(monkeypatch, lambda: next(days))
    copy_stream(
        BlockStreamReader(BytesIO(b'hello\n').read1),
        [LogFileWriter(OutputDir(tmp_path, max_files=1000), 1024)],
    )
    assert (tmp_path / '2026-11-28.000001.log').read_bytes() == b'hello\n'
    assert not (tmp_path / '2026-11-27.000001.log').exists()
