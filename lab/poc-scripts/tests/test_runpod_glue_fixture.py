"""Offline tests of the fixture's staging-bucket choice and POC prefix cleanup."""

import pytest

import poc_staging

CATALOG_ERROR = "Set SIMDPS_POC_R2_BUCKET to a bucket distinct from SOW_R2_BUCKET."


@pytest.mark.parametrize(
    "environ, expected",
    [
        ({"SOW_R2_BUCKET": "catalog", "SIMDPS_POC_ALLOW_CATALOG": "1"}, ("catalog", None)),
        ({"SOW_R2_BUCKET": "catalog"}, (None, CATALOG_ERROR)),
        (
            {"SOW_R2_BUCKET": "catalog", "SIMDPS_POC_R2_BUCKET": "sow-simdps"},
            ("sow-simdps", None),
        ),
        (
            {"SOW_R2_BUCKET": "catalog", "SIMDPS_POC_R2_BUCKET": "Catalog"},
            (None, CATALOG_ERROR),
        ),
        ({"SIMDPS_POC_R2_BUCKET": "sow-simdps"}, (None, CATALOG_ERROR)),
        ({"SIMDPS_POC_ALLOW_CATALOG": "1"}, (None, "SOW_R2_BUCKET is required")),
        ({"SOW_R2_BUCKET": "catalog", "SIMDPS_POC_ALLOW_CATALOG": "0"}, (None, CATALOG_ERROR)),
    ],
)
def test_select_staging_bucket(environ, expected):
    bucket, error = poc_staging.select_staging_bucket(environ)
    if expected[1] is None:
        assert (bucket, error) == expected
    else:
        assert bucket is None
        assert error.startswith(expected[1])


@pytest.mark.parametrize(
    "prefix, accepted",
    [
        ("glue-simdps-tmp/poc/0f2b6f6a-1f3a-4a8f-9c7a-2d1b0e5f6a7b", True),
        ("glue-simdps-tmp/15/0f2b6f6a-1f3a-4a8f-9c7a-2d1b0e5f6a7b", False),
        ("glue-simdps-tmp/poc/../x", False),
        ("glue-simdps-tmp/poc", False),
        ("glue-simdps-tmp/poc/0f2b6f6a-1f3a-4a8f-9c7a-2d1b0e5f6a7b/extra", False),
    ],
)
def test_poc_prefix_shape(prefix, accepted):
    assert bool(poc_staging.POC_PREFIX.fullmatch(prefix)) is accepted


class FakeR2:
    def __init__(self, keys):
        self.bucket_name = "catalog"
        self.deleted = []
        self.listed = []
        self.client = self
        self._keys = keys

    def get_paginator(self, name):
        assert name == "list_objects_v2"
        outer = self

        class Paginator:
            def paginate(self, **kwargs):
                outer.listed.append(kwargs)
                return [{"Contents": [{"Key": key} for key in outer._keys]}]

        return Paginator()

    def delete_objects(self, **kwargs):
        assert kwargs["Bucket"] == self.bucket_name
        assert kwargs["Delete"]["Quiet"] is True
        self.deleted.extend(obj["Key"] for obj in kwargs["Delete"]["Objects"])


def test_cleanup_prefix_deletes_only_its_own_objects():
    prefix = "glue-simdps-tmp/poc/0f2b6f6a-1f3a-4a8f-9c7a-2d1b0e5f6a7b"
    wanted = [f"{prefix}/inputs/montage.flac", f"{prefix}/result.wav"]
    r2 = FakeR2(
        wanted
        + [
            f"{prefix}x/decoy.flac",
            "glue-simdps-tmp/poc/1a2b3c4d-0000-4000-8000-00000000abcd/result.wav",
            "glue-simdps-tmp/15/job/result.wav",
        ]
    )

    poc_staging.cleanup_prefix(r2, prefix)

    assert sorted(r2.deleted) == sorted(wanted)
    assert [call["Prefix"] for call in r2.listed] == [f"{prefix}/"]


def test_cleanup_refuses_a_non_poc_prefix(capsys):
    r2 = FakeR2(["glue-simdps-tmp/15/job/result.wav"])

    poc_staging.cleanup_prefix(r2, "glue-simdps-tmp/15/job")

    assert r2.deleted == [] and r2.listed == []
    assert "refusing to clean unexpected prefix" in capsys.readouterr().err
