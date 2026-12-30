"""Moving files: ``upload`` / ``download`` for one, ``upload_many`` / ``download_many`` for several, and folders.

Same shape as sftp-helper's functions of the same names, so code written for
one store moves to the other: ``(local_path, address)`` pairs for an upload,
``(address, local_path)`` pairs for a download, ``overwrite`` and
``progress`` with the same meaning, a ``{source: destination}`` dict back.

Unlike an SFTP server, S3 runs no command, so no archive is unpacked on
arrival: N files remain N objects, sent one after the other over the one
shared client (one connection per host, every request paced). What a batch
does change is the progress bar (one for the whole batch, sized by its total
bytes) plus the skip of files already in place when ``overwrite=False``.

Each file travels through :mod:`bucket_helper.resumable`: resumable, retried,
atomic, verified, as ``os_helper.download_file`` and sftp-helper move theirs.
:func:`upload` and :func:`download` are the one-file case of
:func:`upload_many` and :func:`download_many`, so the behaviour is written once.
"""

from __future__ import annotations

import logging
import os
import secrets

import botocore.exceptions
import os_helper as osh

from .main import _split_s3_address, exists, get_client_s3
from .resumable import fetch_resumable, send_resumable

logger = logging.getLogger(__name__)


#: Error codes a ``HeadObject`` answers for a key that holds no object.
_MISSING_CODES = {"404", "NoSuchKey", "NotFound"}


def _head(s3, bucket: str, key: str) -> tuple[bool, int | None, str | None]:
    """``(exists, size, etag)`` of an object, from one ``HeadObject``.

    A HEAD refused for another reason gives ``(True, None, None)``, "unknown"
    rather than "absent": some MinIO policies allow GET but not HEAD, and
    AWS answers 403 instead of 404 to a caller without ``s3:ListBucket``.
    The GET that follows then succeeds or fails with the real cause.

    Parameters
    ----------
    s3 : botocore client
        The shared, paced S3 client of :func:`bucket_helper.get_client_s3`.
    bucket : str
        Bucket name.
    key : str
        Object key.

    Returns
    -------
    tuple of (bool, int or None, str or None)
        ``(False, None, None)`` for a key that holds no object, ``(True, size,
        etag)`` for one that does, ``(True, None, None)`` when the HEAD was
        refused for another reason.
    """
    try:
        head = s3.head_object(Bucket=bucket, Key=key)
        return True, head["ContentLength"], head.get("ETag")
    except botocore.exceptions.ClientError as err:
        # 404 / NoSuchKey / NotFound is the one answer that proves absence.
        if err.response.get("Error", {}).get("Code", "") in _MISSING_CODES:
            return False, None, None
        # Any other refusal (403, a policy without HEAD) leaves the question
        # open: report "present, size unknown" and let the GET decide.
        logger.warning("HEAD s3://%s/%s refused (%s); size unknown", bucket, key, err)
        return True, None, None


def _object_address(s3_address: str, cred: dict) -> tuple[str, str]:
    """``(bucket, key)`` of an address naming one object, refusing a bare prefix.

    Parameters
    ----------
    s3_address : str
        ``s3://bucket/key`` or a key in the default bucket.
    cred : dict
        Credentials dict; its ``s3_bucket`` is the default bucket.

    Returns
    -------
    tuple of (str, str)
        ``(bucket, key)``, the key never empty.

    Raises
    ------
    ValueError
        If the address ends in ``/`` or holds no key.
    """
    # A trailing slash names a folder: an object call on it would create or
    # fetch the "folder marker" key, never what the caller meant.
    if s3_address.endswith("/"):
        raise ValueError(f"{s3_address!r} names a prefix, not an object key")
    bucket, key = _split_s3_address(s3_address, cred["s3_bucket"])
    # ``s3://bucket`` alone splits into an empty key, a prefix as well.
    if not key:
        raise ValueError(f"{s3_address!r} names a prefix, not an object key")
    return bucket, key


def _prefix_address(s3_prefix: str, cred: dict) -> tuple[str, str]:
    """``(bucket, prefix)`` of a prefix address; the prefix is ``""`` or ends in ``/``.

    ``s3://bucket/`` names a whole bucket: it has no key, which
    ``_split_s3_address`` refuses, so it is read here.

    Parameters
    ----------
    s3_prefix : str
        ``s3://bucket/prefix``, ``s3://bucket/`` or a prefix in the default bucket.
    cred : dict
        Credentials dict; its ``s3_bucket`` is the default bucket.

    Returns
    -------
    tuple of (str, str)
        ``(bucket, prefix)``, the prefix ``""`` for the bucket's root,
        otherwise ending in exactly one ``/``.

    Examples
    --------
    >>> _prefix_address("s3://media/", {"s3_bucket": "x"})
    ('media', '')
    >>> _prefix_address("s3://media/runs//", {"s3_bucket": "x"})
    ('media', 'runs/')
    """
    # Bucket root: everything after ``s3://`` is the bucket name alone.
    if s3_prefix.startswith("s3://") and "/" not in s3_prefix[5:].strip("/"):
        return s3_prefix[5:].strip("/"), ""
    bucket, prefix = _split_s3_address(s3_prefix, cred["s3_bucket"])
    # Normalise to one trailing slash so ``prefix + relative_path`` never
    # doubles it nor glues two names together.
    prefix = prefix.strip("/")
    return bucket, f"{prefix}/" if prefix else ""


def local_walk_files(folder: str) -> list[tuple[str, str]]:
    """Every non-hidden file under ``folder``, with its ``folder``-relative POSIX path.

    The walk is ``os_helper.folder_description(skip_hidden=True)``: any file
    or directory whose name starts with ``"."`` is left out, ``.git/`` and
    ``.env`` included, as in sftp-helper's folder upload. A symlinked file is
    followed; a symlinked directory is not entered (``os.walk``'s default,
    which guards against loops). Paths come back sorted, with ``/`` on every
    platform, since they become S3 keys.

    Parameters
    ----------
    folder : str
        Local directory to walk.

    Returns
    -------
    list of (str, str)
        ``(local_path, relative_posix_path)`` pairs, sorted by the relative path.
    """
    # os-helper owns the walk (hidden entries, symlink policy); only the
    # ``{relative_path: size}`` map is wanted, not its HTML or JSON reports.
    sizes = osh.folder_description(
        folder, index_html=False, description_json=False, skip_hidden=True
    )
    # Sort on the POSIX spelling so Windows and Unix list a tree in one order.
    return [
        (osh.join(folder, rel), rel.replace(os.sep, "/"))
        for rel in sorted(sizes, key=lambda r: r.replace(os.sep, "/"))
    ]


def upload_many(
    files: list[tuple[str, str]],
    cred: dict,
    *,
    retries: int = 3,
    overwrite: bool = True,
    resume: bool = True,
    progress: bool = True,
    content_type: str | None = None,
) -> dict[str, str]:
    """Upload several files, one object each, under one progress bar.

    Parameters
    ----------
    files : list of (str, str)
        ``(local_path, s3_address)`` pairs; an address is ``s3://bucket/key``
        or a key in the default bucket.
    cred : dict
        Credentials dict from :func:`bucket_helper.credentials`.
    retries : int, optional
        Extra attempts per request after a network error (default 3), with
        full-jitter backoff.
    overwrite : bool, optional
        Re-upload every file (default ``True``). ``False`` skips a file whose
        object already exists with the same size: a repeat call becomes an
        incremental copy, at the cost of one ``HeadObject`` per file.
        os-helper's ``download_file`` defaults to ``False``; the transfer
        helpers keep ``True``, their behaviour since the first release.
    resume : bool, optional
        Reuse the parts of an unfinished multipart upload of the same key
        (default ``True``); ``False`` aborts it and starts again.
    progress : bool, optional
        Show one bar for the whole batch on an interactive terminal.
    content_type : str, optional
        ``Content-Type`` given to every object.

    Returns
    -------
    dict of str to str
        ``{local_path: "s3://bucket/key"}`` for every file, skipped ones included.

    Raises
    ------
    AssertionError
        If a local file does not exist.
    ValueError
        If an address names a prefix rather than an object key.
    botocore.exceptions.ClientError
        If an upload is refused; files sent before it stay sent.

    Every file and every address is checked before the first byte moves, so
    a bad entry fails the batch whole instead of halfway through.
    """
    # An empty batch opens no connection at all.
    if not files:
        return {}
    # Validate the whole batch first: a missing file or a prefix address in
    # last position must fail before the first file is sent, not after.
    plan = []
    for local_path, s3_address in files:
        osh.checkfile(local_path, msg=f"Local file not found: {local_path}")
        bucket, key = _object_address(s3_address, cred)
        plan.append((local_path, bucket, key, osh.size_file(local_path)))
    total = sum(size for *_rest, size in plan)
    extra_args = {"ContentType": content_type} if content_type else {}

    results: dict[str, str] = {}
    skipped = 0
    # One file shows its key on the bar; a batch shows its file count.
    desc = plan[0][2] if len(plan) == 1 else f"{len(plan)} file(s)"
    # One client for the batch (one connection per host), one bar sized by
    # the batch's total bytes. ``disable=None`` lets tqdm hide itself off a TTY.
    with (
        get_client_s3(cred) as s3,
        osh.progress_bar(total=total, desc=desc, disable=None if progress else True) as bar,
    ):
        for local_path, bucket, key, size in plan:
            # Incremental copy: an object of the same size counts as in place.
            # The bar still advances, so it ends at 100 % either way.
            if not overwrite and _head(s3, bucket, key)[:2] == (True, size):
                bar.update(size)
                skipped += 1
            else:
                # Single PutObject or resumable multipart, chosen by size.
                send_resumable(
                    s3,
                    local_path,
                    bucket,
                    key,
                    extra_args=extra_args,
                    retries=retries,
                    resume=resume,
                    callback=bar.update,
                )
            results[local_path] = f"s3://{bucket}/{key}"
    logger.info(
        "S3 upload OK: %d file(s), %d skipped, %s", len(plan), skipped, osh.format_size(total)
    )
    return results


def download_many(
    files: list[tuple[str, str]],
    cred: dict,
    *,
    retries: int = 3,
    overwrite: bool = True,
    resume: bool = True,
    progress: bool = True,
    sha256: dict[str, str] | None = None,
) -> dict[str, str]:
    """Download several objects to their own local paths, under one progress bar.

    Parameters
    ----------
    files : list of (str, str)
        ``(s3_address, local_path)`` pairs, the order of sftp-helper's
        ``download_many``.
    cred : dict
        Credentials dict from :func:`bucket_helper.credentials`.
    retries : int, optional
        Extra attempts after a network error (default 3), each one resuming
        from the bytes already received.
    overwrite : bool, optional
        Re-download every object (default ``True``). ``False`` skips an
        object whose local file already exists with the same size.
    resume : bool, optional
        Continue a ``<local_path>.part`` sidecar left by an earlier call, as
        long as the object kept its ETag (default ``True``).
    progress : bool, optional
        Show one bar for the whole batch on an interactive terminal.
    sha256 : dict of str to str, optional
        ``{s3_address: expected lowercase hex SHA-256}`` for the files to
        verify; a mismatch raises before the file takes its final name.

    Returns
    -------
    dict of str to str
        ``{s3_address: local_path}`` for every object, skipped ones included.

    Raises
    ------
    FileNotFoundError
        If an object does not exist (checked for all before the first download).
    ValueError
        If an address names a prefix, or on a SHA-256 mismatch.
    botocore.exceptions.ClientError
        If a download is refused; files fetched before it stay on disk. Each
        file lands under ``<local_path>.part`` and takes its name once
        complete, so a failure never leaves a truncated file under the final name.
    """
    # An empty batch opens no connection at all.
    if not files:
        return {}
    expected = sha256 or {}
    # The listing pass and the transfers share one client, hence one connection.
    with get_client_s3(cred) as s3:
        # One HeadObject per object: the sizes size the bar, the ETags pin the
        # version a resume continues, and a missing key fails before any byte moves.
        plan = []
        for s3_address, local_path in files:
            bucket, key = _object_address(s3_address, cred)
            found, size, etag = _head(s3, bucket, key)
            if not found:
                raise FileNotFoundError(f"No such object: s3://{bucket}/{key}")
            plan.append((s3_address, local_path, bucket, key, size, etag))
        total = sum(size or 0 for *_rest, size, _etag in plan)

        results: dict[str, str] = {}
        skipped = 0
        desc = plan[0][3] if len(plan) == 1 else f"{len(plan)} file(s)"
        with osh.progress_bar(total=total, desc=desc, disable=None if progress else True) as bar:
            for s3_address, local_path, bucket, key, size, etag in plan:
                # size_file answers -1 for a missing file, never a valid size.
                in_place = size is not None and osh.size_file(local_path) == size
                # Skip a file already in place, unless the caller asked for a
                # SHA-256: a size match proves nothing about the content.
                if not overwrite and in_place and s3_address not in expected:
                    bar.update(size)
                    skipped += 1
                    results[s3_address] = local_path
                    continue
                # folder_name_ext answers an absolute folder, the cwd for a bare name.
                osh.make_directory(osh.folder_name_ext(local_path)[0])
                # Ranged GETs into ``<local_path>.part``, renamed once verified.
                fetch_resumable(
                    s3,
                    bucket,
                    key,
                    local_path,
                    size=size,
                    etag=etag,
                    retries=retries,
                    resume=resume,
                    sha256=expected.get(s3_address),
                    callback=bar.update,
                )
                results[s3_address] = local_path
    logger.info(
        "S3 download OK: %d file(s), %d skipped, %s", len(plan), skipped, osh.format_size(total)
    )
    return results


def upload_folder(
    local_dir: str,
    cred: dict,
    s3_prefix: str,
    *,
    retries: int = 3,
    overwrite: bool = True,
    resume: bool = True,
    progress: bool = True,
    content_type: str | None = None,
) -> str:
    """Upload every non-hidden file under ``local_dir`` below ``s3_prefix``.

    Parameters
    ----------
    local_dir : str
        Local directory, walked by :func:`local_walk_files`.
    cred : dict
        Credentials dict from :func:`bucket_helper.credentials`.
    s3_prefix : str
        ``s3://bucket/prefix``, a prefix in the default bucket, or
        ``s3://bucket/`` for the bucket's root.
    retries, overwrite, resume, progress, content_type
        Forwarded to :func:`upload_many`.

    Returns
    -------
    str
        The prefix as ``s3://bucket/prefix/``, which :func:`bucket_helper.download`
        reads back as the same folder.

    Raises
    ------
    ValueError
        If ``s3_prefix`` is empty: a folder has no single name to derive a key from.
    """
    # A single file gets a random name when no address is given; a folder
    # has no such fallback, since its files need one shared prefix.
    if osh.emptystring(s3_prefix):
        raise ValueError("s3_address is required when uploading a folder (it names the prefix)")
    bucket, prefix = _prefix_address(s3_prefix, cred)
    uri = f"s3://{bucket}/{prefix}"
    # Each file's key is the prefix plus its path relative to ``local_dir``.
    files = [(path, f"{uri}{rel}") for path, rel in local_walk_files(local_dir)]
    # An empty (or all-hidden) folder is not an error: warn, create nothing.
    if not files:
        logger.warning("S3 upload skipped: %s has no files to upload", local_dir)
        return uri
    upload_many(
        files,
        cred,
        retries=retries,
        overwrite=overwrite,
        resume=resume,
        progress=progress,
        content_type=content_type,
    )
    return uri


def _inside(local_dir: str, relative_key: str) -> str:
    """Local path of ``relative_key`` under ``local_dir``, refusing one that escapes it.

    A key is any UTF-8 string. ``a/../../etc/x`` is a valid key; joined as
    is, it would write outside ``local_dir``. ``realpath`` resolves ``..``
    and symlinks before the comparison, so neither route escapes.

    Parameters
    ----------
    local_dir : str
        Destination directory of a folder download.
    relative_key : str
        Key with the listed prefix removed, ``/``-separated.

    Returns
    -------
    str
        Absolute, resolved local path strictly below ``local_dir``.

    Raises
    ------
    ValueError
        If the path resolves outside ``local_dir`` or onto ``local_dir`` itself.
    """
    root = os.path.realpath(local_dir)
    # Split on "/" and rejoin with the platform separator: keys always use
    # "/", while Windows paths use "\".
    target = os.path.realpath(os.path.join(root, *relative_key.split("/")))
    # ``target == root`` catches a key such as ``prefix/.`` that would make
    # the directory itself the file to write.
    if os.path.commonpath([root, target]) != root or target == root:
        raise ValueError(f"Key {relative_key!r} would land outside {local_dir!r}")
    return target


def _local_targets(local_dir: str, keys: list[str], prefix: str) -> dict[str, str]:
    """``{local_path: key}`` for a folder download, every conflict found up front.

    S3 keys are strings, not paths, so a listing holds shapes no directory
    tree can: ``a`` next to ``a/b`` (a file and a directory of one name),
    ``a/x`` next to ``a//x`` (two keys, one file), a key climbing out with
    ``..``. Each one is collected; any of them fails the download before the
    first byte moves, with every offending key named.

    Parameters
    ----------
    local_dir : str
        Destination directory.
    keys : list of str
        Listed keys, folder markers (ending in ``/``) already removed.
    prefix : str
        The listed prefix, stripped from each key to get its relative path.

    Returns
    -------
    dict of str to str
        ``{absolute_local_path: key}``, one entry per key.

    Raises
    ------
    ValueError
        Listing every key that escapes ``local_dir`` or collides with another.
    """
    targets: dict[str, str] = {}
    problems: list[str] = []
    # First pass: map each key to its path, noting escapes and two keys that
    # resolve to one file (``a/x`` and ``a//x``).
    for key in keys:
        try:
            target = _inside(local_dir, key[len(prefix) :])
        except ValueError as err:
            problems.append(str(err))
            continue
        if target in targets:
            problems.append(f"{key!r} and {targets[target]!r} land on the same file {target}")
            continue
        targets[target] = key
    # Second pass: climb from each target towards the root. A parent that
    # is itself a target means one key wants a file where another needs a
    # directory (``a`` next to ``a/b``).
    root = os.path.realpath(local_dir)
    for target, key in targets.items():
        parent = os.path.dirname(target)
        while parent != root and len(parent) > len(root):
            if parent in targets:
                problems.append(
                    f"{targets[parent]!r} is a file, but {key!r} needs it as a directory"
                )
            parent = os.path.dirname(parent)
    # Name the first five problems; a listing of thousands would drown the message.
    if problems:
        shown = "; ".join(problems[:5])
        more = f" (and {len(problems) - 5} more)" if len(problems) > 5 else ""
        raise ValueError(f"Cannot download into {local_dir!r}: {shown}{more}")
    return targets


def download_folder(
    s3_prefix: str,
    local_dir: str,
    cred: dict,
    *,
    retries: int = 3,
    overwrite: bool = True,
    resume: bool = True,
    progress: bool = True,
) -> str:
    """Download every object under ``s3_prefix`` into ``local_dir``.

    Keys are listed in full (paginated, no limit). Each lands at its path
    relative to the prefix. A key ending in ``/`` (the "folder" marker some
    consoles create) holds no file and is skipped. Conflicts between keys are
    checked before any download (see :func:`_local_targets`).

    Parameters
    ----------
    s3_prefix : str
        ``s3://bucket/prefix/``, a prefix in the default bucket, or
        ``s3://bucket/`` for a whole bucket.
    local_dir : str
        Local directory, created if missing.
    cred : dict
        Credentials dict from :func:`bucket_helper.credentials`.
    retries, overwrite, resume, progress
        Forwarded to :func:`download_many`.

    Returns
    -------
    str
        ``local_dir``.

    Raises
    ------
    ValueError
        If a key escapes ``local_dir`` or collides with another key.
    """
    bucket, prefix = _prefix_address(s3_prefix, cred)
    # List every key under the prefix; the paginator follows the
    # continuation tokens past the 1,000 keys of one ListObjectsV2 page.
    keys: list[str] = []
    with get_client_s3(cred) as s3:
        for page in s3.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=prefix):
            keys.extend(obj["Key"] for obj in page.get("Contents") or [])
    # Folder markers hold no file; every other key is checked for conflicts
    # before the directory is even created.
    targets = _local_targets(local_dir, [k for k in keys if not k.endswith("/")], prefix)
    osh.make_directory(local_dir)
    # An empty prefix leaves an empty directory and a warning, not an error.
    if not targets:
        logger.warning("S3 download skipped: %s holds no object", s3_prefix)
        return local_dir
    # Hand the whole folder to download_many: one bar, one HEAD pass.
    files = [(f"s3://{bucket}/{key}", target) for target, key in targets.items()]
    download_many(
        files, cred, retries=retries, overwrite=overwrite, resume=resume, progress=progress
    )
    return local_dir


def upload(
    local_path: str,
    cred: dict,
    s3_address: str = "",
    content_type: str | None = None,
    *,
    if_absent: bool = False,
    retries: int = 3,
    overwrite: bool = True,
    resume: bool = True,
    progress: bool = True,
) -> str:
    """
    Upload a local file (or directory) to S3: resumable, retried, atomic.

    The one-file case of :func:`upload_many`. A file up to one part goes in a
    single ``PutObject``; a larger one as a multipart upload whose parts are
    sized from the file and the measured throughput
    (:mod:`bucket_helper.transfer_plan`). After an interruption, the next call
    for the same key sends only the parts S3 does not hold yet
    (:mod:`bucket_helper.resumable`). The object appears only once complete.
    An empty file becomes an empty object: S3 stores objects "from zero to 50 TB".

    Parameters
    ----------
    local_path : str
        Path to the local file. A directory is uploaded recursively under the
        prefix ``s3_address`` (required then) through :func:`upload_many`;
        hidden entries are skipped. The prefix is returned.
    cred : dict
        Credentials dict from :func:`credentials`.
    s3_address : str, optional
        Destination — either ``"s3://bucket/key"`` or a key under the
        default bucket. If empty, a random unique hex name is generated
        (not derived from the file's content) under ``cred["s3_prefix"]``
        (if set) of the default bucket.
    content_type : str, optional
        Override the MIME ``Content-Type`` header. If None, boto3 lets the
        server default (typically ``application/octet-stream``).
    if_absent : bool, optional
        Write only if no object holds that key yet; never overwrite. For
        content-addressed storage, where a key names exactly one content, and
        for two writers racing to the same key. The request carries
        ``If-None-Match: *`` (S3 conditional writes), so the server itself
        refuses the second write; the key is also checked first, so a provider
        that ignores the header still does not overwrite an object that was
        already there (the race window then remains, and is the provider's).
        The write is one ``PutObject``, so it neither resumes nor goes multipart.
    retries : int, optional
        Extra attempts per request after a network error (default 3), with
        full-jitter backoff.
    overwrite : bool, optional
        Send the file even when the object exists with the same size
        (default ``True``). ``False`` skips it.
    resume : bool, optional
        Reuse the parts of an unfinished multipart upload of this key
        (default ``True``).
    progress : bool, optional
        Show a bar on an interactive terminal (default ``True``).

    Returns
    -------
    str
        The full ``s3://bucket/key`` URI of the uploaded object; for a
        directory, the prefix as ``s3://bucket/prefix/``.

    Raises
    ------
    botocore.exceptions.ClientError
        If the upload fails (permissions, bucket missing, network).
    AssertionError
        If ``local_path`` does not exist.
    FileExistsError
        With ``if_absent=True``, when the key already holds an object.
    ValueError
        With ``if_absent=True`` on a directory, or a directory without ``s3_address``.
    """
    # A directory goes through the folder path; ``if_absent`` has no
    # batch-wide meaning (which file would decide?), so it is refused there.
    if osh.dir_exists(local_path):
        if if_absent:
            raise ValueError("if_absent applies to one file, not to a directory")
        return upload_folder(
            local_path,
            cred,
            s3_address,
            retries=retries,
            overwrite=overwrite,
            resume=resume,
            progress=progress,
            content_type=content_type,
        )

    osh.checkfile(local_path, msg=f"Local file not found: {local_path}")

    # No destination given: mint a random 128-bit name under the configured
    # prefix, keeping the extension so the object's type stays readable.
    if osh.emptystring(s3_address):
        _, _, ext = osh.folder_name_ext(local_path)
        prefix = cred.get("s3_prefix")
        prefix = "" if osh.emptystring(prefix) else prefix.strip("/") + "/"
        name = secrets.token_hex(16)
        if not osh.emptystring(ext):
            name = f"{name}.{ext.lstrip('.')}"
        s3_address = f"{prefix}{name}"

    bucket, key = _split_s3_address(s3_address, cred["s3_bucket"])

    extra_args: dict = {}
    if content_type is not None:
        extra_args["ContentType"] = content_type

    # Conditional write: one PutObject guarded twice, by a client-side check
    # for providers that ignore the header, then by ``If-None-Match: *``.
    if if_absent:
        uri = f"s3://{bucket}/{key}"
        if exists(uri, cred):
            raise FileExistsError(f"{uri} already exists; if_absent=True never overwrites")
        with get_client_s3(cred) as s3, open(local_path, "rb") as body:
            try:
                s3.put_object(Bucket=bucket, Key=key, Body=body, IfNoneMatch="*", **extra_args)
            except botocore.exceptions.ClientError as exc:
                # AWS answers 412 PreconditionFailed when the key exists, 409
                # ConditionalRequestConflict when two such writes overlap.
                code = exc.response.get("Error", {}).get("Code", "")
                status = exc.response.get("ResponseMetadata", {}).get("HTTPStatusCode")
                if code in ("PreconditionFailed", "ConditionalRequestConflict") or status in (
                    409,
                    412,
                ):
                    raise FileExistsError(f"{uri} was written by someone else first") from exc
                raise
        logger.info("S3 upload OK (if absent): %s → %s", local_path, uri)
        return uri

    # Ordinary case: a batch of one, so retries, resume and skip live in
    # one place.
    uri = f"s3://{bucket}/{key}"
    upload_many(
        [(local_path, uri)],
        cred,
        retries=retries,
        overwrite=overwrite,
        resume=resume,
        progress=progress,
        content_type=content_type,
    )
    return uri


def download(
    s3_address: str,
    local_path: str,
    cred: dict,
    *,
    retries: int = 3,
    sha256: str | None = None,
    overwrite: bool = True,
    resume: bool = True,
    progress: bool = True,
) -> str:
    """
    Download an S3 object to a local path: resumable, retried, atomic, verified.

    The one-file case of :func:`download_many`, built on the pattern of
    ``os_helper.download_file``: bytes land in ``<local_path>.part``, an
    interrupted transfer continues with a ranged ``GetObject`` (within this
    call or a later one). The object's ETag pins the version a resume
    continues. The finished file is renamed onto ``local_path`` in one step.

    Parameters
    ----------
    s3_address : str
        ``s3://bucket/key`` or a key in the default bucket. An address ending
        in ``/`` names a prefix: every object under it lands in the directory
        ``local_path`` through :func:`download_many`, keeping the key
        structure below the prefix (``sha256`` then does not apply).
    local_path : str
        Destination file (its folder is created), or directory for a prefix.
    cred : dict
        Credentials dict from :func:`credentials`.
    retries : int, optional
        Extra attempts after a network error (default 3), each resuming from
        the bytes already received, with full-jitter backoff.
    sha256 : str, optional
        Expected lowercase hex SHA-256; a mismatch raises :class:`ValueError`
        and discards the sidecar.
    overwrite : bool, optional
        Download even when ``local_path`` already holds a file of the object's
        size (default ``True``, unlike ``os_helper.download_file``). ``False``
        keeps that file, unless ``sha256`` asks for a verification.
    resume : bool, optional
        Continue a ``.part`` sidecar of the same object version (default
        ``True``). ``False`` starts from zero.
    progress : bool, optional
        Show a bar on an interactive terminal (default ``True``).

    Returns
    -------
    str
        ``local_path``.

    Raises
    ------
    FileNotFoundError
        If the object does not exist.
    ValueError
        On a SHA-256 mismatch.
    RuntimeError
        If the object changed during the download (the sidecar is dropped;
        the next call fetches the new version).
    """
    # A trailing slash names a prefix: fetch the whole folder.
    if s3_address.endswith("/"):
        return download_folder(
            s3_address,
            local_path,
            cred,
            retries=retries,
            overwrite=overwrite,
            resume=resume,
            progress=progress,
        )

    # Ordinary case: a batch of one, then a last check that the file landed.
    download_many(
        [(s3_address, local_path)],
        cred,
        retries=retries,
        overwrite=overwrite,
        resume=resume,
        progress=progress,
        sha256={s3_address: sha256} if sha256 else None,
    )
    osh.checkfile(local_path, msg=f"Download failed (file missing): {local_path}")
    return local_path
