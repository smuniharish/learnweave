"""Applicability of knowledge in a consumer context."""

from __future__ import annotations

import operator
from typing import TYPE_CHECKING

from learnweave.core.models import ConditionOperator
from learnweave.knowledge.models import Applicability, ApplicabilityAssessment

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping

    from learnweave.core.models import Condition, ContextValue

_COMPARE: dict[ConditionOperator, Callable[[float, float], bool]] = {
    ConditionOperator.GT: operator.gt,
    ConditionOperator.GTE: operator.ge,
    ConditionOperator.LT: operator.lt,
    ConditionOperator.LTE: operator.le,
}


def _holds(condition: Condition, actual: ContextValue) -> bool | None:
    expected = condition.value
    if condition.operator is ConditionOperator.EXISTS:
        return True
    if condition.operator is ConditionOperator.EQ:
        return actual == expected
    if condition.operator is ConditionOperator.NE:
        return actual != expected
    if isinstance(expected, tuple):
        return (actual in expected) == (condition.operator is ConditionOperator.IN)
    numeric = (int, float)
    if (
        isinstance(actual, bool)
        or isinstance(expected, bool)
        or not isinstance(actual, numeric)
        or not isinstance(expected, numeric)
    ):
        return None
    return _COMPARE[condition.operator](float(actual), float(expected))


def assess_applicability(
    conditions: Iterable[Condition], context: Mapping[str, ContextValue]
) -> ApplicabilityAssessment:
    """Check applicability conditions against a context.

    Any violated condition makes the knowledge not applicable. Otherwise any
    condition about a missing attribute, or an ordered comparison involving a
    non-number, makes the result unknown.
    """
    satisfied: list[str] = []
    violated: list[str] = []
    unknown: list[str] = []
    for condition in conditions:
        text = condition.describe()
        if condition.attribute not in context:
            (violated if condition.operator is ConditionOperator.EXISTS else unknown).append(text)
            continue
        holds = _holds(condition, context[condition.attribute])
        if holds is None:
            unknown.append(text)
        else:
            (satisfied if holds else violated).append(text)
    if violated:
        result = Applicability.NOT_APPLICABLE
    elif unknown:
        result = Applicability.UNKNOWN
    else:
        result = Applicability.APPLICABLE
    return ApplicabilityAssessment(
        result=result, satisfied=tuple(satisfied), violated=tuple(violated), unknown=tuple(unknown)
    )
