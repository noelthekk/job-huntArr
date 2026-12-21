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


def test_filter_name() -> None:
    assert KeywordFilter.name == "keyword"
    assert KeywordFilter().name == "keyword"


def test_returns_match_result() -> None:
    assert isinstance(evaluate(job(), []), MatchResult)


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
        "title include ignores description",
        {"title": "Backend Engineer", "description": "We love python"},
        [inc("python")],
        False,
        ["no include match in title"],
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
    (
        "description skipped but title group still applies",
        {"title": "Java Developer", "description": None},
        [inc("python"), inc("django", DESC)],
        False,
        ["no include match in title"],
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
    (
        "title ok, location group fails",
        {"title": "Python Developer", "location": "Paris"},
        [inc("python"), inc("london", LOC)],
        False,
        ["no include match in location"],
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
        "description exclude with no description",
        {"description": None},
        [exc("clearance", DESC)],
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
    (
        "inactive include does not form a group",
        {"location": None},
        [inc("london", LOC, active=False)],
        True,
        [],
    ),
    (
        "inactive term in a group does not rescue it",
        {"title": "Java Developer"},
        [inc("python"), inc("java", active=False)],
        False,
        ["no include match in title"],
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


def test_no_location_reason_is_only_reason_for_that_group() -> None:
    result = evaluate(job(location=None), [inc("london", LOC)])

    assert result.reasons == ["no location"]


# --- reasons empty when matched ----------------------------------------------


@pytest.mark.parametrize(
    "terms",
    [
        [],
        [inc("python")],
        [inc("python"), exc("senior")],
        [inc("python"), inc("london", LOC), inc("django", DESC)],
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
        ("PYTHON", "python developer"),
        ("Machine Learning", "machine learning engineer"),
        ("ai", "AI Engineer"),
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
        ("ai", "AI Engineer", True),
        ("ai", "Applied AI, London", True),
        ("ai", "Engineer (AI)", True),
        ("ai", "Maintain Systems Engineer", False),
        ("ai", "Maintenance Engineer", False),
        ("ai", "OpenAI Platform Engineer", False),
        ("ai", "AIOps Engineer", False),
        ("java", "Java Developer", True),
        ("java", "JavaScript Developer", False),
        ("go", "Go Engineer", True),
        ("go", "Google Ads Specialist", False),
        ("go", "Engineer, Go", True),
        ("machine learning", "Senior Machine Learning Engineer", True),
        ("machine learning", "Machine Learnings Lead", False),
        ("ml", "ML_Ops Engineer", False),
        ("python", "python", True),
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
        ("c++", "C++ Developer", True),
        ("c++", "Senior C++ Engineer", True),
        ("c++", "Developer (C++)", True),
        ("c++", "Developer C++", True),
        ("c++", "C++/Rust Engineer", True),
        ("c++", "C Developer", False),
        ("c++", "C+ Developer", False),
        ("c++", "Objective-C Developer", False),
        ("ai/ml", "AI/ML Engineer", True),
        ("ai/ml", "Junior ai/ml engineer", True),
        ("ai/ml", "AI ML Engineer", False),
        ("ai/ml", "AI-ML Engineer", False),
        ("node.js", "Node.js Developer", True),
        ("node.js", "Nodexjs Developer", False),
        ("c#", "C# Developer", True),
        ("c#", "C Developer", False),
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
        (".net", "Senior .NET Engineer", True),
        (".net", "Developer (.NET)", True),
        (".net", "xNET Developer", False),
        (".net", "ASP.NET Developer", False),
        ("c#", "Senior C# Engineer", True),
        ("c#", "Engineer, C#", True),
        ("c#", "C## Engineer", True),
        ("(ml)", "Engineer (ML)", True),
        ("(ml)", "(ML) Engineer", True),
        ("(ml)", "Engineer ML", False),
        ("(ml)", "Engineer(ML)", False),
        ("a.b", "a.b Engineer", True),
        ("a.b", "axb Engineer", False),
        ("c*", "C* Engineer", True),
        ("c*", "Ccc Engineer", False),
        ("r&d", "R&D Engineer", True),
        ("[go]", "[Go] Engineer", True),
        ("[go]", "G Engineer", False),
        ("?", "Engineer ?", True),
        ("\\d", "Engineer 7", False),
        ("\\d", "Engineer \\d", True),
        ("a|b", "a Engineer", False),
        ("a|b", "a|b Engineer", True),
        ("^lead", "Lead Engineer", False),
        ("go$", "Engineer Go", False),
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
        ("python", "Python", True),
        ("python", "Python Developer", True),
        ("python", "Developer Python", True),
        ("python", "Pythonista", False),
        ("python", "Python3 Developer", False),
        ("python", "Developer CPython", False),
        ("c++", "C++", True),
        ("c++", "c++ engineer", True),
        ("c++", "engineer c++", True),
        ("c#", "C#", True),
        (".net", ".NET", True),
        ("machine learning", "Machine Learning", True),
        ("machine learning", "Lead, machine learning", True),
    ],
)
def test_term_at_start_or_end_of_text(term: str, title: str, expected: bool) -> None:
    assert evaluate(job(title=title), [inc(term)]).matched is expected


def test_term_at_edges_of_description_and_location() -> None:
    result = evaluate(
        job(description="Django", location="Remote, London"),
        [inc("django", DESC), inc("london", LOC)],
    )

    assert result.matched is True


def test_exclude_at_start_and_end_of_text() -> None:
    result = evaluate(job(title="Senior Engineer Contract"), [exc("senior"), exc("contract")])

    assert result.matched is False
    assert sorted(result.reasons) == sorted(
        ["excluded: 'senior' in title", "excluded: 'contract' in title"]
    )


# --- verify round: include in one field, exclude in another -------------------


def test_include_hit_in_title_and_exclude_hit_in_description() -> None:
    result = evaluate(
        job(title="Python Developer", description="Requires security clearance"),
        [inc("python"), exc("clearance", DESC)],
    )

    assert result.matched is False
    assert result.reasons == ["excluded: 'clearance' in description"]


def test_include_hit_in_title_and_exclude_miss_in_location() -> None:
    result = evaluate(
        job(title="Python Developer", location="London, UK"),
        [inc("python"), exc("india", LOC)],
    )

    assert result.matched is True
    assert result.reasons == []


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


def test_exclude_in_description_with_include_in_title_and_no_description() -> None:
    result = evaluate(
        job(title="Python Developer", description=None),
        [inc("python"), exc("clearance", DESC)],
    )

    assert result.matched is True


# --- verify round: many terms, reused across calls ----------------------------


def test_many_include_terms_one_hit_matches() -> None:
    terms = [inc(f"skill{n}") for n in range(300)] + [inc("rust")]

    assert evaluate(job(title="Rust Engineer"), terms).matched is True


def test_many_include_terms_no_hit_gives_one_reason_for_the_group() -> None:
    terms = [inc(f"skill{n}") for n in range(300)]

    result = evaluate(job(title="Rust Engineer"), terms)

    assert result.matched is False
    assert result.reasons == ["no include match in title"]


def test_many_exclude_terms_list_every_hit() -> None:
    words = [f"word{n}" for n in range(50)]
    terms = [exc(w) for w in words] + [exc(f"absent{n}") for n in range(50)]

    result = evaluate(job(title=" ".join(words)), terms)

    assert result.matched is False
    assert sorted(result.reasons) == sorted(f"excluded: '{w}' in title" for w in words)


def test_same_terms_reused_across_jobs_give_independent_results() -> None:
    keyword_filter = KeywordFilter()
    terms = [inc("python"), exc("senior")]

    first = keyword_filter.evaluate(job(title="Python Developer"), terms)
    second = keyword_filter.evaluate(job(title="Senior Python Developer"), terms)
    third = keyword_filter.evaluate(job(title="Java Developer"), terms)
    again = keyword_filter.evaluate(job(title="Python Developer"), terms)

    assert (first.matched, first.reasons) == (True, [])
    assert (second.matched, second.reasons) == (False, ["excluded: 'senior' in title"])
    assert (third.matched, third.reasons) == (False, ["no include match in title"])
    assert (again.matched, again.reasons) == (True, [])


def test_term_reused_with_different_case_and_fields() -> None:
    keyword_filter = KeywordFilter()

    in_title = keyword_filter.evaluate(job(title="PYTHON dev"), [inc("Python")])
    in_description = keyword_filter.evaluate(
        job(title="Engineer", description="python shop"), [inc("PYTHON", DESC)]
    )
    as_exclude = keyword_filter.evaluate(job(title="Python dev"), [exc("python")])

    assert in_title.matched is True
    assert in_description.matched is True
    assert as_exclude.reasons == ["excluded: 'python' in title"]


def test_many_distinct_terms_across_many_calls_stay_correct() -> None:
    keyword_filter = KeywordFilter()

    for n in range(2000):
        hit = keyword_filter.evaluate(job(title=f"tool{n} Engineer"), [inc(f"tool{n}")])
        miss = keyword_filter.evaluate(job(title=f"tool{n}x Engineer"), [inc(f"tool{n}")])
        assert hit.matched is True
        assert miss.matched is False
