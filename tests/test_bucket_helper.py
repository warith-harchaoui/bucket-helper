"""
Unit tests for ``bucket_helper`` using ``moto`` to mock S3 in-process.

No real AWS / MinIO endpoint needed; runs by default. Real-endpoint
integration tests would go in a separate ``test_s3_helper_integration.py``
behind the ``integration`` marker.
"""

import json
import re

import pytest
import yaml

import bucket_helper as bh

# moto is in dev extras; if absent, skip the whole module gracefully.
moto = pytest.importorskip("moto")
from moto import mock_aws  # noqa: E402

CRED_KEYS = {
    "s3_access_key": "AKIAFAKEFAKEFAKEFAKE",
    "s3_secret_key": "fakesecretfakesecretfakesecretfakesecret",
    "s3_bucket": "test-bucket",
    "s3_https": "https://test-bucket.s3.amazonaws.com",
    "s3_region": "us-east-1",
}


# ---------------------------------------------------------------------------
# credentials() — config loader
# ---------------------------------------------------------------------------


def test_credentials_from_json(tmp_path):
    cfg = tmp_path / "s3_config.json"
    cfg.write_text(json.dumps(CRED_KEYS))
    cred = bh.credentials(str(cfg))
    for k, v in CRED_KEYS.items():
        assert cred[k] == v


def test_credentials_from_yaml(tmp_path):
    cfg = tmp_path / "s3_config.yaml"
    cfg.write_text(yaml.safe_dump(CRED_KEYS))
    cred = bh.credentials(str(cfg))
    for k, v in CRED_KEYS.items():
        assert cred[k] == v


def test_credentials_from_env(monkeypatch, tmp_path):
    for k, v in CRED_KEYS.items():
        monkeypatch.setenv(k.upper(), v)
    cred = bh.credentials(str(tmp_path))
    for k, v in CRED_KEYS.items():
        assert cred[k] == v


def test_credentials_missing_key_raises(tmp_path):
    incomplete = {k: v for k, v in CRED_KEYS.items() if k != "s3_https"}
    cfg = tmp_path / "s3_config.json"
    cfg.write_text(json.dumps(incomplete))
    with pytest.raises(RuntimeError):
        bh.credentials(str(cfg))


def test_a_file_without_endpoint_never_takes_the_shell_endpoint(monkeypatch, tmp_path, caplog):
    """A file written for AWS next to an ``S3_ENDPOINT_URL`` left in the shell
    for a MinIO: the AWS keys must never sign requests to the MinIO. Optional
    keys come only from the source that supplied the required ones; the
    ignored variable is named in one warning, its value never."""
    stray = "https://minio.stray.example:9000"
    monkeypatch.setenv("S3_ENDPOINT_URL", stray)
    monkeypatch.setenv("S3_VERIFY_SSL", "false")
    cfg = tmp_path / "s3_config.yaml"
    cfg.write_text(yaml.safe_dump(CRED_KEYS))
    with caplog.at_level("WARNING", logger="bucket_helper.main"):
        cred = bh.credentials(str(cfg))
    assert "s3_endpoint_url" not in cred
    assert "s3_verify_ssl" not in cred
    warnings = [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]
    assert len(warnings) == 1, warnings
    assert "S3_ENDPOINT_URL" in warnings[0] and "S3_VERIFY_SSL" in warnings[0]
    assert stray not in caplog.text

    # The environment still supplies optional keys when it supplied the
    # required ones too.
    for k, v in CRED_KEYS.items():
        monkeypatch.setenv(k.upper(), v)
    cred = bh.credentials(str(tmp_path / "absent"))
    assert cred["s3_endpoint_url"] == stray


# ---------------------------------------------------------------------------
# Mocked S3 fixture
# ---------------------------------------------------------------------------


@pytest.fixture
def s3_cred(monkeypatch):
    """Activate moto and yield a credentials dict pointing at the mock."""
    # moto needs SOMETHING for the env credentials; use ours.
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", CRED_KEYS["s3_access_key"])
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", CRED_KEYS["s3_secret_key"])
    monkeypatch.setenv("AWS_DEFAULT_REGION", CRED_KEYS["s3_region"])
    with mock_aws():
        bh.make_bucket(CRED_KEYS["s3_bucket"], CRED_KEYS)
        yield dict(CRED_KEYS)


# ---------------------------------------------------------------------------
# upload / exists / download / delete
# ---------------------------------------------------------------------------


def test_upload_download_roundtrip(s3_cred, tmp_path):
    src = tmp_path / "src.txt"
    src.write_text("hello s3")

    uri = bh.upload(str(src), s3_cred, "folder/src.txt")
    assert uri == "s3://test-bucket/folder/src.txt"
    assert bh.exists(uri, s3_cred) is True

    dst = tmp_path / "downloaded.txt"
    bh.download(uri, str(dst), s3_cred)
    assert dst.read_text() == "hello s3"


def test_upload_random_key_when_address_empty(s3_cred, tmp_path):
    src = tmp_path / "anon.bin"
    src.write_bytes(b"\x00\x01\x02")
    uri = bh.upload(str(src), s3_cred)
    assert uri.startswith("s3://test-bucket/")
    assert uri.endswith(".bin")
    assert bh.exists(uri, s3_cred) is True


def test_upload_random_key_is_128_bits_of_hex(s3_cred, tmp_path):
    # The minted name keeps the documented format: 32 lowercase hex
    # characters (128 bits) before the extension, fresh on every call.
    src = tmp_path / "anon.bin"
    src.write_bytes(b"\x00")
    names = {bh.upload(str(src), s3_cred).rsplit("/", 1)[1] for _ in range(3)}
    assert len(names) == 3
    for name in names:
        assert re.fullmatch(r"[0-9a-f]{32}\.bin", name), name


def test_upload_random_key_honors_s3_prefix(s3_cred, tmp_path):
    src = tmp_path / "p.txt"
    src.write_text("x")
    cred = {**s3_cred, "s3_prefix": "snapshots"}
    uri = bh.upload(str(src), cred)
    assert uri.startswith("s3://test-bucket/snapshots/")


def test_exists_returns_false_for_missing(s3_cred):
    assert bh.exists("missing/nope.txt", s3_cred) is False


def test_delete_is_idempotent(s3_cred, tmp_path):
    # delete on missing must not raise.
    assert bh.delete("does-not-exist.txt", s3_cred) is True

    # Upload, then delete twice — second delete still succeeds.
    src = tmp_path / "v.txt"
    src.write_text("v")
    uri = bh.upload(str(src), s3_cred, "v.txt")
    assert bh.exists(uri, s3_cred)
    assert bh.delete(uri, s3_cred) is True
    assert bh.exists(uri, s3_cred) is False
    assert bh.delete(uri, s3_cred) is True  # second call still True


# ---------------------------------------------------------------------------
# list_prefix
# ---------------------------------------------------------------------------


def test_list_prefix(s3_cred, tmp_path):
    src = tmp_path / "x.txt"
    src.write_text("x")
    for i in range(5):
        bh.upload(str(src), s3_cred, f"batch/{i:03}.txt")
    keys = bh.list_prefix("batch/", s3_cred)
    assert len(keys) == 5
    assert all(k.startswith("batch/") for k in keys)


def test_list_prefix_max_keys(s3_cred, tmp_path):
    src = tmp_path / "x.txt"
    src.write_text("x")
    for i in range(7):
        bh.upload(str(src), s3_cred, f"capped/{i}.txt")
    keys = bh.list_prefix("capped/", s3_cred, max_keys=3)
    assert len(keys) == 3


# ---------------------------------------------------------------------------
# remote_tempfile
# ---------------------------------------------------------------------------


def test_remote_tempfile_cleans_on_exit(s3_cred, tmp_path):
    src = tmp_path / "tmp.json"
    src.write_text('{"a": 1}')

    with bh.remote_tempfile(s3_cred, ext="json", prefix="run-42") as (addr, url):
        assert addr.startswith("s3://test-bucket/run-42/")
        assert addr.endswith(".json")
        assert url.startswith("https://test-bucket.s3.amazonaws.com/run-42/")
        bh.upload(str(src), s3_cred, addr, content_type="application/json")
        assert bh.exists(addr, s3_cred) is True
        seen = addr

    assert bh.exists(seen, s3_cred) is False


def test_remote_tempfile_cleans_on_exception(s3_cred, tmp_path):
    src = tmp_path / "raises.txt"
    src.write_text("hi")

    seen = {}
    # Combine the two context managers into one ``with`` (SIM117): we assert
    # the body raises RuntimeError while inside the remote_tempfile block, so
    # the auto-cleanup runs on the way out of the failing block.
    with (
        pytest.raises(RuntimeError, match="boom"),
        bh.remote_tempfile(s3_cred, ext="txt") as (addr, _url),
    ):
        bh.upload(str(src), s3_cred, addr)
        seen["addr"] = addr
        raise RuntimeError("boom")

    assert bh.exists(seen["addr"], s3_cred) is False


def test_remote_tempfile_name_is_128_bits_of_hex(s3_cred):
    names = set()
    for _ in range(3):
        with bh.remote_tempfile(s3_cred, ext="json") as (addr, _url):
            names.add(addr.rsplit("/", 1)[1])
    assert len(names) == 3
    for name in names:
        assert re.fullmatch(r"[0-9a-f]{32}\.json", name), name


def test_remote_tempfile_uses_default_s3_prefix(s3_cred, tmp_path):
    cred = {**s3_cred, "s3_prefix": "uploads"}
    with bh.remote_tempfile(cred) as (addr, url):
        # No ext, no prefix arg → just bucket/uploads/<hex>
        assert addr.startswith("s3://test-bucket/uploads/")
        assert url.startswith("https://test-bucket.s3.amazonaws.com/uploads/")


# ---------------------------------------------------------------------------
# strip_s3_path / address parsing
# ---------------------------------------------------------------------------


def test_strip_s3_path_with_full_uri(s3_cred):
    assert bh.strip_s3_path("s3://my-bucket/path/to/obj", s3_cred) == "path/to/obj"


def test_strip_s3_path_with_key_only(s3_cred):
    assert bh.strip_s3_path("path/to/obj", s3_cred) == "path/to/obj"


# ---------------------------------------------------------------------------
# A capped listing must say it was capped
# ---------------------------------------------------------------------------
# list_prefix() returns at most max_keys keys and cannot tell the caller whether
# that was all of them. For a human that is a mild annoyance; for a program it
# is a correctness problem, because a response of N keys looks identical whether
# the prefix holds exactly N objects or fifty thousand. list_prefix_page() asks
# S3 for one key beyond the cap: if it arrives, there is more behind it.


def _seed(cred, n: int, prefix: str = "page/") -> None:
    """Put ``n`` tiny objects under ``prefix``."""
    import io

    from bucket_helper.main import get_client_s3

    with get_client_s3(cred) as s3:
        for i in range(n):
            s3.upload_fileobj(io.BytesIO(b"x"), cred["s3_bucket"], f"{prefix}{i:05d}")


def test_list_prefix_page_reports_no_truncation_when_everything_fits(s3_cred):
    _seed(s3_cred, 5)
    keys, truncated = bh.list_prefix_page("page/", s3_cred, max_keys=10)
    assert len(keys) == 5
    assert truncated is False


def test_list_prefix_page_reports_truncation(s3_cred):
    _seed(s3_cred, 12)
    keys, truncated = bh.list_prefix_page("page/", s3_cred, max_keys=10)
    assert len(keys) == 10
    assert truncated is True


def test_exactly_at_the_cap_is_not_truncated(s3_cred):
    """The ambiguous case, and the reason the extra key is probed at all.

    Without the probe, "10 keys returned with max_keys=10" could mean either
    exactly ten objects or the first ten of thousands.
    """
    _seed(s3_cred, 10)
    keys, truncated = bh.list_prefix_page("page/", s3_cred, max_keys=10)
    assert len(keys) == 10
    assert truncated is False


def test_one_past_the_cap_is_truncated(s3_cred):
    _seed(s3_cred, 11)
    keys, truncated = bh.list_prefix_page("page/", s3_cred, max_keys=10)
    assert len(keys) == 10
    assert truncated is True


def test_list_prefix_page_agrees_with_list_prefix_on_the_keys(s3_cred):
    """The new function must not change which keys come back, only report more."""
    _seed(s3_cred, 12)
    plain = bh.list_prefix("page/", s3_cred, max_keys=10)
    paged, _ = bh.list_prefix_page("page/", s3_cred, max_keys=10)
    assert paged == plain


# ---------------------------------------------------------------------------
# upload(if_absent=True): never overwrite
# ---------------------------------------------------------------------------


def test_upload_if_absent_writes_once_and_refuses_the_second(s3_cred, tmp_path):
    first = tmp_path / "a.bin"
    first.write_text("first")
    second = tmp_path / "b.bin"
    second.write_text("second")
    uri = bh.upload(str(first), s3_cred, "blocks/abc", if_absent=True)
    with pytest.raises(FileExistsError):
        bh.upload(str(second), s3_cred, "blocks/abc", if_absent=True)
    out = tmp_path / "out.bin"
    bh.download(uri, str(out), s3_cred)
    assert out.read_text() == "first", "the second write must not have replaced the first"


def test_scaleway_endpoints():
    assert bh.scaleway_endpoint() == "https://s3.fr-par.scw.cloud"
    assert bh.scaleway_endpoint("pl-waw") == "https://s3.pl-waw.scw.cloud"
    with pytest.raises(ValueError):
        bh.scaleway_endpoint("us-east-1")
