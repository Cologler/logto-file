import sys
from io import BufferedIOBase
from pathlib import Path
from typing import Annotated

import typer
from humanfriendly import InvalidSize, parse_size

from .compression import compress_old_logs
from .rotation import copy_stream

app = typer.Typer(no_args_is_help=True)


def _parse_size(value: str | int) -> int:

    try:
        size = parse_size(str(value))
    except InvalidSize as error:
        raise typer.BadParameter('Expected a size such as 10MB, 10MiB, or a byte count.') from error

    if size < 1:
        raise typer.BadParameter('Size must be at least 1 byte.')

    return size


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
            typer.Option(min=1, help='Keep this many newest logs uncompressed; compress older logs on exit.'),
        ] = 10,
    ) -> None:  # fmt: skip  # Preserve the project's multiline parameter indentation.
    """Write stdin to dated logs in OUTPUT, rotating daily or at the size limit."""

    try:
        # read1 returns available pipe data without waiting for a full chunk.
        stdin = sys.stdin.buffer
        read_input = stdin.read1 if isinstance(stdin, BufferedIOBase) else stdin.read

        def read_chunk(size: int) -> bytes:
            chunk = read_input(size)

            if echo and chunk:
                sys.stdout.buffer.write(chunk)
                # Flush each chunk so downstream readers see live input before EOF.
                sys.stdout.buffer.flush()

            return chunk

        try:
            copy_stream(read_chunk, output, max_size, max_files)
        finally:
            # copy_stream closes its file before returning or raising, so zstd
            # never competes with the live pipe, including during Ctrl+C exit.
            if output.is_dir():
                compress_old_logs(output, compress_after)
    except OSError as error:
        typer.echo(f'Error: {error}', err=True)
        raise typer.Exit(code=1) from error
    except KeyboardInterrupt:
        raise typer.Exit(code=130) from None
