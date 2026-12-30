"""Shared test setup: no real pauses, and no client reused across tests.

``get_client_s3`` caches one client per credential set and paces every
request (see bucket_helper.main). Tests must not pay seconds per request, and
a client built under one test's moto mock must never serve the next test.
"""

import pytest

import bucket_helper as bh

from bucket_helper import main as bh_main
from bucket_helper.transfer_plan import METER


@pytest.fixture(autouse=True)
def _fresh_clients_no_pacing(monkeypatch):
    monkeypatch.setattr(bh_main, "_PACE", (0.0, 0.0))
    bh_main._close_clients()
    bh_main._last_request.clear()
    # The throughput meter is process-wide: without a reset, one test's
    # transfer would size the next test's parts.
    METER.reset()
    yield
    bh_main._close_clients()


@pytest.fixture
def s3_cred(monkeypatch):
    """Credentials for an empty moto bucket, alive for the whole test."""
    from moto import mock_aws

    from tests.test_bucket_helper import CRED_KEYS

    monkeypatch.setenv("AWS_ACCESS_KEY_ID", CRED_KEYS["s3_access_key"])
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", CRED_KEYS["s3_secret_key"])
    monkeypatch.setenv("AWS_DEFAULT_REGION", CRED_KEYS["s3_region"])
    with mock_aws():
        bh.make_bucket(CRED_KEYS["s3_bucket"], CRED_KEYS)
        yield dict(CRED_KEYS)
