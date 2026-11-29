"""Staging-bucket policy and POC prefix cleanup for the RunPod glue fixture.

Kept free of render-worker imports so the policy is unit-testable offline.
"""

import json
import re
import sys

POC_PREFIX = re.compile(
    r"glue-simdps-tmp/poc/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
)


def select_staging_bucket(environ):
    """Return the bucket that holds this run's objects, or an explanation."""
    catalog = environ.get("SOW_R2_BUCKET", "").strip().lower()
    scratch = environ.get("SIMDPS_POC_R2_BUCKET", "").strip().lower()
    if environ.get("SIMDPS_POC_ALLOW_CATALOG") == "1":
        if not catalog:
            return None, "SOW_R2_BUCKET is required for production-bucket staging."
        return catalog, None
    if not catalog or not scratch or scratch == catalog:
        return None, "Set SIMDPS_POC_R2_BUCKET to a bucket distinct from SOW_R2_BUCKET."
    return scratch, None


def cleanup_prefix(r2, prefix):
    """Delete only the objects directly under this run's own POC prefix."""
    if not POC_PREFIX.fullmatch(prefix):
        print(f"refusing to clean unexpected prefix {prefix}", file=sys.stderr)
        return
    root = f"{prefix}/"
    keys = [
        obj["Key"]
        for page in r2.client.get_paginator("list_objects_v2").paginate(
            Bucket=r2.bucket_name, Prefix=root
        )
        for obj in page.get("Contents", [])
        if obj["Key"].startswith(root)
    ]
    for start in range(0, len(keys), 100):
        batch = keys[start : start + 100]
        if batch:
            r2.client.delete_objects(
                Bucket=r2.bucket_name,
                Delete={"Objects": [{"Key": key} for key in batch], "Quiet": True},
            )


def endpoint_bucket(endpoint, token):
    """Return the endpoint's SIMDPS_R2_BUCKET when the management API reveals it."""
    import urllib3

    try:
        response = urllib3.PoolManager().request(
            "GET",
            f"https://api.runpod.io/v2/serverless/{endpoint}",
            headers={"Authorization": f"Bearer {token}"},
            timeout=urllib3.Timeout(total=5),
            retries=False,
        )
        if response.status != 200:
            return None
        data = json.loads(response.data)
        env = data.get("env") if isinstance(data, dict) else None
        return env.get("SIMDPS_R2_BUCKET") if isinstance(env, dict) else None
    except Exception:
        return None
