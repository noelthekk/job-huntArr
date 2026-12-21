"""Keyword filter: marks a job as matched from include and exclude search terms."""

import re
from collections.abc import Sequence
from functools import lru_cache
from typing import ClassVar

from job_agent.core.models import MatchResult, RawJob, SearchTerm, TermField, TermType


@lru_cache(maxsize=1024)
def _term_pattern(term: str) -> re.Pattern[str]:
    """Compile a case-insensitive, whole-word pattern that matches `term` literally.

    Lookarounds are used instead of `\\b` so terms that start or end with a symbol
    (`c++`, `c#`) still need a non-word character, or the text edge, on each side.
    """
    return re.compile(rf"(?<!\w){re.escape(term)}(?!\w)", re.IGNORECASE)


def _term_matches(term: SearchTerm, text: str) -> bool:
    """Return True when the term appears in `text` as a whole word."""
    return _term_pattern(term.term).search(text) is not None


def _field_text(job: RawJob, field: TermField) -> str | None:
    """Return the job's text for `field`, or None when the job has none."""
    match field:
        case TermField.TITLE:
            return job.title
        case TermField.DESCRIPTION:
            return job.description
        case TermField.LOCATION:
            return job.location


def _exclude_reasons(job: RawJob, excludes: Sequence[SearchTerm]) -> list[str]:
    """Return one reason per exclude term that matches its field."""
    reasons: list[str] = []
    for term in excludes:
        text = _field_text(job, term.field)
        if text is not None and _term_matches(term, text):
            reasons.append(f"excluded: '{term.term}' in {term.field.value}")
    return reasons


def _include_group_reason(job: RawJob, field: TermField, group: Sequence[SearchTerm]) -> str | None:
    """Return the failure reason for one field's include group, or None when it passes."""
    text = _field_text(job, field)
    if text is None:
        # A job with no description is not penalised; one with no location cannot be placed.
        return "no location" if field is TermField.LOCATION else None
    if any(_term_matches(term, text) for term in group):
        return None
    return f"no include match in {field.value}"


def _include_reasons(job: RawJob, includes: Sequence[SearchTerm]) -> list[str]:
    """Return one reason per field whose include group the job fails."""
    reasons: list[str] = []
    for field in TermField:
        group = [term for term in includes if term.field is field]
        if not group:
            continue
        reason = _include_group_reason(job, field, group)
        if reason is not None:
            reasons.append(reason)
    return reasons


class KeywordFilter:
    """Matches jobs against include and exclude search terms, case-insensitively on whole words."""

    name: ClassVar[str] = "keyword"

    def evaluate(self, job: RawJob, terms: Sequence[SearchTerm]) -> MatchResult:
        """Return whether `job` matches the active `terms`, with every failure reason.

        Exclude terms veto when they match their field. Include terms are grouped by
        field, and every group must have at least one match. Raises nothing.
        """
        active = [term for term in terms if term.active]
        excludes = [term for term in active if term.type is TermType.EXCLUDE]
        includes = [term for term in active if term.type is TermType.INCLUDE]
        reasons = _exclude_reasons(job, excludes) + _include_reasons(job, includes)
        return MatchResult(matched=not reasons, reasons=reasons)
