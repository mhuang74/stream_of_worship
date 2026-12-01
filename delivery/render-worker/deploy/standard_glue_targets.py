"""AWS, Modal and RunPod operations for the Standard Glue release coordinator."""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import time
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

import boto3
import modal
from botocore.config import Config
from botocore.exceptions import ClientError

ROOT = Path(__file__).resolve().parents[3]
MODAL_APP = "sow-glue-simdps"
MODAL_PATH = Path("delivery/simdps-worker/modal_app.py")

CONFIG_FIELDS = (
    "Architectures",
    "DeadLetterConfig",
    "Description",
    "Environment",
    "EphemeralStorage",
    "FileSystemConfigs",
    "ImageConfigResponse",
    "KMSKeyArn",
    "LoggingConfig",
    "MemorySize",
    "PackageType",
    "Role",
    "Timeout",
    "VpcConfig",
)
PROVIDER_ENV = {
    "SOW_ELEVENLABS_API_KEY",
    "RUNPOD_API_KEY",
    "MODAL_TOKEN_ID",
    "MODAL_TOKEN_SECRET",
    "SOW_GLUE_PROVIDER",
    "SOW_GLUE_ELEVENLABS_SECONDS",
    "SOW_GLUE_MODAL_HEDGE_SECONDS",
    "SOW_GLUE_SIMDPS_SECONDS",
}


class ReleaseError(RuntimeError):
    pass


def require(condition, message):
    if not condition:
        raise ReleaseError(message)


def checksum(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def digest_ref(value):
    require(
        isinstance(value, str) and re.fullmatch(r"[^@\s]+@sha256:[a-f0-9]{64}", value),
        "Expected an immutable image digest",
    )
    return value


def git(*args):
    return subprocess.check_output(["git", *args], cwd=ROOT, text=True).strip()


def wait_until(check, seconds, message, interval=10):
    deadline = time.monotonic() + seconds
    while True:
        result = check()
        if result:
            return result
        if time.monotonic() >= deadline:
            raise ReleaseError(message)
        time.sleep(min(interval, max(0, deadline - time.monotonic())))


def request_json(url, token, method="GET", body=None):
    data = None if body is None else json.dumps(body).encode()
    request = Request(
        url,
        data=data,
        method=method,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        },
    )
    try:
        with urlopen(request, timeout=25) as response:
            return json.load(response)
    except HTTPError as exc:
        raise ReleaseError(f"RunPod {method} returned HTTP {exc.code}") from None


def database_identity(dsn):
    url = urlsplit(dsn)
    return re.sub(r"-pooler(?=\.)", "", url.hostname or ""), url.port or 5432, url.path


def config_revision(config):
    return checksum({name: config.get(name) for name in CONFIG_FIELDS})


class LambdaTarget:
    def __init__(self, aws, settings):
        self.client = aws.client(
            "lambda",
            config=Config(
                connect_timeout=5,
                read_timeout=25,
                retries={"total_max_attempts": 1},
            ),
        )
        self.invoker = aws.client(
            "lambda",
            config=Config(
                connect_timeout=5,
                read_timeout=910,
                retries={"total_max_attempts": 1},
            ),
        )
        self.events = aws.client("events")
        self.sqs = aws.client("sqs")
        self.name = settings["lambda"]
        self.rule = settings["sweep"]
        self.queue = settings["queue_url"]

    def function(self, version):
        return self.client.get_function(FunctionName=self.name, Qualifier=version)

    def configuration(self, version):
        return self.function(version)["Configuration"]

    def identity(self, version):
        function = self.function(version)
        require(function["Configuration"]["State"] == "Active", "Lambda version is inactive")
        return {
            "version": version,
            "image": digest_ref(function["Code"]["ResolvedImageUri"]),
            "config": config_revision(function["Configuration"]),
        }

    def alias(self):
        return self.client.get_alias(FunctionName=self.name, Name="live")

    def live(self):
        alias = self.alias()
        require(
            not alias.get("RoutingConfig", {}).get("AdditionalVersionWeights"),
            "Standard Glue live alias has weighted routing",
        )
        return self.identity(alias["FunctionVersion"])

    def desired_config(self, version, overrides, settings):
        config = self.configuration(version)
        env = config["Environment"]["Variables"]
        require(
            set(overrides) <= PROVIDER_ENV
            and all(isinstance(value, str) and value for value in overrides.values()),
            "Invalid Standard Glue Lambda environment overrides",
        )
        env.update(overrides)
        require(
            config["Timeout"] == 900
            and config["MemorySize"] == 3008
            and config["EphemeralStorage"]["Size"] == 2048
            and not config.get("CapacityProviderConfig")
            and env["SOW_GLUE_SQS_QUEUE_URL"] == self.queue
            and env["MODAL_ENVIRONMENT"]
            == env["SOW_GLUE_MODAL_ENVIRONMENT"]
            == settings["modal_environment"]
            and env["RUNPOD_ENDPOINT_ID"] == settings["runpod_endpoint"]
            and database_identity(env["SOW_DATABASE_URL"])
            == database_identity(settings["database_url"])
            and all(
                env[k]
                for k in (
                    "MODAL_TOKEN_ID",
                    "MODAL_TOKEN_SECRET",
                    "RUNPOD_API_KEY",
                    "SOW_ELEVENLABS_API_KEY",
                )
            ),
            "Standard Glue Lambda routing or resource settings did not match the target",
        )
        try:
            elevenlabs = int(env.get("SOW_GLUE_ELEVENLABS_SECONDS", "60"))
            hedge = int(env.get("SOW_GLUE_MODAL_HEDGE_SECONDS", "180"))
            simdps = int(env.get("SOW_GLUE_SIMDPS_SECONDS", "300"))
        except ValueError:
            raise ReleaseError("Invalid Glue provider timing") from None
        require(
            min(elevenlabs, hedge, simdps) >= 1
            and elevenlabs + hedge + 360 + 60 + 40 <= 780
            and simdps * 2 + elevenlabs + 180 <= 900
            and env.get("SOW_GLUE_PROVIDER", "elevenlabs") in ("elevenlabs", "cascade", "simdps"),
            "Invalid Glue provider configuration",
        )
        return config

    def prepare(self, component, cfg, intent):
        image, revision = component["image"], component["config"]
        # Reuse a published version across attempts, including a lost publish acknowledgement.
        versions = self.client.get_paginator("list_versions_by_function")
        for page in versions.paginate(FunctionName=self.name):
            for item in reversed(page["Versions"]):
                version = item["Version"]
                if version.isdecimal() and config_revision(item) == revision:
                    identity = self.identity(version)
                    if identity["image"] == image and identity["config"] == revision:
                        return version

        self.client.get_waiter("function_updated_v2").wait(FunctionName=self.name)
        latest = self.function("$LATEST")
        if latest["Code"]["ResolvedImageUri"] != image:
            intent("lambda.code")
            self.client.update_function_code(
                FunctionName=self.name,
                ImageUri=image,
                RevisionId=latest["Configuration"]["RevisionId"],
            )
            self.client.get_waiter("function_updated_v2").wait(FunctionName=self.name)
        latest = self.configuration("$LATEST")
        if config_revision(latest) != revision:
            intent("lambda.configuration")
            self.client.update_function_configuration(
                FunctionName=self.name,
                Environment=cfg["Environment"],
                RevisionId=latest["RevisionId"],
            )
            self.client.get_waiter("function_updated_v2").wait(FunctionName=self.name)
            latest = self.configuration("$LATEST")
        require(config_revision(latest) == revision, "Unexpected unpublished Lambda configuration")
        intent("lambda.publish")
        result = self.client.publish_version(
            FunctionName=self.name,
            RevisionId=latest["RevisionId"],
            CodeSha256=latest["CodeSha256"],
        )
        version = result["Version"]
        self.client.get_waiter("function_active_v2").wait(FunctionName=self.name, Qualifier=version)
        observed = self.identity(version)
        require(
            observed["image"] == image and observed["config"] == revision,
            "Published Lambda failed verification",
        )
        return version

    def switch(self, version):
        alias = self.alias()
        self.client.update_alias(
            FunctionName=self.name,
            Name="live",
            FunctionVersion=version,
            RevisionId=alias["RevisionId"],
            RoutingConfig={"AdditionalVersionWeights": {}},
        )
        wait_until(
            lambda: self.alias()["FunctionVersion"] == version,
            30,
            "Live alias did not reach the requested version",
            interval=2,
        )

    def bindings(self):
        attrs = self.sqs.get_queue_attributes(
            QueueUrl=self.queue,
            AttributeNames=["QueueArn", "VisibilityTimeout"],
        )["Attributes"]
        require(int(attrs["VisibilityTimeout"]) >= 5400, "Queue visibility is below 5400 seconds")
        # Listing by queue detects an accidental duplicate unqualified mapping.
        pages = self.client.get_paginator("list_event_source_mappings")
        mappings = [
            row
            for page in pages.paginate(EventSourceArn=attrs["QueueArn"])
            for row in page["EventSourceMappings"]
        ]
        require(len(mappings) == 1, "Expected exactly one Standard Glue queue mapping")
        mapping = mappings[0]
        require(
            mapping["BatchSize"] == 1
            and mapping["ScalingConfig"]["MaximumConcurrency"] == 2
            and mapping["FunctionResponseTypes"] == ["ReportBatchItemFailures"],
            "Unexpected Standard Glue queue mapping settings",
        )
        rule = self.events.describe_rule(Name=self.rule)
        require(
            rule["State"] == "ENABLED" and rule["ScheduleExpression"] == "rate(1 minute)",
            "Standard Glue sweep rule is disabled or has an unexpected schedule",
        )
        result = self.events.list_targets_by_rule(Rule=self.rule)
        targets = result["Targets"]
        require(
            len(targets) == 1
            and not result.get("NextToken")
            and targets[0]["Id"] == "glue-sweep"
            and json.loads(targets[0]["Input"]) == {"kind": "glue.sweep"},
            "Unexpected Standard Glue sweep target",
        )
        return mapping, rule, targets[0]

    def verify_bindings(self):
        alias_arn = self.alias()["AliasArn"]
        mapping, rule, target = self.bindings()
        require(
            mapping["FunctionArn"] == alias_arn
            and mapping["State"] == "Enabled"
            and target["Arn"] == alias_arn,
            "Standard Glue invocations must use the live alias",
        )

        self.verify_sweep_permission(alias_arn, rule["Arn"])

    def verify_sweep_permission(self, alias_arn, rule_arn):
        policy = self.client.get_policy(FunctionName=self.name, Qualifier="live")
        require(
            any(
                statement["Sid"] == f"{self.rule}-live"
                and statement["Resource"] == alias_arn
                and statement.get("Principal") == {"Service": "events.amazonaws.com"}
                and statement.get("Action") == "lambda:InvokeFunction"
                and statement.get("Condition", {}).get("ArnLike", {}).get("AWS:SourceArn")
                == rule_arn
                for statement in json.loads(policy["Policy"])["Statement"]
            ),
            "Sweep invoke permission failed verification",
        )

    def validate_seed_bindings(self, baseline):
        version = baseline["version"]
        function_arn = self.configuration(version)["FunctionArn"].removesuffix(f":{version}")
        alias_arn = f"{function_arn}:live"
        mapping, rule, target = self.bindings()
        require(
            all(
                arn in (function_arn, alias_arn) for arn in (mapping["FunctionArn"], target["Arn"])
            ),
            "Seed expects the unqualified function or the live alias",
        )
        if function_arn in (mapping["FunctionArn"], target["Arn"]):
            latest = self.identity("$LATEST")
            require(
                latest["image"] == baseline["image"] and latest["config"] == baseline["config"],
                "Seed version must match the unqualified Lambda currently in use",
            )
        try:
            current = self.live()
        except ClientError as exc:
            if exc.response["Error"]["Code"] != "ResourceNotFoundException":
                raise
            current = None
        require(
            current is None or current == baseline,
            "Existing live alias differs from the seed version",
        )
        return mapping, rule, target, alias_arn, current is not None

    def seed_bindings(self, baseline, intent):
        mapping, rule, target, alias_arn, alias_exists = self.validate_seed_bindings(baseline)
        if not alias_exists:
            intent("seed.alias")
            self.client.create_alias(
                FunctionName=self.name,
                Name="live",
                FunctionVersion=baseline["version"],
            )
        require(self.live() == baseline, "Existing live alias differs from the seed version")
        if target["Arn"] != alias_arn:
            intent("seed.sweep-permission")
            try:
                self.client.add_permission(
                    FunctionName=self.name,
                    Qualifier="live",
                    StatementId=f"{self.rule}-live",
                    Action="lambda:InvokeFunction",
                    Principal="events.amazonaws.com",
                    SourceArn=rule["Arn"],
                )
            except ClientError as exc:
                if exc.response["Error"]["Code"] != "ResourceConflictException":
                    raise
            self.verify_sweep_permission(alias_arn, rule["Arn"])
            intent("seed.sweep-target")
            response = self.events.put_targets(
                Rule=self.rule, Targets=[{**target, "Arn": alias_arn}]
            )
            require(response["FailedEntryCount"] == 0, "Unable to move sweep to live alias")

        def ready():
            current = self.client.get_event_source_mapping(UUID=mapping["UUID"])
            return current if current["State"] == "Enabled" else None

        current = wait_until(ready, 180, "Glue queue mapping failed to become enabled")
        if current["FunctionArn"] != alias_arn:
            intent("seed.queue-mapping")
            self.client.update_event_source_mapping(UUID=mapping["UUID"], FunctionName=alias_arn)
            wait_until(
                lambda: (row := ready()) and row["FunctionArn"] == alias_arn,
                180,
                "Glue queue mapping did not move to live",
            )
        self.verify_bindings()


class ModalTarget:
    def __init__(self, settings):
        self.environment = settings["modal_environment"]
        self.registry_secret = settings.get("modal_registry_secret", "")
        self.client = modal.Client.from_credentials(
            settings["modal_token_id"],
            settings["modal_token_secret"],
        )
        self.cli_env = {
            **os.environ,
            "MODAL_TOKEN_ID": settings["modal_token_id"],
            "MODAL_TOKEN_SECRET": settings["modal_token_secret"],
            "MODAL_ENVIRONMENT": self.environment,
        }

    def function(self):
        return self.sampler()

    def sampler(self):
        cls = modal.Cls.from_name(
            MODAL_APP,
            "GlueSampler",
            environment_name=self.environment,
            client=self.client,
        )
        return cls().sample

    def cli(self, *args, overrides=None, cwd=ROOT):
        return subprocess.check_output(
            ["modal", *args],
            cwd=cwd,
            env={**self.cli_env, **(overrides or {})},
            text=True,
            timeout=1200,
        )

    def live(self):
        history = json.loads(
            self.cli("app", "history", "--json", "--env", self.environment, MODAL_APP)
        )
        info = self.function().info()
        require(info.image_info.image_id, "Unable to verify the deployed Modal image ID")
        return {
            "version": history[0]["version"],
            "tag": history[0].get("tag") or "",
            "image_id": info.image_info.image_id,
            "startup_timeout": info.startup_timeout,
        }

    def deploy(self, component):
        require(
            git("rev-parse", "HEAD") == component["checkout"],
            "Modal deployment checkout does not match the candidate",
        )
        self.cli(
            "deploy",
            "--strategy",
            "recreate",
            "--env",
            self.environment,
            "--tag",
            component["tag"],
            str(MODAL_PATH),
            overrides={
                "SIMDPS_IMAGE": digest_ref(component["image"]),
                "SIMDPS_RELEASE_TAG": component["tag"],
                "SIMDPS_STARTUP_TIMEOUT_SECONDS": "600",
                "SIMDPS_MODAL_REGISTRY_SECRET": self.registry_secret,
            },
        )
        current = self.live()
        require(
            current["tag"] == component["tag"],
            "Modal deployment tag did not match",
        )
        return current

    def restore(self, component):
        baseline = component["live"]
        try:
            self.cli(
                "app",
                "rollback",
                "--strategy",
                "recreate",
                "--env",
                self.environment,
                MODAL_APP,
                baseline["version"],
            )
        except subprocess.CalledProcessError:
            raise ReleaseError(
                f"Modal rollback to {baseline['version']} is unavailable; the workspace "
                "plan may not support app rollbacks. Restore the previous deployment "
                "manually before re-running recovery."
            ) from None
        current = self.live()
        require(
            current["tag"] == baseline["tag"],
            "Modal rollback did not restore the verified release tag",
        )
        return current

    def idle(self, cold=False):
        stats = self.function().get_current_stats()
        return (
            stats.backlog == 0
            and stats.num_running_inputs == 0
            and (not cold or stats.num_total_runners == 0)
        )


class RunPodTarget:
    def __init__(self, settings):
        self.endpoint = settings["runpod_endpoint"]
        require(re.fullmatch(r"[a-zA-Z0-9_-]+", self.endpoint), "Invalid RunPod endpoint ID")
        self.token = settings["runpod_deploy_key"]
        self.runtime_token = settings["runpod_runtime_key"]
        self.admin = f"https://api.runpod.io/v2/serverless/{self.endpoint}"

    def live(self):
        return digest_ref(request_json(self.admin, self.token)["image"])

    def workers(self):
        reply = request_json(f"{self.admin}/workers", self.token)
        require(
            len(reply["workers"]) == reply["summary"]["total"],
            "RunPod worker listing is incomplete",
        )
        return reply["workers"]

    def workers_current(self, image):
        return self.live() == image and all(
            row["isStale"] is False and row["image"] == image for row in self.workers()
        )

    def deploy(self, image):
        request_json(self.admin, self.token, "PATCH", {"image": digest_ref(image)})
        wait_until(lambda: self.workers_current(image), 900, "RunPod stale workers did not clear")

    def idle(self, cold=False):
        health = request_json(
            f"https://api.runpod.ai/v2/{self.endpoint}/health",
            self.runtime_token,
        )
        jobs = health["jobs"]
        return jobs["inQueue"] == jobs["inProgress"] == 0 and (not cold or not self.workers())


class Targets:
    def __init__(self, settings):
        self.settings = settings
        self.aws = boto3.Session(region_name="us-west-2", **settings.get("aws_credentials", {}))
        self.lambda_ = LambdaTarget(self.aws, settings)
        self.modal = ModalTarget(settings)
        self.runpod = RunPodTarget(settings)

    def observed(self):
        return {
            "lambda": self.lambda_.live(),
            "modal": self.modal.live(),
            "runpod": self.runpod.live(),
        }

    def verify(self, release):
        self.lambda_.verify_bindings()
        observed = self.observed()
        expected = release["lambda"]
        require(
            all(observed["lambda"][k] == expected[k] for k in ("version", "image", "config")),
            "Lambda live alias or resolved image does not match the verified release",
        )
        # Modal's own `version`/`image_id` change on every deploy and the sampler
        # handle reports `startup_timeout: 0` regardless of the deployed class
        # config, so the release tag is the durable identity: it is the checksum of
        # the Modal source, the GPU image digest and the required startup timeout.
        require(
            observed["modal"]["tag"] == release["modal"]["live"]["tag"],
            "Modal deployment does not match the verified release",
        )
        require(
            observed["runpod"] == release["runpod"]["image"]
            and self.runpod.workers_current(observed["runpod"]),
            "RunPod endpoint or workers do not match the verified release",
        )
