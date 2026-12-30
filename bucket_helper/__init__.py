"""
Bucket Helper

Utility functions for AWS S3 and any S3-compatible object storage
(MinIO, Backblaze B2 S3 API, DigitalOcean Spaces, Cloudflare R2,
Wasabi, …) via :mod:`boto3`. Same shape as ``sftp-helper``:
``credentials()`` loader + ``upload`` / ``download`` / ``delete`` /
``exists`` / ``list_prefix`` / ``make_bucket``, ``upload_many`` /
``download_many`` for batches and folders, plus a ``remote_tempfile``
context manager for stage-and-share flows.

Also exposes multi-surface entry points:

- Library (this module) — the pure functions.
- CLI — :mod:`bucket_helper.cli` (``bucket-helper``), built with click.
- FastAPI HTTP  — :mod:`bucket_helper.api` (``uvicorn bucket_helper.api:app``).

Usage Example
-------------
>>> import bucket_helper as bh
>>> cred = bh.credentials("path/to/settings.yaml")
>>> uri = bh.upload("local.txt", cred, "folder/uploaded.txt")
>>> assert bh.exists(uri, cred)
>>> bh.download(uri, "back.txt", cred)
>>> bh.delete(uri, cred)

Author
------
Warith Harchaoui, Ph.D. — https://linkedin.com/in/warith-harchaoui/
"""

from __future__ import annotations

__author__ = "Warith Harchaoui, Ph.D."
__email__ = "warithmetics@deraison.ai"

__all__ = [
    "credentials",
    "get_client_s3",
    "upload",
    "download",
    "upload_many",
    "download_many",
    "delete",
    "exists",
    "list_prefix",
    "list_prefix_page",
    "make_bucket",
    "remote_tempfile",
    "scaleway_endpoint",
    "strip_s3_path",
]

from .main import (
    credentials,
    delete,
    download,
    exists,
    get_client_s3,
    list_prefix,
    list_prefix_page,
    make_bucket,
    remote_tempfile,
    scaleway_endpoint,
    strip_s3_path,
    upload,
)
from .transfers import download_many, upload_many
