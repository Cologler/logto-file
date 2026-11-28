# AGENTS.md

## Core Development Environment

- Use Python 3.14 and uv for package and environment management. The local
  interpreter is pinned in `.python-version`; dependencies are locked in `uv.lock`.
- Develop and run tests locally on Windows using the project's `.venv`.
- Use VS Code with the workspace settings in `.vscode/`.
- Use Typer for the CLI. The `logto-file` console entry point is
  `logto_file.cli:app`; implementation belongs under `src/logto_file/`.
- Use pytest for tests under `tests/`.
- Add or remove dependencies through uv. Put development tools in the `dev`
  dependency group and use `P:/packages/uv-cache` as the uv cache directory.

## Architecture Notes

- **Ownership and location:** `.agents/ARCHITECTURE.md` is owned and maintained
  solely by coding agents; humans do not manually maintain it. As the codebase
  grows, agents may split details into `.agents/architecture/` while keeping
  `.agents/ARCHITECTURE.md` as the entry point.
- **Content:** Record the codebase map (entry points, module responsibilities,
  and key flows), architectural boundaries and invariants, and design rationale
  explaining why decisions were made rather than restating what the code shows.
- **Maintenance:** Read `.agents/ARCHITECTURE.md` when present while orienting in
  the repository. Freely create, update, reorganize, or prune it as the codebase
  evolves. Update or remove stale entries when structure, invariants, or design
  decisions change so it reflects the current codebase.
- **Version control:** Commit `.agents/ARCHITECTURE.md` and any files under
  `.agents/architecture/` to the repository. Do not add them to `.gitignore`.

## Python Preferences

- **Scope and precedence:** Follow the user's current instructions, respect
  project configuration, and preserve existing API contracts. Apply preferences
  within the requested scope and avoid unrelated style changes.
- **Fixed-key dictionaries:** Always explicitly define and use a `TypedDict`
  for dictionaries with fixed keys.
- **Thread safety:** Reason about multithreaded race conditions as if the GIL
  were absent, regardless of Python version, interpreter build, or runtime GIL
  setting. Do not rely on the GIL or incidental atomicity of built-in operations
  for correctness. Use explicit synchronization or thread-safe abstractions for
  shared mutable state, including compound read-modify-write and check-then-act
  operations.
- **Tests and requirements:** Tests must follow requirements. When requirements
  and existing tests conflict, update the tests rather than altering the design
  or implementation to fit the tests.
- **Test-only parameters:** When adding a parameter to a public function or
  method for unit testing, prefix the parameter name with `_` and state in the
  docstring that it is prohibited for external use.
- **Blank lines around statement blocks:** Place a blank line before and after
  a statement block, such as an `if` or `try` statement. If variables declared
  immediately before the block are used only by it, treat their declarations as
  part of the block and place the leading blank line before them. If cleanup
  immediately follows for objects associated with that block, treat it as part
  of the block and place the trailing blank line after it.
- **Parameter validation:** Place a blank line after parameter validation code
  in a function body.
- **Multiline function parameters:** When function parameters span multiple
  lines, indent the parameters by two indentation levels and the closing
  parenthesis by one indentation level relative to the `def` statement. Append
  this comment to the closing line of the function header:

  `# fmt: skip  # Preserve the project's multiline parameter indentation.`
- **Ruff:** Follow `pyproject.toml` for lint and formatting rules. Changes must
  pass `uv run ruff check .` and `uv run ruff format --check .`.
- **Type checking:** Changes must pass Pyright checks if Pyright is available
  on the system.
