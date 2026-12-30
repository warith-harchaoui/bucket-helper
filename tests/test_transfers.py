"""upload, download, upload_many, download_many and the folders, against moto's S3."""

import os

import pytest

import bucket_helper as bh
from bucket_helper import transfers
from bucket_helper import transfer_plan as tp

moto = pytest.importorskip("moto")


def _etag(cred, key):
    with bh.get_client_s3(cred) as s3:
        return s3.head_object(Bucket=cred["s3_bucket"], Key=key)["ETag"].strip('"')


def _tree(root):
    files = {
        "a.txt": b"A" * 10,
        "empty.bin": b"",
        "sub/deep/b.txt": b"B" * 3000,
        "accentué 字.txt": "é".encode() * 7,
        ".hidden": b"never sent",
    }
    for rel, data in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    return files


def test_upload_many_then_download_many_round_trip_including_an_empty_file(s3_cred, tmp_path):
    files = _tree(tmp_path / "src")
    pairs = [(str(tmp_path / "src" / rel), f"batch/{rel}") for rel in files]
    out = bh.upload_many(pairs, s3_cred, progress=False)
    assert out == {local: f"s3://test-bucket/{key}" for local, key in pairs}

    back = [(f"batch/{rel}", str(tmp_path / "dst" / f"slot{i}" / rel)) for i, rel in enumerate(files)]
    got = bh.download_many(back, s3_cred, progress=False)
    assert got == dict(back)
    for (_addr, local), data in zip(back, files.values()):
        assert open(local, "rb").read() == data


def test_a_single_empty_file_uploads_and_downloads(s3_cred, tmp_path):
    src = tmp_path / "empty"
    src.write_bytes(b"")
    uri = bh.upload(str(src), s3_cred, "zero/empty")
    dst = tmp_path / "back"
    bh.download(uri, str(dst), s3_cred)
    assert dst.read_bytes() == b""


def test_a_file_larger_than_one_part_goes_multipart(s3_cred, tmp_path):
    src = tmp_path / "twelve"
    src.write_bytes(os.urandom(12 * tp.MIB))
    bh.upload(str(src), s3_cred, "mp/twelve")
    assert _etag(s3_cred, "mp/twelve").endswith("-2")  # two parts of 8 MiB
    dst = tmp_path / "back"
    bh.download("mp/twelve", str(dst), s3_cred)
    assert dst.read_bytes() == src.read_bytes()


def test_a_measured_throughput_resizes_the_parts(s3_cred, tmp_path):
    with bh.get_client_s3(s3_cred) as s3:
        # 10 MiB/s would ask for 100 MiB parts; a quarter of the file wins, then
        # the 5 MiB minimum: three parts instead of the unmeasured two.
        tp.METER.record(tp.endpoint_of(s3, "up"), 100 * tp.MIB, 10.0)
    src = tmp_path / "twelve"
    src.write_bytes(os.urandom(12 * tp.MIB))
    bh.upload(str(src), s3_cred, "sp/twelve")
    assert _etag(s3_cred, "sp/twelve").endswith("-3")


def test_a_download_measurement_never_sizes_an_upload(s3_cred, tmp_path):
    with bh.get_client_s3(s3_cred) as s3:
        tp.METER.record(tp.endpoint_of(s3, "down"), 1000 * tp.MIB, 1.0)
    src = tmp_path / "twelve"
    src.write_bytes(os.urandom(12 * tp.MIB))
    bh.upload(str(src), s3_cred, "dir/twelve")
    assert _etag(s3_cred, "dir/twelve").endswith("-2")  # still boto3's 8 MiB


def test_overwrite_false_skips_objects_already_there_with_the_same_size(s3_cred, tmp_path, monkeypatch):
    a, b = tmp_path / "a", tmp_path / "b"
    a.write_bytes(b"same")
    b.write_bytes(b"old")
    bh.upload_many([(str(a), "s/a"), (str(b), "s/b")], s3_cred, progress=False)
    b.write_bytes(b"newer")  # size changed: sent again

    sent = []
    real = transfers.send_resumable
    monkeypatch.setattr(
        transfers, "send_resumable", lambda s3, lp, *a, **k: sent.append(lp) or real(s3, lp, *a, **k)
    )
    out = bh.upload_many([(str(a), "s/a"), (str(b), "s/b")], s3_cred, overwrite=False, progress=False)
    assert sent == [str(b)]
    assert set(out) == {str(a), str(b)}


def test_download_many_overwrite_false_skips_local_files_of_the_right_size(s3_cred, tmp_path, monkeypatch):
    src = tmp_path / "src"
    src.write_bytes(b"12345")
    bh.upload(str(src), s3_cred, "d/x")
    dst = tmp_path / "dst"
    dst.write_bytes(b"abcde")  # same size, different bytes: kept, by design

    fetched = []
    monkeypatch.setattr(transfers, "fetch_resumable", lambda *a, **k: fetched.append(a))
    bh.download_many([("d/x", str(dst))], s3_cred, overwrite=False, progress=False)
    assert fetched == []
    assert dst.read_bytes() == b"abcde"


def test_download_many_checks_every_key_before_moving_a_byte(s3_cred, tmp_path):
    src = tmp_path / "src"
    src.write_bytes(b"x")
    bh.upload(str(src), s3_cred, "k/present")
    with pytest.raises(FileNotFoundError, match="k/missing"):
        bh.download_many(
            [("k/present", str(tmp_path / "p")), ("k/missing", str(tmp_path / "m"))], s3_cred
        )
    assert not (tmp_path / "p").exists()


def test_folder_upload_and_prefix_download_mirror_the_tree_without_hidden_files(s3_cred, tmp_path):
    files = _tree(tmp_path / "site")
    assert bh.upload(str(tmp_path / "site"), s3_cred, "www/site") == "s3://test-bucket/www/site/"
    assert sorted(bh.list_prefix("www/site/", s3_cred)) == sorted(
        f"www/site/{rel}" for rel in files if rel != ".hidden"
    )
    out = bh.download("www/site/", str(tmp_path / "mirror"), s3_cred)
    assert out == str(tmp_path / "mirror")
    for rel, data in files.items():
        path = tmp_path / "mirror" / rel
        assert (path.read_bytes() == data) if rel != ".hidden" else not path.exists()


def test_folder_upload_needs_a_prefix(s3_cred, tmp_path):
    (tmp_path / "d").mkdir()
    with pytest.raises(ValueError, match="prefix"):
        bh.upload(str(tmp_path / "d"), s3_cred)


def test_a_key_that_climbs_out_of_the_folder_is_refused(s3_cred, tmp_path):
    src = tmp_path / "src"
    src.write_bytes(b"x")
    bh.upload(str(src), s3_cred, "p/../../evil")
    with pytest.raises(ValueError, match="outside"):
        bh.download("p/", str(tmp_path / "out"), s3_cred)
    assert not (tmp_path / "evil").exists()


def test_empty_batches_do_nothing(s3_cred):
    assert bh.upload_many([], s3_cred) == {}
    assert bh.download_many([], s3_cred) == {}


def test_the_cli_sends_a_folder_and_fetches_a_prefix(s3_cred, tmp_path, monkeypatch):
    from click.testing import CliRunner

    from bucket_helper import cli as bh_cli

    files = _tree(tmp_path / "site")
    monkeypatch.setattr(bh_cli, "credentials", lambda _config: s3_cred)
    runner = CliRunner()
    up = runner.invoke(bh_cli.cli, ["upload", "--input", str(tmp_path / "site"), "--key", "cli/site"])
    assert up.exit_code == 0, up.output
    down = runner.invoke(
        bh_cli.cli, ["download", "--key", "cli/site/", "--output", str(tmp_path / "back")]
    )
    assert down.exit_code == 0, down.output
    for rel, data in files.items():
        if rel != ".hidden":
            assert (tmp_path / "back" / rel).read_bytes() == data


def test_a_whole_bucket_downloads_from_its_bare_uri(s3_cred, tmp_path):
    src = tmp_path / "f"
    src.write_bytes(b"whole")
    bh.upload(str(src), s3_cred, "top/f")
    bh.download("s3://test-bucket/", str(tmp_path / "all"), s3_cred)
    assert (tmp_path / "all" / "top" / "f").read_bytes() == b"whole"


def test_a_bad_address_fails_the_batch_before_any_upload(s3_cred, tmp_path):
    good, bad = tmp_path / "g", tmp_path / "b"
    good.write_bytes(b"g")
    bad.write_bytes(b"b")
    with pytest.raises(ValueError, match="prefix"):
        bh.upload_many([(str(good), "ok/g"), (str(bad), "s3://test-bucket/")], s3_cred)
    assert not bh.exists("ok/g", s3_cred)


def test_keys_that_collide_on_disk_fail_before_any_download(s3_cred, tmp_path):
    src = tmp_path / "src"
    src.write_bytes(b"x")
    for key in ("c/a", "c/a/b", "c/x", "c//x"):
        bh.upload(str(src), s3_cred, key)
    with pytest.raises(ValueError) as err:
        bh.download("c/", str(tmp_path / "out"), s3_cred)
    message = str(err.value)
    assert "needs it as a directory" in message and "same file" in message
    assert not (tmp_path / "out" / "x").exists()




def test_each_upload_sizes_its_parts_for_its_own_file(s3_cred, tmp_path, monkeypatch):
    from bucket_helper import resumable

    seen = []
    real = resumable.part_size
    monkeypatch.setattr(resumable, "part_size", lambda total, rate: seen.append(total) or real(total, rate))
    small, big = tmp_path / "s", tmp_path / "b"
    small.write_bytes(b"x" * 10)
    big.write_bytes(b"y" * 3000)
    bh.upload_many([(str(small), "c/s"), (str(big), "c/b")], s3_cred, progress=False)
    assert seen == [10, 3000]


def test_a_refused_head_still_downloads_in_one_plain_get(s3_cred, tmp_path, monkeypatch):
    """403 on HEAD means "unknown", not "absent": the object comes in one GET,
    without a resume (there is no ETag to pin a version to)."""
    import botocore.exceptions

    src = tmp_path / "src"
    src.write_bytes(b"payload")
    bh.upload(str(src), s3_cred, "h/x")

    def refuse(**_kwargs):
        raise botocore.exceptions.ClientError({"Error": {"Code": "403"}}, "HeadObject")

    with bh.get_client_s3(s3_cred) as s3:
        monkeypatch.setattr(s3, "head_object", refuse)
    bh.download_many([("h/x", str(tmp_path / "back"))], s3_cred, progress=False)
    assert (tmp_path / "back").read_bytes() == b"payload"
