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

    Only operations explicitly safe to replay can retry, and only after a
    deadline expires or an adapter reports a classified transient failure.
    Unclassified exceptions are terminal. Cancellation is never swallowed.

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
        retry_safe: bool = False,
    ) -> T:
        """Run ``operation`` and return its result, with a timeout per attempt.

        Args:
            component: Safe, static component name for diagnostics.
            operation: The external operation to call.
            error_type: Integration error used to wrap unclassified failures.
            retry_safe: Allow replay even if an earlier attempt completed but its
                result was lost. Only timeouts from LearnWeave or a sanitized
                `IntegrationError` marked retryable can trigger backoff.

        Raises:
            IntegrationError: The classified error from the adapter or a
                sanitized wrapper for an unclassified exception.
            OperationTimeoutError: If the final attempt timed out.
        """
        retry = self._limits.retry
        delay = min(retry.initial_delay, retry.max_delay)
        attempt = 0
        while True:
            attempt += 1
            failure: IntegrationError | OperationTimeoutError
            async with self._semaphore:
                timeout = asyncio.timeout(self._limits.operation_timeout)
                try:
                    async with timeout:
                        return await operation()
                except OperationTimeoutError:
                    failure = OperationTimeoutError(f"{component} reported an operation timeout")
                    retryable = True
                except IntegrationError as error:
                    failure, retryable = error, error.retryable
                except Exception as error:
                    if isinstance(error, TimeoutError) and timeout.expired():
                        failure = OperationTimeoutError(
                            f"{component} did not answer within {self._limits.operation_timeout}s"
                        )
                        retryable = True
                    else:
                        failure = error_type.wrap(component, error, retryable=False)
                        retryable = False
            if not (retry_safe and retryable) or attempt >= retry.max_attempts:
                raise failure from None
            logger.warning(
                "external call failed; retrying",
                extra={"component": component, "attempt": attempt, "error": type(failure).__name__},
            )
            await asyncio.sleep(delay * (1.0 - retry.jitter * self._random.random()))
            delay = min(delay * retry.multiplier, retry.max_delay)
