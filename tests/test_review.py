import subprocess
import sys
from collections.abc import Buffer, Callable
from datetime import date
from io import BytesIO, TextIOWrapper
from pathlib import Path

import pytest
import typer
from typer.testing import CliRunner

import logto_file.writers.file as file_writer
from logto_file import cli
from logto_file.storage import OpenedLogFile, OutputDir
from logto_file.stream import BlockStreamReader, StreamBlock, copy_stream
from logto_file.writers import LogFileWriter

DAY = date(2026, 11, 27)


def _set_today(monkeypatch: pytest.MonkeyPatch, today: Callable[[], date]) -> None:

    class FakeDate(date):
        @classmethod
        def today(cls) -> date:
            return today()

    monkeypatch.setattr(file_writer, 'date', FakeDate)


class FailingWriter(BytesIO):
    def write(self, data: Buffer, /) -> int:
        raise OSError('echo failed')


class PartialWriter(BytesIO):
    def write(self, data: Buffer, /) -> int:
        return super().write(memoryview(data)[:2])


class TtyStdin(TextIOWrapper):
    def isatty(self) -> bool:
        return True


def test_echo_failure_does_not_discard_the_chunk_already_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    data = b'important log data'
    stdin = TextIOWrapper(BytesIO(data))
    stdout = TextIOWrapper(FailingWriter())

    with monkeypatch.context() as patches:
        patches.setattr(sys, 'stdin', stdin)
        patches.setattr(sys, 'stdout', stdout)

        with pytest.raises(typer.Exit) as failure:
            cli.main(tmp_path, echo=True)

    assert failure.value.exit_code == 1
    assert b''.join(path.read_bytes() for path in sorted(tmp_path.glob('*.log'))) == data


def test_echo_retries_partial_writes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    data = b'complete binary output\x00\xff'
    stdin = TextIOWrapper(BytesIO(data))
    writer = PartialWriter()
    stdout = TextIOWrapper(writer)

    with monkeypatch.context() as patches:
        patches.setattr(sys, 'stdin', stdin)
        patches.setattr(sys, 'stdout', stdout)
        cli.main(tmp_path, echo=True)

    assert writer.getvalue() == data


@pytest.mark.parametrize(('fail_on_call', 'expected'), [(2, b'one'), (3, b'one\nx')])
def test_log_write_failure_stops_log_writes(
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        fail_on_call: int,
        expected: bytes,
    ) -> None:  # fmt: skip  # Preserve the project's multiline parameter indentation.
    older = tmp_path / '2000-01-01.000001.log'
    older.write_bytes(b'older\n')
    real_open = OutputDir.open_log_file
    write_calls = 0

    def open_failing_log(output: OutputDir, day: date) -> OpenedLogFile:
        opened = real_open(output, day)
        real_write = opened.stream.write

        def write(data: Buffer, /) -> int:
            nonlocal write_calls
            write_calls += 1

            if write_calls == fail_on_call:
                raise OSError('injected log write failure')

            view = memoryview(data)

            if write_calls == fail_on_call - 1:
                view = view[:-1]

            return real_write(view)

        monkeypatch.setattr(opened.stream, 'write', write)
        return opened

    monkeypatch.setattr(OutputDir, 'open_log_file', open_failing_log)
    result = CliRunner().invoke(cli.app, [str(tmp_path), '--compress-after', '1'], input=b'one\nxy')
    assert result.exit_code == 1
    assert 'injected log write failure' in result.stderr
    assert write_calls == fail_on_call
    assert older.with_suffix('.log.zst').is_file()
    assert [path.read_bytes() for path in tmp_path.glob('*.log')] == [expected]


@pytest.mark.parametrize('stream_failure', [OSError, KeyboardInterrupt])
def test_shutdown_failure_does_not_hide_stream_failure(
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        stream_failure: type[BaseException],
    ) -> None:  # fmt: skip  # Preserve the project's multiline parameter indentation.

    class FailingReader:
        def __init__(self, *args: object, **kwargs: object) -> None:
            return

        def read(self) -> list[StreamBlock]:
            raise stream_failure('primary stream failure')

    def compress(*args: object, **kwargs: object) -> None:
        raise OSError('secondary compression failure')

    monkeypatch.setattr(cli, 'BlockStreamReader', FailingReader)
    monkeypatch.setattr(OutputDir, 'compress_old_logs', compress)
    result = CliRunner().invoke(cli.app, [str(tmp_path)], input=b'data')
    assert result.exit_code == (1 if stream_failure is OSError else 130)
    assert 'secondary compression failure' in result.stderr

    if stream_failure is OSError:
        assert 'primary stream failure' in result.stderr


@pytest.mark.parametrize('size', ['9' * 400 + '.5MB', '9' * 4500])
def test_overflowing_size_reports_a_usage_error(tmp_path: Path, size: str) -> None:
    output = tmp_path / 'logs'
    result = CliRunner().invoke(cli.app, [str(output), '--max-size', size], input=b'data')
    assert result.exit_code == 2
    assert not output.exists()


def test_noncanonical_sequence_names_are_not_deleted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _set_today(monkeypatch, lambda: DAY)
    unrelated = tmp_path / '2026-11-27.00000\u0661.log'
    unrelated.write_bytes(b'keep this file')
    copy_stream(
        BlockStreamReader(BytesIO(b'new').read1),
        [LogFileWriter(OutputDir(tmp_path, max_files=1), 1024)],
    )
    assert unrelated.read_bytes() == b'keep this file'
    assert (tmp_path / '2026-11-27.000001.log').read_bytes() == b'new'


def test_log_symlink_cannot_modify_a_file_outside_output(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _set_today(monkeypatch, lambda: DAY)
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
        copy_stream(
            BlockStreamReader(BytesIO(b'new').read1),
            [LogFileWriter(OutputDir(output, max_files=1), 1024)],
        )

    assert outside.read_bytes() == b'protected'


def test_broken_stdout_preserves_logs_and_exits_without_shutdown_traceback(tmp_path: Path) -> None:
    data = b'persist before echoing\x00\xff'
    process = subprocess.Popen(
        [sys.executable, '-m', 'logto_file', str(tmp_path), '--echo'],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    assert process.stdout is not None
    process.stdout.close()
    process.stdout = None

    try:
        _, stderr = process.communicate(input=data, timeout=10)
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=5)

    assert process.returncode == 1, stderr.decode(errors='replace')
    assert b'Exception ignored' not in stderr
    assert b'Traceback' not in stderr
    assert b''.join(path.read_bytes() for path in sorted(tmp_path.glob('*.log'))) == data


@pytest.mark.skipif(sys.platform != 'win32', reason='Windows denies deleting an open file.')
def test_retention_failure_does_not_leave_a_new_empty_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _set_today(monkeypatch, lambda: DAY)
    original = tmp_path / '2026-11-27.000001.log'
    original.write_bytes(b'old')

    with original.open('rb'), pytest.raises(PermissionError):
        copy_stream(
            BlockStreamReader(BytesIO(b'new').read1),
            [LogFileWriter(OutputDir(tmp_path, max_files=1), 3)],
        )

    assert sorted(tmp_path.iterdir()) == [original]
    assert original.read_bytes() == b'old'


def test_tty_stdin_refuses_without_creating_output(
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:  # fmt: skip  # Preserve the project's multiline parameter indentation.
    output = tmp_path / 'logs'
    stdin = TtyStdin(BytesIO(b'should not be read'))

    with monkeypatch.context() as patches:
        patches.setattr(sys, 'stdin', stdin)

        with pytest.raises(typer.Exit) as failure:
            cli.main(output)

    assert failure.value.exit_code == 2
    assert 'refusing to read from a terminal' in capsys.readouterr().err
    assert not output.exists()


def test_tty_stdin_refuses_without_modifying_existing_logs(
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:  # fmt: skip  # Preserve the project's multiline parameter indentation.
    logs = [tmp_path / f'2026-11-27.00000{index}.log' for index in range(1, 4)]

    for index, path in enumerate(logs, start=1):
        path.write_bytes(f'log-{index}'.encode())

    stdin = TtyStdin(BytesIO(b'should not be read'))

    with monkeypatch.context() as patches:
        patches.setattr(sys, 'stdin', stdin)

        with pytest.raises(typer.Exit) as failure:
            cli.main(tmp_path, max_files=1, compress_after=1)

    assert failure.value.exit_code == 2
    assert 'refusing to read from a terminal' in capsys.readouterr().err
    assert sorted(tmp_path.iterdir()) == logs

    for index, path in enumerate(logs, start=1):
        assert path.read_bytes() == f'log-{index}'.encode()


def test_missing_stdin_exits_with_error_without_creating_output(
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:  # fmt: skip  # Preserve the project's multiline parameter indentation.
    output = tmp_path / 'logs'

    with monkeypatch.context() as patches:
        patches.setattr(sys, 'stdin', None)

        with pytest.raises(typer.Exit) as failure:
            cli.main(output)

    assert failure.value.exit_code == 1
    assert 'Standard input is not available' in capsys.readouterr().err
    assert not output.exists()
