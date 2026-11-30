"""Write `stems/instrumental.flac` for every recording of a songset into the catalog.

The SimDPS Glue POC guides its latent search with the incoming song's
instrumental stem. This script produces that stem once per recording on the
deployed `sow-stems` Modal app, using the class defaults (the same vocal model
as `SOW_VOCAL_SEPARATION_MODEL`), and uploads it under the catalog key the
analysis service already uses.

Only `instrumental` is written. The analysis-service stem job additionally
requires `vocals`, so an instrumental alone never marks that job complete.

    set -a && . /opt/sow/.env && set +a
    uv run --project lab/poc-scripts --extra audio_inpaint \\
        python lab/poc-scripts/stems_for_songset.py --songset 2ZV5SHjAzw7ceJE-nREs2
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from collections.abc import Sequence
from pathlib import Path

import gen_glue_elevenlabs as glue

DEFAULT_SONGSET = "2ZV5SHjAzw7ceJE-nREs2"
DEFAULT_OUT_ROOT = Path(__file__).resolve().parent / "output" / "stems"
STEMS_APP = "sow-stems"
STEMS_CLASS = "StemSeparator"
INSTRUMENTAL_KEY = "{prefix}/stems/instrumental.flac"
AUDIO_KEY = "{prefix}/audio.mp3"
ENV_KEYS = tuple(key for key in glue.ENV_KEYS if key.startswith("SOW_"))


def parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--songset", default=DEFAULT_SONGSET)
    parser.add_argument("--out-root", type=Path, default=DEFAULT_OUT_ROOT)
    parser.add_argument("--force", action="store_true", help="rewrite stems that already exist")
    parser.add_argument("--dry-run", action="store_true", help="list the work without separating")
    return parser.parse_args(argv)


def load_configuration() -> None:
    glue.load_env_file(keys=ENV_KEYS)
    glue.require_env(ENV_KEYS)


def songset_prefixes(songset: str) -> list[str]:
    import psycopg

    try:
        with psycopg.connect(os.environ["SOW_DATABASE_URL"]) as conn:
            items, _ = glue.fetch_songset(conn, songset)
    except psycopg.Error:
        raise SystemExit("Could not read the songset from Postgres. Check SOW_DATABASE_URL.") from None
    return list(dict.fromkeys(item.hash_prefix for item in items))


def separator():
    import modal

    return modal.Cls.from_name(STEMS_APP, STEMS_CLASS)()


def separate(prefix: str, out_root: Path, r2, *, force: bool) -> None:
    """Separate once per recording; the local FLAC makes a failed upload retryable for free."""
    directory = out_root / "cache" / "stems" / prefix
    directory.mkdir(parents=True, exist_ok=True)
    stem = directory / "instrumental.flac"
    if force or not stem.is_file():
        source = directory / "audio.mp3"
        if not source.is_file():
            r2.download_file(AUDIO_KEY.format(prefix=prefix), source)
        request_id = f"stems-{prefix}-{int(time.time())}"
        result = separator().separate.remote(source.read_bytes(), "audio.mp3", request_id)
        data = result.get("instrumental") if isinstance(result, dict) else None
        if not data:
            raise SystemExit(f"{prefix}: the separator returned no instrumental stem")
        stem.write_bytes(data)
    else:
        print(f"reuse {stem}", flush=True)
    data = stem.read_bytes()
    r2.upload_bytes(INSTRUMENTAL_KEY.format(prefix=prefix), data, content_type="audio/flac")
    print(f"wrote {prefix}: {len(data):,} bytes", flush=True)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    load_configuration()

    from botocore.exceptions import BotoCoreError, ClientError
    from stream_of_worship.admin.services.r2 import R2Client

    try:
        r2 = R2Client(
            bucket=os.environ["SOW_R2_BUCKET"], endpoint_url=os.environ["SOW_R2_ENDPOINT_URL"]
        )
    except (BotoCoreError, ClientError, ValueError, RuntimeError):
        raise SystemExit("Could not configure catalog R2. Check the SOW_R2 settings.") from None

    prefixes = songset_prefixes(args.songset)
    print(f"Songset {args.songset} → {len(prefixes)} recording(s): {', '.join(prefixes)}")
    if args.dry_run:
        for prefix in prefixes:
            present = r2.file_exists(INSTRUMENTAL_KEY.format(prefix=prefix))
            print(f"  {prefix}: {'present' if present else 'missing'}")
        return 0

    written = skipped = 0
    failed: list[str] = []
    for prefix in prefixes:
        if not args.force and r2.file_exists(INSTRUMENTAL_KEY.format(prefix=prefix)):
            print(f"skip {prefix}: instrumental.flac present", flush=True)
            skipped += 1
            continue
        try:
            separate(prefix, args.out_root, r2, force=args.force)
        except (BotoCoreError, ClientError, OSError, RuntimeError, ValueError, SystemExit):
            print(f"failed {prefix}", file=sys.stderr, flush=True)
            failed.append(prefix)
        else:
            written += 1
    print(f"wrote {written}, skipped {skipped}")
    if failed:
        print(f"failed: {', '.join(failed)}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
