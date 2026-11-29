"""Authenticated, bounded calls to the production Glue sampler."""

import asyncio
import os
import time

import modal
from modal import exception

APP_NAME = "sow-glue-simdps"


class ModalEnvironmentError(RuntimeError):
    """The Lambda's Modal environment is not the configured production one."""


def resolve_environment() -> str:
    """Return the one environment used for spawn and for poll-by-id."""
    expected = os.environ.get("SOW_GLUE_MODAL_ENVIRONMENT")
    active = os.environ.get("MODAL_ENVIRONMENT")
    if expected and active and expected != active:
        raise ModalEnvironmentError(
            "MODAL_ENVIRONMENT must equal SOW_GLUE_MODAL_ENVIRONMENT"
        )
    return expected or active or "main"


def assert_environment(environment: str | None = None) -> str:
    """Fail fast instead of polling another environment's call ids."""
    expected = os.environ.get("SOW_GLUE_MODAL_ENVIRONMENT")
    active = os.environ.get("MODAL_ENVIRONMENT")
    if expected and active and expected != active:
        raise ModalEnvironmentError(
            "MODAL_ENVIRONMENT must equal SOW_GLUE_MODAL_ENVIRONMENT"
        )
    resolved = environment or resolve_environment()
    if expected and resolved != expected:
        raise ModalEnvironmentError(
            "MODAL_ENVIRONMENT must equal SOW_GLUE_MODAL_ENVIRONMENT"
        )
    return resolved


class ModalSampler:
    def __init__(self, environment):
        self.environment = environment

    @classmethod
    def configured(cls) -> "ModalSampler":
        return cls(assert_environment())

    @staticmethod
    def _run(operation, deadline):
        async def invoke():
            async with asyncio.timeout(max(0, deadline - time.monotonic())):
                return await operation()

        return asyncio.run(invoke())

    def submit(self, payload, deadline):
        async def spawn():
            sampler = modal.Cls.from_name(
                APP_NAME, "GlueSampler", environment_name=self.environment
            )()
            return (await sampler.sample.spawn.aio(payload)).object_id

        return self._run(spawn, deadline)

    def poll(self, remote_id, deadline):
        async def poll():
            call = modal.FunctionCall.from_id(remote_id)
            try:
                return "COMPLETED", await call.get.aio(timeout=0)
            except exception.FunctionTimeoutError:
                return "TIMED_OUT", {}
            except exception.OutputExpiredError:
                return "FAILED", {}
            except (exception.TimeoutError, exception.ConnectionError, exception.ServiceError):
                return None, {}
            except (
                exception.RemoteError,
                exception.NotFoundError,
                exception.AuthError,
                exception.PermissionDeniedError,
                RuntimeError,
            ):
                return "FAILED", {}

        try:
            return self._run(poll, deadline)
        except TimeoutError:
            return None, {}

    def cancel(self, remote_id, deadline):
        async def cancel():
            call = modal.FunctionCall.from_id(remote_id)
            await call.cancel.aio(terminate_containers=True)

        self._run(cancel, deadline)
