"""Initial schema: companies, search_terms, jobs, workflow_runs and the jobs_view view.

Hand-written (see docs/PHASE1.md section 6). Enum-like columns are plain `text` with
CHECK constraints rather than Postgres enums, so NocoDB can edit them and adding a
value later is a one-line constraint change.

Revision ID: 0001
Revises:
Create Date: 2026-12-21
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0001"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ATS_TYPES = ("greenhouse", "unknown")
COMPANY_ORIGINS = ("file", "freehire", "nocodb")
JOB_STATUSES = ("new", "interested", "applied", "rejected", "ignore")
TERM_TYPES = ("include", "exclude")
TERM_FIELDS = ("title", "description", "location")

# Title terms for the freehire categories the old project searched:
# software_engineering, backend, fullstack, ml_ai, ai_engineering, data_science.
INCLUDE_TITLE_TERMS = (
    "software engineer",
    "software developer",
    "software engineering",
    "backend",
    "back end",
    "back-end",
    "fullstack",
    "full stack",
    "full-stack",
    "machine learning",
    "ml",
    "ai",
    "artificial intelligence",
    "data scientist",
    "data science",
    "data engineer",
    "data analyst",
    "llm",
    "nlp",
    "deep learning",
    "computer vision",
    "mlops",
    "sde",
)

# freehire searched intern, junior and middle only, so titles above that are excluded.
EXCLUDE_TITLE_TERMS = (
    "senior",
    "sr",
    "staff",
    "principal",
    "lead",
    "head of",
    "director",
    "vice president",
    "vp",
    "manager",
    "architect",
)

# The freehire places (UK, Netherlands, Paris, UAE, India), plus hubs Greenhouse often
# lists without a country. Terms match as whole words with no country check, so names
# shared with other places ("wales", "england") and "remote" are left out.
INCLUDE_LOCATION_TERMS = (
    "united kingdom",
    "uk",
    "scotland",
    "northern ireland",
    "london",
    "manchester",
    "edinburgh",
    "cambridge",
    "bristol",
    "glasgow",
    "leeds",
    "oxford",
    "belfast",
    "netherlands",
    "amsterdam",
    "rotterdam",
    "utrecht",
    "eindhoven",
    "the hague",
    "den haag",
    "paris",
    "united arab emirates",
    "uae",
    "dubai",
    "abu dhabi",
    "india",
    "bengaluru",
    "bangalore",
    "mumbai",
    "delhi",
    "hyderabad",
    "pune",
    "chennai",
    "gurugram",
    "gurgaon",
    "noida",
)

JOBS_VIEW_SQL = """
CREATE VIEW jobs_view AS
SELECT
    j.*,
    c.name AS company,
    current_date - COALESCE(j.posted_at, j.first_seen_at)::date AS days_since_posted
FROM jobs AS j
JOIN companies AS c ON c.id = j.company_id
"""


def _one_of(column: str, values: Sequence[str]) -> str:
    """SQL condition that `column` holds one of the given fixed values."""
    quoted = ", ".join(f"'{value}'" for value in values)
    return f"{column} IN ({quoted})"


def _seed_rows() -> list[dict[str, str]]:
    """The initial search terms, as rows for `search_terms`."""
    groups = (
        ("include", "title", INCLUDE_TITLE_TERMS),
        ("exclude", "title", EXCLUDE_TITLE_TERMS),
        ("include", "location", INCLUDE_LOCATION_TERMS),
    )
    return [
        {"term": term, "type": term_type, "field": field}
        for term_type, field, terms in groups
        for term in terms
    ]


def _create_companies() -> None:
    """Create `companies`, keyed by the unique `name_key`."""
    op.create_table(
        "companies",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), primary_key=True),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("name_key", sa.Text(), nullable=False),
        sa.Column("careers_url", sa.Text(), nullable=True),
        sa.Column("ats_type", sa.Text(), nullable=False, server_default="unknown"),
        sa.Column("ats_slug", sa.Text(), nullable=True),
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("origin", sa.Text(), nullable=False),
        sa.Column("discovered_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("file_synced_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("name_key", name="uq_companies_name_key"),
        sa.CheckConstraint("name_key <> ''", name="ck_companies_name_key_not_empty"),
        sa.CheckConstraint(_one_of("ats_type", ATS_TYPES), name="ck_companies_ats_type"),
        sa.CheckConstraint(_one_of("origin", COMPANY_ORIGINS), name="ck_companies_origin"),
    )
    op.create_index("ix_companies_ats_type", "companies", ["ats_type"])


def _create_search_terms() -> None:
    """Create `search_terms` and seed it."""
    search_terms = op.create_table(
        "search_terms",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), primary_key=True),
        sa.Column("term", sa.Text(), nullable=False),
        sa.Column("type", sa.Text(), nullable=False),
        sa.Column("field", sa.Text(), nullable=False, server_default="title"),
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.UniqueConstraint("term", "type", "field", name="uq_search_terms_term_type_field"),
        sa.CheckConstraint("btrim(term) <> ''", name="ck_search_terms_term_not_empty"),
        sa.CheckConstraint(_one_of("type", TERM_TYPES), name="ck_search_terms_type"),
        sa.CheckConstraint(_one_of("field", TERM_FIELDS), name="ck_search_terms_field"),
    )
    op.bulk_insert(search_terms, _seed_rows())


def _create_jobs() -> None:
    """Create `jobs`, one row per (company, source, source_job_id)."""
    op.create_table(
        "jobs",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), primary_key=True),
        sa.Column(
            "company_id",
            sa.BigInteger(),
            sa.ForeignKey("companies.id", name="fk_jobs_company_id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("source", sa.Text(), nullable=False),
        sa.Column("source_job_id", sa.Text(), nullable=False),
        # Which source last wrote the row, so freehire never overwrites Greenhouse data.
        sa.Column("via", sa.Text(), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("url", sa.Text(), nullable=False),
        sa.Column("location", sa.Text(), nullable=True),
        sa.Column("location_verified", sa.Boolean(), nullable=True),
        sa.Column("work_mode", sa.Text(), nullable=True),
        sa.Column("seniority", sa.Text(), nullable=True),
        sa.Column("category", sa.Text(), nullable=True),
        sa.Column("employment_type", sa.Text(), nullable=True),
        sa.Column("visa_sponsorship", sa.Boolean(), nullable=True),
        sa.Column("salary_min", sa.Double(), nullable=True),
        sa.Column("salary_max", sa.Double(), nullable=True),
        sa.Column("salary_currency", sa.Text(), nullable=True),
        sa.Column("salary_period", sa.Text(), nullable=True),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("posted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("posted_at_approx", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("first_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("closed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("matched", sa.Boolean(), nullable=False),
        sa.Column(
            "filter_reasons",
            postgresql.ARRAY(sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::text[]"),
        ),
        sa.Column("opened_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("status", sa.Text(), nullable=False, server_default="new"),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("applied", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.UniqueConstraint(
            "company_id", "source", "source_job_id", name="uq_jobs_company_source_job"
        ),
        sa.CheckConstraint(_one_of("status", JOB_STATUSES), name="ck_jobs_status"),
    )
    op.create_index("ix_jobs_posted_at", "jobs", ["posted_at"])
    # Serves jobs_to_open: open, matched jobs by status, newest first.
    op.create_index(
        "ix_jobs_open_matched",
        "jobs",
        ["status", sa.text("posted_at DESC NULLS LAST")],
        postgresql_where=sa.text("matched AND closed_at IS NULL"),
    )


def _create_workflow_runs() -> None:
    """Create `workflow_runs`, one row per finished workflow run."""
    op.create_table(
        "workflow_runs",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), primary_key=True),
        sa.Column("workflow", sa.Text(), nullable=False),
        sa.Column("run_id", sa.Text(), nullable=False),
        sa.Column("ok", sa.Boolean(), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "summary",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.CheckConstraint("finished_at >= started_at", name="ck_workflow_runs_finished_after"),
    )
    # Serves last_successful_run.
    op.create_index(
        "ix_workflow_runs_ok_finished",
        "workflow_runs",
        ["workflow", "finished_at"],
        postgresql_where=sa.text("ok"),
    )


def upgrade() -> None:
    """Create the four tables, seed search_terms and create jobs_view."""
    _create_companies()
    _create_search_terms()
    _create_jobs()
    _create_workflow_runs()
    op.execute(JOBS_VIEW_SQL)


def downgrade() -> None:
    """Drop everything upgrade created, view first, then tables in dependency order."""
    op.execute("DROP VIEW IF EXISTS jobs_view")
    op.drop_table("workflow_runs")
    op.drop_table("jobs")
    op.drop_table("search_terms")
    op.drop_table("companies")
