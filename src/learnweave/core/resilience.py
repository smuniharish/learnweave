"""Bounded, retry-safe execution of calls to external components."""

from __future__ import annotations

import asyncio
import logging
import random
from typing import TYPE_CHECKING

from learnweave.errors import IntegrationError, OperationTimeoutError

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from learnweave.config import OperationLimits

logger = logging.getLogger("learnweave")


class ExternalCaller:
    """Run external calls under a shared concurrency limit, timeout and retry policy.

    Timeouts, foreign exceptions and `IntegrationError` with ``retryable=True``
    are retried with jittered exponential backoff, so every operation passed
    here must be safe to repeat. Cancellation is never swallowed.

    Args:
        limits: Concurrency, timeout and retry settings.
    """

    def __init__(self, limits: OperationLimits) -> None:
        self._limits = limits
        self._semaphore = asyncio.Semaphore(limits.max_concurrency)
        self._random = random.SystemRandom()

    async def call[T](
        self,
        component: str,
        operation: Callable[[], Awaitable[T]],
        *,
        error_type: type[IntegrationError] = IntegrationError,
    ) -> T:
        """Run ``operation`` and return its result, retrying transient failures.

        Raises:
            IntegrationError: The last failure, sanitized, once attempts run out
                or the failure is not retryable.
            OperationTimeoutError: If the final attempt timed out.
        """
        retry = self._limits.retry
        delay = retry.initial_delay
        attempt = 0
        while True:
            attempt += 1
            failure: IntegrationError | OperationTimeoutError
            try:
                async with self._semaphore, asyncio.timeout(self._limits.operation_timeout):
                    return await operation()
            except TimeoutError:
                failure = OperationTimeoutError(
                    f"{component} did not answer within {self._limits.operation_timeout}s"
                )
                retryable = True
            except IntegrationError as error:
                failure, retryable = error, error.retryable
            except Exception as error:
                failure, retryable = error_type.wrap(component, error), True
            if not retryable or attempt >= retry.max_attempts:
                raise failure
            logger.warning(
                "external call failed; retrying",
                extra={"component": component, "attempt": attempt, "error": type(failure).__name__},
            )
            await asyncio.sleep(delay * (1.0 - retry.jitter * self._random.random()))
            delay = min(delay * retry.multiplier, retry.max_delay)
