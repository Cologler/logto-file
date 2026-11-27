# logto-file

A CLI that copies piped stdin to rotating files without changing the input bytes.

## Usage

```powershell
your-command | uv run logto-file logs
your-command | uv run logto-file logs --max-size 10MiB --max-files 1000
your-command | uv run logto-file logs --echo
your-command | uv run logto-file logs --no-compress
your-command | uv run logto-file logs --compress-after 10 --max-files 1000
```

- `OUTPUT` is a directory. It is created automatically if missing.
- `--echo` also writes each input chunk to stdout after that chunk has been
  logged, preserving the received bytes. Each chunk is flushed immediately.
  An echo failure stops the program with an error, but does not discard the
  chunk already read from stdin. Echo is disabled by default.
- Rotate before writing input from a new local calendar day, or when the current
  file reaches 10 MiB (10,485,760 bytes) by default.
- Files use names such as `2026-11-27.000001.log`. Sequence numbers increase
  within each date. On restart, append to the latest file for today if it has
  room, otherwise create the next file.
- Keep at most 1000 files by default, including the current file. Delete the
  oldest matching log files first, ordered by date and sequence. The limit also
  applies to files from earlier runs and earlier days. Only canonical ASCII
  filenames are managed; symlinks and other filenames are ignored. An
  occupied new log name is rejected rather than followed or overwritten.
- `--max-size` accepts humanfriendly sizes such as `10MB`, `10MiB`, `1.5GB`,
  or a plain byte count. Decimal units use powers of 1000 (`10MB` is
  10,000,000 bytes); binary units use powers of 1024 (`10MiB` is 10,485,760
  bytes). The parsed size must be at least one byte.
- `--max-files` is a positive integer and includes the current file and
  compressed `.log.zst` files. Both formats share the same retention order.
- `--compress-after` keeps the newest N logs uncompressed (default: 10).
  Older retained `.log` files become individual `.log.zst` files only after
  stdin reaches EOF or Ctrl+C ends streaming. No compression runs while the
  pipe is being consumed. If N is at least `--max-files`, no files qualify.
  Existing compressed logs remain compressed. The value must be positive.
- `--no-compress` skips exit compression, including on Ctrl+C, even when
  `--compress-after` is supplied. Rotation, retention, and echo still apply;
  existing compressed files remain part of retention. Compression is enabled
  by default.
- Restarting never appends to or reuses a compressed sequence. Compression
  publishes a complete archive before removing its original; existing
  archive names are preserved. Forced process termination cannot run exit
  compression.

Each input chunk is written immediately. Rotation happens when data arrives;
an idle pipe does not create empty daily files. Size boundaries can split
lines or multibyte characters; concatenating retained files in order preserves
the retained input bytes. Use one writer process per output directory.

## Development

Use Python 3.14 and uv on Windows:

```powershell
uv sync
uv run logto-file --help
uv run ruff check .
uv run ruff format --check .
uv run pytest
```

Open the repository in VS Code to use the workspace interpreter, Ruff formatter,
pytest discovery, and CLI debug configuration.

CLI code lives in `src/logto_file/`; tests live under `tests/`.
