# bucket-helper — exhaustive trigger catalogue

The exhaustive catalogue of what `bucket-helper` does and of the natural-language
phrasings, commands, functions and address cues that should invoke it, whether you
call it yourself or drive it as an agent skill.

It lives twice, byte-identical: `TRIGGERS.md` at the repo root for people, and
`skills/bucket-helper/references/triggers.md` for the skill. `scripts/check_triggers.py`
fails when the two drift apart. The `description:` in `SKILL.md` is what a host
model actually sees and is capped at 1024 characters; this file is the
auditable superset behind it, so keep the two in sync.

`bucket-helper` moves files to and from **AWS S3 and any S3-compatible object
storage** (MinIO, Cloudflare R2, Backblaze B2 S3 API, DigitalOcean Spaces,
Wasabi) via [boto3](https://boto3.amazonaws.com/). It is **remote by design**:
there is no local-first mode and no GUI. A folder or a prefix gets copied
without any deletion on the other side, which is why mirroring is **not** its
job. Presigned URLs, bucket configuration (policies / lifecycle / versioning)
and file contents stay out of its scope.

## The operations → how to invoke

| Intent | CLI | Library | API |
|--------|-----|---------|-----------|
| Upload a local file (auto-key if omitted) or a directory (under a prefix) | `bucket-helper upload` | `upload` (directory → `upload_many`) | `POST /upload` (one file) |
| Download an object, or every object under a prefix ending in `/` | `bucket-helper download` | `download` (prefix → `download_many`) | `POST /download` (one object) |
| Move scattered files in one batch, one progress bar, skip those in place | *(library only)* | `upload_many` / `download_many` | *(library only)* |
| Check existence (exit 0 present, 1 absent, 2 check failed) | `bucket-helper exists` | `exists` | `POST /exists` |
| List keys under a prefix (and say if the cap cut it) | `bucket-helper list` | `list_prefix` / `list_prefix_page` | `POST /list` |
| Delete an object (idempotent) | `bucket-helper delete` | `delete` | `POST /delete` |
| Create a bucket (no-op if owned) | `bucket-helper make-bucket` | `make_bucket` | `POST /make-bucket` |
| Unique random key + public URL (library: a `with` block that deletes the key on exit; CLI / API: mint the name only, nothing is uploaded) | `bucket-helper tempfile` | `remote_tempfile` | `POST /tempfile` |
| Key part of an `s3://` address | `bucket-helper strip-path` | `strip_s3_path` | `POST /strip-path` |
| Load credentials (JSON / YAML / .env / env) | *(`--config` on every subcommand)* | `credentials` | *(request fields / `BUCKET_HELPER_CONFIG`)* |
| Resume a cut transfer, verify a download's SHA-256 | *(call the same command again)* | `upload` / `download` (`resume`, `retries`, `sha256`) | — |
| Machine-readable answer `{"ok", "data", "error"}` | `--json` on every subcommand (`tempfile` always) | *(return values)* | *(JSON bodies)* |
| Raw boto3 client (advanced) | — | `get_client_s3` | — |

Every API route is also an MCP tool, served by `bucket-helper-mcp` (`[mcp]`
extra). There is **no GUI**.

`upload_many` and `download_many` keep the names, the argument order and the
`overwrite` / `progress` flags of sftp-helper's functions. Each file stays one
object, with parts sized from its size and the measured throughput.

## Natural-language phrasings that should fire

- **Upload**: "upload / put / push this file to S3 / my bucket", "store this on
  MinIO / R2 / B2 / Spaces / Wasabi", "save this to s3://bucket/key".
- **Download**: "download s3://…", "fetch this key locally", "pull this down".
- **Folders and batches**: "upload this whole folder to the bucket", "upload
  every file under X", "download everything under this prefix", "copy these
  files to S3 in one go", "only send what is not there yet".
- **Resume and verify**: "the download was cut, continue it", "resume this
  upload", "retry the transfer", "check the SHA-256 of what I downloaded".
- **Machine-readable output**: "give me the answer as JSON", "bucket-helper
  with --json".
- **Exists**: "does this key exist", "is s3://… already there".
- **List**: "list keys under this prefix", "what's in my bucket / this folder".
- **Delete**: "delete / remove this object", "clean up s3://…".
- **Make bucket**: "create / make a bucket".
- **Stage-and-share**: "give me a throwaway remote key + public URL that
  auto-deletes", "stage this and hand me a shareable URL".
- **Strip path**: "get the key part of s3://bucket/key".
- **Credentials**: "use my settings.yaml", "read the bucket creds from env".
- **Surfaces**: "run the bucket-helper API server", "install bucket-helper".

## Address / endpoint cues

- An `s3://bucket/key` URI (with a read/write intent).
- An S3 endpoint: `*.amazonaws.com`, `*.r2.cloudflarestorage.com`,
  `*.backblazeb2.com`, `*.digitaloceanspaces.com`, `*.wasabisys.com`, a MinIO
  `:9000` endpoint.
- A `settings.yaml` file in play.

## When NOT to use bucket-helper (SKIP)

- **Non-S3-shaped storage**: Google Cloud Storage native API, Azure Blob
  native API (only their S3-compat gateways qualify), plain local filesystem, or
  **FTP / SFTP** (use [sftp-helper](https://github.com/warith-harchaoui/sftp-helper)).
- **Out-of-scope S3 features**: presigned URLs, bucket policies / IAM / ACLs,
  lifecycle rules, versioning, replication, CORS, encryption, storage-class
  transitions. Use boto3 or the provider console directly.
- **Mirroring with deletions or two-way sync**: "mirror", "make the bucket
  match this folder exactly", rsync `--delete` style. Use `rclone`,
  `aws s3 sync --delete`, or `mc mirror`.
- **Data versioning**: DVC, lakeFS.
- **File-content work**: parsing / transforming / transcoding the bytes.
- **A GUI or local-first mode**: does not exist here, by design.

## See also

- the repo's `README.md`: features, install, quick start.
- the repo's `LISEZMOI.md`: French mirror.
- the repo's `EXAMPLES.md`: runnable recipes.
- the repo's `LANDSCAPE.md`: competitive positioning.
