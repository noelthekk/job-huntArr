"""Red tests for job_agent.plugins.filters.keyword (P1.10).

Targets the rules in docs/briefs/v0.1-contracts.md only. Pure, no IO.
"""

from typing import Any

import pytest

from job_agent.core.models import MatchResult, RawJob, SearchTerm, TermField, TermType
from job_agent.plugins.filters.keyword import KeywordFilter

TITLE = TermField.TITLE
DESC = TermField.DESCRIPTION
LOC = TermField.LOCATION


def job(
    title: str = "Software Engineer",
    description: str | None = None,
    location: str | None = "London, UK",
) -> RawJob:
    return RawJob(
        source="freehire",
        source_job_id="acme-job-1",
        via="freehire",
        company_name="Acme",
        title=title,
        url="https://jobs.example.com/acme/1",
        description=description,
        location=location,
    )


def inc(term: str, field: TermField = TITLE, active: bool = True) -> SearchTerm:
    return SearchTerm(term=term, type=TermType.INCLUDE, field=field, active=active)


def exc(term: str, field: TermField = TITLE, active: bool = True) -> SearchTerm:
    return SearchTerm(term=term, type=TermType.EXCLUDE, field=field, active=active)


def evaluate(j: RawJob, terms: list[SearchTerm]) -> MatchResult:
    return KeywordFilter().evaluate(j, terms)


# --- every rule, table-driven ------------------------------------------------

CASES: list[tuple[str, dict[str, Any], list[SearchTerm], bool, list[str]]] = [
    # No include terms at all: everything matches unless excluded.
    ("no terms", {}, [], True, []),
    ("only excludes, none hit", {"title": "Junior Engineer"}, [exc("senior")], True, []),
    # Include groups per field.
    ("title include hit", {"title": "Python Developer"}, [inc("python")], True, []),
    (
        "title include miss",
        {"title": "Java Developer"},
        [inc("python")],
        False,
        ["no include match in title"],
    ),
    (
        "title group needs any one term",
        {"title": "Java Developer"},
        [inc("python"), inc("java")],
        True,
        [],
    ),
    (
        "description include hit",
        {"description": "Our stack is Django and Postgres"},
        [inc("django", DESC)],
        True,
        [],
    ),
    (
        "description include miss",
        {"description": "Our stack is Flask"},
        [inc("django", DESC)],
        False,
        ["no include match in description"],
    ),
    (
        "description group skipped when description is None",
        {"description": None},
        [inc("django", DESC)],
        True,
        [],
    ),
    ("location include hit", {"location": "London, UK"}, [inc("london", LOC)], True, []),
    (
        "location include miss",
        {"location": "Paris, France"},
        [inc("london", LOC)],
        False,
        ["no include match in location"],
    ),
    (
        "location group with no location",
        {"location": None},
        [inc("london", LOC)],
        False,
        ["no location"],
    ),
    (
        "both title and location groups must match",
        {"title": "Python Developer", "location": "London, UK"},
        [inc("python"), inc("london", LOC)],
        True,
        [],
    ),
    # Excludes veto, per field.
    (
        "title exclude veto",
        {"title": "Senior Python Developer"},
        [inc("python"), exc("senior")],
        False,
        ["excluded: 'senior' in title"],
    ),
    (
        "description exclude veto",
        {"description": "Requires security clearance"},
        [exc("clearance", DESC)],
        False,
        ["excluded: 'clearance' in description"],
    ),
    (
        "location exclude veto",
        {"location": "Bengaluru, India"},
        [exc("india", LOC)],
        False,
        ["excluded: 'india' in location"],
    ),
    (
        "exclude only checks its own field",
        {"title": "Python Developer", "description": "Not a senior role"},
        [exc("senior")],
        True,
        [],
    ),
    (
        "location exclude with no location",
        {"location": None},
        [exc("india", LOC)],
        True,
        [],
    ),
    # Inactive terms are ignored.
    (
        "inactive include ignored",
        {"title": "Java Developer"},
        [inc("python", active=False)],
        True,
        [],
    ),
    (
        "inactive exclude ignored",
        {"title": "Senior Python Developer"},
        [inc("python"), exc("senior", active=False)],
        True,
        [],
    ),
]


@pytest.mark.parametrize(
    ("fields", "terms", "matched", "reasons"),
    [c[1:] for c in CASES],
    ids=[c[0] for c in CASES],
)
def test_rules(
    fields: dict[str, Any], terms: list[SearchTerm], matched: bool, reasons: list[str]
) -> None:
    result = evaluate(job(**fields), terms)

    assert result.matched is matched
    assert sorted(result.reasons) == sorted(reasons)


# --- every failure is listed -------------------------------------------------


def test_reasons_list_every_failure() -> None:
    result = evaluate(
        job(title="Java Developer", description="Flask shop", location="Paris"),
        [inc("python"), inc("django", DESC), inc("london", LOC)],
    )

    assert result.matched is False
    assert sorted(result.reasons) == sorted(
        [
            "no include match in title",
            "no include match in description",
            "no include match in location",
        ]
    )


def test_reasons_list_exclude_and_include_failures() -> None:
    result = evaluate(
        job(title="Senior Java Developer"),
        [inc("python"), exc("senior")],
    )

    assert result.matched is False
    assert sorted(result.reasons) == sorted(
        ["excluded: 'senior' in title", "no include match in title"]
    )


def test_reasons_list_every_exclude_hit() -> None:
    result = evaluate(job(title="Senior Staff Engineer"), [exc("senior"), exc("staff")])

    assert result.matched is False
    assert sorted(result.reasons) == sorted(
        ["excluded: 'senior' in title", "excluded: 'staff' in title"]
    )


# --- reasons empty when matched ----------------------------------------------


@pytest.mark.parametrize(
    "terms",
    [
        [inc("python"), exc("senior")],
    ],
)
def test_reasons_empty_when_matched(terms: list[SearchTerm]) -> None:
    result = evaluate(
        job(title="Python Developer", description="Django shop", location="London, UK"), terms
    )

    assert result.matched is True
    assert result.reasons == []


# --- case-insensitivity ------------------------------------------------------


@pytest.mark.parametrize(
    ("term", "title"),
    [
        ("python", "PYTHON DEVELOPER"),
        ("Machine Learning", "machine learning engineer"),
    ],
)
def test_include_is_case_insensitive(term: str, title: str) -> None:
    assert evaluate(job(title=title), [inc(term)]).matched is True


def test_exclude_is_case_insensitive() -> None:
    result = evaluate(job(title="SENIOR Engineer"), [exc("senior")])

    assert result.matched is False
    assert result.reasons == ["excluded: 'senior' in title"]


def test_description_and_location_are_case_insensitive() -> None:
    result = evaluate(
        job(description="We use DJANGO daily", location="LONDON, UK"),
        [inc("django", DESC), inc("london", LOC)],
    )

    assert result.matched is True


# --- whole words -------------------------------------------------------------


@pytest.mark.parametrize(
    ("term", "title", "expected"),
    [
        ("ai", "Applied AI, London", True),
        ("ai", "Engineer (AI)", True),
        ("ai", "Maintenance Engineer", False),
        ("ai", "OpenAI Platform Engineer", False),
        ("java", "JavaScript Developer", False),
        ("go", "Google Ads Specialist", False),
        ("machine learning", "Senior Machine Learning Engineer", True),
    ],
)
def test_whole_word_matching(term: str, title: str, expected: bool) -> None:
    assert evaluate(job(title=title), [inc(term)]).matched is expected


def test_whole_word_exclude_does_not_veto_substrings() -> None:
    # "lead" must not veto "Leadership".
    result = evaluate(job(title="Engineer, Leadership Programme"), [exc("lead")])

    assert result.matched is True
    assert result.reasons == []


# --- symbols matched literally -----------------------------------------------


@pytest.mark.parametrize(
    ("term", "title", "expected"),
    [
        ("c++", "Senior C++ Engineer", True),
        ("c++", "C Developer", False),
        ("c++", "Objective-C Developer", False),
        ("ai/ml", "AI/ML Engineer", True),
        ("ai/ml", "AI ML Engineer", False),
        ("node.js", "Nodexjs Developer", False),
    ],
)
def test_symbols_match_literally(term: str, title: str, expected: bool) -> None:
    assert evaluate(job(title=title), [inc(term)]).matched is expected


def test_symbol_term_in_exclude_reason() -> None:
    result = evaluate(job(title="C++ Developer"), [exc("c++")])

    assert result.matched is False
    assert result.reasons == ["excluded: 'c++' in title"]


def test_terms_given_as_tuple() -> None:
    result = KeywordFilter().evaluate(job(title="Python Developer"), (inc("python"),))

    assert result.matched is True


# --- verify round: regex metacharacters are literal ---------------------------


@pytest.mark.parametrize(
    ("term", "title", "expected"),
    [
        (".net", ".NET Developer", True),
        (".net", "ASP.NET Developer", False),
        ("(ml)", "Engineer ML", False),
        ("c*", "Ccc Engineer", False),
        ("a|b", "a Engineer", False),
        ("^lead", "Lead Engineer", False),
    ],
)
def test_regex_metacharacters_match_literally(term: str, title: str, expected: bool) -> None:
    assert evaluate(job(title=title), [inc(term)]).matched is expected


def test_regex_metacharacter_exclude_reason_keeps_the_term() -> None:
    result = evaluate(job(title="Engineer (ML)"), [exc("(ml)")])

    assert result.matched is False
    assert result.reasons == ["excluded: '(ml)' in title"]


# --- verify round: the text edges count as boundaries -------------------------


@pytest.mark.parametrize(
    ("term", "title", "expected"),
    [
        ("python", "Python3 Developer", False),
        ("c++", "engineer c++", True),
    ],
)
def test_term_at_start_or_end_of_text(term: str, title: str, expected: bool) -> None:
    assert evaluate(job(title=title), [inc(term)]).matched is expected


# --- verify round: include in one field, exclude in another -------------------


def test_include_hit_in_title_and_exclude_hit_in_description() -> None:
    result = evaluate(
        job(title="Python Developer", description="Requires security clearance"),
        [inc("python"), exc("clearance", DESC)],
    )

    assert result.matched is False
    assert result.reasons == ["excluded: 'clearance' in description"]


def test_include_miss_in_location_and_exclude_hit_in_title() -> None:
    result = evaluate(
        job(title="Senior Python Developer", location="Paris"),
        [inc("london", LOC), exc("senior")],
    )

    assert result.matched is False
    assert sorted(result.reasons) == sorted(
        ["excluded: 'senior' in title", "no include match in location"]
    )


def test_exclude_in_description_does_not_veto_an_include_word_in_title() -> None:
    # The same word as an include in title and an exclude in description: only description vetoes.
    result = evaluate(
        job(title="Senior Python Developer", description="A friendly team"),
        [inc("senior"), exc("senior", DESC)],
    )

    assert result.matched is True


def test_same_exclude_word_hitting_two_fields_gives_two_reasons() -> None:
    result = evaluate(
        job(title="Senior Engineer", description="A senior role"),
        [exc("senior"), exc("senior", DESC)],
    )

    assert result.matched is False
    assert sorted(result.reasons) == sorted(
        ["excluded: 'senior' in title", "excluded: 'senior' in description"]
    )


# --- verify round: many terms, reused across calls ----------------------------
