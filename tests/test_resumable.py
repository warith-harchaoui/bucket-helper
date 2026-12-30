"""Resumable, retried, verified transfers (bucket_helper.resumable), against moto's S3.

Each network failure is the exception botocore raises when a connection drops
in the middle of a body (``ResponseStreamingError``), injected into the shared
client, so the tests exercise the real resume path rather than a mock of it.
"""

import hashlib
import os

import botocore.exceptions
import pytest

import bucket_helper as bh
from bucket_helper import resumable
from bucket_helper import transfer_plan as tp

moto = pytest.importorskip("moto")
from moto import mock_aws  # noqa: E402

from tests.test_bucket_helper import CRED_KEYS  # noqa: E402

MIB = tp.MIB


@pytest.fixture
def s3_cred(monkeypatch):
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", CRED_KEYS["s3_access_key"])
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", CRED_KEYS["s3_secret_key"])
    monkeypatch.setenv("AWS_DEFAULT_REGION", CRED_KEYS["s3_region"])
    monkeypatch.setattr(resumable, "_backoff", lambda _attempt: 0.0)  # no real sleep
    with mock_aws():
        bh.make_bucket(CRED_KEYS["s3_bucket"], CRED_KEYS)
        yield dict(CRED_KEYS)


def _client(cred):
    with bh.get_client_s3(cred) as s3:
        return s3


def _dropped():
    return botocore.exceptions.ResponseStreamingError(error="connection reset by peer")


def _cut_get_after(monkeypatch, cred, nbytes: int, times: int = 1):
    """Make the next ``times`` GetObject bodies drop after ``nbytes``; record every Range asked."""
    s3 = _client(cred)
    real = s3.get_object
    ranges: list[str | None] = []
    left = {"cuts": times}

    def get_object(**kwargs):
        ranges.append(kwargs.get("Range"))
        response = real(**kwargs)
        if left["cuts"] <= 0:
            return response
        left["cuts"] -= 1
        real_iter = response["Body"].iter_chunks

        def iter_chunks(size):
            sent = 0
            for block in real_iter(size):
                if sent + len(block) > nbytes:
                    yield block[: nbytes - sent]
                    raise _dropped()
                sent += len(block)
                yield block

        response["Body"].iter_chunks = iter_chunks
        return response

    monkeypatch.setattr(s3, "get_object", get_object)
    return ranges


def _object(cred, tmp_path, key, nbytes):
    data = os.urandom(nbytes)
    src = tmp_path / "src.bin"
    src.write_bytes(data)
    bh.upload(str(src), cred, key, progress=False)
    return data


def test_a_dropped_download_resumes_on_the_next_call(s3_cred, tmp_path, monkeypatch):
    data = _object(s3_cred, tmp_path, "r/big", 3 * MIB)
    ranges = _cut_get_after(monkeypatch, s3_cred, MIB)
    dst = tmp_path / "out.bin"

    with pytest.raises(botocore.exceptions.ResponseStreamingError):
        bh.download("r/big", str(dst), s3_cred, retries=0, progress=False)
    assert not dst.exists()  # never a truncated file under the final name
    assert (tmp_path / "out.bin.part").stat().st_size == MIB

    bh.download("r/big", str(dst), s3_cred, progress=False)
    assert ranges == ["bytes=0-", f"bytes={MIB}-"]  # the second call asks only for the rest
    assert dst.read_bytes() == data
    assert not (tmp_path / "out.bin.part").exists()
    assert not (tmp_path / "out.bin.part.etag").exists()


def test_a_retry_within_one_call_resumes_too(s3_cred, tmp_path, monkeypatch):
    data = _object(s3_cred, tmp_path, "r/big", 3 * MIB)
    ranges = _cut_get_after(monkeypatch, s3_cred, 2 * MIB)
    dst = tmp_path / "out.bin"
    bh.download("r/big", str(dst), s3_cred, retries=1, progress=False)
    assert ranges == ["bytes=0-", f"bytes={2 * MIB}-"]
    assert dst.read_bytes() == data


def test_a_changed_object_restarts_from_zero_instead_of_mixing_versions(
    s3_cred, tmp_path, monkeypatch
):
    _object(s3_cred, tmp_path, "r/big", 3 * MIB)
    ranges = _cut_get_after(monkeypatch, s3_cred, MIB)
    dst = tmp_path / "out.bin"
    with pytest.raises(botocore.exceptions.ResponseStreamingError):
        bh.download("r/big", str(dst), s3_cred, retries=0, progress=False)

    newer = _object(s3_cred, tmp_path, "r/big", 3 * MIB)  # same size, new bytes, new ETag
    bh.download("r/big", str(dst), s3_cred, progress=False)
    assert ranges[-1] == "bytes=0-"
    assert dst.read_bytes() == newer


def test_resume_false_starts_over(s3_cred, tmp_path, monkeypatch):
    data = _object(s3_cred, tmp_path, "r/big", 3 * MIB)
    ranges = _cut_get_after(monkeypatch, s3_cred, MIB)
    dst = tmp_path / "out.bin"
    with pytest.raises(botocore.exceptions.ResponseStreamingError):
        bh.download("r/big", str(dst), s3_cred, retries=0, progress=False)
    bh.download("r/big", str(dst), s3_cred, resume=False, progress=False)
    assert ranges[-1] == "bytes=0-"
    assert dst.read_bytes() == data


def test_a_version_change_during_the_transfer_drops_the_sidecar(s3_cred, tmp_path, monkeypatch):
    _object(s3_cred, tmp_path, "r/x", MIB)
    s3 = _client(s3_cred)

    def precondition_failed(**_kwargs):
        raise botocore.exceptions.ClientError(
            {"Error": {"Code": "PreconditionFailed"}, "ResponseMetadata": {"HTTPStatusCode": 412}},
            "GetObject",
        )

    monkeypatch.setattr(s3, "get_object", precondition_failed)
    dst = tmp_path / "out.bin"
    with pytest.raises(RuntimeError, match="changed during the download"):
        bh.download("r/x", str(dst), s3_cred, progress=False)
    assert not (tmp_path / "out.bin.part").exists()


def test_sha256_is_checked_before_the_file_takes_its_name(s3_cred, tmp_path):
    data = _object(s3_cred, tmp_path, "r/x", 4096)
    good = hashlib.sha256(data).hexdigest()
    dst = tmp_path / "out.bin"
    with pytest.raises(ValueError, match="sha256 mismatch"):
        bh.download("r/x", str(dst), s3_cred, sha256="0" * 64, progress=False)
    assert not dst.exists() and not (tmp_path / "out.bin.part").exists()
    bh.download("r/x", str(dst), s3_cred, sha256=good.upper(), progress=False)
    assert dst.read_bytes() == data


def test_a_network_error_that_never_ends_raises_after_the_retries(s3_cred, tmp_path, monkeypatch):
    _object(s3_cred, tmp_path, "r/big", 3 * MIB)
    ranges = _cut_get_after(monkeypatch, s3_cred, MIB // 2, times=10)
    with pytest.raises(botocore.exceptions.ResponseStreamingError):
        bh.download("r/big", str(tmp_path / "o"), s3_cred, retries=2, progress=False)
    assert len(ranges) == 3  # one attempt plus two retries, each resuming
    assert ranges[1] == f"bytes={MIB // 2}-"


def test_a_local_error_is_never_retried(s3_cred, tmp_path, monkeypatch):
    _object(s3_cred, tmp_path, "r/x", 4096)
    s3 = _client(s3_cred)
    calls = []

    def broken(**_kwargs):
        calls.append(1)
        raise PermissionError("disk is read-only")

    monkeypatch.setattr(s3, "get_object", broken)
    with pytest.raises(PermissionError):
        bh.download("r/x", str(tmp_path / "o"), s3_cred, retries=3, progress=False)
    assert calls == [1]


# ---------------------------------------------------------------------------
# Multipart upload resume
# ---------------------------------------------------------------------------


def _cut_part(monkeypatch, cred, failing_part: int):
    """Make ``UploadPart`` drop on ``failing_part``; record every part number sent."""
    s3 = _client(cred)
    real = s3.upload_part
    sent: list[int] = []
    cut = {"done": False}

    def upload_part(**kwargs):
        if kwargs["PartNumber"] == failing_part and not cut["done"]:
            cut["done"] = True
            sent.append(failing_part)
            raise _dropped()
        sent.append(kwargs["PartNumber"])
        return real(**kwargs)

    monkeypatch.setattr(s3, "upload_part", upload_part)
    return sent


def test_an_interrupted_multipart_upload_sends_only_the_missing_parts(
    s3_cred, tmp_path, monkeypatch
):
    data = os.urandom(20 * MIB)  # three parts of 8 MiB, unmeasured link
    src = tmp_path / "big.bin"
    src.write_bytes(data)
    sent = _cut_part(monkeypatch, s3_cred, failing_part=3)

    with pytest.raises(botocore.exceptions.ResponseStreamingError):
        bh.upload(str(src), s3_cred, "mp/big", retries=0, progress=False)
    assert not bh.exists("mp/big", s3_cred)  # no half object

    sent.clear()
    bh.upload(str(src), s3_cred, "mp/big", progress=False)
    assert sent == [3]  # parts 1 and 2 were found stored and reused
    back = tmp_path / "back.bin"
    bh.download("mp/big", str(back), s3_cred, progress=False)
    assert back.read_bytes() == data


def test_a_changed_local_file_resends_the_parts_that_differ(s3_cred, tmp_path, monkeypatch):
    src = tmp_path / "big.bin"
    src.write_bytes(os.urandom(20 * MIB))
    sent = _cut_part(monkeypatch, s3_cred, failing_part=3)
    with pytest.raises(botocore.exceptions.ResponseStreamingError):
        bh.upload(str(src), s3_cred, "mp/big", retries=0, progress=False)

    data = bytearray(src.read_bytes())
    data[:4] = b"NEW!"  # part 1 changes, part 2 does not
    src.write_bytes(bytes(data))
    sent.clear()
    bh.upload(str(src), s3_cred, "mp/big", progress=False)
    assert sent == [1, 3]
    back = tmp_path / "back.bin"
    bh.download("mp/big", str(back), s3_cred, progress=False)
    assert back.read_bytes() == bytes(data)


def test_upload_resume_false_aborts_the_unfinished_upload(s3_cred, tmp_path, monkeypatch):
    src = tmp_path / "big.bin"
    src.write_bytes(os.urandom(20 * MIB))
    sent = _cut_part(monkeypatch, s3_cred, failing_part=3)
    with pytest.raises(botocore.exceptions.ResponseStreamingError):
        bh.upload(str(src), s3_cred, "mp/big", retries=0, progress=False)
    sent.clear()
    bh.upload(str(src), s3_cred, "mp/big", resume=False, progress=False)
    # Every part sent again; their count follows the throughput measured meanwhile.
    assert sent[:2] == [1, 2] and sent == sorted(set(sent))
    s3 = _client(s3_cred)
    assert not s3.list_multipart_uploads(Bucket="test-bucket").get("Uploads")


def test_a_retry_within_one_upload_call_resends_one_part(s3_cred, tmp_path, monkeypatch):
    data = os.urandom(20 * MIB)
    src = tmp_path / "big.bin"
    src.write_bytes(data)
    sent = _cut_part(monkeypatch, s3_cred, failing_part=2)
    bh.upload(str(src), s3_cred, "mp/big", retries=1, progress=False)
    assert sent == [1, 2, 2, 3]
    back = tmp_path / "back.bin"
    bh.download("mp/big", str(back), s3_cred, progress=False)
    assert back.read_bytes() == data
