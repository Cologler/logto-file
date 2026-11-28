import os
import sys
from collections.abc import Callable
from io import BufferedIOBase
from pathlib import Path
from typing import Annotated

import typer
from humanfriendly import InvalidSize, parse_size
from rich.console import Console

from .compression import compress_old_logs
from .rotation import copy_stream
from .timestamp import TimestampStream, echo_segments

app = typer.Typer(no_args_is_help=True)


def _parse_size(value: str | int) -> int:

    try:
        size = parse_size(str(value))
    except (InvalidSize, ValueError, OverflowError) as error:
        raise typer.BadParameter('Expected a size such as 10MB, 10MiB, or a byte count.') from error

    if size < 1:
        raise typer.BadParameter('Size must be at least 1 byte.')

    return size


def _echo_chunk(chunk: bytes) -> None:
    remaining = memoryview(chunk)

    try:
        while remaining:
            written = sys.stdout.buffer.write(remaining)

            if written is None or written <= 0:
                raise OSError('Unable to echo input to stdout.')

            remaining = remaining[written:]

        # Flush so downstream readers see live data before EOF, even under redirection.
        sys.stdout.buffer.flush()
    except OSError:
        # Windows can report a closed pipe as a plain OSError rather than EPIPE.
        _silence_failed_stdout()
        raise


def _silence_failed_stdout() -> None:

    try:
        descriptor = sys.stdout.fileno()

        # Python flushes stdout again at shutdown; redirect the failed descriptor
        # so that flush cannot replace our error exit with status 120.
        with open(os.devnull, 'wb') as sink:
            os.dup2(sink.fileno(), descriptor)

    except OSError, ValueError:
        # Cleanup is best-effort: streams without a usable descriptor must not
        # replace the original echo error with a secondary failure.
        pass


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
        read_chunk = read_input
        on_chunk: Callable[[bytes], None] | None = _echo_chunk if echo else None

        if timestamp:
            timestamped = TimestampStream(read_input, capture_segments=echo)
            read_chunk = timestamped.read

            if echo:
                console = Console(file=sys.stdout, highlight=False, markup=False)

                def echo_timestamped(_: bytes) -> None:

                    try:
                        echo_segments(timestamped.take_segments(), console, _echo_chunk)
                    except OSError:
                        _silence_failed_stdout()
                        raise

                on_chunk = echo_timestamped

        stream_failed = False

        try:
            copy_stream(read_chunk, output, max_size, max_files, on_chunk=on_chunk)
        except BaseException:
            # Preserve the primary failure even if optional shutdown work also fails.
            stream_failed = True
            raise
        finally:
            try:
                # copy_stream has closed its file; no compression runs during copying.
                if compress_after > 0 and output.is_dir():
                    compress_old_logs(output, compress_after)

            except OSError as error:
                if not stream_failed:
                    raise

                typer.echo(f'Compression error: {error}', err=True)
    except OSError as error:
        typer.echo(f'Error: {error}', err=True)
        raise typer.Exit(code=1) from error
    except KeyboardInterrupt:
        raise typer.Exit(code=130) from None
