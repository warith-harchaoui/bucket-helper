# bucket-helper CLI reference

One CLI, `bucket-helper`, built with click and shipped with the core package,
over the same operations the library and the HTTP surface expose, with the
same subcommands and flags.

## Configuration

Credentials resolve through `os_helper.get_config`, in precedence order:
a JSON / YAML config file, a `.env`, then environment variables.

| Key | Meaning |
|---|---|
| `s3_access_key` | access key ID |
| `s3_secret_key` | secret access key |
| `s3_bucket` | default bucket |
| `s3_https` | base public URL used to build object URLs |

Start from the repo's `settings.yaml.example`. Point any command at a
different config with `--config PATH`.

**Never echo a secret.** A command that needs a key reads it without
printing it; do the same.

## Transfer

```bash
bucket-helper upload   --input LOCAL_PATH [--key REMOTE_KEY] [--content-type TYPE] [--config PATH]
bucket-helper download --key REMOTE_KEY --output LOCAL_PATH [--config PATH]
```

Every flag is named: no subcommand takes a positional argument. `--key`
accepts a bare key (resolved against `s3_bucket`) or a full `s3://bucket/key`
URI; the bucket is chosen that way, there is no `--bucket` flag on these
commands.

`upload` prints the `s3://bucket/key` URI of the object. Without `--key` it
picks a random name under `s3_prefix`, keeping the file's extension. An upload
to an existing key **overwrites it**; run `exists` first when that is a
possibility. For a public `https://` URL, use `tempfile`, the one command that
builds one from `s3_https`.

`--input` also takes a directory: the files under it go up below the prefix
`--key` (required then), hidden entries left out. A `--key` ending in `/` on
`download` fetches the objects under that prefix into the directory
`--output`, keeping the key structure. Neither direction deletes anything on
the other side.

## Inspection

```bash
bucket-helper exists --key REMOTE_KEY [--config PATH]
bucket-helper list   --prefix PREFIX [--max-keys N] [--config PATH]
```

`list` matches by **string prefix**, not by directory: `a/b` also matches
`a/bc/…`. Include the trailing slash when you mean a folder.

## Mutation — confirm with the user first

```bash
bucket-helper delete      --key REMOTE_KEY [--config PATH]
bucket-helper make-bucket --bucket NAME [--config PATH]
```

Both change storage the user is paying for and neither is undoable. Name the
bucket and the exact key back to them before calling either.

## Utilities

```bash
bucket-helper tempfile   [--ext wav] [--prefix runs] [--config PATH]   # a fresh remote key
bucket-helper strip-path --address s3://bucket/some/key.ext [--config PATH]   # → some/key.ext
```

`tempfile` mints a collision-free key for pipeline intermediates and prints
it inside the JSON envelope, `data` being
`{"s3_address": ..., "public_url":
...}`, the URL built from `s3_https`. It
sends no bytes. `strip-path` prints the key part of an `s3://` URL, slashes
inside the key included. Prefer it to string surgery.

## Output contract

Each command prints a plain line by default. `--json` prints one envelope
instead, `{"ok": true, "data": ..., "error": null}`, the contract the
suite's command lines share. Reach for `--json` whenever a program reads
the answer.

- `upload` prints the `s3://bucket/key` URI of the object (`data`: that URI).
- `download` prints the local path written (`data`: that path).
- `exists` prints `true` with exit `0`, or `false` with exit `1`, so it works in
  a shell `if`. A check that could not run (bad credentials, unreachable
  endpoint) writes one `Error: ...` line on stderr, then exits `2`. Under
  `--json`, `data` holds `true` or `false`.
- `list` prints one key per line, capped at `--max-keys` (1000 by default),
  with a warning on stderr when more keys exist. Under `--json`, `data` is
  `{"keys": [...], "truncated": ...}`.
- `delete` and `make-bucket` print nothing. Both are no-ops when the object is
  already gone or the bucket exists. Under `--json`, `data` holds the key or the
  bucket name.
- `tempfile` prints the envelope even without `--json`, its `data` being
  `{"s3_address": ..., "public_url": ...}`. `strip-path` prints the key.
- Any other failure (a missing file, the network, a refusal of the store such
  as `AccessDenied`) is one `Error: <Type>: <message>` line on stderr and exit
  `1`, never a traceback. Under `--json`, stdout also holds
  `{"ok": false, "data": null, "error": {"type": ..., "message": ...}}`.
- A download lands in `<file>.part` first, then is renamed in one step, so the
  output path never holds half a file. A later call resumes the `.part`.

## When a call fails

1. **403 / SignatureDoesNotMatch** — credentials resolved, but to the wrong
   values, or the key lacks permission on that bucket. Check *which* config
   won the precedence order before changing anything.
2. **404 / NoSuchKey** — confirm with `exists`; remember prefixes are
   case-sensitive and have no implicit directories.
3. **Endpoint errors on a non-AWS provider** — MinIO, R2, B2 and Scaleway each
   need their own `s3_endpoint_url` in the config (plus `s3_use_path_style:
   "true"` for most MinIO setups); empty means AWS.
