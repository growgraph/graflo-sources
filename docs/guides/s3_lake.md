# The S3 lake

How do I keep the lake in a bucket?

The lake is GraFlo's (`graflo.lake`). `S3Lake(client, bucket, prefix)`, or
`S3Lake.from_config(S3ConnConfig)`, keeps it in a bucket, one object per segment,
written once; GraFlo's
[lake guide](https://growgraph.github.io/graflo/guides/lake/) says how writes,
reads and rewrites behave. It needs the `s3` extra:

```bash
pip install "graflo-sources[s3]"
```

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
