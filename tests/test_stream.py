import sys
from collections.abc import Buffer, Callable, Sequence
from compression import zstd
from datetime import date, datetime, tzinfo
from io import BytesIO, TextIOWrapper
from pathlib import Path

import pytest
import typer
from rich.console import Console
from typer.testing import CliRunner

import logto_file.stream as stream_module
import logto_file.writers.file as file_writer_module
from logto_file import cli
from logto_file.storage import OutputDir
from logto_file.stream import (
    BlockStreamReader,
    Chunk,
    Newline,
    StreamBlock,
    Timestamp,
    TimestampStreamReader,
    copy_stream,
    format_timestamp,
)
from logto_file.writers import LogFileWriter, StdoutWriter
from logto_file.writers.stdout import TIMESTAMP_STYLE

DAY = date(2026, 11, 27)


def _set_today(monkeypatch: pytest.MonkeyPatch, today: Callable[[], date]) -> None:

    class FakeDate(date):
        @classmethod
        def today(cls) -> date:
            return today()

    monkeypatch.setattr(file_writer_module, 'date', FakeDate)


def _set_now(monkeypatch: pytest.MonkeyPatch, now: Callable[[], datetime]) -> None:

    class FakeDatetime(datetime):
        @classmethod
        def now(cls, tz: tzinfo | None = None) -> datetime:
            return now()

    monkeypatch.setattr(stream_module, 'datetime', FakeDatetime)


class FailingWriter(BytesIO):
    def write(self, data: Buffer, /) -> int:
        raise OSError('echo failed')


class PartialWriter(BytesIO):
    def write(self, data: Buffer, /) -> int:
        return super().write(memoryview(data)[:2])


class TtyBytes(BytesIO):
    def isatty(self) -> bool:
        return True


def test_format_timestamp_zero_pads_and_floors_microseconds() -> None:
    assert format_timestamp(datetime(2026, 11, 28, 3, 4, 5, 999999)) == '[03:04:05.999]'
    assert format_timestamp(datetime(2026, 11, 28, 0, 0, 0, 7000)) == '[00:00:00.007]'


def test_block_stream_reader_rejects_non_positive_chunk_size() -> None:

    with pytest.raises(ValueError, match='must be positive'):
        BlockStreamReader(BytesIO().read1, chunk_size=0)


def test_block_stream_reader_emits_chunks_and_newlines() -> None:
    reader = BlockStreamReader(BytesIO(b'alpha\r\nbeta\rgamma\n\n').read1)
    assert reader.read() == [
        Chunk(b'alpha\r'),
        Newline(),
        Chunk(b'beta\rgamma'),
        Newline(),
        Newline(),
    ]
    assert reader.read() == []


def test_timestamp_stream_reader_emits_typed_timestamps_and_preserves_bare_cr_binary_and_markup(
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:  # fmt: skip  # Preserve the project's multiline parameter indentation.
    chunks = iter(
        [
            b'first\rprogress\r\n\n\x00\xff[bold red]tag[/bold red]',
            b'',
        ]
    )
    t1 = datetime(2026, 11, 28, 15, 0, 0, 1000)
    t2 = datetime(2026, 11, 28, 15, 0, 0, 2000)
    t3 = datetime(2026, 11, 28, 15, 0, 0, 3000)
    times = iter([t1, t1, t2, t3])
    _set_now(monkeypatch, lambda: next(times))
    reader = TimestampStreamReader(BlockStreamReader(lambda _: next(chunks)))

    assert reader.read() == [
        Timestamp(t1),
        Chunk(b'first\rprogress\r'),
        Newline(),
        Timestamp(t2),
        Newline(),
        Timestamp(t3),
        Chunk(b'\x00\xff[bold red]tag[/bold red]'),
    ]
    assert reader.read() == []


def test_timestamp_stream_reader_handles_partial_reads_without_duplicate_or_trailing_timestamps(
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:  # fmt: skip  # Preserve the project's multiline parameter indentation.
    chunks = iter([b'hel', b'lo\nwo', b'rld\n', b'tail', b''])
    t1 = datetime(2026, 11, 28, 15, 0, 1, 10000)
    t2 = datetime(2026, 11, 28, 15, 0, 1, 20000)
    t3 = datetime(2026, 11, 28, 15, 0, 1, 30000)
    times = iter([t1, t1, t2, t3])
    _set_now(monkeypatch, lambda: next(times))
    reader = TimestampStreamReader(BlockStreamReader(lambda _: next(chunks)))

    assert reader.read() == [Timestamp(t1), Chunk(b'hel')]
    assert reader.read() == [Chunk(b'lo'), Newline(), Timestamp(t2), Chunk(b'wo')]
    assert reader.read() == [Chunk(b'rld'), Newline()]
    assert reader.read() == [Timestamp(t3), Chunk(b'tail')]
    assert reader.read() == []


def test_timestamp_stream_reader_empty_input_anchors_initial_clock_only(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = 0

    def now() -> datetime:
        nonlocal calls
        calls += 1
        return datetime(2026, 11, 28, 15, 0, 0)

    _set_now(monkeypatch, now)
    reader = TimestampStreamReader(BlockStreamReader(lambda _: b''))
    assert calls == 1
    assert reader.read() == []
    assert calls == 1


def test_timestamp_stream_reader_skips_empty_chunks_without_stopping_or_emitting_timestamps(
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:  # fmt: skip  # Preserve the project's multiline parameter indentation.
    batches: list[list[StreamBlock]] = [
        [Chunk(b'')],
        [Chunk(b'hello'), Newline()],
        [],
    ]
    t1 = datetime(2026, 11, 28, 15, 0, 2, 5000)

    class CustomReader:
        def read(self) -> list[StreamBlock]:
            return batches.pop(0)

    _set_now(monkeypatch, lambda: t1)
    reader = TimestampStreamReader(CustomReader())
    assert reader.read() == [Timestamp(t1), Chunk(b'hello'), Newline()]
    assert reader.read() == []


def test_stdout_writer_omits_ansi_when_stdout_is_not_a_tty() -> None:
    raw = BytesIO()
    output = TextIOWrapper(raw)
    console = Console(file=output, highlight=False, markup=False, _environ={})
    writer = StdoutWriter(stdout=output, console=console)
    blocks: list[StreamBlock] = [
        Timestamp(datetime(2026, 11, 28, 15, 0, 0, 1000)),
        Chunk(b'first'),
        Newline(),
        Chunk(b'cont'),
    ]

    writer.write(blocks)
    assert raw.getvalue() == b'[15:00:00.001] first\ncont'


def test_stdout_writer_colors_only_timestamp_on_tty_and_preserves_body() -> None:
    raw = TtyBytes()
    output = TextIOWrapper(raw, encoding='utf-8')
    console = Console(file=output, highlight=False, markup=False, legacy_windows=False, _environ={})
    writer = StdoutWriter(stdout=output, console=console)
    blocks: list[StreamBlock] = [
        Timestamp(datetime(2026, 11, 28, 15, 0, 0, 1000)),
        Chunk(b'[red]raw[/red]\x00\xff'),
        Newline(),
        Chunk(b'continuation'),
    ]

    writer.write(blocks)
    assert raw.getvalue() == b'\x1b[36m[15:00:00.001]\x1b[0m [red]raw[/red]\x00\xff\ncontinuation'


def test_stdout_writer_respects_no_color_on_tty() -> None:
    raw = TtyBytes()
    output = TextIOWrapper(raw, encoding='utf-8')
    console = Console(
        file=output,
        highlight=False,
        markup=False,
        legacy_windows=False,
        _environ={'NO_COLOR': '1'},
    )
    writer = StdoutWriter(stdout=output, console=console)
    blocks: list[StreamBlock] = [
        Timestamp(datetime(2026, 11, 28, 15, 0, 0, 1000)),
        Chunk(b'line'),
        Newline(),
    ]

    writer.write(blocks)
    assert raw.getvalue() == b'[15:00:00.001] line\n'


def test_stdout_writer_uses_console_print_for_legacy_windows_tty(monkeypatch: pytest.MonkeyPatch) -> None:
    raw = TtyBytes()
    output = TextIOWrapper(raw, encoding='utf-8')
    console = Console(
        file=output,
        highlight=False,
        markup=False,
        color_system='windows',
        legacy_windows=True,
        _environ={},
    )
    events: list[tuple[str, object]] = []

    def fake_print(text: object, **kwargs: object) -> None:
        events.append(('print', (text, kwargs.get('style'), kwargs.get('end'), kwargs.get('soft_wrap'))))

    monkeypatch.setattr(console, 'print', fake_print)
    writer = StdoutWriter(stdout=output, console=console)
    blocks: list[StreamBlock] = [
        Timestamp(datetime(2026, 11, 28, 15, 0, 0, 1000)),
        Chunk(b'first'),
        Newline(),
        Chunk(b'second'),
    ]

    writer.write(blocks)
    assert events == [
        ('print', ('[15:00:00.001]', TIMESTAMP_STYLE, '', True)),
    ]
    assert raw.getvalue() == b' first\nsecond'


def test_stdout_writer_does_not_create_console_without_timestamps(monkeypatch: pytest.MonkeyPatch) -> None:

    def fail_console(*args: object, **kwargs: object) -> Console:
        raise AssertionError('Console should not be instantiated when no Timestamp block is present')

    monkeypatch.setattr('logto_file.writers.stdout.Console', fail_console)
    raw = BytesIO()
    output = TextIOWrapper(raw)
    writer = StdoutWriter(stdout=output)

    writer.write([Chunk(b'plain'), Newline(), Chunk(b'bytes')])
    assert raw.getvalue() == b'plain\nbytes'


def test_copy_stream_persists_all_lines_in_batch_before_stdout_failure(
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:  # fmt: skip  # Preserve the project's multiline parameter indentation.
    _set_today(monkeypatch, lambda: DAY)
    raw_input = b'line1\nline2\n'
    times = iter(
        [
            datetime(2026, 11, 28, 15, 0, 0, 1000),
            datetime(2026, 11, 28, 15, 0, 0, 1000),
            datetime(2026, 11, 28, 15, 0, 0, 2000),
        ]
    )
    _set_now(monkeypatch, lambda: next(times))
    reader = TimestampStreamReader(BlockStreamReader(BytesIO(raw_input).read1))
    file_writer = LogFileWriter(OutputDir(tmp_path, max_files=10), 1024)
    stdout_writer = StdoutWriter(stdout=TextIOWrapper(FailingWriter()))

    with pytest.raises(OSError, match='echo failed'):
        copy_stream(reader, [file_writer, stdout_writer])

    assert (tmp_path / '2026-11-27.000001.log').read_bytes() == (b'[15:00:00.001] line1\n[15:00:00.002] line2\n')


def test_copy_stream_closes_all_writers_and_preserves_primary_error_with_notes() -> None:
    events: list[str] = []
    reader = BlockStreamReader(BytesIO(b'hello').read1)

    class RecordingWriter:
        def __init__(self, name: str, *, fail_write: bool = False, fail_close: bool = False) -> None:
            self._name = name
            self._fail_write = fail_write
            self._fail_close = fail_close

        def write(self, blocks: Sequence[StreamBlock]) -> None:
            events.append(f'write:{self._name}')

            if self._fail_write:
                raise OSError(f'write error from {self._name}')

        def close(self) -> None:
            events.append(f'close:{self._name}')

            if self._fail_close:
                raise OSError(f'close error from {self._name}')

    with pytest.raises(OSError, match='write error from first') as failure:
        copy_stream(
            reader,
            [
                RecordingWriter('first', fail_write=True, fail_close=True),
                RecordingWriter('second', fail_close=True),
            ],
        )

    assert events == ['write:first', 'close:first', 'close:second']
    assert getattr(failure.value, '__notes__', []) == [
        'close error from first',
        'close error from second',
    ]


def test_copy_stream_raises_first_close_error_and_attaches_later_close_notes() -> None:
    events: list[str] = []

    class EmptyReader:
        def read(self) -> list[StreamBlock]:
            return []

    class CloseFailWriter:
        def __init__(self, name: str) -> None:
            self._name = name

        def write(self, blocks: Sequence[StreamBlock]) -> None:
            return

        def close(self) -> None:
            events.append(f'close:{self._name}')
            raise OSError(f'close error from {self._name}')

    with pytest.raises(OSError, match='close error from first') as failure:
        copy_stream(EmptyReader(), [CloseFailWriter('first'), CloseFailWriter('second')])

    assert events == ['close:first', 'close:second']
    assert getattr(failure.value, '__notes__', []) == ['close error from second']


def test_log_file_writer_init_has_no_filesystem_side_effects(tmp_path: Path) -> None:
    missing = tmp_path / 'missing'
    LogFileWriter(OutputDir(missing, max_files=1), 1024)
    assert not missing.exists()

    with pytest.raises(ValueError, match='must be positive'):
        LogFileWriter(OutputDir(missing, max_files=1), 0)

    assert not missing.exists()

    existing = tmp_path / 'existing'
    existing.mkdir()
    oldest = existing / '2026-11-26.000001.log'
    oldest.write_bytes(b'oldest')
    duplicate = existing / '2026-11-27.000001.log'
    duplicate.write_bytes(b'dup')
    archive = existing / '2026-11-27.000001.log.zst'

    with zstd.open(archive, 'wb') as stream:
        stream.write(b'archive')

    writer = LogFileWriter(OutputDir(existing, max_files=1), 1024)
    assert sorted(existing.iterdir()) == [oldest, duplicate, archive]

    writer.close()
    assert sorted(existing.iterdir()) == [archive]


def test_cli_timestamp_writes_plain_timestamps_to_disk_without_echo(tmp_path: Path) -> None:
    output = tmp_path / 'logs'
    result = CliRunner().invoke(cli.app, [str(output), '--timestamp'], input=b'alpha\nbeta\n')
    assert result.exit_code == 0, result.output
    assert result.stdout == ''
    files = list(output.iterdir())
    assert len(files) == 1
    content = files[0].read_bytes()
    assert b'\x1b[' not in content
    lines = content.splitlines(keepends=True)
    assert len(lines) == 2
    assert lines[0].startswith(b'[') and lines[0].endswith(b'] alpha\n')
    assert lines[1].startswith(b'[') and lines[1].endswith(b'] beta\n')


def test_cli_timestamp_empty_input_creates_no_log_file(tmp_path: Path) -> None:
    output = tmp_path / 'logs'
    result = CliRunner().invoke(cli.app, [str(output), '--timestamp', '--echo'], input=b'')
    assert result.exit_code == 0, result.output
    assert result.stdout_bytes == b''
    assert list(output.iterdir()) == []


def test_cli_timestamp_echo_is_plain_when_stdout_is_not_a_tty(
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:  # fmt: skip  # Preserve the project's multiline parameter indentation.
    monkeypatch.delenv('FORCE_COLOR', raising=False)
    monkeypatch.delenv('NO_COLOR', raising=False)
    monkeypatch.delenv('TERM', raising=False)
    output = tmp_path / 'logs'
    result = CliRunner().invoke(cli.app, [str(output), '--timestamp', '--echo'], input=b'hello\nworld')
    assert result.exit_code == 0, result.output
    disk_bytes = next(output.iterdir()).read_bytes()
    assert b'\x1b[' not in result.stdout_bytes
    assert result.stdout_bytes == disk_bytes


def test_cli_timestamp_echo_colors_timestamp_when_force_color_is_set(
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:  # fmt: skip  # Preserve the project's multiline parameter indentation.
    monkeypatch.setenv('FORCE_COLOR', '1')
    monkeypatch.delenv('NO_COLOR', raising=False)
    monkeypatch.delenv('TERM', raising=False)
    output = tmp_path / 'logs'
    payload = b'[bold red]hello[/bold red]\x00\xff\nsecond'
    result = CliRunner().invoke(cli.app, [str(output), '--timestamp', '--echo'], input=payload)
    assert result.exit_code == 0, result.output

    disk_bytes = next(output.iterdir()).read_bytes()
    assert b'\x1b[' not in disk_bytes
    assert disk_bytes.endswith(b'] second')
    assert b'[bold red]hello[/bold red]\x00\xff\n' in disk_bytes

    assert b'\x1b[36m[' in result.stdout_bytes
    assert b']\x1b[0m [bold red]hello[/bold red]\x00\xff\n' in result.stdout_bytes
    assert b']\x1b[0m second' in result.stdout_bytes


def test_cli_timestamp_echo_disables_color_when_no_color_is_set(
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:  # fmt: skip  # Preserve the project's multiline parameter indentation.
    monkeypatch.setenv('FORCE_COLOR', '1')
    monkeypatch.setenv('NO_COLOR', '1')
    monkeypatch.delenv('TERM', raising=False)
    output = tmp_path / 'logs'
    result = CliRunner().invoke(cli.app, [str(output), '--timestamp', '--echo'], input=b'hello\n')
    assert result.exit_code == 0, result.output
    assert b'\x1b[' not in result.stdout_bytes
    assert result.stdout_bytes == next(output.iterdir()).read_bytes()


def test_cli_timestamp_echo_failure_persists_plain_timestamped_bytes(
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:  # fmt: skip  # Preserve the project's multiline parameter indentation.
    stdin = TextIOWrapper(BytesIO(b'important line\n'))
    stdout = TextIOWrapper(FailingWriter())

    with monkeypatch.context() as patches:
        patches.setattr(sys, 'stdin', stdin)
        patches.setattr(sys, 'stdout', stdout)

        with pytest.raises(typer.Exit) as failure:
            cli.main(tmp_path, echo=True, timestamp=True)

    assert failure.value.exit_code == 1
    disk_bytes = next(tmp_path.glob('*.log')).read_bytes()
    assert b'\x1b[' not in disk_bytes
    assert disk_bytes.startswith(b'[')
    assert disk_bytes.endswith(b'] important line\n')


def test_cli_timestamp_echo_retries_partial_writes_with_ansi(
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:  # fmt: skip  # Preserve the project's multiline parameter indentation.
    monkeypatch.setenv('FORCE_COLOR', '1')
    monkeypatch.delenv('NO_COLOR', raising=False)
    monkeypatch.delenv('TERM', raising=False)
    stdin = TextIOWrapper(BytesIO(b'first\n\x00\xffsecond'))
    writer = PartialWriter()
    stdout = TextIOWrapper(writer)

    with monkeypatch.context() as patches:
        patches.setattr(sys, 'stdin', stdin)
        patches.setattr(sys, 'stdout', stdout)
        cli.main(tmp_path, echo=True, timestamp=True)

    written = writer.getvalue()
    assert b'\x1b[36m[' in written
    assert b']\x1b[0m first\n' in written
    assert b']\x1b[0m \x00\xffsecond' in written


def test_cli_timestamp_works_with_rotation_and_exit_compression(tmp_path: Path) -> None:
    output = tmp_path / 'logs'
    result = CliRunner().invoke(
        cli.app,
        [str(output), '--timestamp', '--echo', '--max-size', '20B', '--max-files', '5', '--compress-after', '1'],
        input=b'one\ntwo\nthree\n',
    )
    assert result.exit_code == 0, result.output

    files = sorted(output.iterdir())
    assert len(files) >= 2
    assert any(path.suffix == '.zst' for path in files)

    def read_any(path: Path) -> bytes:

        if path.suffix == '.zst':
            with zstd.open(path, 'rb') as stream:
                return stream.read()

        return path.read_bytes()

    combined = b''.join(read_any(path) for path in files)
    assert combined == result.stdout_bytes
    assert len(combined.splitlines()) == 3


def test_timestamp_prefix_and_line_body_are_not_split_across_files(
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:  # fmt: skip  # Preserve the project's multiline parameter indentation.
    _set_today(monkeypatch, lambda: DAY)
    moments = iter(
        [
            datetime(2026, 11, 27, 8, 0, 0, 1_000),
            datetime(2026, 11, 27, 8, 0, 0, 1_000),
            datetime(2026, 11, 27, 8, 0, 0, 2_000),
            datetime(2026, 11, 27, 8, 0, 0, 3_000),
        ]
    )
    _set_now(monkeypatch, lambda: next(moments))
    reader = TimestampStreamReader(BlockStreamReader(BytesIO(b'first\nsecond\nthird\n').read1))
    copy_stream(reader, [LogFileWriter(OutputDir(tmp_path), 10)])
    files = sorted(tmp_path.iterdir())
    assert [path.read_bytes() for path in files] == [
        b'[08:00:00.001] first\n',
        b'[08:00:00.002] second\n',
        b'[08:00:00.003] third\n',
    ]


def test_timestamp_stream_reader_never_moves_backward(monkeypatch: pytest.MonkeyPatch) -> None:
    t0 = datetime(2026, 11, 28, 15, 0, 2, 0)
    t1 = datetime(2026, 11, 28, 15, 0, 1, 0)
    t2 = datetime(2026, 11, 28, 15, 0, 0, 0)
    t3 = datetime(2026, 11, 28, 15, 0, 3, 0)
    times = iter([t0, t1, t2, t3])
    _set_now(monkeypatch, lambda: next(times))
    reader = TimestampStreamReader(BlockStreamReader(BytesIO(b'one\ntwo\nthree\n').read1))

    assert reader.read() == [
        Timestamp(t0),
        Chunk(b'one'),
        Newline(),
        Timestamp(t0),
        Chunk(b'two'),
        Newline(),
        Timestamp(t3),
        Chunk(b'three'),
        Newline(),
    ]
    assert reader.read() == []


def test_timestamp_stream_reader_clamps_backward_passthrough_timestamps(monkeypatch: pytest.MonkeyPatch) -> None:
    t0 = datetime(2026, 11, 28, 15, 0, 0, 0)
    t1 = datetime(2026, 11, 28, 15, 0, 1, 0)
    t2 = datetime(2026, 11, 28, 15, 0, 2, 0)
    t3 = datetime(2026, 11, 28, 15, 0, 3, 0)
    batches: list[list[StreamBlock]] = [
        [Timestamp(t2), Chunk(b'one'), Newline()],
        [Timestamp(t1), Chunk(b'two'), Newline()],
        [Timestamp(t3), Chunk(b'three'), Newline()],
        [],
    ]

    class UpstreamReader:
        def read(self) -> list[StreamBlock]:
            return batches.pop(0)

    _set_now(monkeypatch, lambda: t0)
    reader = TimestampStreamReader(UpstreamReader())
    assert reader.read() == [Timestamp(t2), Chunk(b'one'), Newline()]
    assert reader.read() == [Timestamp(t2), Chunk(b'two'), Newline()]
    assert reader.read() == [Timestamp(t3), Chunk(b'three'), Newline()]
    assert reader.read() == []
