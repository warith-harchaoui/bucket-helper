"""
Bucket Helper — FastAPI HTTP surface.

Exposes every public function in :mod:`bucket_helper.main` as an HTTP
endpoint so ``bucket-helper`` can be dropped behind any reverse proxy
and consumed by other services. Kept intentionally minimal:

- Multipart uploads for the ``/upload`` endpoint (``UploadFile``),
  streamed straight to a temporary file so large blobs don't blow up
  memory.
- ``FileResponse`` for ``/download`` — bytes stream straight from S3 to
  the client with cleanup after the response is fully sent.
- JSON responses for the CRUD reads (``/exists``, ``/list``, ``/tempfile``,
  ``/strip-path``).
- ``BackgroundTasks`` cleans temp files after the response has been
  streamed — no leftover garbage on disk after a request.

Credentials flow
----------------
Two ways to feed credentials to the API:

- **Server-side default**: set ``BUCKET_HELPER_CONFIG`` in the process
  env; every request loads the same credentials via
  :func:`bucket_helper.credentials` (path or folder).
- **Per-request**: send ``s3_access_key`` / ``s3_secret_key`` /
  ``s3_bucket`` / ``s3_https`` (+ optional ``s3_endpoint_url``,
  ``s3_region``, ``s3_prefix``, ``s3_use_path_style``, ``s3_verify_ssl``)
  as form fields. Per-request wins over server default.

Install the extra to get the runtime dependencies::

    pip install 'bucket-helper[api]'

Then run the app with any ASGI server::

    uvicorn bucket_helper.api:app --host 0.0.0.0 --port 8000

Usage Example
-------------
>>> # Start the server:
>>> #   uvicorn bucket_helper.api:app --reload
>>> # Probe existence (server-side default cred loaded from BUCKET_HELPER_CONFIG):
>>> #   curl -F 'key=folder/obj.txt' http://localhost:8000/exists
>>> # Upload a file (per-request cred inline, path-style MinIO):
>>> #   curl -F 'file=@in.bin' -F 'key=folder/obj.bin' \\
>>> #        -F 's3_access_key=minioadmin' -F 's3_secret_key=minioadmin' \\
>>> #        -F 's3_bucket=uploads' -F 's3_https=http://minio.example.com:9000/uploads' \\
>>> #        -F 's3_endpoint_url=http://minio.example.com:9000' \\
>>> #        -F 's3_use_path_style=true' \\
>>> #        http://localhost:8000/upload
>>> # Full OpenAPI docs at http://localhost:8000/docs

Author
------
Warith Harchaoui, Ph.D. — https://linkedin.com/in/warith-harchaoui/
"""

from __future__ import annotations

import os
import shutil
from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as _pkg_version
from pathlib import Path

import botocore.exceptions
import os_helper as osh

try:
    from fastapi import (
        BackgroundTasks,
        Depends,
        FastAPI,
        File,
        Form,
        HTTPException,
        Request,
        UploadFile,
    )
    from fastapi.responses import FileResponse, JSONResponse
except ImportError as exc:  # pragma: no cover
    raise ImportError(
        "The FastAPI HTTP surface requires the [api] extra. "
        "Install with: pip install 'bucket-helper[api]'"
    ) from exc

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

# ---------------------------------------------------------------------------
# App factory + shared plumbing
# ---------------------------------------------------------------------------


# Resolve the OpenAPI ``version`` from the installed package metadata so it
# tracks ``pyproject.toml`` automatically and never drifts to a stale literal.
# ``PackageNotFoundError`` covers the "running from a source tree with no
# installed dist" case; a broad fallback keeps app import robust even if metadata
# resolution misbehaves in some packaging edge case — a missing version string
# must never stop the API from booting.
try:
    _API_VERSION = _pkg_version("bucket-helper")
except PackageNotFoundError:  # pragma: no cover — source-tree / uninstalled run
    _API_VERSION = "0"
except Exception:  # pragma: no cover — never fatal on any packaging quirk
    _API_VERSION = "0"


app = FastAPI(
    title="Bucket Helper API",
    description=(
        "HTTP surface for the bucket-helper utilities: upload, download, "
        "delete, exists, list, make-bucket, tempfile, strip-path. Works "
        "against AWS S3 and any S3-compatible endpoint (MinIO, R2, B2, "
        "Spaces, Wasabi)."
    ),
    version=_API_VERSION,
    docs_url="/docs",
    redoc_url="/redoc",
)


@app.exception_handler(ValueError)
async def _value_error_handler(request: Request, exc: ValueError) -> JSONResponse:
    """Map a library ``ValueError`` (e.g. a malformed ``s3://`` URI) to 400.

    Without this, FastAPI's default handler turns it into a generic 500,
    indistinguishable from an actual server bug — this is ordinary
    client-input validation, not a server failure.

    Parameters
    ----------
    request : fastapi.Request
        The failed request, unused.
    exc : ValueError
        The raised exception; its message becomes ``detail``.

    Returns
    -------
    fastapi.responses.JSONResponse
        ``{"detail": str(exc)}`` with the status above.
    """
    return JSONResponse(status_code=400, content={"detail": str(exc)})


@app.exception_handler(FileNotFoundError)
async def _not_found_handler(request: Request, exc: FileNotFoundError) -> JSONResponse:
    """A key that holds no object is the client's request missing its target: 404.

    The library checks every key with a ``HeadObject`` before moving a byte,
    so a missing object raises this, never a 502 for a store that answered.

    Parameters
    ----------
    request : fastapi.Request
        The failed request, unused.
    exc : FileNotFoundError
        The raised exception; its message becomes ``detail``.

    Returns
    -------
    fastapi.responses.JSONResponse
        ``{"detail": str(exc)}`` with the status above.
    """
    return JSONResponse(status_code=404, content={"detail": str(exc)})


@app.exception_handler(botocore.exceptions.ClientError)
async def _client_error_handler(
    request: Request, exc: botocore.exceptions.ClientError
) -> JSONResponse:
    """Map an S3-side failure (auth, missing bucket, throttling, ...) to 502.

    The server did its job correctly; the *upstream* S3/S3-compatible
    endpoint is what failed — 502 (Bad Gateway) says that, 500 does not.

    Parameters
    ----------
    request : fastapi.Request
        The failed request, unused.
    exc : botocore.exceptions.ClientError
        The raised exception; its message becomes ``detail``.

    Returns
    -------
    fastapi.responses.JSONResponse
        ``{"detail": str(exc)}`` with the status above.
    """
    return JSONResponse(status_code=502, content={"detail": str(exc)})


@app.exception_handler(RuntimeError)
async def _runtime_error_handler(request: Request, exc: RuntimeError) -> JSONResponse:
    """Map the library's own ``RuntimeError`` (``delete()``'s failure path,
    which already wraps a ``ClientError`` with context) to 502, same
    reasoning as :func:`_client_error_handler`.

    Parameters
    ----------
    request : fastapi.Request
        The failed request, unused.
    exc : RuntimeError
        The raised exception; its message becomes ``detail``.

    Returns
    -------
    fastapi.responses.JSONResponse
        ``{"detail": str(exc)}`` with the status above.
    """
    return JSONResponse(status_code=502, content={"detail": str(exc)})


# The set of credential keys the API accepts as form fields. Kept in
# one place so every endpoint that mutates S3 uses the same schema.
_CRED_FIELDS = (
    "s3_access_key",
    "s3_secret_key",
    "s3_bucket",
    "s3_https",
    "s3_region",
    "s3_endpoint_url",
    "s3_prefix",
    "s3_use_path_style",
    "s3_verify_ssl",
)


def _resolve_cred(overrides: dict) -> dict:
    """
    Build the credentials dict for a single request.

    Merging order (lowest → highest priority): server-side default
    (loaded from ``BUCKET_HELPER_CONFIG``), then per-request form fields.
    Empty / None values from the request do not override the server
    defaults — so the client can send a partial override.

    Parameters
    ----------
    overrides : dict
        Per-request credential fields (form data).

    Returns
    -------
    dict
        Merged credentials dict, ready for the library.
    """
    # Start from the server-side default if configured.
    base = {}
    default_config = os.environ.get("BUCKET_HELPER_CONFIG")
    if default_config:
        try:
            base = dict(credentials(default_config))
        except Exception as exc:  # pragma: no cover — surface as 500
            raise HTTPException(
                status_code=500,
                detail=f"Server default credentials failed to load: {exc}",
            ) from exc

    # Layer per-request overrides on top, skipping empty values so the
    # client can send partial overrides without wiping defaults.
    for k in _CRED_FIELDS:
        v = overrides.get(k)
        if v is not None and v != "":
            base[k] = v

    # Minimal sanity check — the library will re-check at call time but
    # a fast fail here gives a nicer 400.
    for required in ("s3_access_key", "s3_secret_key", "s3_bucket", "s3_https"):
        if required not in base:
            raise HTTPException(
                status_code=400,
                detail=(
                    f"Missing credential '{required}'. Either set "
                    "BUCKET_HELPER_CONFIG server-side or send the field with the request."
                ),
            )
    return base


def _spool(upload_file: UploadFile, dest_dir: Path) -> Path:
    """
    Persist an ``UploadFile`` to a temp path on disk.

    We copy the stream instead of holding the bytes in memory so a
    multi-hundred-MB blob does not OOM the worker. The file inherits
    the caller's suffix when available so downstream tooling picks
    the right content type.

    Parameters
    ----------
    upload_file : fastapi.UploadFile
        The multipart file of the request.
    dest_dir : pathlib.Path
        Request-scoped temp directory.

    Returns
    -------
    pathlib.Path
        ``dest_dir / "upload<ext>"``, ``.bin`` when the name has no suffix.
    """
    ext = Path(upload_file.filename or "").suffix or ".bin"
    out = dest_dir / f"upload{ext}"
    with out.open("wb") as fp:
        shutil.copyfileobj(upload_file.file, fp)
    return out


def _cleanup(*paths) -> None:
    """Best-effort cleanup — never let a tidy-up failure kill a response.

    Parameters
    ----------
    *paths : str or pathlib.Path
        Files or directories to remove; missing ones are skipped.
    """
    # Runs after the response is built (or in a background task): raising
    # here would turn a served request into a 500, so failures are dropped.
    for p in paths:
        try:
            path = Path(p)
            if path.is_dir():
                osh.remove_directory(str(path))
            elif path.exists():
                osh.remove_files([str(path)])
        except Exception:
            pass


def _new_tmpdir() -> Path:
    """Create a request-scoped temp directory under the system temp root.

    Returns
    -------
    pathlib.Path
        A new, empty ``bucket-helper-*`` directory; the caller removes it.
    """
    return Path(osh.make_temporary_directory(prefix="bucket-helper-"))


# ---------------------------------------------------------------------------
# Meta
# ---------------------------------------------------------------------------


@app.get("/health", tags=["meta"])
def health() -> dict:
    """Simple liveness probe — no dependency check, just proves the app is up.
    \f
    Returns
    -------
    dict
        ``{"status": "ok"}``.
    """
    return {"status": "ok"}


# ---------------------------------------------------------------------------
# Mutations — upload / delete / make-bucket
# ---------------------------------------------------------------------------


def _cred_dep(
    s3_access_key: str | None = Form(None),
    s3_secret_key: str | None = Form(None),
    s3_bucket: str | None = Form(None),
    s3_https: str | None = Form(None),
    s3_region: str | None = Form(None),
    s3_endpoint_url: str | None = Form(None),
    s3_prefix: str | None = Form(None),
    s3_use_path_style: str | None = Form(None),
    s3_verify_ssl: str | None = Form(None),
) -> dict:
    """FastAPI dependency resolving per-request S3 credentials once.

    Parameters
    ----------
    s3_access_key, s3_secret_key, s3_bucket, s3_https : str or None
        Required keys, sent as form fields or taken from the server default.
    s3_region, s3_endpoint_url, s3_prefix, s3_use_path_style, s3_verify_ssl : str or None
        Optional keys, same sources.

    Returns
    -------
    dict
        The merged credentials of :func:`_resolve_cred`.
    """
    return _resolve_cred(
        {
            "s3_access_key": s3_access_key,
            "s3_secret_key": s3_secret_key,
            "s3_bucket": s3_bucket,
            "s3_https": s3_https,
            "s3_region": s3_region,
            "s3_endpoint_url": s3_endpoint_url,
            "s3_prefix": s3_prefix,
            "s3_use_path_style": s3_use_path_style,
            "s3_verify_ssl": s3_verify_ssl,
        }
    )


@app.post("/upload", tags=["actions"])
def upload_endpoint(
    background: BackgroundTasks,
    file: UploadFile = File(..., description="File to upload."),
    key: str | None = Form(
        None, description="Destination key or 's3://bucket/key' URI (empty = auto)."
    ),
    content_type: str | None = Form(None, description="Override the S3 Content-Type header."),
    cred: dict = Depends(_cred_dep),
) -> JSONResponse:
    """Upload a local file to S3. Returns the resulting ``s3://bucket/key`` URI.
    \f
    Parameters
    ----------
    background : fastapi.BackgroundTasks
        Unused; kept for the route's signature.
    file : fastapi.UploadFile
        The file to store.
    key : str or None
        Destination key or URI; empty draws a random name.
    content_type : str or None
        ``Content-Type`` of the object.
    cred : dict
        Credentials resolved by :func:`_cred_dep`.

    Returns
    -------
    fastapi.responses.JSONResponse
        ``{"s3_address": "s3://bucket/key"}``.
    """
    # Spool the multipart body to a temp dir first: boto3 wants a real path
    # on disk, and streaming avoids holding a large blob in memory.
    tmp = _new_tmpdir()
    try:
        src = _spool(file, tmp)
        uri = upload(
            local_path=str(src), cred=cred, s3_address=key or "", content_type=content_type
        )
    finally:
        # Small response, no need to defer cleanup — wipe the temp dir now.
        _cleanup(tmp)
    return JSONResponse({"s3_address": uri})


@app.post("/delete", tags=["actions"])
def delete_endpoint(
    key: str = Form(..., description="'s3://bucket/key' URI or bare key."),
    cred: dict = Depends(_cred_dep),
) -> JSONResponse:
    """Delete an S3 object (idempotent).
    \f
    Parameters
    ----------
    key : str
        ``s3://bucket/key`` URI or bare key.
    cred : dict
        Credentials resolved by :func:`_cred_dep`.

    Returns
    -------
    fastapi.responses.JSONResponse
        ``{"deleted": key}``.
    """
    # Dispatch straight to the library — S3's delete is idempotent, so no
    # "not found" special-casing is needed.
    delete(s3_address=key, cred=cred)
    return JSONResponse({"deleted": key})


@app.post("/make-bucket", tags=["actions"])
def make_bucket_endpoint(
    bucket: str = Form(..., description="Bucket name to create."),
    cred: dict = Depends(_cred_dep),
) -> JSONResponse:
    """Create a bucket. No-op if it already belongs to the caller.
    \f
    Parameters
    ----------
    bucket : str
        Bucket name.
    cred : dict
        Credentials resolved by :func:`_cred_dep`.

    Returns
    -------
    fastapi.responses.JSONResponse
        ``{"bucket": bucket, "created": true}``.
    """
    # We always report ``created: True`` even on the idempotent no-op path:
    # the library treats "already owned by you" as success, so from the
    # caller's point of view the bucket now exists either way.
    make_bucket(bucket=bucket, cred=cred)
    return JSONResponse({"bucket": bucket, "created": True})


# ---------------------------------------------------------------------------
# Reads — exists / list / download / tempfile / strip-path
# ---------------------------------------------------------------------------


@app.post("/exists", tags=["reads"])
def exists_endpoint(
    key: str = Form(..., description="'s3://bucket/key' URI or bare key."),
    cred: dict = Depends(_cred_dep),
) -> JSONResponse:
    """Return ``{"exists": true|false}`` for the given key.
    \f
    Parameters
    ----------
    key : str
        ``s3://bucket/key`` URI or bare key.
    cred : dict
        Credentials resolved by :func:`_cred_dep`.

    Returns
    -------
    fastapi.responses.JSONResponse
        ``{"exists": bool}``.
    """
    # Pure read: probe existence, hand back a JSON bool.
    return JSONResponse({"exists": exists(s3_address=key, cred=cred)})


@app.post("/list", tags=["reads"])
def list_endpoint(
    # Optional with an empty default: a required Form field rejects "" (and a
    # missing field) with a 422, so the whole bucket, which the CLI lists with
    # --prefix "", could not be listed over HTTP.
    prefix: str = Form("", description="Key prefix in the default bucket; empty lists it all."),
    max_keys: int = Form(1000, description="Cap on the number of returned keys."),
    cred: dict = Depends(_cred_dep),
) -> JSONResponse:
    """List keys under ``prefix`` in the default bucket.
    \f
    Parameters
    ----------
    prefix : str
        Key prefix; empty lists the whole bucket.
    max_keys : int
        Most keys returned.
    cred : dict
        Credentials resolved by :func:`_cred_dep`.

    Returns
    -------
    fastapi.responses.JSONResponse
        ``{"keys": [...], "count": int, "truncated": bool}``.
    """
    # `truncated` is the difference between "that is all of them" and "that is
    # the first page". Without it a response of 1000 keys looks identical
    # whether the prefix holds exactly 1000 objects or fifty thousand, and
    # `count` -- the length of this response -- invites the wrong reading.
    keys, truncated = list_prefix_page(prefix=prefix, cred=cred, max_keys=max_keys)
    return JSONResponse({"keys": keys, "count": len(keys), "truncated": truncated})


@app.post("/download", tags=["reads"])
def download_endpoint(
    background: BackgroundTasks,
    key: str = Form(..., description="'s3://bucket/key' URI or bare key."),
    cred: dict = Depends(_cred_dep),
):
    """Download an S3 object; the file is streamed back and cleaned up after.
    \f
    Parameters
    ----------
    background : fastapi.BackgroundTasks
        Runs the temp-directory cleanup once the body is sent.
    key : str
        ``s3://bucket/key`` URI or bare key, never a prefix.
    cred : dict
        Credentials resolved by :func:`_cred_dep`.

    Returns
    -------
    fastapi.responses.FileResponse
        The object's bytes as ``application/octet-stream``.

    Raises
    ------
    ValueError
        For a key ending in ``/`` (mapped to 400).
    FileNotFoundError
        For a missing object (mapped to 404).
    """
    # One object per request. download() reads a trailing "/" as a whole
    # prefix, which over HTTP would walk a bucket of any size into the
    # server's temp directory before failing on a directory response.
    if key.endswith("/"):
        raise ValueError(f"/download returns one object; {key!r} names a prefix")
    # Stage the object on disk first, then let FileResponse stream it out.
    tmp = _new_tmpdir()
    # Preserve the suffix — clients that stream the response benefit.
    ext = Path(key).suffix or ".bin"
    dst = tmp / f"download{ext}"
    try:
        download(s3_address=key, local_path=str(dst), cred=cred)
    except Exception:
        # download() never wrote a usable file (missing key, S3 error, ...) —
        # nothing left to stream, so reclaim the temp dir immediately instead
        # of leaking it: the deferred background cleanup below is never
        # reached once this re-raises.
        _cleanup(tmp)
        raise
    # Defer cleanup to a background task: the file must still exist while
    # FileResponse streams it, so we can only wipe it once the response is sent.
    background.add_task(_cleanup, tmp)
    return FileResponse(
        str(dst),
        filename=Path(key).name or dst.name,
        media_type="application/octet-stream",
    )


@app.post("/tempfile", tags=["reads"])
def tempfile_endpoint(
    ext: str | None = Form(None, description="Extension for the generated name."),
    prefix: str | None = Form(None, description="Extra prefix under the default bucket."),
    cred: dict = Depends(_cred_dep),
) -> JSONResponse:
    """
    Return ``{"s3_address": ..., "public_url": ...}`` for a fresh random key.

    Does NOT upload anything. Since :func:`remote_tempfile` deletes the
    key on exit and we never wrote anything to it, this is a pure name
    generator — handy when the client wants to know *where* it will
    write before doing the upload itself.
    \f
    Parameters
    ----------
    ext : str or None
        Extension of the random name.
    prefix : str or None
        Extra prefix under the bucket's default one.
    cred : dict
        Credentials resolved by :func:`_cred_dep`.

    Returns
    -------
    fastapi.responses.JSONResponse
        ``{"s3_address": ..., "public_url": ...}``.
    """
    # Enter and immediately leave the context manager: we only want the
    # generated (address, url) pair. Nothing is uploaded, so the auto-delete
    # on exit is a harmless no-op against a key that was never written.
    with remote_tempfile(cred, ext=ext or "", prefix=prefix or "") as (addr, url):
        payload = {"s3_address": addr, "public_url": url}
    return JSONResponse(payload)


@app.post("/strip-path", tags=["reads"])
def strip_path_endpoint(
    address: str = Form(..., description="Full 's3://bucket/key' URI or bare key."),
    cred: dict = Depends(_cred_dep),
) -> JSONResponse:
    """Return the key part of an ``s3://bucket/key`` address.
    \f
    Parameters
    ----------
    address : str
        Full URI or bare key.
    cred : dict
        Credentials resolved by :func:`_cred_dep`.

    Returns
    -------
    fastapi.responses.JSONResponse
        ``{"key": ...}``.
    """
    # Pure string work: no request reaches the store.
    return JSONResponse({"key": strip_s3_path(address, cred)})
