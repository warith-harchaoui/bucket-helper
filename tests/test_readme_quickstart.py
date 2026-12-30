"""The quick start runs as written against an S3 server, in both languages.

The DX review of 2026-12-21 found it reading ``path/to/settings.yaml``, a file
nobody has, and ``local.txt``, which nothing wrote. It now opens on a local
MinIO and writes its own file. Here moto stands in for MinIO: in-process moto
only intercepts the default AWS endpoint, so the one ``s3_endpoint_url`` line
is dropped and every other line runs as written.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from moto import mock_aws

_ROOT = Path(__file__).resolve().parent.parent
_SECTIONS = {"README.md": "## Quick start", "LISEZMOI.md": "## Prise en main rapide"}


@pytest.mark.parametrize("name", sorted(_SECTIONS))
def test_quickstart_runs_against_s3(
    name: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    text = (_ROOT / name).read_text(encoding="utf-8")
    start = text.index(_SECTIONS[name])
    section = text[start : text.index("\n## ", start + 1)]
    # minio/minio left Docker Hub in 2026: the block builds the last community
    # release from its archived source, then runs that image.
    assert "docker run" in section and "minio-local" in section
    assert "go install github.com/minio/minio@RELEASE.2025-10-15T17-29-55Z" in section
    assert "minio/minio server" not in section
    code = "\n".join(re.findall(r"```python\n(.*?)```", section, flags=re.S))
    endpoint = '    "s3_endpoint_url": "http://localhost:9000",\n'
    assert code.count(endpoint) == 1
    code = code.replace(endpoint, "")
    monkeypatch.chdir(tmp_path)
    with mock_aws():
        exec(compile(code, name, "exec"), {"__name__": "quickstart"})
    assert (tmp_path / "downloaded.txt").read_text() == "hello"
    assert "folder/uploaded.txt" in capsys.readouterr().out
