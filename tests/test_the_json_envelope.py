"""
Every JSON the CLI prints is one envelope, and ``exists`` answers like grep.

The suite settled the contract on 2026-12-28 (see
:mod:`os_helper.envelope`). ``tempfile`` prints ``{"ok", "data", "error"}``
with no option asked; every other command prints its plain line unless
``--json`` asks for the envelope. ``exists`` exits 0 for an object that is
there, 1 for one that is not and 2 when the check itself failed: a script
used to read "absent" and "the check crashed" from the same exit 1. A
failure of the store (``ClientError``) is a failed envelope too, not a
traceback. moto stands in for S3, so nothing here touches the network.
"""

from __future__ import annotations

import json

import botocore.exceptions
import pytest
from click.testing import CliRunner

import bucket_helper as bh
from bucket_helper import cli as bh_cli


@pytest.fixture
def run(s3_cred, monkeypatch):
    """Invoke the CLI against the moto bucket of ``s3_cred``."""
    monkeypatch.setattr(bh_cli, "credentials", lambda _config: s3_cred)
    return lambda *args: CliRunner().invoke(bh_cli.cli, list(args))


def _envelope(result) -> dict:
    return json.loads(result.stdout)


def test_tempfile_is_wrapped_with_no_option(run) -> None:
    result = run("tempfile", "--ext", "json")
    assert result.exit_code == 0, result.output
    payload = _envelope(result)
    assert payload["ok"] is True and payload["error"] is None
    assert payload["data"]["s3_address"].endswith(".json")
    assert "public_url" in payload["data"]


def test_upload_prints_its_uri_or_an_envelope(run, tmp_path) -> None:
    src = tmp_path / "a.txt"
    src.write_bytes(b"a")
    plain = run("upload", "--input", str(src), "--key", "env/a.txt")
    assert plain.stdout.strip() == "s3://test-bucket/env/a.txt"
    wrapped = run("upload", "--input", str(src), "--key", "env/b.txt", "--json")
    assert _envelope(wrapped) == {"ok": True, "data": "s3://test-bucket/env/b.txt", "error": None}


def test_download_names_the_local_path(run, s3_cred, tmp_path) -> None:
    src = tmp_path / "a.txt"
    src.write_bytes(b"a")
    bh.upload(str(src), s3_cred, "env/a.txt")
    out = tmp_path / "back.txt"
    result = run("download", "--key", "env/a.txt", "--output", str(out), "--json")
    assert result.exit_code == 0, result.output
    assert _envelope(result)["data"] == str(out)


def test_list_puts_keys_and_truncation_in_data(run, s3_cred, tmp_path) -> None:
    src = tmp_path / "a.txt"
    src.write_bytes(b"a")
    for key in ("ls/1", "ls/2", "ls/3"):
        bh.upload(str(src), s3_cred, key)
    result = run("list", "--prefix", "ls/", "--max-keys", "2", "--json")
    assert result.exit_code == 0, result.output
    assert _envelope(result)["data"] == {"keys": ["ls/1", "ls/2"], "truncated": True}


@pytest.mark.parametrize(("key", "code", "said"), [("ex/here", 0, True), ("ex/gone", 1, False)])
def test_exists_says_yes_or_no(run, s3_cred, tmp_path, key, code, said) -> None:
    src = tmp_path / "a.txt"
    src.write_bytes(b"a")
    bh.upload(str(src), s3_cred, "ex/here")
    plain = run("exists", "--key", key)
    assert (plain.exit_code, plain.stdout.strip()) == (code, str(said).lower())
    wrapped = run("exists", "--key", key, "--json")
    assert wrapped.exit_code == code
    assert _envelope(wrapped) == {"ok": True, "data": said, "error": None}


def _raising(exc: BaseException):
    def call(*_args, **_kwargs):
        raise exc

    return call


def test_a_failed_check_exits_2(run, monkeypatch) -> None:
    monkeypatch.setattr(bh_cli, "exists", _raising(OSError("no route to host")))
    plain = run("exists", "--key", "x")
    assert (plain.exit_code, plain.stdout) == (2, "")
    wrapped = run("exists", "--key", "x", "--json")
    assert wrapped.exit_code == 2
    assert _envelope(wrapped)["error"] == {"type": "OSError", "message": "no route to host"}


def test_a_store_refusal_is_a_failed_envelope(run, monkeypatch, tmp_path) -> None:
    refusal = botocore.exceptions.ClientError(
        {"Error": {"Code": "AccessDenied", "Message": "Access Denied"}}, "GetObject"
    )
    monkeypatch.setattr(bh_cli, "download", _raising(refusal))
    result = run("download", "--key", "k", "--output", str(tmp_path / "o"), "--json")
    assert result.exit_code == 1
    payload = _envelope(result)
    assert payload["ok"] is False and payload["data"] is None
    assert payload["error"]["type"] == "ClientError"
    assert "AccessDenied" in payload["error"]["message"]


def test_a_store_refusal_without_json_is_one_error_line(run, monkeypatch, tmp_path) -> None:
    refusal = botocore.exceptions.ClientError({"Error": {"Code": "NoSuchBucket"}}, "PutObject")
    monkeypatch.setattr(bh_cli, "upload", _raising(refusal))
    src = tmp_path / "a.txt"
    src.write_bytes(b"a")
    result = run("upload", "--input", str(src), "--key", "k")
    assert result.exit_code == 1
    assert result.stdout == ""
    assert "Error: ClientError" in result.output
    assert "Traceback" not in result.output
