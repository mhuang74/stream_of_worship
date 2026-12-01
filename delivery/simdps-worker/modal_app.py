"""Production Modal entry point for the shared SimDPS image."""

import os
import re

import modal

# Shared SimDPS execution budget. Keep in step with the RunPod
# executionTimeout and the derived staleness window:
#   STALE_SECONDS = PROVIDER_SECONDS + RUNPOD_STARTUP_SECONDS + 300
#   PRESIGN_SECONDS = 3600 > the RunPod 3_060_000 ms TTL and STALE_SECONDS
EXECUTION_SECONDS = 300
PROVIDER_SECONDS = 1800
RUNPOD_STARTUP_SECONDS = 600
STALE_SECONDS = PROVIDER_SECONDS + RUNPOD_STARTUP_SECONDS + 300  # 2700

# The coordinator deploys with SIMDPS_STARTUP_TIMEOUT_SECONDS=600 and folds that value into
# the release tag, so the tag, not the runtime handle, is what identifies the deployment:
# `GlueSampler.sample.info()` reports startup_timeout=0 whatever this class configures.
try:
    startup_timeout_seconds = int(os.environ.get("SIMDPS_STARTUP_TIMEOUT_SECONDS", "300"))
except ValueError:
    startup_timeout_seconds = 0
if not 1 <= startup_timeout_seconds <= 3600:
    raise ValueError("SIMDPS_STARTUP_TIMEOUT_SECONDS must be between 1 and 3600")

# Modal re-imports this module in a container that already has the deployed image.
image = None
if modal.is_local():
    image_ref = os.environ.get("SIMDPS_IMAGE", "")
    if not re.fullmatch(r"[^@\s]+@sha256:[a-f0-9]{64}", image_ref):
        raise ValueError(
            "Set SIMDPS_IMAGE to an immutable image reference (<image>@sha256:<digest>)"
        )
    if startup_timeout_seconds != 600:
        # The Standard Glue release tag asserts a 600 s startup budget. Nothing can
        # observe the deployed value afterwards, so refuse to deploy with a different one.
        raise ValueError(
            "Set SIMDPS_STARTUP_TIMEOUT_SECONDS=600: the release tag asserts that startup budget"
        )

    registry_secret_name = os.environ.get("SIMDPS_MODAL_REGISTRY_SECRET")
    image = modal.Image.from_registry(
        image_ref,
        secret=modal.Secret.from_name(registry_secret_name) if registry_secret_name else None,
        setup_dockerfile_commands=[
            "ENTRYPOINT []",
            "RUN uv pip install --python /opt/env/bin/python pip==25.3",
            "ENV PYTHONPATH=/worker",
        ],
    ).env({"SIMDPS_RELEASE_TAG": os.environ.get("SIMDPS_RELEASE_TAG", "")})

app = modal.App("sow-glue-simdps")


@app.cls(
    image=image,
    gpu="L4",
    min_containers=0,
    max_containers=2,
    timeout=EXECUTION_SECONDS,
    startup_timeout=startup_timeout_seconds,
    retries=0,
    secrets=[modal.Secret.from_name("sow-glue-simdps-r2")],
)
class GlueSampler:
    @modal.enter()
    def load(self):
        from handler import configured_handler, load_sampler
        from simdps_audio import STALE_SECONDS as image_stale_seconds

        if image_stale_seconds != STALE_SECONDS:
            raise RuntimeError(
                "SimDPS image STALE_SECONDS is "
                f"{image_stale_seconds}, expected derived {STALE_SECONDS}"
            )

        self.handle = configured_handler(*load_sampler())

    @modal.method()
    def sample(self, payload):
        result = self.handle({"input": payload})
        release_tag = os.environ.get("SIMDPS_RELEASE_TAG")
        if release_tag:
            result["release_tag"] = release_tag
        return result
