# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/)
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [1.6.0] - 2026-12-31

### Changed (breaking)

- **The command line keeps the suite's JSON contract.** `tempfile` prints one envelope, `{"ok": true, "data": {"s3_address": ..., "public_url": ...}, "error": null}`, in place of the bare object. A script reads `.data.s3_address` where it read `.s3_address`. The other commands keep their plain line and take `--json` to print the envelope. A failure under `--json` prints `{"ok": false, "data": null, "error": {"type", "message"}}` on stdout.
- **`exists` exits 2 when the check could not run.** It exits 0 for an object that is there and 1 for one that is not, as before. A check that raised (bad credentials, unreachable endpoint) used to exit 1 too, so a script could not tell "absent" from "the check crashed".

### Added

- **Resumable, retried, verified transfers.** `upload` and `download` take `retries=3`, `resume=True` and `overwrite=True`, the flags of sftp-helper; `download` also takes `sha256`. Downloaded bytes land in `<file>.part`. After a cut it resumes with a ranged `GetObject`, in the same call or a later one. The object's ETag (`If-Match`) pins the version a resume continues. Size, then SHA-256, are checked before the file is renamed in one step. An upload of several parts finds its unfinished multipart upload on the next call, then sends only the parts S3 lacks or holds with another content. Only network errors are retried, with full-jitter backoff.

- **`upload_many` and `download_many`.** Each takes a list of pairs, `(local_path, s3_address)` for an upload and `(s3_address, local_path)` for a download: the names, the argument order and the `overwrite` / `progress` flags of sftp-helper. One progress bar covers the whole batch. With `overwrite=False`, a file already in place with the same size is skipped. `download_many` checks each key of the batch before the first byte moves.
- **Folders** in one call. `upload` of a directory sends the files under it below the prefix `s3_address`, hidden entries left out. `download` of an address ending in `/` brings the whole prefix back into a local directory. A key that would land outside that directory (`a/../../x`) is refused. The CLI takes both through `--input DIR` and `--key PREFIX/`.

### Changed

- **More plumbing comes from os-helper, now required at 5.2.0 or later.** The HTTP API makes and removes its scratch folders through os-helper. The in-memory key of a cached client hashes the secret through `osh.hash_string(algorithm="sha256")`, the same SHA-256 as before. An upload with no destination and `remote_tempfile()` draw their keys from `osh.random_name(size=32)`: 32 hex characters, 128 bits, as before.
- **The command line and the MCP server set up logging once.** Warnings and errors reach stderr in the suite's format; INFO lines stay quiet. stdout keeps only the JSON a script reads.
- **Parts sized for each transfer.** Every upload and download used boto3's defaults: 8 MiB parts and 10 threads, whatever the object. Each part pays the pacing gap, so a large object spent much of its time waiting. The part size now grows with the object's size, up to the 10,000-part limit of AWS S3 and MinIO, then with the measured throughput (about 10 s per part, 256 MiB at most, from 5 MiB to 5 GiB). The parts travel one after the other over the one shared client. boto3's transfer manager (`TransferConfig`) is gone, so no upload or download opens a second connection.
- **No upper bound on any dependency.** `click`, `os-helper`, `boto3`, `botocore`, `fastapi`, `uvicorn`, `python-multipart` and `fastmcp` keep their floor and lose their cap, which refused a newer release with no recorded reason. The test suite passes against os-helper 5.0.0.

- **`bucket-helper-mcp` listens on port 8006 by default, instead of 8000.** Nine bricks of the suite shared port 8000, so no two of them ran side by side. The suite's Code Mode gateway, one MCP endpoint in front of every running brick, found none of them to reach. `--port` and `BUCKET_HELPER_PORT` choose another port as before.
- **The Windows console fix comes from os-helper.** The cp1252 fix of the previous release now calls os-helper's `console_never_refuses_a_character()` in place of a local copy of that function. os-helper 4.4.0 is the new minimum: the folder walk skips hidden entries through `folder_description(skip_hidden=True)`, while `sha256_file` hashes a downloaded file.
- **The MCP (Model Context Protocol) surface runs on FastMCP.** Installing the `[mcp]` extra now pulls `fastmcp` in place of `fastapi-mcp` and its `mcp<2` cap, which clashed with every package needing version 2 of the `mcp` library. Python 3.11 and later get fastmcp 4, built on `mcp` 2.x, while Python 3.10 gets fastmcp 3, which stays on `mcp` 1.x. Every HTTP route is published as a tool at the same `/mcp` path, as before.

### Fixed

- **`POST /download` of an absent key returns 404.** It returned 502, as if the store had failed. A key ending in `/` now returns 400, since the route sends back one object.
- **`--help` shows each command summary whole.** `download`, `exists` and `upload` lost the end of their line to click's truncation (`to...`).
- **An empty file uploads and downloads.** `upload` refused a 0-byte file and `download` raised on an empty object. S3 stores objects "from zero to 50 TB". Both now pass through, in a batch as well as alone.
- **A settings file no longer borrows an endpoint from the shell.** Before this fix, a `settings.yaml` written for AWS took the `S3_ENDPOINT_URL` left in the shell for a MinIO server. The AWS keys then signed requests sent to that MinIO. Optional keys now come only from the source that supplied the four required ones: the file, or the environment when no file holds them. Beside a complete file, an exported variable is ignored. One warning names it, without its value. Whoever kept the endpoint in the shell next to a file now writes it in the file.
- **The quick start runs as written.** `settings.yaml.example` is missing from the PyPI package, so its `cp` failed. A shell heredoc now writes the configuration file. The quick start opens on a local MinIO server ready to copy (`docker run`, credentials `minioadmin`). A test replays the block against moto, a mock of S3.
- **`bucket-helper-mcp` without its extra prints one line.** A missing extra ended in a traceback that buried the install command. The command, `--help` included, now prints that command (`pip install "bucket-helper[mcp]"`) on one line and exits 1. A library import of the module raises `ImportError` as before.

## [1.5.1] - 2026-12-07

### Fixed

- **`--help` survives a redirected Windows console.** Redirected on Windows (`--help > help.txt`, a CI log), stdout takes the cp1252 code page, which has neither ⭐️ nor →, so the last line of the help killed the command with a `UnicodeEncodeError`. stdout and stderr now print `?` for a character the code page lacks; a test replays the `--help` of each console script on a cp1252 stream.

## [1.5.0] - 2026-11-23

### Added

- Every command line ends its `--help` on one line, after a blank one: `⭐️ on GitHub: https://github.com/warith-harchaoui/bucket-helper`. A test checks it for each console script. README.md and LISEZMOI.md carry one invitation to star the repository, right after the paragraph that says what the tool does.

### Changed

- Every module that logs declares `logger = logging.getLogger(__name__)` at the top and logs through it instead of `osh.info(...)`, so each record carries the module's dotted name rather than `os_helper`, and a CLI that configures its own package logger now sees them. Logging is still configured only in the entry point.
- CODING.md and CONTRIBUTING.md state the logging rule (a module logger, configuration only in the entry point) and the modern typing syntax (`list[dict]`, `str | None`).

## [1.4.1] - 2026-11-15

### Changed

- **No upper bound on Python any more.** `requires-python` was capped at
  `>=3.10,<3.14` with no recorded reason, which refused every newer Python at install
  time; it is now `>=3.10`. Badges and prerequisites say "Python 3.10 or later".

## [1.4.0] - 2026-11-15

### Added

- **One client per credential set, reused** by `get_client_s3` for the life of
  the process: its connection pool stays open and its retry quota carries over,
  where every call used to open a new client and a new TLS connection.
- **Pacing on every HTTP request** (a botocore `before-send` hook, so
  paginator pages and multipart parts count too): a random pause of 0.3 to
  1.5 s per host, measured from the previous request. `BUCKET_HELPER_PACE`
  (`"min,max"`, `"0,0"` disables) tunes it.
- `s3_retry_mode`: `standard` stays the default (exponential backoff with full
  jitter and a retry quota, AWS's documented choice); `adaptive` adds
  client-side rate limiting after throttling and is opt-in, since AWS calls it
  experimental.
- `upload(..., if_absent=True)`: write only if the key holds no object yet, never
  overwrite. Sends an S3 conditional write (`If-None-Match: *`) so the server refuses a
  second writer, after a first `exists` check so a provider that ignores the header
  still does not replace an object that was already there; raises `FileExistsError`.
  For content-addressed storage, where a key names exactly one content.
- `scaleway_endpoint(region)` and the Scaleway rows in the provider docs: `fr-par`,
  `nl-ams`, `pl-waw`.

## [1.3.3] - 2026-11-05

### Fixed

- **`bucket-helper-mcp --help` started the server.** The entry point read its
  bind from `BUCKET_HELPER_HOST` / `BUCKET_HELPER_PORT` and ignored its
  arguments, so `--help` bound a port and never returned. It is now a click
  command: `--help` prints the usage, `--host` / `--port` are accepted, and a
  plain run behaves as before (same variables, same `127.0.0.1:8000` default,
  same banner). `tests/test_every_command_answers_help.py` runs every console
  script with `--help` under a timeout.
- **The two trigger catalogues had drifted apart.** `TRIGGERS.md` and the
  skill's `references/triggers.md` are now one text, written to both paths,
  and `scripts/check_triggers.py` fails when they differ. The `tempfile` row
  no longer promises an auto-clean the CLI and the API never do: only the
  library `with` block deletes the key on exit.

## [1.3.2] - 2026-11-05

### Fixed

- **`POST /list` refused an empty prefix.** `prefix` was a required form
  field, so `prefix=""` (or no field at all) came back 422, while
  `bucket-helper list --prefix ""` lists the whole bucket. It now defaults to
  `""` and lists the whole bucket.

## [1.3.1] - 2026-11-01

### Fixed

- **The published metadata capped `os-helper<4`, so nobody installing from the
  index could reach 4.0.0.** The ceiling was raised in this repository on
  2026-10-31, but a wheel's `Requires-Dist` is frozen at upload: until this
  release a fresh resolve still pulled os-helper 3.1.0 and the raised ceiling
  reached no installer at all. This release is what carries the `<5` to the
  index. This package never calls `hashfile` or `hashfolder`, the two functions whose
  contract 4.0.0 tightened, so the ceiling was the only thing in the way.

## [1.3.0] - 2026-10-25

### Changed
- **One command line, built with click.** `bucket-helper` now runs the click
  implementation. The argparse CLI and the `bucket-helper-click` twin are both
  gone, with the `[cli]` extra: `click` is a core dependency, the CLI no longer
  being optional.

  The suffix named the parsing library rather than the interface, and keeping
  two front-ends meant writing each case twice so the pair could be checked for
  drift. Parity was verified before the removal — by introspecting the
  `ArgumentParser` and `click.Group` objects, not by diffing help text — and the
  two doors agreed on all eight verbs and every flag.

- `cli_click.py` is now `cli.py`; `cli_argparse.py` is deleted. The module no
  longer guards `import click` behind a try/except with an install hint.
- `os-helper` cap widened to `<4` (os-helper 3.0.0 dropped its own CLI).

### Fixed
- `--help` claimed the CLI was the "click twin of the argparse CLI", which
  described a layout that no longer exists. It now says what the tool does.
- `-V` had no short form, though the argparse door offered one.

### Migration
`bucket-helper-click <verb>` becomes `bucket-helper <verb>` — same verbs, same
flags. `pip install "bucket-helper[cli]"` fails on the unknown extra; plain
`pip install bucket-helper` carries the CLI.

## [1.2.0] - 2026-10-19

### Added

- **`list_prefix_page(prefix, cred, *, max_keys=1000) -> tuple[list[str], bool]`**
  — the keys, plus whether S3 held more than `max_keys` of them under the
  prefix.

  `list_prefix` was already correct and honest about its cap, but nothing
  downstream could tell whether the cap had been *reached*. `POST /list`
  returned `{"keys": [...], "count": N}`, a payload byte-identical whether the
  prefix holds exactly 1000 objects or fifty thousand — and `count`, being the
  length of the response, reads naturally as "the number of objects under this
  prefix". A program that lists a prefix and then acts on the result silently
  operated on the first page. Both CLIs had the same gap: 1000 lines and stop,
  with nothing to suggest more, so an `xargs` over the output quietly missed
  objects.

  `list_prefix_page` asks S3 for one key beyond the cap and reports whether it
  arrived. That probe is what resolves the ambiguous case — "10 keys with
  `max_keys=10`" could mean ten objects or the first ten of thousands — for the
  cost of a single extra key.

### Changed

- **`POST /list` adds `truncated` to its payload**, alongside `keys` and
  `count`.
- **Both CLIs warn on stderr when a listing is truncated.** Keys stay on
  stdout, so pipelines are unaffected.
- **README / LISEZMOI** flag the cap in the listing example (which previously
  taught `list_prefix` with no mention of it) and gain a section on
  `list_prefix_page`.

`list_prefix` itself is unchanged: returning a tuple would break every caller,
and raising on truncation would break the legitimate "show me the first page"
use.

## [1.1.2] - 2026-08-17

### Fixed

- **API**: `/download` leaked its request-scoped temp directory on every
  failed download (missing key, credential error, upstream S3 failure) —
  `upload_endpoint` correctly cleaned up via `try/finally`, but
  `download_endpoint` called the library's `download()` unguarded before
  its deferred background cleanup was ever scheduled. A client repeatedly
  requesting a bad key could exhaust server disk. Fixed by cleaning up
  immediately on failure, same as every other failure-cleanup path in the
  suite.

### Documentation

- README.md/LISEZMOI.md's opening line used "S3" and "S3-compatible object
  storage" without ever explaining either, leaving a first-time reader with
  no foothold. Added a short paragraph grounding object storage against a
  familiar mental model (a flat, addressable bucket-plus-key store vs. a
  folder tree on a hard drive), glossing the S3 acronym, and explaining why
  the S3-compatible ecosystem (MinIO, R2, B2, Spaces, Wasabi) works as one
  shared protocol.

## [1.1.1] - 2026-08-15

### Fixed

- **CLI**: an exception from the library (a boto3 `ClientError`, a malformed
  `s3://` URI, ...) now prints one clean `Error: ...` line to stderr and
  exits 1, instead of a raw Python traceback, on both CLI twins.
  `bucket-helper-click`'s console-script entry point now points at a new
  `cli_click.main()` wrapper (was the bare `cli` group); its docstring's
  since-incorrect claim that "click handles the formatting" is corrected.
- **API**: a library `ValueError` (malformed input, e.g. an `s3://` URI with
  no bucket) now maps to HTTP 400; an upstream S3/S3-compatible failure
  (`botocore.exceptions.ClientError`, or the library's own `RuntimeError`
  wrapping one) now maps to 502 — previously all three collapsed into
  FastAPI's generic 500, indistinguishable from an actual server bug.

## [1.1.0] - 2026-08-08

### Added

- **MCP surface** (`bucket_helper.mcp`, `[mcp]` extra, entry point
  `bucket-helper-mcp`): exposes the existing FastAPI app as MCP tools via
  `fastapi-mcp`, mirroring the pattern already shipped in `standpoint` /
  `vocal-helper` / `md2star` / `os-helper`. Closes the CLI/API/MCP surface
  gap for bucket-helper flagged in `ai-helpers/.private/do.md` §7.

## [1.0.0] - 2026-08-02

First stable release. The storage API (`upload` / `download` / `list` /
`delete` / `exists` / `make_bucket` / `remote_tempfile`, plus the `credentials`
loader) has been stable across the 0.x line; 1.0.0 commits to it and adopts the
hardened suite foundation.

### Changed

- **Requires os-helper 2.x** (`os-helper>=2.0.0,<3`, was `>=1.5.3`), adopting the
  stable AI Helpers foundation for logging and file management.
- Development status promoted to Production/Stable.
- **CI is now a real gate.** The lint job dropped its `continue-on-error: true`
  and `ruff check . || true` — both silently swallowed lint failures — and now
  runs a blocking `ruff check .` plus `ruff format --check .`. The test matrix
  is trimmed to a single Python (the full sweep runs locally before push), and
  the vestigial `ffmpeg` system-deps step (a template leftover; bucket-helper
  never touches ffmpeg) is removed.

### Fixed

- README / LISEZMOI install commands no longer self-pin to a git tag (`@v0.4.0`);
  they use `pip install bucket-helper`, which always resolves to the latest
  published release.

### Added

- `tests/test_readme_install_pin.py` guards against the stale git self-pin ever
  returning to any Markdown file.

## [0.4.1] - 2026-08-01

### Removed

- **Agent skill dropped from the public repo.** Without an MCP surface,
  the Claude/OpenCode skill (`skills/`) no longer earns its keep as public
  distribution — moved to the gitignored `.private/skills/` (kept locally
  as reference, never published). `TRIGGERS.md` stays public; its
  skill-specific framing, install instructions, and dead `skills/` links
  are removed.

## [0.4.0] - 2026-08-01

### Removed

- **MCP surface dropped.** `fastapi-mcp`'s latest release (0.4.0) is
  incompatible with the latest `mcp` SDK (`Server.__init__()` signature
  mismatch), breaking CI with no available version pairing to pin around.
  Removed `bucket_helper/mcp.py`, the `bucket-helper-mcp` entry point, the
  `mcp` extra, and every doc/skill mention. The library, both CLIs, and the
  FastAPI HTTP surface are unaffected — bucket-helper now ships **three**
  surfaces instead of four (it never had a GUI, by design).

## [0.3.0] - 2026-07-20

### Added

- **Agent skill (Claude + OpenCode).** New `skills/bucket-helper/` package with a
  trigger-rich `SKILL.md` (third-person description, exhaustive enforced TRIGGER
  clause + SKIP rules) and progressive-disclosure `references/`
  (`cli-reference.md`, `surfaces.md`, `triggers.md`), plus `skills/README.md`
  with symlink install steps for both `~/.claude/skills/` and
  `~/.opencode/skills/`. Lets an AI agent discover and drive the toolkit without
  the user opening a terminal.
- **Root `TRIGGERS.md`.** User-facing, auditable catalogue of the phrasings,
  commands, functions, and `s3://` / endpoint cues that invoke bucket-helper,
  with explicit SKIP boundaries (non-S3 clouds, SFTP → sftp-helper, tree sync →
  rclone / `aws s3 sync`, presigned URLs / bucket config → boto3). Referenced
  from README and LISEZMOI.

### Changed

- **FastAPI OpenAPI `version` now resolves from installed package metadata**
  (`importlib.metadata.version`) instead of a hardcoded literal, so it tracks
  `pyproject.toml` and no longer drifts (was stuck at `0.2.2`).
- README and LISEZMOI gain Skills + Triggers navigation; source-install pins
  refreshed to `v0.3.0`.

### Notes

- No GUI and no local-first badge — by design. bucket-helper moves data to
  *remote* object storage, so a local-first claim would be misleading.
- Public API unchanged and fully backward-compatible.

## [0.2.5] - 2026-07-20

### Changed

- **Upload and download now show a progress bar.** `upload` and `download` wire
  boto3's transfer `Callback` into the shared `os_helper.progress_bar` (byte
  scaled, ETA, auto-quiet on a non-TTY), so moving a large object gives live
  feedback instead of a silent stall. Download reads the object size via a cheap
  `head_object` for the bar total (falls back to open-ended if HEAD is denied).
  Requires `os-helper>=1.5.3`.

## [0.2.4] - 2026-07-15

### Documentation

- Harmonize README/LISEZMOI to the AI Helpers common structure (single H1,
  PyPI + source install paths, refreshed pins to v0.2.4); no code changes.

## [0.2.3] - 2026-07-14

### Maintenance

- Apply the project coding standards across the package and `tests/`:
  Numpy-style docstrings on every function/class (including private and
  nested helpers), full type annotations with `from __future__ import
  annotations`, and comment density raised above the floor in every
  module. No public API or behavior changes.
- Route library logging through the os-helper logging surface
  (`osh.info/warning/error`) and adopt os-helper path/file utilities
  more widely; pin `os-helper>=1.5.0`.
- Refresh the project logo asset.

## [0.2.2] - 2026-07-08

### Documentation

- Cross-platform Install prerequisites (macOS / Ubuntu / Windows).

## [0.2.1] - 2026-07-07

### Documentation

- Establish suite-wide Python coding-style mandate in `CONTRIBUTING.md`:
  numpy-style docstrings on every function and class, module-level
  docstring header (with usage example + author), full type annotations,
  generous explanatory comments.
- `EXAMPLES.md` cookbook present at the repo root and linked from
  README + LISEZMOI.
- `print(...)` in docs (EXAMPLES.md / README / LISEZMOI) is followed by
  a `#`-comment showing the expected output (doctest / REPL style);
  library `.py` code uses `osh.info` / `osh.warning` / `osh.error`
  instead of bare `print`.
- Every `brew install <pkg>` mention is paired with a brew.sh hint when
  not already obvious from context.
- `.gitignore` updated to drop accidental `*config.json` commits while
  keeping `*config.json.example` templates tracked.
- Ship `s3_config.json.example` template at the repo root for first-time setup.

### Changed

- Add GitHub Actions CI.

## [0.1.0] - 2026-06-29

First release under the `bucket-helper` name (formerly the
`s3-helper` repository, renamed for PyPI naming-conflict reasons).

### Features at release

- `credentials(path)` — JSON / env loader for S3-compatible
  storage credentials (AWS, MinIO, R2, B2, Spaces, Wasabi).
- `get_client_s3(cred)` — boto3 client factory respecting custom
  endpoints and region overrides.
- CRUD: `upload`, `download`, `delete`, `exists`, `list_prefix`,
  `make_bucket`.
- `remote_tempfile(cred, ext=...)` context manager for
  stage-and-share flows (mirrors `sftp-helper`).
- `strip_s3_path` URI helper.
- `moto`-backed unit tests; integration marker for hitting real
  endpoints.
