"""Fault injection at each coordinator write boundary, without cloud credentials."""

from copy import deepcopy
from importlib import import_module
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest


LAMBDA_IMAGE = "ecr.example/worker@sha256:" + "1" * 64
GPU_IMAGE = "ghcr.io/example/worker@sha256:" + "2" * 64
NEXT_LAMBDA = "ecr.example/worker@sha256:" + "3" * 64
NEXT_GPU = "ghcr.io/example/worker@sha256:" + "4" * 64
BASE_MODAL = {"version": "v1", "tag": "", "image_id": "im-1", "startup_timeout": 600}


class RunnerTerminated(BaseException):
    pass


@pytest.fixture
def release(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "deploy"))
    module = import_module("standard_glue_release")
    monkeypatch.setattr(module, "fresh", Mock())
    monkeypatch.setattr(module, "provider_smoke", Mock())
    return module


@pytest.fixture
def stack(release):
    config = {"Timeout": 900}
    baseline = {
        "checkout": "a" * 40,
        "lambda": {
            "version": "1",
            "image": LAMBDA_IMAGE,
            "source": "b" * 40,
            "config": release.config_revision(config),
        },
        "runpod": {"image": GPU_IMAGE, "source": "c" * 40},
        "modal": {"image": GPU_IMAGE, "source": "d" * 40, "live": BASE_MODAL},
    }
    next_artifacts = release.Artifacts(
        "e" * 40,
        "f" * 40,
        NEXT_LAMBDA,
        "3" * 40,
        "7" * 40,
        NEXT_GPU,
    )
    state = {"closed": False, "verified": baseline, "pending_release_id": None}
    baseline_modal = {**BASE_MODAL, "tag": release.checksum(["d" * 40, GPU_IMAGE, 600])[:48]}
    baseline["modal"]["live"] = baseline_modal
    observed = {
        "lambda": deepcopy(baseline["lambda"]),
        "modal": baseline_modal,
        "runpod": GPU_IMAGE,
    }
    writes, history, failures = [], [], {}
    journal = Mock()
    pending = {}
    controls = SimpleNamespace(terminate=None, fail=None, recovery_uncertain=False)

    def write(operation, apply=lambda: None):
        assert state["closed"]
        assert pending["intents"][-1] == {"operation": operation}
        writes.append(operation)
        apply()
        if controls.terminate == operation:
            raise RunnerTerminated(operation)
        if controls.fail == operation:
            raise release.ReleaseError(f"Lost response for {operation}")

    def begin(candidate, previous, fingerprint, status, closed=False):
        assert state["pending_release_id"] is None
        pending.update(
            id=1,
            candidate=deepcopy(candidate),
            previous=deepcopy(previous),
            fingerprint=fingerprint,
            status=status,
            intents=[],
        )
        state.update(closed=closed, pending_release_id=1)
        return 1

    def phase(release_id, status):
        assert state["pending_release_id"] == release_id
        state.update(closed=True)
        pending.update(status=status)

    def intent(release_id, operation):
        assert state["closed"] and state["pending_release_id"] == release_id
        pending["intents"].append({"operation": operation})

    def verify(manifest):
        for field in ("version", "image", "config"):
            assert observed["lambda"][field] == manifest["lambda"][field]
        assert observed["modal"]["tag"] == manifest["modal"]["live"]["tag"]
        assert observed["runpod"] == manifest["runpod"]["image"]
        if controls.recovery_uncertain:
            raise release.ReleaseError("Worker rollout could not be verified")

    def finish(release_id, status, verified):
        assert state["pending_release_id"] == release_id
        verify(verified)
        history.append(status)
        if status == "failed":
            fingerprint = pending["fingerprint"]
            failures[fingerprint] = failures.get(fingerprint, 0) + 1
        state.update(closed=False, verified=deepcopy(verified), pending_release_id=None)

    journal.state.side_effect = lambda: state
    journal.migrated.return_value = True
    journal.active.return_value = False
    journal.pending.side_effect = lambda _state: deepcopy(pending)
    journal.begin.side_effect = begin
    journal.phase.side_effect = phase
    journal.intent.side_effect = intent
    journal.finish.side_effect = finish
    journal.attempts.side_effect = lambda fingerprint: failures.get(fingerprint, 0)

    targets = Mock(settings={})
    targets.verify.side_effect = verify
    targets.observed.side_effect = lambda: deepcopy(observed)
    targets.runpod.idle.return_value = True
    targets.modal.idle.return_value = True
    targets.runpod.workers_current.side_effect = lambda image: observed["runpod"] == image
    targets.lambda_.desired_config.return_value = config

    def prepare(_component, _config, record):
        for operation in ("lambda.code", "lambda.configuration", "lambda.publish"):
            record(operation)
            write(operation)
        return "2"

    def switch(version):
        component = (
            baseline["lambda"]
            if version == "1"
            else {
                "version": version,
                "image": NEXT_LAMBDA,
                "config": release.config_revision(config),
            }
        )
        write(
            "restore.lambda.alias" if version == "1" else "lambda.alias",
            lambda: observed.update(lambda_=component),
        )
        observed["lambda"] = observed.pop("lambda_")

    def alias_write(version):
        # The remote write is durable even when the runner is killed before acknowledgement.
        try:
            switch(version)
        finally:
            if "lambda_" in observed:
                observed["lambda"] = observed.pop("lambda_")

    def deploy_modal(component):
        deployment = {**BASE_MODAL, "version": "v2", "tag": component["tag"], "image_id": "im-2"}
        write("modal.deploy", lambda: observed.update(modal=deployment))
        return deployment

    def restore_modal(component):
        value = {**component["live"], "version": "v3"}
        write("restore.modal", lambda: observed.update(modal=value))
        return value

    targets.lambda_.prepare.side_effect = prepare
    targets.lambda_.switch.side_effect = alias_write
    targets.runpod.deploy.side_effect = lambda image: write(
        "restore.runpod" if image == GPU_IMAGE else "runpod.image",
        lambda: observed.update(runpod=image),
    )
    targets.modal.deploy.side_effect = deploy_modal
    targets.modal.restore.side_effect = restore_modal
    targets.modal.live.side_effect = lambda: deepcopy(observed["modal"])
    coordinator = release.Coordinator(journal, targets, Mock(), {})
    coordinator.verify_candidate_in_staging = Mock()
    return SimpleNamespace(
        coordinator=coordinator,
        journal=journal,
        targets=targets,
        baseline=baseline,
        state=state,
        observed=observed,
        writes=writes,
        history=history,
        artifacts=next_artifacts,
        controls=controls,
    )


@pytest.mark.parametrize(
    "change,operations",
    [
        ("lambda", ["lambda.code", "lambda.configuration", "lambda.publish", "lambda.alias"]),
        ("gpu", ["runpod.image", "modal.deploy"]),
        (
            "both",
            [
                "lambda.code",
                "lambda.configuration",
                "lambda.publish",
                "runpod.image",
                "modal.deploy",
                "lambda.alias",
            ],
        ),
    ],
)
def test_promotes_only_changed_components(release, stack, change, operations):
    from dataclasses import replace

    artifacts = stack.artifacts
    if change == "lambda":
        artifacts = replace(artifacts, gpu_source="c" * 40, modal_source="d" * 40, gpu_image="")
    if change == "gpu":
        artifacts = replace(artifacts, lambda_source="b" * 40, lambda_image="")
    stack.coordinator.promote(artifacts)
    assert stack.writes == operations
    assert stack.history == ["verified"]
    assert not stack.state["closed"]
    candidate, _config = stack.coordinator.verify_candidate_in_staging.call_args.args
    assert candidate["lambda"]["image"] == (LAMBDA_IMAGE if change == "gpu" else NEXT_LAMBDA)
    assert candidate["runpod"]["image"] == (GPU_IMAGE if change == "lambda" else NEXT_GPU)
    assert release.provider_smoke.call_count == 2


@pytest.mark.parametrize(
    "operation",
    [
        "lambda.code",
        "lambda.configuration",
        "lambda.publish",
        "runpod.image",
        "modal.deploy",
        "lambda.alias",
    ],
)
def test_recovers_after_runner_termination_at_each_write(release, stack, operation):
    stack.controls.terminate = operation
    with pytest.raises(RunnerTerminated):
        stack.coordinator.promote(stack.artifacts)
    assert stack.state["closed"]
    assert stack.state["verified"] == stack.baseline
    stack.controls.terminate = None
    release.Coordinator(stack.journal, stack.targets, None, {}).recover()
    assert not stack.state["closed"]
    assert stack.history == ["failed"]
    assert stack.state["verified"]["lambda"] == stack.baseline["lambda"]
    assert stack.state["verified"]["runpod"] == stack.baseline["runpod"]
    assert stack.state["verified"]["modal"]["live"]["image_id"] == BASE_MODAL["image_id"]


def test_stale_build_cannot_pause_or_write(release, stack):
    release.fresh.side_effect = [None, release.Deferred("main moved")]
    with pytest.raises(release.Deferred):
        stack.coordinator.promote(stack.artifacts)
    assert not stack.state["closed"]
    assert stack.history == ["deferred"]
    assert stack.writes == []


def test_drain_timeout_reopens_the_previous_release(release, stack):
    stack.coordinator.drain = Mock(side_effect=release.ReleaseError("Drain timed out"))
    with pytest.raises(release.ReleaseError, match="Drain timed out"):
        stack.coordinator.promote(stack.artifacts)
    assert stack.state["verified"] == stack.baseline
    assert not stack.state["closed"]
    assert stack.writes == []


def test_staging_failure_does_not_touch_production(release, stack):
    stack.coordinator.verify_candidate_in_staging.side_effect = release.ReleaseError(
        "Staging failed"
    )
    with pytest.raises(release.ReleaseError, match="Staging failed"):
        stack.coordinator.promote(stack.artifacts)
    assert stack.state["verified"] == stack.baseline
    assert stack.history == ["failed"]
    assert stack.writes == []


def test_smoke_failure_restores_both_providers(release, stack):
    release.provider_smoke.side_effect = [release.ReleaseError("Smoke failed"), None, None]
    with pytest.raises(release.ReleaseError, match="Smoke failed"):
        stack.coordinator.promote(stack.artifacts)
    assert stack.writes[-2:] == ["restore.runpod", "restore.modal"]
    assert not stack.state["closed"]


def test_failed_alias_acknowledgement_restores_the_old_version_and_quarantines(release, stack):
    stack.controls.fail = "lambda.alias"
    for _ in range(3):
        with pytest.raises(release.ReleaseError, match="Lost response"):
            stack.coordinator.promote(stack.artifacts)
        assert stack.writes[-1] == "restore.lambda.alias"
        assert not stack.state["closed"]
    with pytest.raises(release.ReleaseError, match="quarantined"):
        stack.coordinator.promote(stack.artifacts)
    assert stack.history == ["failed"] * 3


def test_uncertain_restoration_keeps_gate_closed_until_reconciliation(release, stack):
    stack.controls.terminate = "runpod.image"
    with pytest.raises(RunnerTerminated):
        stack.coordinator.promote(stack.artifacts)
    stack.controls.terminate = None
    stack.controls.recovery_uncertain = True
    with pytest.raises(release.ReleaseError):
        stack.coordinator.recover()
    assert stack.state["closed"]
    stack.controls.recovery_uncertain = False
    stack.coordinator.recover()
    assert not stack.state["closed"]


def test_seed_freezes_the_code_already_serving_unqualified_traffic(release, stack):
    baseline = deepcopy(stack.baseline)
    baseline["lambda"]["version"] = "$LATEST"
    journal = Mock()
    targets = Mock()
    targets.lambda_.identity.return_value = {
        key: baseline["lambda"][key] for key in ("version", "image", "config")
    }
    targets.lambda_.prepare.return_value = "8"

    coordinator = release.Coordinator(journal, targets, None, {})
    coordinator.finish_seed(1, baseline)

    frozen = journal.save_candidate.call_args.args[1]
    assert frozen["lambda"]["version"] == "8"
    assert frozen["lambda"]["image"] == baseline["lambda"]["image"]
    assert frozen["lambda"]["config"] == baseline["lambda"]["config"]
    assert targets.lambda_.seed_bindings.call_args.args[0]["version"] == "8"
    journal.finish.assert_called_once_with(1, "verified", frozen)


def test_promotion_without_staging_requires_opt_in(release, stack, monkeypatch):
    monkeypatch.delenv("RELEASE_UNSTAGED", raising=False)
    stack.coordinator.staging = None
    with pytest.raises(release.ReleaseError, match="GLUE_UNSTAGED_RELEASES"):
        stack.coordinator.promote(stack.artifacts)
    stack.coordinator.verify_candidate_in_staging.assert_not_called()
    assert stack.writes == []
    assert stack.history == []
    assert stack.state["pending_release_id"] is None


def test_unstaged_promotion_skips_staging_verification(release, stack, monkeypatch):
    from dataclasses import replace

    monkeypatch.setenv("RELEASE_UNSTAGED", "true")
    stack.coordinator.staging = None
    artifacts = replace(stack.artifacts, gpu_source="c" * 40, modal_source="d" * 40, gpu_image="")
    stack.coordinator.promote(artifacts)
    stack.coordinator.verify_candidate_in_staging.assert_not_called()
    assert stack.writes == [
        "lambda.code",
        "lambda.configuration",
        "lambda.publish",
        "lambda.alias",
    ]
    assert stack.history == ["verified"]
    assert stack.state["verified"]["staging"] == {
        "verified": False,
        "reason": "not-configured",
    }
    assert release.provider_smoke.call_count == 2


def test_modal_tag_drift_redeploys_instead_of_rolling_back(release, stack):
    """A deploy outside the coordinator (same source and image) moves the tag."""
    from dataclasses import replace

    artifacts = replace(
        stack.artifacts,
        lambda_source="b" * 40,
        lambda_image="",
        gpu_source="c" * 40,
        modal_source="d" * 40,
        gpu_image="",
    )
    stack.observed["modal"].update(tag="f" * 48, version="v9")
    stack.coordinator.promote(artifacts)
    assert stack.writes == ["modal.deploy"]
    assert stack.history == ["verified"]
    assert not stack.state["closed"]


def test_drift_recovery_skips_the_modal_rollback_when_the_tag_matches(release, stack):
    """A redeploy that keeps the tag is not provider drift for recovery purposes."""
    stack.observed["modal"].update(version="v9", image_id="im-9")
    stack.controls.recovery_uncertain = True
    with pytest.raises(release.ReleaseError):
        stack.coordinator.recover()
    assert stack.writes == []


def test_target_verify_tolerates_modal_runtime_drift_but_requires_the_tag(release):
    from importlib import import_module

    targets_module = import_module("standard_glue_targets")
    targets = targets_module.Targets.__new__(targets_module.Targets)
    release_row = {
        "lambda": {"version": "1", "image": LAMBDA_IMAGE, "config": {"Timeout": 900}},
        "modal": {"live": {**BASE_MODAL, "tag": "t" * 48}},
        "runpod": {"image": GPU_IMAGE},
    }
    observed = {
        "lambda": deepcopy(release_row["lambda"]),
        "modal": {
            **BASE_MODAL,
            "tag": "t" * 48,
            "version": "v9",
            "image_id": "im-9",
            "startup_timeout": 0,
        },
        "runpod": GPU_IMAGE,
    }
    targets.lambda_ = Mock(verify_bindings=Mock())
    targets.observed = Mock(return_value=observed)
    targets.runpod = Mock(workers_current=Mock(return_value=True))
    targets.verify(release_row)
    observed["modal"]["tag"] = "u" * 48
    with pytest.raises(targets_module.ReleaseError, match="Modal"):
        targets.verify(release_row)


def test_modal_rollback_failure_names_the_remediation(release):
    import subprocess
    from importlib import import_module

    targets_module = import_module("standard_glue_targets")
    target = targets_module.ModalTarget.__new__(targets_module.ModalTarget)
    target.environment = "glue-production"
    target.cli = Mock(side_effect=subprocess.CalledProcessError(1, "modal"))
    with pytest.raises(targets_module.ReleaseError, match="rollback|unavailable"):
        target.restore({"live": {"version": "v1", "tag": "t" * 48}})
