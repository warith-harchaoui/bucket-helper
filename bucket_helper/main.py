"""
Bucket Helper

Utility functions to interact with **AWS S3 and any S3-compatible
object storage**: upload, download, list, exists, remove, plus a
``remote_tempfile`` context manager that gives you a unique key and
cleans up automatically.

Backed by :mod:`boto3`. SSL certificate verification is on by default
and never disabled silently — callers may opt out per-call via
``cred["s3_verify_ssl"] = false`` only if they really mean it (handy
for a self-signed MinIO behind a corporate VPN).

S3-compatible endpoints
-----------------------
Anything that speaks the AWS S3 API works transparently — just set
``cred["s3_endpoint_url"]`` to the endpoint:

- **AWS S3** : leave ``s3_endpoint_url`` empty or unset (boto3 picks
  ``s3.<region>.amazonaws.com`` automatically).
- **MinIO** : ``"http://minio.example.com:9000"`` or ``"https://minio.example.com"``.
- **DigitalOcean Spaces** : ``"https://nyc3.digitaloceanspaces.com"``.
- **Cloudflare R2** : ``"https://<account_id>.r2.cloudflarestorage.com"``.
- **Backblaze B2** (S3 API) : ``"https://s3.us-west-001.backblazeb2.com"``.
- **Wasabi** : ``"https://s3.us-east-1.wasabisys.com"``.
- **Scaleway** (Paris, Amsterdam, Warsaw) : ``"https://s3.fr-par.scw.cloud"``,
  ``"https://s3.nl-ams.scw.cloud"``, ``"https://s3.pl-waw.scw.cloud"`` — or
  :func:`scaleway_endpoint`.

Usage Example
-------------
>>> import bucket_helper as bh
>>> cred = bh.credentials("path/to/settings.yaml")
>>> # Upload a local file at an explicit key.
>>> uri = bh.upload("local.bin", cred, "folder/local.bin")
>>> # Probe it, download it, list around it, then delete it.
>>> assert bh.exists(uri, cred)
>>> bh.download(uri, "back.bin", cred)
>>> [k for k in bh.list_prefix("folder/", cred)]  # noqa: E501
>>> bh.delete(uri, cred)

Author
------
Warith Harchaoui, Ph.D. — https://linkedin.com/in/warith-harchaoui/
"""

from __future__ import annotations

import atexit
import contextlib
import hashlib
import logging
import os
import secrets
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from urllib.parse import urlparse

import boto3
import botocore.exceptions
import os_helper as osh

logger = logging.getLogger(__name__)

# Diagnostics go through os-helper's logging surface (``osh.info`` /
# ``osh.warning`` / ``osh.error``) rather than stdlib ``logging`` or bare
# ``print(...)``. This is the suite-wide convention: verbosity is controlled
# from one place across every AI-Helpers package, so callers tune it once.

# ---------------------------------------------------------------------------
# Credentials loader
# ---------------------------------------------------------------------------


_REQUIRED_KEYS = ["s3_access_key", "s3_secret_key", "s3_bucket", "s3_https"]
_OPTIONAL_KEYS = (
    "s3_region",
    "s3_endpoint_url",
    "s3_prefix",
    "s3_use_path_style",
    "s3_verify_ssl",
    "s3_retry_mode",
)


def _required_from_file(config_path: str | None) -> dict | None:
    """Return the parsed config when a file under `config_path` holds every required key.

    Parameters
    ----------
    config_path : str | None
        Path to a JSON/YAML file or a directory containing one.

    Returns
    -------
    dict | None
        The whole parsed file (required and optional keys alike), or ``None``
        when no file there holds every required key, so the environment is
        the source to read.
    """
    if osh.emptystring(config_path):
        return None
    try:
        return osh.get_config(
            _REQUIRED_KEYS, "S3", config_path, env_files=[], allow_ambient_env=False
        )
    except RuntimeError:
        return None


def credentials(config_path: str | None = None) -> dict:
    """
    Retrieve S3 credentials from a configuration file, folder, or environment.

    Loads (in this precedence order) from JSON / YAML files, ``.env``, then
    environment variables — see :func:`os_helper.get_config`.

    Required keys
    -------------
    - ``s3_access_key`` : your access key ID
    - ``s3_secret_key`` : your secret access key
    - ``s3_bucket``     : default bucket name
    - ``s3_https``      : base public URL for built objects, e.g.
      ``"https://my-bucket.s3.eu-west-3.amazonaws.com"`` or
      ``"https://cdn.example.com"`` (used by ``remote_tempfile`` to build
      the public URL handed back to the caller)

    Optional keys
    -------------
    - ``s3_region``       : AWS region (defaults to ``"us-east-1"`` if absent,
      mostly irrelevant for path-style MinIO etc.)
    - ``s3_endpoint_url`` : custom endpoint for S3-compatible storage
      (MinIO, R2, B2, Spaces, Wasabi). Empty / missing → AWS S3.
    - ``s3_prefix``       : default key prefix (path-like, e.g. ``"uploads"``)
    - ``s3_use_path_style`` : ``"true"`` to force path-style addressing
      (typical for MinIO with custom domains). Default ``"false"`` (uses
      virtual-hosted style).
    - ``s3_verify_ssl``   : ``"false"`` to disable TLS verification (use
      sparingly — e.g. dev MinIO with self-signed cert).
    - ``s3_retry_mode``   : botocore retry mode, ``"standard"`` (default:
      exponential backoff with full jitter and a retry quota) or
      ``"adaptive"`` (also slows the send rate after throttling; AWS calls it
      experimental).

    Optional keys come only from the source that supplied the required ones.
    A file that holds every required key gets nothing from ``.env`` or the
    environment; an ``S3_ENDPOINT_URL`` exported beside it is ignored, with
    one warning that names the variable.

    Parameters
    ----------
    config_path : str, optional
        A YAML / JSON file or a folder holding one. ``None`` reads ``.env``
        and the environment only.

    Returns
    -------
    dict
        Credentials dict, keys in lower case.

    Raises
    ------
    RuntimeError
        When no source holds every required key (raised by ``os_helper.get_config``).
    """
    # Optional keys come only from the source that supplied the required ones.
    # A file written for AWS next to an ``S3_ENDPOINT_URL`` left in the shell
    # for a MinIO would otherwise sign requests to that MinIO with the AWS
    # keys. The first call reads the file alone (no ``.env``, no process
    # environment), which tells a file source from an environment source
    # without guessing from the shape of the result.
    cred = _required_from_file(config_path)
    if cred is not None:
        ignored = [
            name
            for opt in _OPTIONAL_KEYS
            if opt not in cred
            for name in (opt.upper(), opt)
            if name in os.environ
        ]
        if ignored:
            # Names only, never values: this line reaches logs and MCP hosts.
            logger.warning(
                "S3 credentials come from %s; ignoring environment variable(s) %s, "
                "which belong to another source. Put the key in that file to use it.",
                config_path,
                ", ".join(ignored),
            )
        return cred

    # ``osh.get_config`` tries the file again, then ``.env`` / the environment,
    # and raises when no source holds every required key. It has merged any
    # ``.env`` into ``os.environ`` by the time it returns, so the optional keys
    # below read the same environment as the required ones.
    cred = osh.get_config(_REQUIRED_KEYS, "S3", config_path)
    for opt in _OPTIONAL_KEYS:
        if opt in cred:
            continue
        env_val = os.environ.get(opt.upper()) or os.environ.get(opt)
        if env_val is not None:
            cred[opt] = env_val
    return cred


# ---------------------------------------------------------------------------
# Client factory
# ---------------------------------------------------------------------------


def _truthy(value: object) -> bool:
    """Lenient bool parser for string-valued config flags.

    Parameters
    ----------
    value : object
        A bool, ``None`` or a string such as ``"true"``, ``"0"``, ``"Yes"``.

    Returns
    -------
    bool
        ``True`` for ``True`` or ``"1"``, ``"true"``, ``"yes"``, ``"on"`` in
        any case; ``False`` otherwise.

    Examples
    --------
    >>> _truthy(" Yes "), _truthy("0"), _truthy(None)
    (True, False, False)
    """
    if isinstance(value, bool):
        return value
    if value is None:
        return False
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


# ---------------------------------------------------------------------------
# Pacing — one client reused, jittered gaps, SDK retries with full jitter.
# ---------------------------------------------------------------------------
#
# Why this exists. Every call used to build a fresh client, so a loop of small
# calls (an existence check per key, a delete per key) opened a new TLS
# connection each time and fired requests back to back. Object stores throttle
# that (S3 answers 503 SlowDown; S3-compatible hosts publish lower limits or
# none), and a client that hammers a host until it is throttled is at fault,
# not the host. Applied here once so no caller has to remember it:
#
# 1. One client per credential set, reused for the life of the process: its
#    urllib3 pool keeps connections alive instead of a handshake per call, and
#    its retry quota is shared instead of reset on every call.
# 2. A random pause before every HTTP request, measured from the previous
#    one, paginator pages and multipart parts included (a ``before-send``
#    hook sees them all). Random, never fixed: fixed intervals line up across
#    processes (AWS Architecture Blog, "Exponential Backoff and Jitter").
# 3. Throttling and transient errors are retried by botocore's documented
#    "standard" mode: exponential backoff with full jitter plus a retry quota
#    that stops retry storms. ``s3_retry_mode: adaptive`` adds client-side
#    rate limiting that slows down after throttling; AWS calls that mode
#    experimental, so it is opt-in.
#
# Tunable without code: BUCKET_HELPER_PACE as "min,max" seconds ("0,0"
# disables, e.g. for a bulk job against your own MinIO).


def _env_range(name: str, default: tuple[float, float]) -> tuple[float, float]:
    """Read a ``"min,max"`` seconds range from the environment.

    Parameters
    ----------
    name : str
        Environment variable, such as ``BUCKET_HELPER_PACE``.
    default : tuple of (float, float)
        Range used when the variable is unset or malformed.

    Returns
    -------
    tuple of (float, float)
        ``(low, high)``, both non-negative, ``low <= high`` whatever order
        the variable gave.
    """
    # Unset or blank: the default, silently.
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        low, high = (float(x) for x in raw.split(","))
    except ValueError:
        logger.warning(f"{name}={raw!r} is not 'min,max' seconds; using {default}")
        return default
    # Accept "1.5,0.3" as well as "0.3,1.5" and clamp negatives to zero.
    return (max(0.0, min(low, high)), max(0.0, low, high))


_PACE = _env_range("BUCKET_HELPER_PACE", (0.3, 1.5))
_RETRY_MODES = {"standard", "adaptive", "legacy"}
_pace_lock = threading.Lock()
_last_request: dict[str, float] = {}
_clients: dict[tuple, boto3.client] = {}
_clients_lock = threading.Lock()
_rng = secrets.SystemRandom()


def _wait_turn(host: str) -> None:
    """Sleep until a random gap has passed since the last request to ``host``.

    Parameters
    ----------
    host : str
        ``netloc`` of the request's URL; each host has its own clock.
    """
    low, high = _PACE
    # The lock serialises threads: two of them never both see an old
    # timestamp and fire together.
    with _pace_lock:
        last = _last_request.get(host)
        if last is not None and high > 0:
            remaining = last + _rng.uniform(low, high) - time.monotonic()
            if remaining > 0:
                time.sleep(remaining)
        _last_request[host] = time.monotonic()


def _pace_hook(request, **_kwargs) -> None:
    """botocore ``before-send`` handler: pace every HTTP request per host.

    Parameters
    ----------
    request : botocore.awsrequest.AWSPreparedRequest
        The request about to leave; only its URL is read.
    **_kwargs
        Event arguments botocore passes along, unused.
    """
    _wait_turn(urlparse(request.url).netloc)


def _client_key(cred: dict) -> tuple:
    """Everything that changes how a client talks to the store (never the secret itself).

    Parameters
    ----------
    cred : dict
        Credentials dict.

    Returns
    -------
    tuple
        Hashable cache key; the secret appears only as its SHA-256, so the
        key is safe to keep in memory dumps and logs.
    """
    # Hash the secret: a rotated secret still gets a fresh client.
    secret_digest = hashlib.sha256(str(cred["s3_secret_key"]).encode("utf-8")).hexdigest()
    return (
        str(cred["s3_access_key"]),
        secret_digest,
        cred.get("s3_endpoint_url") or "",
        cred.get("s3_region") or "us-east-1",
        _truthy(cred.get("s3_use_path_style")),
        "s3_verify_ssl" not in cred or _truthy(cred.get("s3_verify_ssl")),
        str(cred.get("s3_retry_mode") or "standard"),
    )


def _close_clients() -> None:
    """Close every cached client's connection pool (at exit, or between tests)."""
    with _clients_lock:
        for client in _clients.values():
            # Some boto3 versions raise on ``close()`` (a known quirk); a
            # failed tidy-up must never mask anything.
            with contextlib.suppress(Exception):  # pragma: no cover — boto3 quirk
                client.close()
        _clients.clear()


atexit.register(_close_clients)


def _build_client(cred: dict) -> boto3.client:
    """Build one boto3 S3 client honoring ``cred``, with the pacing hook attached.

    Parameters
    ----------
    cred : dict
        Credentials dict from :func:`credentials`.

    Returns
    -------
    boto3.client
        A new S3 client; :func:`get_client_s3` caches it.
    """
    # No endpoint means AWS S3; an endpoint means MinIO, R2, B2...
    endpoint_url = cred.get("s3_endpoint_url")
    if osh.emptystring(endpoint_url):
        endpoint_url = None

    region = cred.get("s3_region") or "us-east-1"

    # Path style (``host/bucket/key``) for MinIO behind a custom domain;
    # "auto" lets botocore choose virtual-hosted style elsewhere.
    use_path_style = _truthy(cred.get("s3_use_path_style"))
    addressing_style = "path" if use_path_style else "auto"

    # TLS verification stays on unless the key is present and false.
    verify_ssl = True
    if "s3_verify_ssl" in cred and not _truthy(cred.get("s3_verify_ssl")):
        verify_ssl = False

    retry_mode = str(cred.get("s3_retry_mode") or "standard").strip().lower()
    if retry_mode not in _RETRY_MODES:
        logger.warning(f"s3_retry_mode={retry_mode!r} unknown; using 'standard'")
        retry_mode = "standard"

    # SigV4 everywhere; botocore retries each request itself, up to 5 attempts.
    config = boto3.session.Config(
        signature_version="s3v4",
        s3={"addressing_style": addressing_style},
        retries={"max_attempts": 5, "mode": retry_mode},
    )

    client = boto3.client(
        "s3",
        aws_access_key_id=cred["s3_access_key"],
        aws_secret_access_key=cred["s3_secret_key"],
        region_name=region,
        endpoint_url=endpoint_url,
        verify=verify_ssl,
        config=config,
    )
    # Every HTTP request of this client, pages and parts included, waits its turn.
    client.meta.events.register("before-send.s3", _pace_hook)
    return client


@contextmanager
def get_client_s3(cred: dict) -> Iterator[boto3.client]:
    """
    Yield the boto3 S3 client for ``cred``, built once and then reused.

    The client is configured per AWS S3 (no ``endpoint_url``) or per the
    S3-compatible endpoint when ``cred["s3_endpoint_url"]`` is set. It is
    cached per credential set for the life of the process (boto3 clients are
    thread-safe), so its connection pool and retry quota carry over from one
    call to the next. Every request it sends is paced (see above).

    Parameters
    ----------
    cred : dict
        Credentials dict from :func:`credentials`.

    Yields
    ------
    boto3.client
        Ready-to-use S3 client. Do not close it: it is shared.
    """
    key = _client_key(cred)
    # Build under the lock so two threads never create two clients.
    with _clients_lock:
        client = _clients.get(key)
        if client is None:
            client = _clients[key] = _build_client(cred)
    yield client


# ---------------------------------------------------------------------------
# Key helpers
# ---------------------------------------------------------------------------


def _split_s3_address(s3_address: str, default_bucket: str) -> tuple[str, str]:
    """Normalise ``s3_address`` into ``(bucket, key)``.

    Accepted forms:
    - ``"s3://bucket/path/to/object"`` → ``("bucket", "path/to/object")``
    - ``"path/to/object"`` (no scheme) → ``(default_bucket, "path/to/object")``

    Parameters
    ----------
    s3_address : str
        ``s3://bucket/key`` or a bare key.
    default_bucket : str
        Bucket of a bare key.

    Returns
    -------
    tuple of (str, str)
        ``(bucket, key)``, the key without a leading ``/``.

    Raises
    ------
    ValueError
        For an ``s3://`` URI with no bucket or no key.

    Examples
    --------
    >>> _split_s3_address("s3://media/a/b.mp4", "x")
    ('media', 'a/b.mp4')
    >>> _split_s3_address("/a/b.mp4", "x")
    ('x', 'a/b.mp4')
    """
    if s3_address.startswith("s3://"):
        parsed = urlparse(s3_address)
        bucket = parsed.netloc
        key = parsed.path.lstrip("/")
        if not bucket or not key:
            raise ValueError(f"Malformed s3:// URI: {s3_address!r}")
        return bucket, key
    return default_bucket, s3_address.lstrip("/")


def _build_public_url(cred: dict, key: str) -> str:
    """Compose ``cred["s3_https"] + "/" + key`` cleanly.

    Parameters
    ----------
    cred : dict
        Credentials dict; ``s3_https`` is the public base URL.
    key : str
        Object key.

    Returns
    -------
    str
        The public URL, with exactly one ``/`` between base and key.

    Examples
    --------
    >>> _build_public_url({"s3_https": "https://cdn.example.com/"}, "/a/b.png")
    'https://cdn.example.com/a/b.png'
    """
    base = cred["s3_https"].rstrip("/")
    return f"{base}/{key.lstrip('/')}"


def strip_s3_path(s3_address: str, cred: dict) -> str:
    """Return the key part of ``s3_address`` (compat with sftp-helper's ``strip_sftp_path``).

    Parameters
    ----------
    s3_address : str
        ``s3://bucket/key`` or a bare key.
    cred : dict
        Credentials dict; its ``s3_bucket`` is the default bucket.

    Returns
    -------
    str
        The key alone.

    Examples
    --------
    >>> strip_s3_path("s3://media/a/b.mp4", {"s3_bucket": "x"})
    'a/b.mp4'
    """
    _, key = _split_s3_address(s3_address, cred["s3_bucket"])
    return key


# ---------------------------------------------------------------------------
# Core CRUD
# ---------------------------------------------------------------------------


def exists(s3_address: str, cred: dict) -> bool:
    """Return True if the object at ``s3_address`` exists, False otherwise.

    Parameters
    ----------
    s3_address : str
        ``s3://bucket/key`` or a key in the default bucket.
    cred : dict
        Credentials dict from :func:`credentials`.

    Returns
    -------
    bool
        ``True`` when a ``HeadObject`` succeeds, ``False`` on a 404.

    Raises
    ------
    botocore.exceptions.ClientError
        On any other refusal (403, bad credentials): "unknown" is not "absent".
    """
    bucket, key = _split_s3_address(s3_address, cred["s3_bucket"])
    with get_client_s3(cred) as s3:
        try:
            s3.head_object(Bucket=bucket, Key=key)
            return True
        except botocore.exceptions.ClientError as err:
            # Only a "not found" code proves absence; anything else is raised.
            code = err.response.get("Error", {}).get("Code", "")
            if code in {"404", "NoSuchKey", "NotFound"}:
                return False
            raise


#: Scaleway Object Storage regions and their S3 endpoints.
SCALEWAY_REGIONS: tuple[str, ...] = ("fr-par", "nl-ams", "pl-waw")


def scaleway_endpoint(region: str = "fr-par") -> str:
    """The S3 endpoint of a Scaleway Object Storage region.

    Parameters
    ----------
    region : str, optional
        ``"fr-par"`` (Paris, default), ``"nl-ams"`` (Amsterdam) or ``"pl-waw"``
        (Warsaw).

    Returns
    -------
    str
        The endpoint URL, to put in ``cred["s3_endpoint_url"]`` with
        ``cred["s3_region"]`` set to the same region.

    Raises
    ------
    ValueError
        For a region Scaleway does not offer.

    Examples
    --------
    >>> scaleway_endpoint()
    'https://s3.fr-par.scw.cloud'
    >>> scaleway_endpoint("nl-ams")
    'https://s3.nl-ams.scw.cloud'
    """
    if region not in SCALEWAY_REGIONS:
        raise ValueError(
            f"Scaleway region {region!r} unknown; use one of {', '.join(SCALEWAY_REGIONS)}"
        )
    return f"https://s3.{region}.scw.cloud"


def delete(s3_address: str, cred: dict) -> bool:
    """
    Delete an S3 object; S3's delete is idempotent, so a missing key succeeds too.

    Parameters
    ----------
    s3_address : str
        ``s3://bucket/key`` or a key in the default bucket.
    cred : dict
        Credentials dict from :func:`credentials`.

    Returns
    -------
    bool
        ``True``: the object is gone after the call, including when it never existed.

    Raises
    ------
    RuntimeError
        When S3 refuses the delete, with the original error chained.
    """
    bucket, key = _split_s3_address(s3_address, cred["s3_bucket"])
    with get_client_s3(cred) as s3:
        try:
            s3.delete_object(Bucket=bucket, Key=key)
        except botocore.exceptions.ClientError as err:
            raise RuntimeError(f"Failed to delete S3 object s3://{bucket}/{key}: {err}") from err
    logger.info("S3 delete OK: s3://%s/%s", bucket, key)
    return True


def list_prefix(prefix: str, cred: dict, *, max_keys: int = 1000) -> list[str]:
    """
    List the object keys under ``prefix`` in the default bucket.

    Returns at most ``max_keys`` keys, ordered by S3's lexicographic
    response (no client-side sort). For very large prefixes, paginate
    via boto3 directly with ``get_client_s3``.

    Parameters
    ----------
    prefix : str
        Key prefix in the default bucket; a leading ``/`` is ignored.
    cred : dict
        Credentials dict from :func:`credentials`.
    max_keys : int, optional
        Most keys returned (default 1000).

    Returns
    -------
    list of str
        The keys, in S3's order.
    """
    bucket = cred["s3_bucket"]
    keys: list[str] = []
    with get_client_s3(cred) as s3:
        # MaxItems stops the paginator itself; the check below also stops
        # mid-page, so no extra page is ever requested.
        paginator = s3.get_paginator("list_objects_v2")
        for page in paginator.paginate(
            Bucket=bucket,
            Prefix=prefix.lstrip("/"),
            PaginationConfig={"MaxItems": max_keys},
        ):
            for obj in page.get("Contents") or []:
                keys.append(obj["Key"])
                if len(keys) >= max_keys:
                    return keys
    return keys


def list_prefix_page(prefix: str, cred: dict, *, max_keys: int = 1000) -> tuple[list[str], bool]:
    """List keys under ``prefix``, and say whether more were left behind.

    :func:`list_prefix` returns at most ``max_keys`` keys and cannot tell the
    caller whether that was all of them. For a human reading a terminal that is
    a mild annoyance; for a program it is a correctness problem, because a
    response of 1000 keys looks identical whether the prefix holds exactly 1000
    objects or fifty thousand.

    This asks S3 for one key more than it will return. If that extra key
    arrives, there is more behind it. The cost is a single additional key, and
    it turns an ambiguous answer into a definite one.

    Parameters
    ----------
    prefix : str
        Key prefix to list under, in the credentials' default bucket.
    cred : dict
        Credentials, as accepted by :func:`get_client_s3`.
    max_keys : int, default 1000
        Maximum number of keys to return.

    Returns
    -------
    tuple[list[str], bool]
        The keys (at most ``max_keys`` of them), and ``True`` when S3 held
        more than that under the prefix.

    Examples
    --------
    >>> keys, truncated = list_prefix_page("logs/", cred, max_keys=10)  # doctest: +SKIP
    >>> if truncated:  # doctest: +SKIP
    ...     print("there are more than 10 objects under logs/")
    """
    # One extra key is the whole trick: present ⇒ truncated.
    probed = list_prefix(prefix, cred, max_keys=max_keys + 1)
    if len(probed) > max_keys:
        return probed[:max_keys], True
    return probed, False


def make_bucket(bucket: str, cred: dict) -> None:
    """Create a bucket if it doesn't exist.

    Honors ``cred["s3_region"]`` for the LocationConstraint. No-op when
    the bucket already exists.

    Parameters
    ----------
    bucket : str
        Bucket name.
    cred : dict
        Credentials dict from :func:`credentials`.

    Raises
    ------
    botocore.exceptions.ClientError
        On a refusal other than "bucket already exists".
    """
    region = cred.get("s3_region") or "us-east-1"
    with get_client_s3(cred) as s3:
        try:
            if region == "us-east-1":
                # us-east-1 must NOT have a LocationConstraint — AWS quirk.
                s3.create_bucket(Bucket=bucket)
            else:
                s3.create_bucket(
                    Bucket=bucket,
                    CreateBucketConfiguration={"LocationConstraint": region},
                )
            logger.info("S3 bucket created: %s (region=%s)", bucket, region)
        except botocore.exceptions.ClientError as err:
            # MinIO answers BucketAlreadyExists where AWS says
            # BucketAlreadyOwnedByYou: both mean nothing is left to do.
            code = err.response.get("Error", {}).get("Code", "")
            if code in {"BucketAlreadyOwnedByYou", "BucketAlreadyExists"}:
                logger.info("S3 bucket already exists: %s", bucket)
                return
            raise


# ---------------------------------------------------------------------------
# remote_tempfile — unique key, auto-cleanup
# ---------------------------------------------------------------------------


@contextmanager
def remote_tempfile(
    cred: dict,
    *,
    ext: str = "",
    prefix: str = "",
) -> Iterator[tuple[str, str]]:
    """
    Yield ``(s3_address, public_url)`` for a unique key, deleted on exit.

    Useful for stage-and-share flows: upload a generated file, hand the
    public URL to whoever needs it (a downstream worker, a webhook
    target, a test fixture), and let the context manager clean up the
    remote artifact at the end of the block — even on exception.

    Parameters
    ----------
    cred : dict
        Credentials dict from :func:`credentials`. The object goes under
        ``cred["s3_bucket"]``; the public URL is built from
        ``cred["s3_https"]``.
    ext : str, optional
        Extension to append to the random name (with or without leading
        ``.``). Default empty.
    prefix : str, optional
        Extra path segment under the bucket / default prefix. Default empty.

    Yields
    ------
    (s3_address, public_url) : tuple of str
        ``s3_address`` is ``"s3://bucket/key"``; ``public_url`` is the
        ``https://...`` URL built from ``cred["s3_https"]``.

    Example
    -------
    >>> import bucket_helper as bh
    >>> cred = bh.credentials("path/to/settings.yaml")
    >>> with bh.remote_tempfile(cred, ext="json") as (addr, url):
    ...     bh.upload("payload.json", cred, addr, content_type="application/json")
    ...     # publish `url` somewhere, e.g. trigger a webhook
    >>> # the object is gone after the block — even if the body raised.
    """
    name = secrets.token_hex(16)
    if not osh.emptystring(ext):
        name = f"{name}.{ext.lstrip('.')}"

    base_prefix = cred.get("s3_prefix")
    base_prefix = "" if osh.emptystring(base_prefix) else base_prefix.strip("/")
    if not osh.emptystring(prefix):
        clean = prefix.strip("/")
        base_prefix = f"{base_prefix}/{clean}" if base_prefix else clean

    key = f"{base_prefix}/{name}" if base_prefix else name
    bucket = cred["s3_bucket"]
    s3_address = f"s3://{bucket}/{key}"
    public_url = _build_public_url(cred, key)

    try:
        yield s3_address, public_url
    finally:
        # Best-effort cleanup; never re-raise so the caller's original
        # exception (if any) wins.
        try:
            delete(s3_address, cred)
        except Exception as err:  # pragma: no cover
            logger.warning("S3 remote_tempfile cleanup failed for %s: %s", s3_address, err)


# upload() and download() live with upload_many() / download_many(), of which
# they are the one-file case; imported last because that module imports this one.
from .transfers import download, upload  # noqa: E402, F401 (re-exported)
