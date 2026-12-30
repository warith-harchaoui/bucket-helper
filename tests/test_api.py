"""
Smoke tests for the FastAPI HTTP surface.

Only exercises endpoints that do not require live S3 credentials
(``/health``, plus OpenAPI schema introspection to catch endpoint-name
drift). Heavier round-trip tests belong to the ``integration`` suite
where a real (or moto-mocked) S3 endpoint is wired end-to-end through
the API.

Usage Example
-------------
>>> #   pytest tests/test_api.py

Author
------
Warith Harchaoui, Ph.D. — https://linkedin.com/in/warith-harchaoui/
"""

from __future__ import annotations

import os

import pytest

# FastAPI is in the ``[api]`` optional extra — skip cleanly otherwise.
fastapi = pytest.importorskip("fastapi")
httpx = pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402


@pytest.fixture(scope="module")
def client():
    """Yield a TestClient bound to the bucket-helper FastAPI app."""
    from bucket_helper.api import app

    with TestClient(app) as c:
        yield c


def test_health_returns_ok(client):
    """``/health`` should return 200 + ``{"status": "ok"}``."""
    r = client.get("/health")
    assert r.status_code == 200
    assert r.json() == {"status": "ok"}


def test_openapi_lists_expected_endpoints(client):
    """The OpenAPI spec should list every expected route path."""
    r = client.get("/openapi.json")
    assert r.status_code == 200
    paths = r.json()["paths"]
    expected = {
        "/health",
        "/upload",
        "/download",
        "/delete",
        "/exists",
        "/list",
        "/make-bucket",
        "/tempfile",
        "/strip-path",
    }
    assert expected.issubset(set(paths.keys()))


def test_openapi_version_matches_package_metadata(client):
    """The OpenAPI ``info.version`` should track the installed package version.

    The app resolves its version from ``importlib.metadata`` rather than a
    hardcoded literal, so this guards against the old drift (the spec was once
    frozen at ``0.2.2`` while the package moved on).
    """
    from importlib.metadata import version

    r = client.get("/openapi.json")
    assert r.status_code == 200
    # In an editable/installed test env the package metadata is available; the
    # OpenAPI spec must echo exactly that string.
    assert r.json()["info"]["version"] == version("bucket-helper")


def test_docs_endpoint_is_served(client):
    """``/docs`` should serve the Swagger UI landing HTML."""
    r = client.get("/docs")
    assert r.status_code == 200
    assert "swagger" in r.text.lower() or "openapi" in r.text.lower()


def test_missing_cred_returns_400(client):
    """A mutation without any credentials should fail fast with a 400."""
    # We hit /exists with a bare key but no credentials at all — the
    # server has no BUCKET_HELPER_CONFIG default in the test env, so
    # this must be a 400 (missing credential), not a 500 (crash).
    r = client.post("/exists", data={"key": "some/key"})
    # Some FastAPI versions surface HTTPException as 400; the important
    # bit is that we do not 500 on a missing credential.
    assert r.status_code == 400
    assert "credential" in r.json().get("detail", "").lower()


_FAKE_CRED = {
    "s3_access_key": "AKIAFAKEFAKEFAKEFAKE",
    "s3_secret_key": "fakesecretfakesecretfakesecretfakesecret",
    "s3_bucket": "test-bucket",
    "s3_https": "https://test-bucket.s3.amazonaws.com",
    "s3_region": "us-east-1",
}


def test_malformed_s3_address_returns_400_not_500(client):
    """A malformed ``s3://`` URI (empty bucket) is a client-input error: 400.

    ``_split_s3_address`` raises ``ValueError`` for this — previously
    uncaught, it fell through to FastAPI's generic 500 handler.
    """
    r = client.post("/strip-path", data={"address": "s3:///no-bucket-here", **_FAKE_CRED})
    assert r.status_code == 400


def test_s3_client_error_returns_502_not_500(client):
    """An upstream S3 failure (e.g. a bucket that doesn't exist) maps to 502.

    ``exists()`` only swallows 404/NoSuchKey/NotFound; a missing *bucket*
    (``NoSuchBucket``) re-raises the real ``botocore.exceptions.ClientError``
    — previously uncaught here, it fell through to a generic 500.
    """
    moto = pytest.importorskip("moto")
    with moto.mock_aws():
        # No bucket is ever created under the mock, so this raises
        # NoSuchBucket -- a real ClientError, not the caught 404/NoSuchKey.
        r = client.post("/exists", data={"key": "some/key", **_FAKE_CRED})
    assert r.status_code == 502


def test_download_endpoint_cleans_up_temp_dir_on_failure(client):
    """A failed ``/download`` (key doesn't exist) must not leak its temp dir.

    ``download_endpoint`` creates a request-scoped temp dir *before* calling
    the library's ``download()``. Unlike ``upload_endpoint`` (wrapped in
    try/finally), the download call used to run unguarded: if ``download()``
    raised (missing key, S3 error, ...), the temp dir was never cleaned up —
    a client repeatedly requesting a bad key could exhaust server disk.
    """
    import glob
    import tempfile

    boto3 = pytest.importorskip("boto3")
    moto = pytest.importorskip("moto")
    with moto.mock_aws():
        boto3.client("s3", region_name="us-east-1").create_bucket(
            Bucket=_FAKE_CRED["s3_bucket"]
        )
        before = set(glob.glob(os.path.join(tempfile.gettempdir(), "bucket-helper-*")))
        r = client.post("/download", data={"key": "does/not/exist.txt", **_FAKE_CRED})
        after = set(glob.glob(os.path.join(tempfile.gettempdir(), "bucket-helper-*")))
    assert r.status_code == 404  # the key holds no object: the request's target is missing
    assert after == before, f"download_endpoint leaked a temp dir: {after - before}"


def test_list_response_declares_whether_it_was_truncated(client, monkeypatch):
    """A programmatic client cannot act on a capped list it cannot detect.

    `count` is the length of the response, which reads naturally as "the number
    of objects under this prefix" -- so 1000 keys looked the same whether the
    prefix held exactly 1000 objects or fifty thousand. The payload now carries
    `truncated` alongside it. Driven against moto, so this exercises the real
    boto3 pagination path rather than asserting on source text.
    """
    import io

    from moto import mock_aws

    import bucket_helper as bh
    from bucket_helper.main import get_client_s3

    cred = {
        "s3_access_key": "AKIAFAKEFAKEFAKEFAKE",
        "s3_secret_key": "fakesecretfakesecretfakesecretfakesecret",
        "s3_bucket": "trunc-bucket",
        "s3_https": "https://trunc-bucket.s3.amazonaws.com",
        "s3_region": "us-east-1",
    }
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", cred["s3_access_key"])
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", cred["s3_secret_key"])
    monkeypatch.setenv("AWS_DEFAULT_REGION", cred["s3_region"])

    with mock_aws():
        bh.make_bucket(cred["s3_bucket"], cred)
        with get_client_s3(cred) as s3:
            for i in range(7):
                s3.upload_fileobj(io.BytesIO(b"x"), cred["s3_bucket"], f"p/{i}")

        # Cap below the object count: truncated must be True.
        r = client.post("/list", data={**cred, "prefix": "p/", "max_keys": 3})
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["count"] == 3
        assert body["truncated"] is True

        # Cap above it: the same shape, truncated False.
        r = client.post("/list", data={**cred, "prefix": "p/", "max_keys": 50})
        body = r.json()
        assert body["count"] == 7
        assert body["truncated"] is False


def test_list_with_empty_or_absent_prefix_lists_the_whole_bucket(client, monkeypatch):
    """``bucket-helper list --prefix ""`` lists the whole bucket; the HTTP
    route must too. ``prefix`` was ``Form(...)``: an empty string or no field
    at all came back 422 instead of the bucket's keys."""
    import io

    from moto import mock_aws

    import bucket_helper as bh
    from bucket_helper.main import get_client_s3

    cred = {
        "s3_access_key": "AKIAFAKEFAKEFAKEFAKE",
        "s3_secret_key": "fakesecretfakesecretfakesecretfakesecret",
        "s3_bucket": "whole-bucket",
        "s3_https": "https://whole-bucket.s3.amazonaws.com",
        "s3_region": "us-east-1",
    }
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", cred["s3_access_key"])
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", cred["s3_secret_key"])
    monkeypatch.setenv("AWS_DEFAULT_REGION", cred["s3_region"])

    with mock_aws():
        bh.make_bucket(cred["s3_bucket"], cred)
        with get_client_s3(cred) as s3:
            for key in ("a/1", "b/2", "top"):
                s3.upload_fileobj(io.BytesIO(b"x"), cred["s3_bucket"], key)

        for data in ({**cred, "prefix": ""}, cred):
            r = client.post("/list", data=data)
            assert r.status_code == 200, r.text
            assert sorted(r.json()["keys"]) == ["a/1", "b/2", "top"]


def test_download_refuses_a_prefix(client):
    """One object per request: a trailing "/" would walk a whole prefix into
    the server's temp directory."""
    response = client.post("/download", data={"key": "logs/", **_FAKE_CRED})
    assert response.status_code == 400
    assert "prefix" in response.json()["detail"]
