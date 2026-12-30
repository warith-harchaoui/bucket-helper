"""Bucket Helper: Model Context Protocol (MCP) surface.

A thin adapter that exposes the FastAPI app from :mod:`bucket_helper.api` as
MCP tools, so any MCP-aware host (an agent runtime, an IDE integration, a
custom shell) can call the bucket-helper utilities — upload, download,
delete, exists, list, make-bucket, tempfile, strip-path — as first-class
tools, against AWS S3 or any S3-compatible endpoint (MinIO, R2, B2, Spaces,
Wasabi). Uses `fastmcp` (https://github.com/PrefectHQ/fastmcp): one
wrapper publishes the whole existing HTTP surface, so the routes are never
duplicated.

Install the extra to pull in ``fastmcp``::

    pip install "bucket-helper[mcp]"

Then run the server (HTTP API + MCP endpoint at ``/mcp``)::

    bucket-helper-mcp                 # console entry point
    python -m bucket_helper.mcp       # equivalent

Author
------
Warith Harchaoui, Ph.D. — https://linkedin.com/in/warith-harchaoui/
"""

from __future__ import annotations

import logging
import os
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import os_helper as osh

try:
    from fastmcp import FastMCP
except ImportError as exc:  # pragma: no cover - exercised only without the extra
    _msg = 'The MCP surface needs the [mcp] extra: pip install "bucket-helper[mcp]"'
    # Run as the console script, a traceback would bury this one useful line;
    # a library import keeps the ImportError its callers catch.
    if os.path.basename(sys.argv[0]).startswith("bucket-helper-mcp"):
        raise SystemExit(_msg) from None
    raise ImportError(_msg) from exc

# Reuse the exact same FastAPI app: MCP is a thin wrapper on top, no new routes.
from bucket_helper.api import app

# Publish the HTTP endpoints (upload / download / delete / exists / list /
# make-bucket / tempfile / strip-path) as MCP tools.
mcp = FastMCP.from_fastapi(
    app=app,
    name="bucket-helper",
    instructions=(
        "Bucket Helper MCP tools: upload, download, delete, exists, list, "
        "make-bucket, tempfile, strip-path against AWS S3 or any "
        "S3-compatible object storage (MinIO, R2, B2, Spaces, Wasabi). "
        "Credentials come from BUCKET_HELPER_CONFIG server-side or per call."
    ),
)
_mcp_app = mcp.http_app(path="/mcp", json_response=True)
_orig_lifespan = app.router.lifespan_context


@asynccontextmanager
async def _mcp_lifespan(target_app: Any) -> AsyncIterator[None]:
    """Run the API's own lifespan and FastMCP's together, the MCP one inside.

    FastMCP's session manager only starts in its app's lifespan, which a mounted
    sub-app never gets: without this wrapper ``/mcp`` has no session manager
    to serve its requests.

    Parameters
    ----------
    target_app : fastapi.FastAPI
        The app being started, handed to both lifespans.

    Yields
    ------
    None
        Control while the server runs; both lifespans close on exit.
    """
    # The API's lifespan outside, FastMCP's inside: MCP sessions close
    # before the API tears down what they use.
    async with _orig_lifespan(target_app), _mcp_app.lifespan(target_app):
        yield


app.router.lifespan_context = _mcp_lifespan
for _route in _mcp_app.routes:
    app.router.routes.append(_route)


def main(argv: list[str] | None = None) -> None:
    """Console entry point (``bucket-helper-mcp``): serve the API + MCP endpoint.

    Boots the FastAPI app (now serving both the ``/upload``/``/download``/...
    routes and the ``/mcp`` MCP endpoint) with uvicorn in a single worker.
    Local-first: binds to loopback by default (override with ``--host`` /
    ``--port`` or ``BUCKET_HELPER_HOST`` / ``BUCKET_HELPER_PORT``). A click command,
    so ``--help`` answers instead of starting the server.

    Parameters
    ----------
    argv : list of str, optional
        Arguments without the program name; ``None`` reads ``sys.argv``.
    """
    # Imported here: a library import of this module needs neither click
    # nor uvicorn.
    import click

    # Diagnostics to stderr, warnings and up only, in the suite's format.
    osh.init_logging(level=logging.WARNING, stdout=False)

    @click.command(context_settings={"help_option_names": ["-h", "--help"]})
    @click.option("--host", envvar="BUCKET_HELPER_HOST", default="127.0.0.1", show_default=True)
    @click.option("--port", envvar="BUCKET_HELPER_PORT", default=8006, type=int, show_default=True)
    def serve(host: str, port: int) -> None:
        """Serve the Bucket Helper HTTP API and its MCP endpoint (/mcp).
        \f
        Parameters
        ----------
        host : str
            Interface to bind, loopback by default.
        port : int
            TCP port, 8006 by default.
        """
        import uvicorn

        print(f"Bucket Helper API + MCP -> http://{host}:{port}  (MCP at /mcp)")
        uvicorn.run(app, host=host, port=port, workers=1)

    serve.main(args=argv, prog_name="bucket-helper-mcp")


if __name__ == "__main__":  # pragma: no cover
    main()
