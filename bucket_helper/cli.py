"""
Bucket Helper — click-based command-line interface.

The one command-line surface, installed as the ``bucket-helper`` entry
point. It used to be the optional twin of an argparse CLI, kept in
lock-step by hand and reachable only under a ``-click`` suffix that named
the parsing library rather than the interface; both are gone.

Design notes
------------
- Flags keep the names the argparse door used (``--input`` / ``--key`` /
  …) rather than the more idiomatic click positional style: a spelling
  people already type is worth more than micro-idiomaticity.
- Subcommand names are the ones the FastAPI surface introspects, so the
  two doors cannot answer differently.
- Output follows the suite's JSON contract (:mod:`os_helper.envelope`):
  ``tempfile`` prints ``{"ok", "data", "error"}`` with no option asked;
  every other command prints its plain line, or the envelope under
  ``--json``. A failure while JSON was asked for is a failed envelope.
- A failure from outside the code (a file, the network, a refusal of the
  store) is one ``Error: ...`` line on stderr and exit 1, never a
  traceback. ``exists`` answers like ``grep``: 0 present, 1 absent, 2 when
  the check itself failed.

Usage Example
-------------
>>> #   bucket-helper upload      --config settings.yaml --input local.txt --key folder/uploaded.txt
>>> #   bucket-helper download    --config settings.yaml --key folder/uploaded.txt --output local.txt
>>> #   bucket-helper list        --config settings.yaml --prefix folder/
>>> #   bucket-helper tempfile    --config settings.yaml --ext json --prefix runs
>>> #   bucket-helper exists      --config settings.yaml --key folder/uploaded.txt --json

Author
------
Warith Harchaoui, Ph.D. — https://linkedin.com/in/warith-harchaoui/
"""

from __future__ import annotations

import logging
import sys
from collections.abc import Callable
from typing import Any

import botocore.exceptions
import click
import os_helper as osh
from os_helper import envelope

# The same functions the library and the HTTP surface call — one source of truth.
from . import (
    credentials,
    delete,
    download,
    exists,
    list_prefix_page,
    make_bucket,
    remote_tempfile,
    strip_s3_path,
    upload,
)

# Failures of the store or of the transport. They are not among
# ``envelope.ANTICIPATED`` (a ``ClientError`` is a bare ``Exception``), yet
# they come from outside the code as much as an ``OSError`` does.
_STORE_FAILURES = (botocore.exceptions.ClientError, botocore.exceptions.BotoCoreError)

# Keys of ``ctx.meta`` where the group keeps the mode and the sub-command
# path, read back when a store failure has to be written.
_JSON_MODE = "bucket_helper.cli.json"
_COMMAND_PATH = "bucket_helper.cli.path"

# ---------------------------------------------------------------------------
# Top-level group
#
# ``invoke_without_command=False`` forces the user to name a subcommand;
# ``context_settings`` widens the help output so long option lists stay
# readable on modern terminals.
# ---------------------------------------------------------------------------


class _Group(envelope.Group):
    """The command group: one JSON envelope, one error line (see envelope).

    It adds the store's own failures to the ones :class:`envelope.Group`
    already turns into one line, so a refused ``GetObject`` reads like a
    missing file rather than a traceback.
    """

    json_by_default = frozenset({"tempfile"})
    # exists answers yes (0) or no (1); a check that could not run exits 2.
    exit_codes_on_failure = {"exists": 2}

    def parse_args(self, ctx: click.Context, args: list[str]) -> list[str]:
        """Record the JSON mode and the sub-command path, then parse.

        Parameters
        ----------
        ctx : click.Context
            The group's context.
        args : list of str
            The raw arguments.

        Returns
        -------
        list of str
            What :meth:`envelope.Group.parse_args` returns.
        """
        ctx.meta[_JSON_MODE] = self.wants_json(args)
        ctx.meta[_COMMAND_PATH] = self.command_path(args)
        return super().parse_args(ctx, args)

    def invoke(self, ctx: click.Context) -> object:
        """Run the sub-command, turning a store failure into one line.

        Parameters
        ----------
        ctx : click.Context
            The group's context.

        Returns
        -------
        object
            What the sub-command returns.

        Raises
        ------
        click.ClickException
            For a ``ClientError`` or a ``BotoCoreError``, with the
            per-command exit code.
        """
        try:
            return super().invoke(ctx)
        except _STORE_FAILURES as exc:
            kind = type(exc).__name__
            if ctx.meta.get(_JSON_MODE):
                envelope.fail(kind, str(exc))
            failure = click.ClickException(f"{kind}: {exc}")
            failure.exit_code = self.exit_codes_on_failure.get(ctx.meta.get(_COMMAND_PATH, ""), 1)
            raise failure from exc


@click.group(
    cls=_Group,
    epilog="⭐️ on GitHub: https://github.com/warith-harchaoui/bucket-helper",
    context_settings={"help_option_names": ["-h", "--help"], "max_content_width": 100},
)
# ``-V`` beside ``--version``, as the argparse door offered. The version comes
# from the installed distribution metadata because ``pyproject.toml`` is this
# package's only version site — there is no ``__version__`` to drift from it.
@click.version_option(None, "-V", "--version", prog_name="bucket-helper")
def cli() -> None:
    """Bucket Helper — S3-compatible object storage from the shell."""
    # Nothing to do at the group level — every subcommand carries its
    # own arguments and side effects.


# ---------------------------------------------------------------------------
# Shared option: --config
# ---------------------------------------------------------------------------


# Repeating the ``--config`` option across eight subcommands would be
# noisy — we define it once as a decorator and apply it everywhere.
def _config_option(f: Callable[..., Any]) -> Callable[..., Any]:
    """Attach the shared ``--config`` click option to a command callback.

    Parameters
    ----------
    f : callable
        The click command callback to decorate.

    Returns
    -------
    callable
        The same callback with the ``--config`` option registered.
    """
    # Applying the decorator programmatically lets every subcommand share
    # one definition of ``--config`` instead of repeating it eight times.
    return click.option(
        "--config",
        default=None,
        type=click.Path(exists=False),
        help="Path to settings.yaml (or .json), or a folder holding one. Empty = env-only.",
    )(f)


# ``--json`` on every command that prints a plain line by default. The flag is
# read by the group from the raw arguments (see ``envelope.Group``); the
# callback receives it too, to pick between the line and the envelope.
def _json_option(f: Callable[..., Any]) -> Callable[..., Any]:
    """Attach the shared ``--json`` flag to a command callback.

    Parameters
    ----------
    f : callable
        The click command callback to decorate.

    Returns
    -------
    callable
        The same callback with the ``--json`` flag registered.
    """
    return click.option(
        "--json",
        "as_json",
        is_flag=True,
        default=False,
        help='Print {"ok", "data", "error"} instead of the plain line.',
    )(f)


def _answer(as_json: bool, data: object, line: str | None) -> None:
    """Print a command's result, as the envelope or as its plain line.

    Parameters
    ----------
    as_json : bool
        Whether ``--json`` was asked for.
    data : object
        What the envelope carries under ``data``.
    line : str or None
        What the plain mode prints; ``None`` prints nothing.
    """
    if as_json:
        envelope.emit(data)
    elif line is not None:
        click.echo(line)


# ---------------------------------------------------------------------------
# upload
#
# We name each click command explicitly (``cli.command("verb")``) so the
# subcommand name is stable regardless of the Python function name, which
# has to be suffixed (``upload_``, ``list_cmd`` …) to avoid shadowing the
# library-level import of the same verb (``from . import upload``).
# ---------------------------------------------------------------------------


@cli.command("upload")
@_config_option
@click.option(
    "--input",
    "input_",
    required=True,
    type=click.Path(exists=True),
    help="Local file, or a directory sent recursively under the prefix --key.",
)
@click.option(
    "--key", default=None, help="Destination key or full 's3://bucket/key' URI (empty = auto)."
)
@click.option(
    "--content-type",
    default=None,
    help="Override the S3 Content-Type header (e.g. application/json).",
)
@_json_option
def upload_(
    config: str | None, input_: str, key: str | None, content_type: str | None, as_json: bool
) -> None:
    """Upload a file, or a directory minus its hidden entries.

    A directory goes up recursively under the prefix ``--key``.

    \f
    Parameters
    ----------
    config : str or None
        Path given to ``--config``; ``None`` reads ``.env`` and the environment.
    input_ : str
        ``--input``, a local file or directory.
    key : str or None
        ``--key``, destination key or URI; empty draws a random name.
    content_type : str or None
        ``--content-type`` of the object.
    as_json : bool
        ``--json``: print the ``{"ok", "data", "error"}`` envelope.
    """
    # Thin dispatch to the library; a directory is handled there.
    cred = credentials(config)
    uri = upload(local_path=input_, cred=cred, s3_address=key or "", content_type=content_type)
    _answer(as_json, uri, uri)


# ---------------------------------------------------------------------------
# download
# ---------------------------------------------------------------------------


@cli.command("download")
@_config_option
@click.option(
    "--key",
    required=True,
    help="Source key or full 's3://bucket/key' URI; a trailing '/' fetches the whole prefix.",
)
@click.option(
    "--output",
    required=True,
    type=click.Path(),
    help="Destination local file, or the directory a prefix lands in.",
)
@_json_option
def download_(config: str | None, key: str, output: str, as_json: bool) -> None:
    """Download an object, or every object under a prefix.

    A ``--key`` ending in ``/`` names a prefix; its objects land in the
    directory ``--output``. A cut download resumes on the next call.

    \f
    Parameters
    ----------
    config : str or None
        Path given to ``--config``; ``None`` reads ``.env`` and the environment.
    key : str
        ``--key``, the object or prefix.
    output : str
        ``--output``, destination file or directory.
    as_json : bool
        ``--json``: print the ``{"ok", "data", "error"}`` envelope.
    """
    cred = credentials(config)
    out = download(s3_address=key, local_path=output, cred=cred)
    _answer(as_json, out, out)


# ---------------------------------------------------------------------------
# delete
# ---------------------------------------------------------------------------


@cli.command("delete")
@_config_option
@click.option("--key", required=True, help="Object address — 's3://bucket/key' or bare key.")
@_json_option
def delete_(config: str | None, key: str, as_json: bool) -> None:
    """Delete an S3 object (idempotent).

    \f
    Parameters
    ----------
    config : str or None
        Path given to ``--config``; ``None`` reads ``.env`` and the environment.
    key : str
        ``--key``, the object.
    as_json : bool
        ``--json``: print the ``{"ok", "data", "error"}`` envelope.
    """
    cred = credentials(config)
    delete(s3_address=key, cred=cred)
    _answer(as_json, key, None)


# ---------------------------------------------------------------------------
# exists
# ---------------------------------------------------------------------------


@cli.command("exists")
@_config_option
@click.option("--key", required=True, help="Object address — 's3://bucket/key' or bare key.")
@_json_option
def exists_(config: str | None, key: str, as_json: bool) -> None:
    """Exit 0 if the object exists, 1 if not, 2 on failure.

    \f
    Parameters
    ----------
    config : str or None
        Path given to ``--config``; ``None`` reads ``.env`` and the environment.
    key : str
        ``--key``, the object.
    as_json : bool
        ``--json``: print the ``{"ok", "data", "error"}`` envelope.
    """
    cred = credentials(config)
    present = exists(s3_address=key, cred=cred)
    # "No" is an answer, not a failure: the envelope says ok, the exit says 1.
    _answer(as_json, present, "true" if present else "false")
    if not present:
        sys.exit(1)


# ---------------------------------------------------------------------------
# list
# ---------------------------------------------------------------------------


@cli.command("list")
@_config_option
@click.option("--prefix", required=True, help="Key prefix (e.g. 'uploads/').")
@click.option("--max-keys", type=int, default=1000, show_default=True, help="Cap on returned keys.")
@_json_option
def list_cmd(config: str | None, prefix: str, max_keys: int, as_json: bool) -> None:
    """List keys under a prefix in the default bucket.

    \f
    Parameters
    ----------
    config : str or None
        Path given to ``--config``; ``None`` reads ``.env`` and the environment.
    prefix : str
        ``--prefix``; ``""`` lists the whole bucket.
    max_keys : int
        ``--max-keys``, most keys printed.
    as_json : bool
        ``--json``: print the ``{"ok", "data", "error"}`` envelope.
    """
    cred = credentials(config)
    keys, truncated = list_prefix_page(prefix=prefix, cred=cred, max_keys=max_keys)
    if as_json:
        envelope.emit({"keys": keys, "truncated": truncated})
        return
    for key in keys:
        click.echo(key)
    # Keys stay on stdout so pipelines are unaffected; the caveat goes to
    # stderr. Printing nothing here would let a capped listing read as a
    # complete one, which is how an `xargs` over it quietly misses objects.
    if truncated:
        click.echo(
            f"warning: more than {max_keys} keys under {prefix!r}; "
            "raise --max-keys to see the rest.",
            err=True,
        )


# ---------------------------------------------------------------------------
# make-bucket
# ---------------------------------------------------------------------------


@cli.command("make-bucket")
@_config_option
@click.option("--bucket", required=True, help="Bucket name to create.")
@_json_option
def make_bucket_cmd(config: str | None, bucket: str, as_json: bool) -> None:
    """Create a bucket (no-op if it already exists).

    \f
    Parameters
    ----------
    config : str or None
        Path given to ``--config``; ``None`` reads ``.env`` and the environment.
    bucket : str
        ``--bucket``, its name.
    as_json : bool
        ``--json``: print the ``{"ok", "data", "error"}`` envelope.
    """
    cred = credentials(config)
    make_bucket(bucket=bucket, cred=cred)
    _answer(as_json, bucket, None)


# ---------------------------------------------------------------------------
# tempfile
# ---------------------------------------------------------------------------


@cli.command("tempfile")
@_config_option
@click.option("--ext", default=None, help="File extension for the generated name.")
@click.option("--prefix", default=None, help="Extra prefix path under the bucket / default prefix.")
def tempfile_(config: str | None, ext: str | None, prefix: str | None) -> None:
    """Emit a unique random key + public URL (JSON). Does NOT upload anything.

    \f
    Parameters
    ----------
    config : str or None
        Path given to ``--config``; ``None`` reads ``.env`` and the environment.
    ext : str or None
        ``--ext`` of the random name.
    prefix : str or None
        ``--prefix`` under the bucket's default one.
    """
    cred = credentials(config)
    with remote_tempfile(cred, ext=ext or "", prefix=prefix or "") as (addr, url):
        envelope.emit({"s3_address": addr, "public_url": url})


# ---------------------------------------------------------------------------
# strip-path
# ---------------------------------------------------------------------------


@cli.command("strip-path")
@_config_option
@click.option("--address", required=True, help="Full 's3://bucket/key' URI or a bare key.")
@_json_option
def strip_path_cmd(config: str | None, address: str, as_json: bool) -> None:
    """Extract the key part of an 's3://bucket/key' address.

    \f
    Parameters
    ----------
    config : str or None
        Path given to ``--config``; ``None`` reads ``.env`` and the environment.
    address : str
        ``--address``, full URI or bare key.
    as_json : bool
        ``--json``: print the ``{"ok", "data", "error"}`` envelope.
    """
    cred = credentials(config)
    key = strip_s3_path(address, cred)
    _answer(as_json, key, key)


def main() -> None:
    """Console entry point (``bucket-helper``).

    Click's own ``main()`` only special-cases ``ClickException``/``Abort``
    (and a broken pipe); a plain library exception (a boto3 ``ClientError``,
    the library's own ``RuntimeError``/``ValueError``, ...) would otherwise
    propagate as a raw Python traceback instead of a clean CLI error. This
    wraps the whole invocation and translates that last case into a one-line
    stderr message + exit 1 — click's own control flow (usage errors,
    ``--help``, an explicit ``sys.exit(1)`` in a subcommand) already raises
    ``SystemExit``, a ``BaseException`` this does not catch, so it passes
    through untouched.
    """
    osh.console_never_refuses_a_character()
    # Diagnostics to stderr, warnings and up only: stdout carries the JSON.
    osh.init_logging(level=logging.WARNING, stdout=False)
    try:
        cli()
    except Exception as err:  # noqa: BLE001 — last resort: see docstring
        click.echo(f"Error: {err}", err=True)
        sys.exit(1)


if __name__ == "__main__":  # pragma: no cover
    main()
