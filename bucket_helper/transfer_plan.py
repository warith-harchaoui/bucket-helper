"""How big each part of an upload is: chosen from the object's size and the measured throughput.

The S3 API sends a large object in parts, one request each (a multipart
upload, see :mod:`bucket_helper.resumable`). Every request pays the pacing gap
of :mod:`bucket_helper.main` (0.3 to 1.5 s by default), so the part size
settles how much of an upload is spent waiting:

- the object's size sets a minimum. AWS S3 and MinIO both limit an upload
  to 10,000 parts of at least 5 MiB ("Part size: 5 MiB to 5 GiB", "Maximum
  number of parts per upload: 10,000", AWS S3 quotas page; MinIO's thresholds
  page gives the same 5 MiB and 10,000 parts). A 1 TiB object therefore
  needs parts of at least 105 MiB;
- the measured throughput sets the target: a part lasts about
  :data:`TARGET_PART_SECONDS`, which keeps the pacing gap under a tenth of it;
- a retry sets an upper bound: a part never exceeds a quarter of the object,
  so a dropped connection resends a quarter at most, and never
  :data:`MEMORY_PART`, since the part being sent sits in memory.

A download needs no parts: one ranged ``GetObject`` streams the whole object
and resumes from any byte, so only its throughput is measured here.

:data:`METER` measures the throughput: every completed request of at least
:data:`MIN_SAMPLE_BYTES` feeds an exponential moving average per endpoint and
per direction.
"""

from __future__ import annotations

import math
import threading
from typing import Any

MIB = 1 << 20

#: Smallest part S3 and MinIO accept (the last part of an upload has no minimum).
MIN_PART = 5 * MIB
#: Largest part AWS S3 accepts; MinIO accepts up to 5 TiB, AWS sets the bound.
MAX_PART = 5 * 1024 * MIB
#: Most parts one multipart upload holds, on AWS S3 and on MinIO alike.
MAX_PARTS = 10_000
#: Part size before the first measurement (boto3's own default). A file up to
#: this size goes in one ``PutObject``: smaller parts would only add requests.
DEFAULT_PART = 8 * MIB
#: Largest part a measured throughput leads to. The part being sent sits in
#: memory; only the 10,000-part limit pushes a part above this size.
MEMORY_PART = 256 * MIB
#: Duration of one part at the measured throughput. The mean pacing
#: gap is 0.9 s, so a 10 s part spends about 8 % of its time waiting.
TARGET_PART_SECONDS = 10.0
#: A measured throughput never makes a part larger than a quarter of the
#: object: a request that fails is sent again whole, so with four parts or
#: more a dropped connection resends one part, not the object.
MIN_PARTS_WHEN_MEASURED = 4

#: Transfers smaller than this measure latency, not throughput: ignored.
MIN_SAMPLE_BYTES = 8 * MIB
#: Weight of the newest sample in the moving average.
_EWMA_WEIGHT = 0.3


class ThroughputMeter:
    """Bytes per second per endpoint, as a moving average of completed transfers.

    One instance, :data:`METER`, lives for the process: a batch's first
    files size the parts of the next ones.

    Examples
    --------
    >>> meter = ThroughputMeter()
    >>> meter.record("e|r|up", 100 * MIB, 10.0)
    >>> meter.throughput("e|r|up") == 10 * MIB
    True
    """

    _lock: threading.Lock
    _rate: dict[str, float]

    def __init__(self) -> None:
        """Start with no measurement; transfers run in threads, hence the lock."""
        self._lock = threading.Lock()
        self._rate: dict[str, float] = {}

    def record(self, endpoint: str, nbytes: int, seconds: float) -> None:
        """Fold one completed transfer into the endpoint's average (small ones are ignored).

        Parameters
        ----------
        endpoint : str
            Meter key from :func:`endpoint_of`.
        nbytes : int
            Bytes moved by the transfer.
        seconds : float
            Wall time it took.
        """
        # Below 8 MiB the time is mostly round trips: such a sample would
        # drag the average down and shrink every later part.
        if nbytes < MIN_SAMPLE_BYTES or seconds <= 0:
            return
        rate = nbytes / seconds
        # Exponential moving average: the first sample is taken as is, each
        # later one moves the average 30 % of the way towards it.
        with self._lock:
            old = self._rate.get(endpoint)
            self._rate[endpoint] = rate if old is None else old + _EWMA_WEIGHT * (rate - old)

    def throughput(self, endpoint: str) -> float | None:
        """Measured bytes per second for ``endpoint``, ``None`` before the first sample.

        Parameters
        ----------
        endpoint : str
            Meter key from :func:`endpoint_of`.

        Returns
        -------
        float or None
            The moving average in bytes per second.
        """
        with self._lock:
            return self._rate.get(endpoint)

    def reset(self) -> None:
        """Forget every measurement (tests, or after a network change)."""
        with self._lock:
            self._rate.clear()


METER = ThroughputMeter()


def _round_up_mib(nbytes: float) -> int:
    """Round ``nbytes`` up to a whole number of MiB.

    Parameters
    ----------
    nbytes : float
        A size in bytes.

    Returns
    -------
    int
        The smallest multiple of :data:`MIB` at least ``nbytes``.

    Examples
    --------
    >>> _round_up_mib(1) == MIB, _round_up_mib(2 * MIB) == 2 * MIB
    (True, True)
    """
    return int(math.ceil(nbytes / MIB)) * MIB


def part_size(total_bytes: int, throughput: float | None) -> int:
    """Part size for an object of ``total_bytes`` at ``throughput`` bytes per second.

    Parameters
    ----------
    total_bytes : int
        Size of the object.
    throughput : float or None
        Measured bytes per second; ``None`` keeps boto3's 8 MiB.

    Returns
    -------
    int
        A whole number of MiB, between :data:`MIN_PART` and :data:`MAX_PART`,
        large enough that the object fits in :data:`MAX_PARTS` parts. A
        measured throughput sets about :data:`TARGET_PART_SECONDS` per part,
        at most :data:`MEMORY_PART` and at most a quarter of the object
        (:data:`MIN_PARTS_WHEN_MEASURED`).
    """
    # Floor set by the store: 10,000 parts at most, whatever the speed.
    smallest = _round_up_mib(max(total_bytes, 0) / MAX_PARTS)
    # With a measurement: about 10 s per part, capped by memory and by a
    # quarter of the object, so a retry resends one part, not most of it.
    if throughput:
        quarter = max(total_bytes, 0) / MIN_PARTS_WHEN_MEASURED
        wanted = _round_up_mib(min(throughput * TARGET_PART_SECONDS, MEMORY_PART, quarter))
    else:
        wanted = DEFAULT_PART
    # The hard bounds of S3 multipart (5 MiB to 5 GiB) win over both.
    return min(MAX_PART, max(MIN_PART, smallest, wanted))


def endpoint_of(s3: Any, direction: str) -> str:
    """The meter key of a live client: endpoint URL, region and direction.

    Uploads and downloads are measured apart: on an asymmetric line (a home
    connection downloads several times faster than it uploads), one average
    would size upload parts for the download speed.

    Parameters
    ----------
    s3 : botocore client
        A live S3 client; its endpoint URL and region are read.
    direction : str
        ``"up"`` or ``"down"``.

    Returns
    -------
    str
        ``"<endpoint_url>|<region>|<direction>"``.
    """
    return f"{s3.meta.endpoint_url}|{s3.meta.region_name}|{direction}"
