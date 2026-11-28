# logto-file

A CLI that copies piped stdin to daily- and size-rotated log files without altering input bytes, with bounded file retention and optional Zstandard exit compression.

- **Verbatim binary passthrough**: reads available bytes (`read1`) and writes immediately (`buffering=0`) without encoding or newline translation.
- **Daily and size rotation**: rotates on a new local calendar day or when the active file reaches `--max-size`.
- **Bounded retention**: enforces `--max-files` across all managed `.log` and `.log.zst` files from all runs and dates.
- **Live tee (`--echo`)**: mirrors each chunk to stdout after persisting it to disk.
- **Line timestamps (`--timestamp`)**: prefixes each line with a local `[HH:MM:SS.mmm] ` timestamp (plain text on disk, Rich-colored in `--echo` on color terminals).
- **Deferred compression**: compresses older retained logs into individual `.log.zst` archives after streaming ends.

## Requirements & Installation

Requires **Python 3.14+** (uses the standard library `compression.zstd` module) and [uv](https://docs.astral.sh/uv/).

Install `logto-file` directly from GitHub as a user-wide CLI tool with uv:

```powershell
uv tool install git+https://github.com/Cologler/logto-file
```

Or install from a local clone:

```powershell
uv tool install .
```

To run directly from a clone of this repository without installing globally:

```powershell
uv sync
your-command | uv run logto-file logs
```

Or run the module directly inside the environment:

```powershell
your-command | python -m logto_file logs
```

## Usage

```text
logto-file [OPTIONS] OUTPUT
```

Examples in PowerShell:

```powershell
# Write stdin to .\logs with defaults (10MiB max size, 1000 max files, compress after 10)
your-command | uv run logto-file logs

# Rotate every 10MiB and retain at most 1000 files
your-command | uv run logto-file logs --max-size 10MiB --max-files 1000

# Mirror stdin bytes to stdout after persisting each chunk to disk
your-command | uv run logto-file logs --echo

# Prefix each line with [HH:MM:SS.mmm] on disk and color the timestamp in --echo
your-command | uv run logto-file logs --timestamp --echo

# Keep the newest 10 files uncompressed and compress older ones on exit
your-command | uv run logto-file logs --compress-after 10 --max-files 1000

# Disable Zstandard compression on exit
your-command | uv run logto-file logs --compress-after 0
```

> **PowerShell 7.4+ note:** Direct native-to-native pipes (`your-command | logto-file ...`) buffer output until the upstream process exits. For live streaming from long-running native commands, see [PowerShell 7.4+ Native Pipe Buffering](#powershell-74-native-pipe-buffering).

## Options

| Argument / Option | Default | Description |
| --- | --- | --- |
| `OUTPUT` | *(required)* | Output directory, created automatically if missing. Rejected with exit code `2` if it points to an existing file. |
| `--max-size SIZE` | `10MiB` | Target maximum file size before rotating at a line boundary. Accepts `humanfriendly` sizes: plain byte counts (`1000`), decimal units using powers of 1000 (`10MB` = 10,000,000 bytes, `1.5GB`), or binary units using powers of 1024 (`10MiB` = 10,485,760 bytes, `1KiB` = 1,024 bytes). Must be at least 1 byte. |
| `--max-files INT` | `1000` | Maximum managed log files retained, including the active file and `.log.zst` archives. Must be at least 1. |
| `--echo` | `off` | Also write each received chunk to stdout (flushed immediately) after writing it to disk. |
| `--timestamp` | `off` | Prefix each LF-delimited line with a local `[HH:MM:SS.mmm] ` timestamp on disk, and color the timestamp with Rich in `--echo` when stdout supports color. |
| `--compress-after INT` | `10` | Keep the newest `N` managed logs uncompressed and compress older `.log` files to `.log.zst` after streaming stops. Use `0` to disable exit compression; must be at least 0. |

## Behavior

### File Naming and Restart

- Managed files use canonical ASCII names in the form `YYYY-MM-DD.NNNNNN.log` (or `.log.zst` once compressed), using the local calendar date and 1-based sequence numbers zero-padded to at least 6 digits (expanding naturally past 6 digits when needed).
- Each run opens a new log on its first input and at each rotation. The new sequence follows the day's highest existing sequence, including compressed logs. If another writer claims the selected sequence, creation retries up to 10 times.
- Only regular files matching canonical ASCII log names are managed. Unrelated files, invalid calendar dates, non-ASCII digits, and symlinks are ignored. New sequence files are opened with exclusive creation (`xb`) so an occupied unrecognized name (such as a symlink) fails rather than being followed or overwritten.

### Streaming, Rotation, and Echo

- `logto-file` checks `sys.stdin.isatty()` and refuses interactive terminal input with exit code `2` before creating `OUTPUT` or touching existing logs, while still accepting piped or redirected stdin (such as `< input.txt` or `< NUL`).
- Input bytes are copied verbatim from stdin without text decoding or newline conversion. `logto-file` reads available pipe data (`read1`, up to 64 KiB) and writes immediately with unbuffered file I/O (`buffering=0`).
- Rotation is lazy and strictly aligned to LF (`\n`) line boundaries: `logto-file` never splits a single line across files on either a local calendar day change or `--max-size` overflow. An empty or idle pipe does not create empty log files, and a stream without `\n` writes continuously to the current file. Daily rotation dates are monotonic within a run (clamped if the system clock moves backward).
- At the start of a line on the same calendar day, `logto-file` keeps a line in the active file whenever the active file is empty (`0` bytes) or `current_size + line_length / 2 <= --max-size`, and rotates to a new sequence file before writing when `current_size >= --max-size` or `current_size + line_length / 2 > --max-size`. Concatenating retained files in chronological order (after decompressing `.log.zst` files) reproduces the retained byte stream.
- With `--echo`, each chunk is persisted to disk before it is written to stdout (retrying partial writes) and flushed immediately. An echo failure exits with code `1` without discarding the chunk already written to disk and without emitting a Python shutdown traceback.
- With `--timestamp`, each line (split strictly on LF `\n`, preserving bare `\r`, binary bytes, and literal `[...]` text verbatim) is prefixed with a local `[HH:MM:SS.mmm] ` timestamp as bytes arrive (monotonic within a run, clamped if the system clock moves backward). Log files always receive plain ASCII timestamps; `--echo` styles only the timestamp prefix using Rich when stdout is a color terminal (and omits ANSI escape sequences when redirected or when `NO_COLOR` is set).

### Retention

- Retention counts all managed `.log` and `.log.zst` files across all runs and dates, deleting the oldest `(date, sequence)` files first while always keeping the currently active file (even if the local system clock moves backward).
- Pruning runs at startup and whenever a file is opened or rotated. If deleting an old file fails while opening a new file (for example, on Windows when another process holds an old file open), the newly created empty file is closed and removed while existing logs remain untouched.

### Exit Compression

- Compression uses Python 3.14's built-in `compression.zstd` module and never runs while stdin is actively streaming. It runs only after streaming finishes and the active log file is closed (on EOF, `Ctrl+C`, or a stream error). Forced process termination bypasses exit compression.
- `logto-file` keeps the newest `--compress-after` managed files (counting both `.log` and `.log.zst`) uncompressed and compresses older `.log` files into individual `.log.zst` files from oldest to newest (stopping on error). If `--compress-after` is greater than or equal to `--max-files`, no files qualify for compression.
- Each archive is published atomically: compressed data is written to a temporary file outside the managed log namespace, renamed to `.log.zst` once complete, and only then is the original `.log` removed. Existing `.log.zst` archives are never overwritten or recompressed; if a `.log` and its `.log.zst` archive coexist from an interrupted compression, the existing `.log.zst` archive is preserved and the redundant `.log` is removed before retention and compression counting. If compression fails before publishing, the original `.log` is kept intact and the temporary file is cleaned up.
- `--compress-after 0` skips exit compression while keeping rotation, retention (including existing `.log.zst` files), and `--echo` active.

## Exit Codes

| Code | Meaning |
| --- | --- |
| `0` | Completed normally (stdin reached EOF and exit compression, if enabled, succeeded). |
| `1` | Runtime I/O error (log write, retention deletion, `--echo` write, or exit compression failure). |
| `2` | Invalid CLI arguments, options, or interactive terminal stdin (validated before creating `OUTPUT`). |
| `130` | Interrupted by `Ctrl+C` (`KeyboardInterrupt`). |

If exit compression fails after a streaming error or `Ctrl+C`, the compression error is printed to stderr while preserving the primary exit code (`1` or `130`).

## Operational Notes

- Use only one `logto-file` writer process per `OUTPUT` directory; there is no cross-process file locking.

### PowerShell 7.4+ Native Pipe Buffering

- **Cause:** In PowerShell 7.4+, piping one native executable directly into another (`your-command | logto-file ...`) uses PowerShell's native byte pipe (`PSNativeCommandPreserveBytePipe`). PowerShell buffers that byte stream until the upstream process exits before forwarding it to `logto-file`'s `stdin`. Even though `logto-file` uses `read1` and unbuffered file writes, live output from long-running native commands (such as `ping -t` or servers) will not be written to disk or printed via `--echo` until the upstream command exits.
- **Option 1 — Use `cmd /c` (recommended for exact bytes / binary streams):**

  ```powershell
  cmd /c "your-command | uv run logto-file logs --echo"
  ```

  `cmd.exe` connects the two processes directly through an OS anonymous pipe, enabling real-time streaming without text decoding or re-encoding.
- **Option 2 — Insert `% { $_ }` for live line-by-line text streaming:**

  ```powershell
  your-command | % { $_ } | uv run logto-file logs --echo
  ```

  Inserting a PowerShell pipeline step (`ForEach-Object` alias `%`, or `Out-String -Stream`) breaks the native byte pipe and restores live line-by-line forwarding. **Caveat:** PowerShell decodes upstream stdout using `[Console]::OutputEncoding` and re-encodes it using `$OutputEncoding` (UTF-8 by default in PowerShell 7) with platform line endings, so use this only for text streams—it does not preserve binary data or exact original bytes/encodings.

## Development

Use Python 3.14 and `uv` on Windows (source code lives under `src/logto_file/` and tests under `tests/`):

```powershell
uv sync
uv run logto-file --help
uv run ruff check .
uv run ruff format --check .
uv run pytest
```

Open the repository in VS Code to use the configured `.venv` interpreter, Ruff formatter/import sorting, pytest discovery, and CLI debug launch configuration.

## License

[MIT License](LICENSE)
