# logto-file

A CLI that copies piped stdin to rotating files without changing the input bytes.

## Usage

```powershell
your-command | uv run logto-file logs
your-command | uv run logto-file logs --max-size 10MiB --max-files 1000
your-command | uv run logto-file logs --echo
```

- `OUTPUT` is a directory. It is created automatically if missing.
- `--echo` also writes each input chunk to stdout immediately, preserving
  the received bytes. It is disabled by default.
- Rotate before writing input from a new local calendar day, or when the current
  file reaches 10 MiB (10,485,760 bytes) by default.
- Files use names such as `2026-11-27.000001.log`. Sequence numbers increase
  within each date. On restart, append to the latest file for today if it has
  room, otherwise create the next file.
- Keep at most 1000 files by default, including the current file. Delete the
  oldest matching log files first, ordered by date and sequence. The limit also
  applies to files from earlier runs and earlier days. Other filenames are ignored.
- `--max-size` accepts humanfriendly sizes such as `10MB`, `10MiB`, `1.5GB`,
  or a plain byte count. Decimal units use powers of 1000 (`10MB` is
  10,000,000 bytes); binary units use powers of 1024 (`10MiB` is 10,485,760
  bytes). The parsed size must be at least one byte.
- `--max-files` is a positive integer and includes the current file.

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
