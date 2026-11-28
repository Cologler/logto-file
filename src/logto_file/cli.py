import sys
from io import BufferedIOBase
from pathlib import Path
from typing import Annotated

import typer
from humanfriendly import InvalidSize, parse_size

from .storage import OutputDir
from .stream import BlockStreamReader, StreamReader, StreamWriter, TimestampStreamReader, copy_stream
from .writers import LogFileWriter, StdoutWriter

app = typer.Typer(no_args_is_help=True)


def _parse_size(value: str | int) -> int:

    try:
        size = parse_size(str(value))
    except (InvalidSize, ValueError, OverflowError) as error:
        raise typer.BadParameter('Expected a size such as 10MB, 10MiB, or a byte count.') from error

    if size < 1:
        raise typer.BadParameter('Size must be at least 1 byte.')

    return size


def _echo_error_notes(error: BaseException) -> None:

    for note in getattr(error, '__notes__', ()):
        typer.echo(f'Error: {note}', err=True)


@app.command()
def main(
        output: Annotated[Path, typer.Argument(file_okay=False, help='Output directory; created if missing.')],
        max_size: Annotated[
            int,
            typer.Option(
                parser=_parse_size,
                metavar='SIZE',
                show_default='10MiB',
                help='Maximum file size, such as 10MB, 10MiB, or a byte count.',
            ),
        ] = 10 * 1024 * 1024,
        max_files: Annotated[int, typer.Option(min=1, help='Maximum total files, including the current file.')] = 1000,
        echo: Annotated[bool, typer.Option('--echo', help='Also copy input bytes to stdout.')] = False,
        compress_after: Annotated[
            int,
            typer.Option(
                min=0,
                help='Keep this many newest logs uncompressed; compress older logs on exit. Use 0 to disable compression.',
            ),
        ] = 10,
        timestamp: Annotated[
            bool,
            typer.Option('--timestamp', help='Prefix each line with a local [HH:MM:SS.mmm] timestamp.'),
        ] = False,
    ) -> None:  # fmt: skip  # Preserve the project's multiline parameter indentation.
    """Write stdin to dated logs in OUTPUT, rotating daily or at the size limit."""

    if sys.stdin is None:
        typer.echo('Error: Standard input is not available.', err=True)
        raise typer.Exit(code=1)

    if sys.stdin.isatty():
        typer.echo('Error: Stdin must be piped or redirected; refusing to read from a terminal.', err=True)
        raise typer.Exit(code=2)

    try:
        # read1 returns available pipe data without waiting for a full chunk.
        stdin = sys.stdin.buffer
        read_input = stdin.read1 if isinstance(stdin, BufferedIOBase) else stdin.read
        reader: StreamReader = BlockStreamReader(read_input)

        if timestamp:
            reader = TimestampStreamReader(reader)

        output_dir = OutputDir(output, max_files=max_files, compress_after=compress_after)
        writers: list[StreamWriter] = [LogFileWriter(output_dir, max_size)]

        if echo:
            writers.append(StdoutWriter())

        copy_stream(reader, writers)
    except OSError as error:
        typer.echo(f'Error: {error}', err=True)
        _echo_error_notes(error)
        raise typer.Exit(code=1) from error
    except KeyboardInterrupt as error:
        _echo_error_notes(error)
        raise typer.Exit(code=130) from None
