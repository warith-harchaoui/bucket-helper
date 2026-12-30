"""Resumable, retried, verified transfers of one object: the S3 side of ``os_helper.download_file``.

The suite moves bytes the same way everywhere: os-helper over HTTP,
sftp-helper over SFTP, this module over the S3 API.

- **Download.** Bytes land in a ``<local_path>.part`` sidecar. Each attempt
  sends one ``GetObject`` with ``Range: bytes=<bytes already held>-``, so an
  interrupted transfer continues where it stopped, within one call or across
  calls days apart. ``If-Match: <ETag>`` makes S3 refuse the request when the
  object changed in between: the sidecar then restarts from zero instead of
  joining two versions. The ETag is kept next to the sidecar in
  ``<local_path>.part.etag``. A finished sidecar is checked for size, then for
  SHA-256 when one is given, and renamed onto ``local_path`` in one step:
  ``local_path`` only ever holds a complete file.
- **Upload.** A file that fits in one part goes in one ``PutObject``. A larger
  one goes as a multipart upload, one part at a time over the one shared
  client. On a later call for the same key, the upload left unfinished is found
  again (``ListMultipartUploads``, ``ListParts``); each stored part is kept when
  its ETag equals the MD5 of the same slice of the local file, and only the
  missing or different parts are sent. The object appears only when
  ``CompleteMultipartUpload`` succeeds, so a reader never sees half of it.
- **Retries.** Only network errors are retried (:data:`NETWORK_ERRORS`), with
  full-jitter exponential backoff (AWS Architecture Blog, "Exponential Backoff
  and Jitter"). A refusal, a missing key or a full disk raises at once.
  botocore's own retries (standard mode) still apply to each request; these
  outer attempts cover a connection that drops in the middle of a body.

The part size comes from :func:`bucket_helper.transfer_plan.part_size`, and
every completed request feeds :data:`bucket_helper.transfer_plan.METER`.
"""

from __future__ import annotations

import hashlib
import logging
import os
import secrets
import time
from collections.abc import Callable
from typing import Any

import botocore.exceptions
import os_helper as osh

from .transfer_plan import DEFAULT_PART, MAX_PARTS, METER, MIN_PART, endpoint_of, part_size

logger = logging.getLogger(__name__)

#: Errors raised by a connection that failed or dropped: worth another attempt.
NETWORK_ERRORS = (
    botocore.exceptions.ConnectionError,  # EndpointConnectionError, ConnectTimeoutError
    botocore.exceptions.HTTPClientError,  # ReadTimeoutError, ConnectionClosedError, ResponseStreamingError
    botocore.exceptions.IncompleteReadError,
)

#: Full-jitter backoff: ``uniform(0, min(BACKOFF_CAP, BACKOFF_BASE * 2**attempt))`` seconds.
BACKOFF_BASE = 2.0
BACKOFF_CAP = 60.0

#: Bytes read from a response body per write to the sidecar.
READ_BLOCK = 1 << 20

#: Callback fed with each count of bytes moved, such as ``tqdm.update``.
Report = Callable[[int], Any]

# The OS random source: two processes started together never draw the same
# waits, so their retries do not land on the server in step.
_rng = secrets.SystemRandom()


def _backoff(attempt: int) -> float:
    """Seconds to wait before attempt ``attempt + 1`` (full jitter, never a fixed interval).

    Parameters
    ----------
    attempt : int
        Zero-based number of the attempt that just failed.

    Returns
    -------
    float
        A uniform draw in ``[0, min(BACKOFF_CAP, BACKOFF_BASE * 2**attempt)]``.
    """
    return _rng.uniform(0.0, min(BACKOFF_CAP, BACKOFF_BASE * 2**attempt))


def _code(err: botocore.exceptions.ClientError) -> str:
    """Error code of a botocore ``ClientError``, ``""`` when the answer has none.

    Parameters
    ----------
    err : botocore.exceptions.ClientError
        The refusal.

    Returns
    -------
    str
        ``"PreconditionFailed"``, ``"NoSuchKey"``, ``"412"``... as S3 sent it.
    """
    return str(err.response.get("Error", {}).get("Code", ""))


# ---------------------------------------------------------------------------
# Download
# ---------------------------------------------------------------------------


def _read_sidecar_etag(path: str) -> str | None:
    """ETag recorded next to a ``.part`` sidecar, or ``None`` when there is none.

    Parameters
    ----------
    path : str
        Path of the ``<local_path>.part.etag`` file.

    Returns
    -------
    str or None
        The ETag as S3 sent it (quotes included), ``None`` for a missing or
        empty file.
    """
    try:
        with open(path, encoding="utf-8") as fh:
            return fh.read().strip() or None
    except FileNotFoundError:
        return None


def _drop(*paths: str) -> None:
    """Delete those of ``paths`` that exist; a missing one is not an error.

    Parameters
    ----------
    *paths : str
        Sidecar files to remove.
    """
    osh.remove_files([p for p in paths if osh.file_exists(p)])


def fetch_resumable(
    s3: Any,
    bucket: str,
    key: str,
    local_path: str,
    *,
    size: int | None,
    etag: str | None,
    retries: int = 3,
    resume: bool = True,
    sha256: str | None = None,
    callback: Report | None = None,
) -> dict:
    """Download ``s3://bucket/key`` to ``local_path``: resumable, retried, atomic, verified.

    Parameters
    ----------
    s3 : botocore client
        The shared client from :func:`bucket_helper.get_client_s3`.
    bucket, key : str
        The object.
    local_path : str
        Destination; its folder must exist.
    size : int or None
        Object size in bytes, from the caller's ``HeadObject``.
    etag : str or None
        Object ETag from the same ``HeadObject``: the version every ranged
        request must still match. With ``size`` or ``etag`` unknown (a store
        that refuses HEAD), the object comes in one plain ``GetObject``, from
        the first byte: there is no version to pin a resume to.
    retries : int, optional
        Extra attempts after a network error (default 3, so four in all).
        Each one resumes from the sidecar's size.
    resume : bool, optional
        Continue an existing sidecar of the same version (default ``True``).
        ``False`` deletes it and starts from zero.
    sha256 : str, optional
        Expected lowercase hex SHA-256. A mismatch deletes the sidecar and
        raises :class:`ValueError`.
    callback : callable, optional
        Called with each number of bytes written, for a progress bar. Bytes
        already in the sidecar are reported once, at the start.

    Returns
    -------
    dict
        ``{"bytes": size, "resumed_from": <bytes already held>, "sha256": <hex or "">}``.

    Raises
    ------
    ValueError
        On a SHA-256 mismatch.
    botocore.exceptions.ClientError
        On any refusal other than a changed object (403, 404...).
    Exception
        From :data:`NETWORK_ERRORS` once every attempt failed; the sidecar is
        kept, so the next call resumes.
    """
    part = f"{local_path}.part"
    tag_path = f"{part}.etag"
    report = callback or (lambda _n: None)
    # Without a size and an ETag, no range request is safe: fall back to one
    # whole GET, still through a sidecar renamed at the end.
    if size is None or etag is None:
        return _fetch_whole(
            s3, bucket, key, local_path, retries=retries, sha256=sha256, report=report
        )
    # Keep a sidecar only when it was written for this very version; then
    # record the ETag before the first byte, so a crash leaves both together.
    if not resume or _read_sidecar_etag(tag_path) != etag:
        _drop(part, tag_path)  # no sidecar, a stale version, or a fresh start asked
    with open(tag_path, "w", encoding="utf-8") as fh:
        fh.write(etag)

    # size_file answers -1 for a missing file, hence the max().
    held = max(osh.size_file(part), 0)
    # A sidecar longer than the object is corrupt, whatever its ETag says.
    if held > size:
        _drop(part)
        held = 0
    resumed_from = held
    # Credit the bar with the bytes already on disk, once, before any request.
    if held:
        logger.info(
            "Resuming s3://%s/%s at %s of %s",
            bucket,
            key,
            osh.format_size(held),
            osh.format_size(size),
        )
        report(held)

    meter_key = endpoint_of(s3, "down")
    for attempt in range(retries + 1):
        # Re-measure the sidecar each round: a dropped connection left the
        # bytes it delivered on disk, and the next range starts after them.
        held = max(osh.size_file(part), 0)
        try:
            if held < size:
                # Append mode plus ``Range: bytes=held-`` continues the file;
                # ``If-Match`` refuses the request if the object was replaced.
                with osh.wall_timer() as elapsed:
                    response = s3.get_object(
                        Bucket=bucket, Key=key, Range=f"bytes={held}-", IfMatch=etag
                    )
                    with open(part, "ab") as out:
                        for block in response["Body"].iter_chunks(READ_BLOCK):
                            out.write(block)
                            report(len(block))
                # Feed the measured throughput to the part-size planner.
                METER.record(meter_key, size - held, elapsed["seconds"])
            elif size == 0:
                open(part, "ab").close()  # an empty object: an empty file
            break
        except botocore.exceptions.ClientError as err:
            # A refusal other than "version changed" (403, 404...) is final.
            if _code(err) not in {"PreconditionFailed", "412"}:
                raise
            # The object changed since the HEAD: these bytes belong to another version.
            _drop(part, tag_path)
            raise RuntimeError(
                f"s3://{bucket}/{key} changed during the download; call again to fetch the new version"
            ) from err
        except NETWORK_ERRORS as err:
            # Out of attempts: raise, keeping the sidecar for the next call.
            if attempt == retries:
                raise
            wait = _backoff(attempt)
            logger.warning(
                "S3 download of s3://%s/%s interrupted at %s (%s); attempt %d in %s",
                bucket,
                key,
                osh.format_size(max(osh.size_file(part), 0)),
                err,
                attempt + 2,
                osh.time2str(wait),
            )
            time.sleep(wait)

    # Verify before the rename: first the size, which is free, then the
    # SHA-256, which reads the whole file once.
    got = max(osh.size_file(part), 0)
    if got != size:
        raise RuntimeError(
            f"s3://{bucket}/{key}: got {got} bytes, expected {size}; the sidecar is kept"
        )
    digest = ""
    if sha256 is not None:
        digest = osh.sha256_file(part)
        if digest != sha256.lower():
            _drop(part, tag_path)
            raise ValueError(
                f"sha256 mismatch for s3://{bucket}/{key}: expected {sha256.lower()}, got {digest}"
            )
    # os.replace is atomic on one filesystem: ``local_path`` goes from
    # absent (or the old file) to the complete new file, never in between.
    os.replace(part, local_path)
    _drop(tag_path)
    return {"bytes": size, "resumed_from": resumed_from, "sha256": digest}


def _fetch_whole(
    s3: Any,
    bucket: str,
    key: str,
    local_path: str,
    *,
    retries: int,
    sha256: str | None,
    report: Report,
) -> dict:
    """Plain ``GetObject`` into ``<local_path>.part``, renamed once complete (no resume).

    The fallback of :func:`fetch_resumable` when the HEAD gave no size or
    no ETag: without a version to pin, each attempt starts from byte zero.

    Parameters
    ----------
    s3 : botocore client
        The shared S3 client.
    bucket, key : str
        The object.
    local_path : str
        Destination; its folder must exist.
    retries : int
        Extra attempts after a network error.
    sha256 : str or None
        Expected lowercase hex SHA-256, checked before the rename.
    report : callable
        Progress callback, fed with each block's byte count.

    Returns
    -------
    dict
        ``{"bytes": size, "resumed_from": 0, "sha256": <hex or "">}``.

    Raises
    ------
    ValueError
        On a SHA-256 mismatch.
    """
    part = f"{local_path}.part"

    def get() -> None:
        """One attempt: truncate the sidecar, then stream the whole body into it."""
        # Start clean: a partial body from a failed attempt cannot be joined.
        _drop(part)
        response = s3.get_object(Bucket=bucket, Key=key)
        with open(part, "wb") as out:
            for block in response["Body"].iter_chunks(READ_BLOCK):
                out.write(block)
                report(len(block))

    _with_retries(f"GET s3://{bucket}/{key}", retries, get)
    # Same verification and atomic rename as the resumable path.
    digest = ""
    if sha256 is not None:
        digest = osh.sha256_file(part)
        if digest != sha256.lower():
            _drop(part)
            raise ValueError(
                f"sha256 mismatch for s3://{bucket}/{key}: expected {sha256.lower()}, got {digest}"
            )
    size = osh.size_file(part)
    os.replace(part, local_path)
    return {"bytes": size, "resumed_from": 0, "sha256": digest}


# ---------------------------------------------------------------------------
# Upload
# ---------------------------------------------------------------------------


def _with_retries(what: str, retries: int, call: Callable[[], Any]) -> Any:
    """Run ``call()``; on a network error, wait with full jitter and run it again.

    Parameters
    ----------
    what : str
        Label of the request, for the warning logged before each new attempt.
    retries : int
        Extra attempts after the first one.
    call : callable
        The request, taking no argument.

    Returns
    -------
    Any
        What ``call()`` returned on its first success.

    Raises
    ------
    Exception
        A member of :data:`NETWORK_ERRORS` once every attempt failed; any
        other exception at once, untouched.
    """
    # Only network errors loop; a refusal or a local bug propagates on the
    # first raise, since retrying it would fail the same way.
    for attempt in range(retries + 1):
        try:
            return call()
        except NETWORK_ERRORS as err:
            if attempt == retries:
                raise
            wait = _backoff(attempt)
            logger.warning(
                "%s failed (%s); attempt %d in %s", what, err, attempt + 2, osh.time2str(wait)
            )
            time.sleep(wait)
    raise AssertionError("unreachable")  # pragma: no cover


def _pending_upload(s3: Any, bucket: str, key: str) -> str | None:
    """Id of the latest unfinished multipart upload for exactly ``key``, if any.

    Parameters
    ----------
    s3 : botocore client
        The shared S3 client.
    bucket, key : str
        The destination object.

    Returns
    -------
    str or None
        The ``UploadId`` started last, ``None`` when no upload is pending.
    """
    found: list[tuple] = []
    # ``Prefix=key`` also lists ``key.bak`` or ``key/x``: keep exact matches only.
    for page in s3.get_paginator("list_multipart_uploads").paginate(Bucket=bucket, Prefix=key):
        found.extend(
            (u["Initiated"], u["UploadId"]) for u in page.get("Uploads") or [] if u["Key"] == key
        )
    # Tuples sort on ``Initiated`` first, so max() is the most recent upload.
    return max(found)[1] if found else None


def _stored_parts(s3: Any, bucket: str, key: str, upload_id: str) -> dict[int, tuple[int, str]]:
    """``{part_number: (size, etag)}`` of the parts an unfinished upload already holds.

    Parameters
    ----------
    s3 : botocore client
        The shared S3 client.
    bucket, key : str
        The destination object.
    upload_id : str
        The unfinished multipart upload.

    Returns
    -------
    dict of int to (int, str)
        Part number to ``(size, etag)``, the ETag without its quotes, so it
        compares with a hex MD5 digest.
    """
    parts: dict[int, tuple[int, str]] = {}
    for page in s3.get_paginator("list_parts").paginate(Bucket=bucket, Key=key, UploadId=upload_id):
        for p in page.get("Parts") or []:
            parts[p["PartNumber"]] = (p["Size"], p["ETag"].strip('"'))
    return parts


def _abort_pending(s3: Any, bucket: str, key: str) -> None:
    """Abort every unfinished multipart upload for ``key`` (their parts are billed storage).

    Parameters
    ----------
    s3 : botocore client
        The shared S3 client.
    bucket, key : str
        The destination object.
    """
    # Several uploads may have piled up for one key: abort until none is left.
    while upload_id := _pending_upload(s3, bucket, key):
        s3.abort_multipart_upload(Bucket=bucket, Key=key, UploadId=upload_id)


def send_resumable(
    s3: Any,
    local_path: str,
    bucket: str,
    key: str,
    *,
    extra_args: dict | None = None,
    retries: int = 3,
    resume: bool = True,
    callback: Report | None = None,
) -> dict:
    """Upload ``local_path`` to ``s3://bucket/key``: resumable, retried, atomic.

    Parameters
    ----------
    s3 : botocore client
        The shared client from :func:`bucket_helper.get_client_s3`.
    local_path : str
        The file to send.
    bucket, key : str
        The destination object.
    extra_args : dict, optional
        Extra ``PutObject`` / ``CreateMultipartUpload`` arguments, such as
        ``{"ContentType": "text/html"}``.
    retries : int, optional
        Extra attempts after a network error, per request (default 3).
    resume : bool, optional
        Reuse the parts of an unfinished multipart upload of the same key
        (default ``True``). ``False`` aborts any such upload first.
    callback : callable, optional
        Called with each number of bytes sent or found already stored.

    Returns
    -------
    dict
        ``{"bytes": size, "parts": <count>, "reused_parts": <count>}``.

    Raises
    ------
    botocore.exceptions.ClientError
        On a refusal. An unfinished multipart upload is left in place for the
        next call to resume; a lifecycle rule (``AbortIncompleteMultipartUpload``)
        reclaims those that nobody resumes.
    """
    extra = dict(extra_args or {})
    report = callback or (lambda _n: None)
    size = osh.size_file(local_path)
    meter_key = endpoint_of(s3, "up")
    # Part size from the file's size and the throughput measured so far.
    part = part_size(size, METER.throughput(meter_key))

    # Up to one part (8 MiB at least), a single PutObject costs one request
    # instead of three; a retry then resends the whole, small, file.
    if size <= max(part, DEFAULT_PART):

        def put() -> None:
            """One attempt: reopen the file, so a retry sends it from byte zero."""
            with open(local_path, "rb") as body, osh.wall_timer() as elapsed:
                s3.put_object(Bucket=bucket, Key=key, Body=body, **extra)
            METER.record(meter_key, size, elapsed["seconds"])

        _with_retries(f"PUT s3://{bucket}/{key}", retries, put)
        report(size)
        return {"bytes": size, "parts": 1, "reused_parts": 0}

    # Multipart: either pick up the unfinished upload of this key, or abort
    # it when the caller asked for a fresh start.
    if not resume:
        _abort_pending(s3, bucket, key)
    upload_id = _pending_upload(s3, bucket, key) if resume else None
    stored: dict[int, tuple[int, str]] = {}
    if upload_id:
        stored = _stored_parts(s3, bucket, key, upload_id)
        first = stored.get(1, (0, ""))[0]
        # Parts already stored set the part size: reusing them needs the same cut.
        if first >= MIN_PART and -(-size // first) <= MAX_PARTS:
            part = first
        else:
            # An unusable first part: keep the upload id, resend every part.
            stored = {}
        logger.info(
            "Resuming the multipart upload of s3://%s/%s (%d part(s) stored)",
            bucket,
            key,
            len(stored),
        )
    else:
        # Nothing to resume: open a new multipart upload.
        upload_id = _with_retries(
            f"CreateMultipartUpload s3://{bucket}/{key}",
            retries,
            lambda: s3.create_multipart_upload(Bucket=bucket, Key=key, **extra)["UploadId"],
        )

    # Ceiling division: the last part holds the remainder.
    count = -(-size // part)
    etags: list[dict] = []
    reused = 0
    with open(local_path, "rb") as fh:
        # One part in memory at a time (256 MiB at most), sent one after
        # the other over the one client.
        for number in range(1, count + 1):
            fh.seek((number - 1) * part)
            data = fh.read(part)
            # A part's ETag is the MD5 of its bytes (no SSE-KMS / SSE-C):
            # equal size plus equal MD5 means S3 holds this very slice.
            md5 = hashlib.md5(data, usedforsecurity=False).hexdigest()
            have = stored.get(number)
            if have and have == (len(data), md5):
                etags.append({"PartNumber": number, "ETag": f'"{md5}"'})
                reused += 1
                report(len(data))
                continue

            # Defaults bind this iteration's values, not the loop's last ones.
            def send(data: bytes = data, number: int = number) -> str:
                """One attempt at this part.

                Parameters
                ----------
                data : bytes
                    The part's bytes.
                number : int
                    Its 1-based part number.

                Returns
                -------
                str
                    The ETag S3 gave the part, quotes included.
                """
                with osh.wall_timer() as elapsed:
                    answer = s3.upload_part(
                        Bucket=bucket, Key=key, UploadId=upload_id, PartNumber=number, Body=data
                    )
                METER.record(meter_key, len(data), elapsed["seconds"])
                return answer["ETag"]

            etags.append(
                {
                    "PartNumber": number,
                    "ETag": _with_retries(f"part {number}/{count}", retries, send),
                }
            )
            report(len(data))

    # The object appears only now, assembled from the listed parts in order.
    _with_retries(
        f"CompleteMultipartUpload s3://{bucket}/{key}",
        retries,
        lambda: s3.complete_multipart_upload(
            Bucket=bucket, Key=key, UploadId=upload_id, MultipartUpload={"Parts": etags}
        ),
    )
    return {"bytes": size, "parts": count, "reused_parts": reused}
