# Architecture

## Codebase Map

- **Entry points**:
  - Console script `logto-file = "logto_file.cli:app"` (`pyproject.toml`)
  - Package runner `src/logto_file/__main__.py` (`python -m logto_file`)
- **Modules (`src/logto_file/`)**:
  - `cli.py`: Typer CLI definition (`app`, `main`), `--max-size` validation via `humanfriendly.parse_size`, missing/TTY `sys.stdin` rejection before side effects, binary `read1`/`read` selection, `--echo` partial-write/flush handling (`_echo_chunk`), failed-stdout descriptor silencing (`_silence_failed_stdout`), shutdown exit-compression orchestration, and exit code mapping (`0`, `1`, `2`, `130`).
  - `rotation.py`: Canonical ASCII log discovery (`_log_files`), oldest-first retention pruning (`_prune`), daily/size file opening and rollback (`_open_file`), and the main `copy_stream` loop (`CHUNK_SIZE = 64 * 1024`).
  - `compression.py`: Deferred Zstandard exit compression (`compress_old_logs`, `_compress_file`) using stdlib `compression.zstd`.
- **Tests (`tests/`)**:
  - `test_rotation.py`: Binary passthrough, size/midnight rotation, restart appending, retention across days, CLI size parsing, and `--echo` behavior.
  - `test_compression.py`: `--compress-after` thresholds (`0` to disable), `.log.zst` preservation, restart sequence reservation, atomic temp-file cleanup on failure, and exit-lifecycle hooks.
  - `test_review.py`: Edge cases and regression tests—persist-before-echo on stdout failure, partial stdout writes, primary-exception preservation when shutdown compression fails, overflowing sizes, non-ASCII sequence names, symlink rejection, broken stdout shutdown suppression, Windows open-handle retention rollback, and missing/TTY `sys.stdin` rejection.

## Execution Flow

1. **CLI parsing and stdin check (`cli.py`)**: Typer validates `output` (`file_okay=False`), `max_size` (`_parse_size`, `>= 1`), `max_files` (`>= 1`), and `compress_after` (`>= 0`); `main()` then rejects `sys.stdin is None` (exit `1`) and `sys.stdin.isatty()` (exit `2`) before creating `output`, pruning, or running exit compression.
2. **Streaming (`rotation.py:copy_stream`)**:
   - Creates `output` if missing and runs initial `_prune` on existing managed files.
   - Loops reading available bytes via `stdin.read1(CHUNK_SIZE)` (falling back to `stdin.read`).
   - Lazily opens or rotates files only when non-empty bytes arrive and either `stream is None`, `today() != active_day`, or `size >= max_size`.
   - Writes chunks using unbuffered binary I/O (`buffering=0`), slicing across `max_size` boundaries as needed.
   - Calls `on_chunk(chunk)` (`_echo_chunk`) only after the entire chunk is persisted to disk.
3. **Shutdown (`cli.py:main` `finally` block)**:
   - `copy_stream` closes any open log stream in its own `finally`.
   - If `compress_after > 0` and `output.is_dir()`, `compress_old_logs(output, compress_after)` runs after streaming stops.

## Invariants & Boundaries

- **Canonical log namespace (`_log_files`)**: Shared by both `rotation.py` and `compression.py`. Matches only regular files with ASCII `YYYY-MM-DD.<seq>.log[.zst]` names (`<seq>` at least 6 digits without leading-zero ambiguity above 6 digits, `index > 0`, valid `date.fromisoformat`). Symlinks, unrelated files, malformed dates, and non-ASCII digits are ignored.
- **Exclusive creation and rollback (`_open_file`)**: New sequence files are opened with `'xb'` so an occupied path not recognized by `_log_files` (such as a symlink) raises `FileExistsError` rather than overwriting or following outside `OUTPUT`. If `_prune` fails after opening a brand-new file (e.g., Windows `PermissionError` when a reader holds an older log open), the new stream is closed and the empty file is unlinked before re-raising.
- **Retention safety (`_prune`)**: Reconciles interrupted compression pairs first (`_cleanup_compressed_duplicates`) so a coexisting `.log` and regular `.log.zst` archive do not double-count against `--max-files`, then deletes oldest `(date, index)` entries up to `max(0, len(files) - max_files)`, excluding `current` so an active file is never deleted even if the local clock moves backward.
- **Persist-before-echo & clean stdout failure**: `copy_stream` writes to disk before invoking `on_chunk`. When stdout breaks, `_silence_failed_stdout` redirects `sys.stdout.fileno()` to `os.devnull` via `os.dup2` so Python's interpreter-shutdown flush does not emit an ignored exception or exit with status `120` instead of `1`.
- **Atomic exit compression (`_compress_file`)**: Compresses eligible files in oldest-to-newest order (stopping immediately on error) by writing zstd output to a hidden `NamedTemporaryFile` (`.<name>.*.tmp`) in `OUTPUT`, checking destination non-existence, renaming into `.log.zst`, and unlinking the `.log` source only after publishing. Coexisting `<name>.log` and regular `<name>.log.zst` files are treated as an interrupted post-rename state and reconciled by removing the redundant `.log` before retention and compression counting (and inside `_compress_file`). Temporary files are always cleaned up in `finally`.
- **Exception priority on shutdown**: If `copy_stream` raised (`OSError`, `KeyboardInterrupt`, etc.) and `compress_old_logs` also raises `OSError`, `cli.py` logs the secondary compression error to stderr and preserves the primary failure/exit code.
- **Single-writer assumption**: No inter-process locking is implemented; callers must run at most one writer process per `OUTPUT` directory.

## Design Rationale

- **`read1` + unbuffered file writes**: Using `BufferedIOBase.read1` avoids waiting to fill 64 KiB on low-volume streams, and `buffering=0` makes each chunk visible to tailing readers immediately.
- **Exit-only compression**: Deferring compression until after `copy_stream` exits avoids CPU overhead and partial-frame complexity while piping live output, ensuring only closed, inactive files are compressed.
- **Stdlib `compression.zstd`**: Leveraging Python 3.14's built-in Zstandard support keeps runtime dependencies minimal (`typer` and `humanfriendly` only).
