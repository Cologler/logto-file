# Architecture

## Codebase Map

- **Entry points**:
  - Console script `logto-file = "logto_file.cli:app"` (`pyproject.toml`)
  - Package runner `src/logto_file/__main__.py` (`python -m logto_file`)
- **Modules (`src/logto_file/`)**:
  - `cli.py`: Thin Typer CLI entry point (`app`, `main`): validates options (`--max-size` via `humanfriendly.parse_size`) and `sys.stdin` (`None` -> exit `1`, `isatty()` -> exit `2`) before side effects, constructs `OutputDir(output, max_files=max_files, compress_after=compress_after)`, wires `BlockStreamReader` (optionally wrapped in `TimestampStreamReader` when `--timestamp` is set) and peer `StreamWriter`s (`LogFileWriter`, optional `StdoutWriter`), runs `copy_stream`, prints errors/notes, and maps exit codes (`0`, `1`, `2`, `130`).
  - `stream.py`: Pure standard-library typed stream protocol and dispatch (`CHUNK_SIZE = 64 * 1024`, `format_timestamp`, `Chunk`, `Newline`, `Timestamp`, `StreamBlock`, `StreamReader`, `StreamWriter` with `write`/`close`, `BlockStreamReader`, `TimestampStreamReader`, and `copy_stream`).
  - `compression.py`: Pure standard-library single-file Zstandard compression (`compress_file(source: Path)`) with zero internal module dependencies.
  - `storage.py`: Managed log directory abstraction following Command-Query Separation (`LogFile`, `OpenedLogFile`, and `OutputDir` owning `path`, `max_files`, `compress_after`, `ensure`, `list_log_files`, `cleanup_compressed_duplicates`, `prune_log_files`, `compress_old_logs`, `_next_log_target`, and `open_log_file`, with zero constructor I/O).
  - `writers/`: Peer `StreamWriter` sinks (`write` and `close` only, zero constructor I/O):
    - `__init__.py`: Exports `LogFileWriter` and `StdoutWriter`.
    - `file.py`: `LogFileWriter(output: OutputDir, max_size, today)` focusing strictly on block serialization and daily/size file rotation while delegating directory cleanup, retention pruning (with new-file rollback), and exit compression to `OutputDir`.
    - `stdout.py`: `StdoutWriter` echoing typed blocks to stdout with lazy Rich `Console` creation for `Timestamp` coloring (`TIMESTAMP_STYLE`), plain/non-TTY/`NO_COLOR`/legacy-Windows handling, partial-write/flush handling, and failed-stdout descriptor silencing (`_silence_failed_stdout`).
- **Tests (`tests/`)**:
  - `test_storage.py`: `OutputDir` zero-I/O construction and limit validation, canonical ASCII log discovery, symlink/non-ASCII/zero-index exclusion, CQS duplicate cleanup, retention pruning with backward-clock safety, and pure `open_log_file` symlink refusal.
  - `test_stream.py`: `BlockStreamReader` (`Chunk`, `Newline`) and composable `TimestampStreamReader` (`Timestamp`) behavior, microsecond-floor formatting, `LogFileWriter` zero-I/O constructor, peer `StreamWriter` / `copy_stream` dispatch and cleanup, Rich TTY/non-TTY/`NO_COLOR`/legacy-Windows rendering in `StdoutWriter`, and `--timestamp` / `--echo` CLI integration.
  - `test_rotation.py`: Binary passthrough, size/midnight rotation, restart appending, retention across days, single-prune-on-first-write verification, CLI size parsing, and `--echo` behavior.
  - `test_compression.py`: `--compress-after` thresholds (`0` to disable), `.log.zst` preservation, restart sequence reservation, atomic temp-file cleanup on failure, and exit-lifecycle hooks.
  - `test_review.py`: Edge cases and regression tests—persist-before-echo on stdout failure, partial stdout writes, primary-exception preservation when shutdown compression fails, overflowing sizes, non-ASCII sequence names, symlink rejection, broken stdout shutdown suppression, Windows open-handle retention rollback, and missing/TTY `sys.stdin` rejection.

## Execution Flow

1. **CLI parsing and stdin check (`cli.py`)**: Typer validates `output` (`file_okay=False`), `max_size` (`_parse_size`, `>= 1`), `max_files` (`>= 1`), and `compress_after` (`>= 0`); `main()` then rejects `sys.stdin is None` (exit `1`) and `sys.stdin.isatty()` (exit `2`) before creating `output`, pruning, or running exit compression.
2. **Pipeline assembly (`cli.py`)**: Instantiates `BlockStreamReader`, wraps it in `TimestampStreamReader` when `--timestamp` is set, builds `OutputDir(output, max_files=max_files, compress_after=compress_after)`, and constructs `[LogFileWriter(output_dir, max_size), *([StdoutWriter()] if echo else [])]` (no filesystem side effects during construction).
3. **Typed streaming and peer fan-out (`stream.py`, `writers/`)**:
   - `BlockStreamReader` reads available bytes via `stdin.read1(CHUNK_SIZE)` (falling back to `stdin.read`) and splits strictly on LF into `Chunk` and `Newline` blocks; `TimestampStreamReader` wraps any `StreamReader` to inject `Timestamp` blocks at LF-delimited line starts.
   - `copy_stream(reader, writers)` dispatches each non-empty `list[StreamBlock]` batch sequentially to `writers` (`LogFileWriter` first, then `StdoutWriter` when `--echo` is enabled), and guarantees every writer's `close()` runs in `finally` (recording secondary `OSError`s via `add_note`).
   - On the first `write()` (or on rotation when `today() != active_day` or `size >= max_size`), `LogFileWriter` prepares `OutputDir` (`ensure()` + `cleanup_compressed_duplicates()` once), opens/rotates the active file via `OutputDir.open_log_file`, runs `OutputDir.prune_log_files` once per rotation, and writes unbuffered bytes (`buffering=0`) sliced across `max_size` boundaries.
   - `StdoutWriter` processes each batch through a single `match block:` loop, lazily constructing a Rich `Console` only when a `Timestamp` block arrives and flushing persisted bytes before returning.
4. **Shutdown (`LogFileWriter.close()`)**:
   - Closes any open file handle first, ensures empty-stream runs still prepare `OutputDir` and run `OutputDir.prune_log_files()` once, and then runs `OutputDir.compress_old_logs()`.
   - Any secondary `OSError` during `close()` is attached via `add_note()` so `copy_stream` and `cli.py` preserve primary streaming/`KeyboardInterrupt` failures and exit codes (`1` or `130`).

## Invariants & Boundaries

- **Canonical log namespace (`OutputDir.list_log_files`)**: Matches only regular files with ASCII `YYYY-MM-DD.<seq>.log[.zst]` names (`<seq>` at least 6 digits without leading-zero ambiguity above 6 digits, `index > 0`, valid `date.fromisoformat`). Symlinks, unrelated files, malformed dates, and non-ASCII digits are ignored.
- **Exclusive creation and rollback (`OutputDir.open_log_file` + `LogFileWriter._rotate`)**: New sequence files are opened with `'xb'` so an occupied path not recognized by `list_log_files` (such as a symlink) raises `FileExistsError` rather than overwriting or following outside `OUTPUT`. If `prune_log_files` fails after opening a brand-new file (e.g., Windows `PermissionError` when a reader holds an older log open), the new stream is closed and the empty file is unlinked before re-raising.
- **Retention safety (`OutputDir.prune_log_files`)**: `cleanup_compressed_duplicates` removes redundant `.log` files with an existing regular `.log.zst` archive before pruning or compression counting so interrupted compression pairs do not double-count against `--max-files`; `prune_log_files` deletes oldest `(date, index)` entries up to `max(0, len(files) - max_files)`, excluding `current` so an active file is never deleted even if the local clock moves backward.
- **Persist-before-echo & clean stdout failure**: `copy_stream` dispatches to `LogFileWriter` before `StdoutWriter`. When stdout breaks, `_silence_failed_stdout` redirects `stdout.fileno()` to `os.devnull` via `os.dup2` so Python's interpreter-shutdown flush does not emit an ignored exception or exit with status `120` instead of `1`.
- **Atomic exit compression (`compression.compress_file`)**: `OutputDir.compress_old_logs` compresses eligible files in oldest-to-newest order (stopping immediately on error) by writing zstd output to a hidden `NamedTemporaryFile` (`.<name>.*.tmp`) in `OUTPUT`, checking destination non-existence, renaming into `.log.zst`, and unlinking the `.log` source only after publishing. Temporary files are always cleaned up in `finally`.
- **Single-writer assumption**: No inter-process locking is implemented; callers must run at most one writer process per `OUTPUT` directory.

## Design Rationale

- **`OutputDir` owns directory policy; `LogFileWriter` owns byte/file rotation**: Keeping `max_files` and `compress_after` (along with `ensure`, `list_log_files`, `cleanup_compressed_duplicates`, `prune_log_files`, `open_log_file`, and `compress_old_logs`) on `OutputDir` eliminates directory-policy pass-through fields on `LogFileWriter` and makes `compression.py` a pure single-file leaf module (`compress_file`) with zero internal dependencies.
- **Typed `StreamBlock` batches + composable readers + peer `StreamWriter`s**: Separating byte-to-block splitting (`BlockStreamReader`) from timestamp injection (`TimestampStreamReader`) keeps each `StreamReader` single-purpose, while `LogFileWriter` and `StdoutWriter` share a uniform `StreamWriter` (`write`/`close`) interface with distinct presentation rules (plain ASCII timestamps on disk vs. Rich-colored timestamps on color terminals).
- **`read1` + unbuffered file writes**: Using `BufferedIOBase.read1` avoids waiting to fill 64 KiB on low-volume streams, and `buffering=0` makes each chunk visible to tailing readers immediately.
- **Exit-only compression**: Deferring compression until after `copy_stream` closes writers avoids CPU overhead and partial-frame complexity while piping live output, ensuring only closed, inactive files are compressed.
- **Stdlib `compression.zstd` + explicit `rich` dependency**: Leveraging Python 3.14's built-in Zstandard support keeps compression dependencies out of the graph, while `rich` is declared explicitly alongside `typer` and `humanfriendly` to render terminal-aware `--timestamp --echo` styling (`Style.render` / `Console`) without parsing or altering body bytes.
