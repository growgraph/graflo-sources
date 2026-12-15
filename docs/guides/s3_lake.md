# The S3 lake

How does a lake in a bucket stay immutable under concurrent writers?

`S3Lake(client, bucket, prefix)`, or `S3Lake.from_config(S3ConnConfig)`, is a
lake in a bucket; the address is the key, as for `FileLake`. It needs the `s3`
extra:

```bash
pip install "graflo-sources[s3]"
```

## Writes

- A put reads the key first: the same bytes are a no-op, different bytes raise
  `LakeConflictError`.
- A new key is written with `If-None-Match: *`, so a racing writer gets the
  server's `412`, and a `409` is compared once more.
- A server answering `501` to the condition is written to without it, never over
  a key it would not let us read.
- A read refused with `403` leaves the key unknown, not absent: the conditional
  put decides. A key that exists but cannot be read, or a refused put, raises
  `LakeAccessError`.

A server that ignores `If-None-Match` is not detected.

## On the command line

`--lake s3://BUCKET[/PREFIX]` reads these variables:

| Variable | Holds |
|---|---|
| `LAKE_S3_ENDPOINT_URL` | The S3 API endpoint |
| `LAKE_S3_REGION` | The region |
| `LAKE_S3_ACCESS_KEY_ID` | The access key |
| `LAKE_S3_SECRET_ACCESS_KEY` | The secret key |

Unset credentials fall back to boto3's own (`AWS_*`). The run index is a
graph-tables store under the same prefix, with the same endpoint and keys.

## Testing

`uv run pytest --run-s3` adds the live test, against an S3 API on
`localhost:8333` by default (SeaweedFS, for one), or the `LAKE_S3_*` variables.
