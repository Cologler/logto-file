import sys
from collections.abc import Buffer
from compression import zstd
from datetime import datetime
from io import BytesIO, TextIOWrapper
from pathlib import Path

import pytest
import typer
from rich.console import Console
from typer.testing import CliRunner

from logto_file import cli
from logto_file.timestamp import TIMESTAMP_STYLE, LineSegment, TimestampStream, echo_segments, format_timestamp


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


def test_timestamp_stream_prefixes_lines_and_preserves_bare_cr_binary_and_markup() -> None:
    chunks = iter(
        [
            b'first\rprogress\r\n\n\x00\xff[bold red]tag[/bold red]',
            b'',
        ]
    )
    times = iter(
        [
            datetime(2026, 11, 28, 15, 0, 0, 1000),
            datetime(2026, 11, 28, 15, 0, 0, 2000),
            datetime(2026, 11, 28, 15, 0, 0, 3000),
        ]
    )
    stream = TimestampStream(lambda _: next(chunks), lambda: next(times), capture_segments=True)

    output = stream.read(1024)
    assert output == (
        b'[15:00:00.001] first\rprogress\r\n[15:00:00.002] \n[15:00:00.003] \x00\xff[bold red]tag[/bold red]'
    )
    assert stream.take_segments() == [
        LineSegment('[15:00:00.001]', b'first\rprogress\r\n'),
        LineSegment('[15:00:00.002]', b'\n'),
        LineSegment('[15:00:00.003]', b'\x00\xff[bold red]tag[/bold red]'),
    ]
    assert stream.take_segments() == []
    assert stream.read(1024) == b''
    assert stream.take_segments() == []


def test_timestamp_stream_handles_partial_reads_without_duplicate_or_trailing_timestamps() -> None:
    chunks = iter([b'hel', b'lo\nwo', b'rld\n', b'tail', b''])
    times = iter(
        [
            datetime(2026, 11, 28, 15, 0, 1, 10000),
            datetime(2026, 11, 28, 15, 0, 1, 20000),
            datetime(2026, 11, 28, 15, 0, 1, 30000),
        ]
    )
    stream = TimestampStream(lambda _: next(chunks), lambda: next(times), capture_segments=True)

    assert stream.read(1024) == b'[15:00:01.010] hel'
    assert stream.take_segments() == [LineSegment('[15:00:01.010]', b'hel')]

    assert stream.read(1024) == b'lo\n[15:00:01.020] wo'
    assert stream.take_segments() == [
        LineSegment(None, b'lo\n'),
        LineSegment('[15:00:01.020]', b'wo'),
    ]

    assert stream.read(1024) == b'rld\n'
    assert stream.take_segments() == [LineSegment(None, b'rld\n')]

    assert stream.read(1024) == b'[15:00:01.030] tail'
    assert stream.take_segments() == [LineSegment('[15:00:01.030]', b'tail')]

    assert stream.read(1024) == b''


def test_timestamp_stream_empty_input_does_not_call_clock() -> None:
    calls = 0

    def now() -> datetime:
        nonlocal calls
        calls += 1
        return datetime(2026, 11, 28, 15, 0, 0)

    stream = TimestampStream(lambda _: b'', now, capture_segments=True)
    assert stream.read(1024) == b''
    assert stream.take_segments() == []
    assert calls == 0


def test_echo_segments_omits_ansi_when_stdout_is_not_a_tty() -> None:
    output = TextIOWrapper(BytesIO())
    console = Console(file=output, highlight=False, markup=False, _environ={})
    written: list[bytes] = []
    segments = [
        LineSegment('[15:00:00.001]', b'first\n'),
        LineSegment(None, b'cont'),
    ]

    echo_segments(segments, console, written.append)
    assert written == [b'[15:00:00.001] first\ncont']


def test_echo_segments_colors_only_timestamp_on_tty_and_preserves_body() -> None:
    output = TextIOWrapper(TtyBytes(), encoding='utf-8')
    console = Console(file=output, highlight=False, markup=False, legacy_windows=False, _environ={})
    written: list[bytes] = []
    segments = [
        LineSegment('[15:00:00.001]', b'[red]raw[/red]\x00\xff\n'),
        LineSegment(None, b'continuation'),
    ]

    echo_segments(segments, console, written.append)
    assert written == [b'\x1b[36m[15:00:00.001]\x1b[0m [red]raw[/red]\x00\xff\ncontinuation']


def test_echo_segments_respects_no_color_on_tty() -> None:
    output = TextIOWrapper(TtyBytes(), encoding='utf-8')
    console = Console(
        file=output,
        highlight=False,
        markup=False,
        legacy_windows=False,
        _environ={'NO_COLOR': '1'},
    )
    written: list[bytes] = []
    segments = [LineSegment('[15:00:00.001]', b'line\n')]

    echo_segments(segments, console, written.append)
    assert written == [b'[15:00:00.001] line\n']


def test_echo_segments_uses_console_print_for_legacy_windows_tty(monkeypatch: pytest.MonkeyPatch) -> None:
    output = TextIOWrapper(TtyBytes(), encoding='utf-8')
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
    segments = [
        LineSegment('[15:00:00.001]', b'first\n'),
        LineSegment(None, b'second'),
    ]

    echo_segments(segments, console, lambda data: events.append(('write', data)))
    assert events == [
        ('print', ('[15:00:00.001]', TIMESTAMP_STYLE, '', True)),
        ('write', b' first\n'),
        ('write', b'second'),
    ]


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
