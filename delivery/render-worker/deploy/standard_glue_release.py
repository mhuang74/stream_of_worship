"""Coordinate, journal and reconcile one Standard Glue release at a time."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

import psycopg2
from psycopg2.extras import Json, RealDictCursor

from standard_glue_smoke import provider_smoke, verify_staging
from standard_glue_targets import (
    ROOT,
    PROVIDER_ENV,
    ReleaseError,
    Targets,
    checksum,
    config_revision,
    database_identity,
    digest_ref,
    git,
    require,
    wait_until,
)

LOCK_KEY = 0x534F57474C554532
DRAIN_SECONDS = 90 * 60


class Deferred(ReleaseError):
    pass


class Journal:
    def __init__(self, conn):
        self.conn = conn
        self.conn.autocommit = True

    def get(self, sql, *params):
        with self.conn.cursor(cursor_factory=RealDictCursor) as cursor:
            cursor.execute(sql, params)
            return cursor.fetchone() if cursor.description else None

    def lock(self):
        return self.get("SELECT pg_try_advisory_lock(%s) AS held", LOCK_KEY)["held"]

    def state(self):
        return self.get("SELECT * FROM glue_standard_admission WHERE id = 1")

    def pending(self, state):
        row = self.get(
            "SELECT * FROM glue_standard_releases WHERE id = %s", state["pending_release_id"]
        )
        require(row is not None, "Pending release is missing from the journal")
        return row

    def attempts(self, fingerprint):
        return self.get(
            "SELECT count(*) AS attempts FROM glue_standard_releases "
            "WHERE fingerprint = %s AND status = 'failed'",
            fingerprint,
        )["attempts"]

    def begin(self, candidate, previous, fingerprint, status, *, closed=False):
        with self.conn:
            row = self.get(
                "INSERT INTO glue_standard_releases (candidate, previous, fingerprint, status) "
                "VALUES (%s, %s, %s, %s) RETURNING id",
                Json(candidate),
                Json(previous),
                fingerprint,
                status,
            )
            release_id = row["id"]
            result = self.get(
                "UPDATE glue_standard_admission SET pending_release_id = %s, closed = %s "
                "WHERE id = 1 AND pending_release_id IS NULL RETURNING id",
                release_id,
                closed,
            )
            require(result, "Another Standard Glue release is pending")
        return release_id

    def phase(self, release_id, status, *, closed=True):
        with self.conn:
            self.get(
                "UPDATE glue_standard_releases SET status = %s WHERE id = %s", status, release_id
            )
            result = self.get(
                "UPDATE glue_standard_admission SET closed = %s WHERE id = 1 "
                "AND pending_release_id = %s RETURNING id",
                closed,
                release_id,
            )
            require(result, "Standard Glue admission no longer belongs to the release")

    def intent(self, release_id, operation):
        result = self.get(
            "UPDATE glue_standard_releases SET intents = intents || %s::jsonb "
            "WHERE id = (SELECT pending_release_id FROM glue_standard_admission "
            "WHERE id = 1 AND closed) AND id = %s RETURNING id",
            Json([{"operation": operation, "at": datetime.now(timezone.utc).isoformat()}]),
            release_id,
        )
        require(result, "Release write attempted without a closed gate and active journal")
        print(f"Release {release_id} write intent {operation}", flush=True)

    def save_candidate(self, release_id, candidate):
        self.get(
            "UPDATE glue_standard_releases SET candidate = %s WHERE id = %s",
            Json(candidate),
            release_id,
        )

    def finish(self, release_id, status, verified):
        with self.conn:
            self.get(
                "UPDATE glue_standard_releases SET status = %s, finished_at = now() WHERE id = %s",
                status,
                release_id,
            )
            result = self.get(
                "UPDATE glue_standard_admission SET verified = %s, closed = false, "
                "pending_release_id = NULL WHERE id = 1 AND pending_release_id = %s RETURNING id",
                Json(verified),
                release_id,
            )
            require(result, "Could not atomically record verification and reopen admission")

    def active(self):
        return self.get(
            "SELECT EXISTS (SELECT 1 FROM glue_jobs WHERE active AND mode = 'standard') AS active",
        )["active"]

    def migrated(self):
        folder = ROOT / "delivery/webapp/drizzle"
        entries = json.loads((folder / "meta/_journal.json").read_text())["entries"]
        expected = {
            hashlib.sha256((folder / f"{row['tag']}.sql").read_bytes()).hexdigest()
            for row in entries
            if row["idx"] >= 35
        }
        with self.conn.cursor() as cursor:
            cursor.execute("SELECT hash FROM drizzle.__drizzle_migrations")
            return expected <= {row[0] for row in cursor.fetchall()}


@dataclass(frozen=True)
class Artifacts:
    checkout: str
    lambda_source: str
    lambda_image: str
    modal_source: str
    gpu_source: str
    gpu_image: str

    @classmethod
    def from_env(cls):
        return cls(
            *(
                os.environ.get(key, "")
                for key in (
                    "RELEASE_CHECKOUT",
                    "RELEASE_LAMBDA_SOURCE",
                    "RELEASE_LAMBDA_IMAGE",
                    "RELEASE_MODAL_SOURCE",
                    "RELEASE_GPU_SOURCE",
                    "RELEASE_GPU_IMAGE",
                )
            )
        )


def fresh(checkout):
    if (
        git("rev-parse", "HEAD") != checkout
        or git(
            "ls-remote",
            "--exit-code",
            "origin",
            "refs/heads/main",
        ).split()[0]
        != checkout
    ):
        raise Deferred("main moved during release preparation")


def choose_image(previous, source, built):
    return previous["image"] if source == previous["source"] else digest_ref(built)


class Coordinator:
    def __init__(self, journal, targets, staging, overrides):
        self.journal = journal
        self.target = targets
        self.staging = staging
        self.overrides = overrides

    def intent(self, release_id):
        return lambda operation: self.journal.intent(release_id, operation)

    def drain(self):
        wait_until(
            lambda: not self.journal.active()
            and self.target.modal.idle()
            and self.target.runpod.idle(),
            DRAIN_SECONDS,
            "Standard jobs and provider queues did not drain in 90 minutes",
            interval=15,
        )

    def seed(self, seed):
        require(self.journal.migrated(), "Database migrations have not reached this checkout")
        state = self.journal.state()
        require(
            state["verified"] is None and not state["closed"], "Standard Glue is already seeded"
        )
        for name in ("checkout", "lambda_source", "gpu_source", "modal_source"):
            revision = seed[name]
            require(re.fullmatch(r"[0-9a-f]{40}", revision), "Invalid seed source revision")
            git("merge-base", "--is-ancestor", revision, "HEAD")
        image = digest_ref(seed["gpu_image"])
        version = seed["lambda_version"]
        require(
            isinstance(version, str) and (version.isdecimal() or version == "$LATEST"),
            "Seed requires a published version or the live unqualified Lambda",
        )
        live = self.target.modal.live()
        require(
            live["version"] == seed["modal_version"] and live["image_id"] == seed["modal_image_id"],
            "Modal deployment and image ID did not match the attested seed",
        )
        require(self.target.runpod.workers_current(image), "RunPod does not match the seed image")
        identity = self.target.lambda_.identity(version)
        self.target.lambda_.validate_seed_bindings(identity)
        self.target.lambda_.desired_config(version, {}, self.target.settings)
        baseline = {
            "checkout": seed["checkout"],
            "lambda": {**identity, "source": seed["lambda_source"]},
            "runpod": {"source": seed["gpu_source"], "image": image},
            "modal": {"source": seed["modal_source"], "image": image, "live": live},
        }
        release_id = self.journal.begin(baseline, {}, checksum(baseline), "promoting", closed=True)
        self.finish_seed(release_id, baseline)

    def finish_seed(self, release_id, baseline):
        component = baseline["lambda"]
        if component["version"] == "$LATEST":
            # Install an immutable version of the code and configuration already
            # serving unqualified traffic. This also resumes a lost publish response.
            observed = self.target.lambda_.identity("$LATEST")
            require(
                all(observed[key] == component[key] for key in ("image", "config")),
                "Unqualified Lambda changed during seed",
            )
            config = self.target.lambda_.configuration("$LATEST")
            version = self.target.lambda_.prepare(component, config, self.intent(release_id))
            component = {**component, "version": version}
            baseline = {**baseline, "lambda": component}
            self.journal.save_candidate(release_id, baseline)
        self.target.lambda_.seed_bindings(
            {key: baseline["lambda"][key] for key in ("version", "image", "config")},
            self.intent(release_id),
        )
        self.target.verify(baseline)
        for provider in ("modal", "runpod"):
            provider_smoke(self.target, baseline["lambda"]["version"], provider)
        self.target.verify(baseline)
        self.journal.finish(release_id, "verified", baseline)

    def recover(self):
        state = self.journal.state()
        previous = state["verified"]
        if not state["pending_release_id"]:
            if previous:
                try:
                    self.target.verify(previous)
                except Exception:
                    # A failed live inspection is itself uncertainty. Persist the closed gate
                    # before another component can be promoted.
                    release_id = self.journal.begin(
                        previous, previous, "drift", "recovering", closed=True
                    )
                    self.restore(release_id, previous)
            return
        row = self.journal.pending(state)
        if not row["previous"]:
            self.finish_seed(row["id"], row["candidate"])
            return
        require(previous == row["previous"], "Pending release rollback record disagrees with gate")
        if row["status"] in ("staging", "draining") and not row["intents"]:
            try:
                self.target.verify(previous)
            except Exception:
                self.restore(row["id"], previous)
            else:
                status = "failed" if row["status"] == "staging" else "deferred"
                self.journal.finish(row["id"], status, previous)
            return
        self.restore(row["id"], previous)

    def restore(self, release_id, previous, failure_status="failed"):
        self.journal.phase(release_id, "recovering")
        intent = self.intent(release_id)
        observed = self.target.observed()
        restored = {**previous, "modal": {**previous["modal"]}}
        image = previous["runpod"]["image"]
        # A failed smoke can leave a GPU request running. Give it time to finish
        # before restoring the provider, and keep admission closed on timeout.
        wait_until(
            lambda: self.target.modal.idle() and self.target.runpod.idle(),
            960,
            "Provider queues did not drain for recovery",
        )
        if observed["runpod"] != image:
            intent("restore.runpod")
            self.target.runpod.deploy(image)
        else:
            wait_until(
                lambda: self.target.runpod.workers_current(image),
                900,
                "Restored RunPod workers did not converge",
            )
        if observed["modal"]["tag"] != previous["modal"]["live"]["tag"]:
            intent("restore.modal")
            restored["modal"]["live"] = self.target.modal.restore(previous["modal"])
        if observed["lambda"]["version"] != previous["lambda"]["version"]:
            intent("restore.lambda.alias")
            self.target.lambda_.switch(previous["lambda"]["version"])
        self.target.verify(restored)
        for provider in ("modal", "runpod"):
            provider_smoke(
                self.target, previous["lambda"]["version"], provider, previous["modal"].get("tag")
            )
        self.target.verify(restored)
        self.journal.finish(release_id, failure_status, restored)

    def candidate(self, artifacts, previous):
        lambda_image = choose_image(
            previous["lambda"], artifacts.lambda_source, artifacts.lambda_image
        )
        gpu_image = choose_image(previous["runpod"], artifacts.gpu_source, artifacts.gpu_image)
        config = self.target.lambda_.desired_config(
            previous["lambda"]["version"],
            self.overrides,
            self.target.settings,
        )
        component = {
            "source": artifacts.lambda_source,
            "image": lambda_image,
            "config": config_revision(config),
            "version": previous["lambda"]["version"],
        }
        tag = checksum([artifacts.modal_source, gpu_image, 600])[:48]
        return {
            "checkout": artifacts.checkout,
            "lambda": component,
            "modal": {
                "source": artifacts.modal_source,
                "image": gpu_image,
                "tag": tag,
                "checkout": artifacts.checkout,
                "live": previous["modal"]["live"],
            },
            "runpod": {"source": artifacts.gpu_source, "image": gpu_image},
        }, config

    def verify_candidate_in_staging(self, candidate, config):
        targets = self.staging
        require(targets is not self.target, "Staging must be separate from the promotion target")
        stage_live = targets.lambda_.live()["version"]
        stage_env = targets.lambda_.configuration(stage_live)["Environment"]["Variables"]
        production_env = config["Environment"]["Variables"]
        require(
            targets.settings["lambda"] != self.target.settings["lambda"]
            and targets.runpod.endpoint != self.target.runpod.endpoint
            and targets.modal.environment != self.target.modal.environment
            and database_identity(stage_env["SOW_DATABASE_URL"])
            != database_identity(production_env["SOW_DATABASE_URL"])
            and stage_env["SOW_R2_BUCKET"] != production_env["SOW_R2_BUCKET"],
            "Staging Lambda, database, R2, Modal and RunPod must be isolated from production",
        )
        # Match the candidate provider behavior with staging-scoped credentials.
        secrets = {
            "SOW_ELEVENLABS_API_KEY",
            "MODAL_TOKEN_ID",
            "MODAL_TOKEN_SECRET",
            "RUNPOD_API_KEY",
        }
        overrides = {
            name: production_env[name] for name in PROVIDER_ENV - secrets if name in production_env
        }
        stage_config = targets.lambda_.desired_config(stage_live, overrides, targets.settings)
        component = {**candidate["lambda"], "config": config_revision(stage_config)}
        version = targets.lambda_.prepare(
            component,
            stage_config,
            lambda operation: print(
                f"Staging write {operation}",
                flush=True,
            ),
        )
        if targets.runpod.live() != candidate["runpod"]["image"]:
            targets.runpod.deploy(candidate["runpod"]["image"])
        if targets.modal.live()["tag"] != candidate["modal"]["tag"]:
            targets.modal.deploy(candidate["modal"])
        require(
            targets.runpod.workers_current(candidate["runpod"]["image"]),
            "Staging RunPod digest did not match",
        )
        # The staging sweeper may deliver polls before the runner's direct invoke.
        # Route those invocations through the exact candidate image too.
        if stage_live != version:
            targets.lambda_.switch(version)
        targets.lambda_.verify_bindings()
        verify_staging(targets, version, candidate["modal"]["tag"])

    def promote(self, artifacts, *, stage_only=False, exercise_rollback=False):
        previous = self.journal.state()["verified"]
        require(previous, "Seed and verify the current Standard Glue release first")
        require(self.journal.migrated(), "Database migrations have not reached this checkout")
        require(
            all(
                re.fullmatch(r"[0-9a-f]{40}", value)
                for value in (
                    artifacts.checkout,
                    artifacts.lambda_source,
                    artifacts.modal_source,
                    artifacts.gpu_source,
                )
            ),
            "Artifact source revisions are missing",
        )
        fresh(artifacts.checkout)
        candidate, config = self.candidate(artifacts, previous)
        lambda_changed = any(
            candidate["lambda"][field] != previous["lambda"][field] for field in ("image", "config")
        )
        runpod_changed = candidate["runpod"]["image"] != previous["runpod"]["image"]
        # The release tag is the Modal identity: it is the checksum of the Modal source,
        # the GPU image and the 600s startup timeout. Compare it against the live
        # deployment, so a redeploy triggered outside the coordinator (same source and
        # image, different tag) is repaired instead of being left for the unavailable
        # rollback path.
        live_modal = self.target.modal.live()
        modal_changed = live_modal["tag"] != candidate["modal"]["tag"]
        if not modal_changed:
            candidate["modal"]["live"] = live_modal
        if exercise_rollback:
            require(lambda_changed, "Rollback rehearsal needs a candidate with a different Lambda")
        if not any((lambda_changed, runpod_changed, modal_changed)) and not stage_only:
            print("Standard Glue already matches the verified release", flush=True)
            return
        fingerprint = checksum(
            [
                candidate["lambda"]["image"],
                candidate["lambda"]["config"],
                candidate["modal"]["tag"],
                candidate["runpod"]["image"],
            ]
        )
        require(self.journal.attempts(fingerprint) < 3, "Standard Glue candidate is quarantined")
        isolated = not stage_only and self.staging is not None and self.staging is not self.target
        if not stage_only and not isolated:
            require(
                unstaged_releases(),
                "GLUE_STAGING_CONFIG is required unless GLUE_UNSTAGED_RELEASES=true",
            )
            candidate = {
                **candidate,
                "staging": {"verified": False, "reason": "not-configured"},
            }
            print("::notice::Promoting without isolated staging verification", flush=True)
        release_id = self.journal.begin(candidate, previous, fingerprint, "staging")
        intent = self.intent(release_id)
        try:
            if isolated:
                self.verify_candidate_in_staging(candidate, config)
            fresh(artifacts.checkout)
        except Exception as exc:
            self.target.verify(previous)
            self.journal.finish(
                release_id, "deferred" if isinstance(exc, Deferred) else "failed", previous
            )
            raise

        self.journal.phase(release_id, "draining")
        try:
            self.drain()
            fresh(artifacts.checkout)
            self.target.verify(previous)
        except Exception:
            self.target.verify(previous)
            self.journal.finish(release_id, "deferred", previous)
            raise

        self.journal.phase(release_id, "promoting")
        try:
            if lambda_changed:
                candidate["lambda"]["version"] = self.target.lambda_.prepare(
                    candidate["lambda"],
                    config,
                    intent,
                )
            fresh(artifacts.checkout)
            if runpod_changed:
                intent("runpod.image")
                self.target.runpod.deploy(candidate["runpod"]["image"])
            if modal_changed:
                intent("modal.deploy")
                candidate["modal"]["live"] = self.target.modal.deploy(candidate["modal"])
            self.journal.save_candidate(release_id, candidate)
            for provider in ("runpod", "modal"):
                provider_smoke(
                    self.target, candidate["lambda"]["version"], provider, candidate["modal"]["tag"]
                )
            fresh(artifacts.checkout)
            if lambda_changed:
                intent("lambda.alias")
                self.target.lambda_.switch(candidate["lambda"]["version"])
            self.target.verify(candidate)
            if exercise_rollback:
                self.restore(release_id, previous, "deferred")
                print("Staging rollback verified after switching the candidate alias", flush=True)
                return
            fresh(artifacts.checkout)
            self.journal.finish(release_id, "verified", candidate)
        except Exception as exc:
            self.restore(
                release_id, previous, "deferred" if isinstance(exc, Deferred) else "failed"
            )
            raise

        if stage_only:
            verify_staging(self.target, candidate["lambda"]["version"], candidate["modal"]["tag"])


def env_json(name, default=None):
    value = os.environ.get(name)
    return json.loads(value) if value else default


def target_settings(name):
    config = env_json(f"GLUE_{name}_CONFIG")
    require(isinstance(config, dict), f"GLUE_{name}_CONFIG is required")
    if name == "PRODUCTION":
        require(
            config["lambda"] == "sow-glue-worker-standard"
            and config["modal_environment"] == "glue-production"
            and config["sweep"] == "sow-glue-sweep"
            and config.get("alert_topic")
            and Path(config["queue_url"]).name == "sow-glue-jobs",
            "Production Glue release targets must match their known names",
        )
    else:
        require(
            config["lambda"] != "sow-glue-worker-standard"
            and config["modal_environment"] not in ("glue-production", "main")
            and config["sweep"] != "sow-glue-sweep"
            and Path(config["queue_url"]).name != "sow-glue-jobs",
            "Staging release configuration points to a production target",
        )
    require(
        all(
            config.get("aws_credentials", {}).get(key)
            for key in (
                "aws_access_key_id",
                "aws_secret_access_key",
            )
        ),
        f"GLUE_{name}_CONFIG requires dedicated AWS deployment credentials",
    )
    require(
        "-pooler" not in (urlsplit(config["database_url"]).hostname or ""),
        "The release journal advisory lock requires a direct database connection",
    )
    return config


def optional_target(name):
    """Return a release target only when its JSON config is provisioned."""
    return Targets(target_settings(name)) if os.environ.get(f"GLUE_{name}_CONFIG") else None


def unstaged_releases():
    return os.environ.get("RELEASE_UNSTAGED") == "true"


def report_verified_artifacts(release):
    output = os.environ.get("GITHUB_OUTPUT")
    if release and output:
        with Path(output).open("a") as stream:
            for component, prefix in (("lambda", "lambda"), ("runpod", "gpu")):
                values = release[component]
                require(re.fullmatch(r"[a-f0-9]{40}", values["source"]), "Invalid verified source")
                stream.write(f"{prefix}_source={values['source']}\n")
                stream.write(f"{prefix}_image={digest_ref(values['image'])}\n")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "action", choices=("seed", "reconcile", "recovery-only", "rehearse", "rehearse-rollback")
    )
    parser.add_argument("--target", choices=("PRODUCTION", "STAGING"), default="PRODUCTION")
    args = parser.parse_args()
    require(
        args.action not in ("rehearse", "rehearse-rollback") or args.target == "STAGING",
        "Promotion rehearsal requires isolated staging",
    )
    if (
        args.action == "recovery-only"
        and os.environ.get("RELEASE_AUTOMATIC") == "true"
        and not os.environ.get(f"GLUE_{args.target}_CONFIG")
    ):
        print("Standard Glue release credentials are not provisioned", flush=True)
        return
    settings = target_settings(args.target)
    target = Targets(settings)
    with closing(
        psycopg2.connect(
            settings["database_url"],
            connect_timeout=10,
            keepalives=1,
            keepalives_idle=30,
            keepalives_interval=10,
            keepalives_count=3,
            options="-c statement_timeout=60000 -c idle_in_transaction_session_timeout=60000",
        )
    ) as conn:
        journal = Journal(conn)
        if not journal.lock():
            print("Another Standard Glue release holds the database lock", flush=True)
            return
        try:
            if args.action in ("reconcile", "rehearse", "rehearse-rollback"):
                fresh(Artifacts.from_env().checkout)
            coordinator = Coordinator(journal, target, None, settings.get("lambda_overrides", {}))
            coordinator.recover()
            if args.action == "recovery-only":
                report_verified_artifacts(journal.state()["verified"])
            elif args.action == "seed":
                if journal.state()["verified"] is None:
                    coordinator.seed(env_json("GLUE_RELEASE_SEED", {}))
            else:
                if args.action == "reconcile":
                    coordinator.staging = optional_target("STAGING")
                coordinator.promote(
                    Artifacts.from_env(),
                    stage_only=args.target == "STAGING",
                    exercise_rollback=args.action == "rehearse-rollback",
                )
        except Deferred as exc:
            print(f"::notice::{exc}", flush=True)
        except Exception as exc:
            message = str(exc) if isinstance(exc, ReleaseError) else type(exc).__name__
            print(f"::error::Standard Glue {args.action} failed: {message}", flush=True)
            try:
                closed = journal.state()["closed"]
            except Exception:
                closed = True
            if closed:
                print(
                    "::error::Standard Glue admission may remain closed. Recovery is pending.",
                    flush=True,
                )
                if settings.get("alert_topic"):
                    target.aws.client("sns").publish(
                        TopicArn=settings["alert_topic"],
                        Subject="Standard Glue recovery pending",
                        Message="Admission may remain closed. Inspect the release journal and "
                        f"{os.environ.get('GITHUB_SERVER_URL', '')}/"
                        f"{os.environ.get('GITHUB_REPOSITORY', '')}/actions/runs/"
                        f"{os.environ.get('GITHUB_RUN_ID', '')}",
                    )
            raise SystemExit(1) from None


if __name__ == "__main__":
    main()
