"""Deterministic fact preservation of reworded claims."""

from __future__ import annotations

from collections import Counter

import pytest

from learnweave.integrations.claims import claim_discrepancies, extract_facts

ORIGINAL = (
    "To handle error_code = 503, perform: 1) wait for 2 seconds; 2) retry the request. "
    "This procedure succeeded in 13 of 14 recorded attempts (93%)."
)


@pytest.mark.parametrize(
    "candidate",
    [
        "When error_code = 503, wait for 2 seconds and retry the request; this succeeded in "
        "13 of 14 recorded attempts (93%).",
        "For error_code = 503: wait two seconds, then retry. It succeeded in thirteen of "
        "fourteen attempts (93 percent).",
        "If error_code = 503, wait 2 s and retry - 13 of 14 attempts succeeded (93 %).",
    ],
)
def test_safe_paraphrases_are_accepted(candidate: str) -> None:
    assert claim_discrepancies(ORIGINAL, candidate, mentioned=["503"]) == ()


@pytest.mark.parametrize(
    ("original", "candidate", "problems"),
    [
        (
            "20% of executions experienced failures.",
            "20% of executions experienced failures, resulting in a 40% increase in costs.",
            ("added or changed quantities: 40%", "added causal wording"),
        ),
        (
            "13 of 14 attempts succeeded (93%).",
            "13 of 14 attempts succeeded.",
            ("dropped or changed quantities: 93%",),
        ),
        (
            "A 5% rise followed a 5% fall.",
            "A 5% rise followed a fall.",
            ("dropped or changed quantities: 5%",),
        ),
        (
            "A 5% rise.",
            "A 5% rise and a 5% fall.",
            ("added or changed quantities: 5%",),
        ),
        (
            "A 5% rise.",
            "A 5% rise, 5% fall and 5% rebound.",
            ("added or changed quantities: 5% x2",),
        ),
        (
            "Median latency is 120 ms.",
            "Median latency is 120 s.",
            ("added or changed quantities: 120s", "dropped or changed quantities: 120ms"),
        ),
        (
            "Failures fell by 12%.",
            "Failures fell by 12 points.",
            ("added or changed quantities: 12", "dropped or changed quantities: 12%"),
        ),
        (
            "The fix cost $1,500.",
            "The fix cost EUR 1500.",
            (
                "added or changed quantities: EUR 1500",
                "dropped or changed quantities: USD 1500",
            ),
        ),
        (
            "Repairs take 10-20 minutes.",
            "Repairs take 10-25 minutes.",
            (
                "added or changed quantities: range:10min..25min",
                "dropped or changed quantities: range:10min..20min",
            ),
        ),
        (
            "The outage began on 2024-03-05.",
            "The outage began on 6 March 2024.",
            (
                "added or changed quantities: date:2024-03-06",
                "dropped or changed quantities: date:2024-03-05",
            ),
        ),
        (
            "Failures are not frequent.",
            "Failures are frequent.",
            ("changed negation",),
        ),
        (
            "The fallback usually succeeds.",
            "The fallback succeeds.",
            ("dropped hedging or uncertainty",),
        ),
        (
            "The fallback succeeds.",
            "The fallback always succeeds.",
            ("increased certainty",),
        ),
        (
            "Failures are associated with high load.",
            "Failures occur under high load.",
            ("dropped association wording",),
        ),
        (
            "Failures are associated with high load.",
            "Failures are associated with high load because it exhausts the pool.",
            ("added causal wording",),
        ),
        (
            "Retry only when the queue is empty.",
            "Retry the request.",
            ("dropped conditions",),
        ),
        (
            "Retries succeed in at least 3 cases.",
            "Retries succeed in at most 3 cases.",
            ("changed bounds",),
        ),
        ("Latency is up to 20 ms.", "Latency is 20 ms.", ("changed bounds",)),
        (
            "Rate of 5/min.",
            "Rate of 5/hour.",
            ("added or changed quantities: per:h", "dropped or changed quantities: per:min"),
        ),
        (
            "Latency p99 of 200ms in v2 builds.",
            "Latency p95 of 200ms in v3 builds.",
            (
                "added or changed quantities: label:p95, label:v3",
                "dropped or changed quantities: label:p99, label:v2",
            ),
        ),
    ],
)
def test_changed_facts_are_reported(
    original: str, candidate: str, problems: tuple[str, ...]
) -> None:
    assert claim_discrepancies(original, candidate) == problems


def test_condition_values_the_original_mentions_must_remain() -> None:
    original = "When service = payments-api and region = eu, retry after 2 seconds."

    problems = claim_discrepancies(
        original, "When the service fails, retry after 2 seconds.", mentioned=["payments-api", "us"]
    )

    assert problems == ("dropped condition values: payments-api",)


@pytest.mark.parametrize(
    ("text", "quantities"),
    [
        ("Spend 2k or 2,000 or 2 thousand.", {"2000": 3}),
        (
            "Budget $3 million, £3M or 3 million EUR.",
            {"USD 3000000": 1, "GBP 3000000": 1, "EUR 3000000": 1},
        ),
        ("Drift of -5% and \u22125%; +7%.", {"-5%": 2, "7%": 1}),
        ("Between 10 and 20 ms, or 10\u201320 ms.", {"range:10ms..20ms": 2}),
        (
            "Shift at 09:30 on May 4th, 2024 or 4 May 2024, since Jan 2023.",
            {
                "time:09:30": 1,
                "date:2024-05-04": 2,
                "date:2023-01": 1,
            },
        ),
        ("At 2024-05-04T09:30Z it ran twice as fast.", {"date:2024-05-04T09:30": 1, "2x": 1}),
        ("Use HTTP/2 with gpt-5, build v1.2.3 and pat_42.", {}),
        ("Wait 10 - 20 minutes.", {"10": 1, "20min": 1}),
        ("Run 5 kg at 3 kph, 2 °C.", {"5kg": 1, "3km/h": 1, "2°c": 1}),
        ("Serve 5 req/s at 60 km/h.", {"5": 1, "per:s": 1, "per:h": 1, "60km/h": 1}),
    ],
)
def test_quantities_are_normalised(text: str, quantities: dict[str, int]) -> None:
    assert extract_facts(text).quantities == Counter(quantities)


def test_month_name_may_is_a_date_not_a_hedge() -> None:
    facts = extract_facts("It may recur after May 2024.")

    assert facts.hedges == 1
    assert facts.quantities == Counter({"date:2024-05": 1})
