"""ATS detection: parse public job links, guess board tokens and probe Greenhouse boards."""
from job_agent.core.models import AshbyRef, GreenhouseRef, LeverRef
_ASHBY_HOST = "jobs.ashbyhq.com"
_LEVER_HOST = "jobs.lever.co"
_LEVER_EU_HOST = "jobs.eu.lever.co"
_ASHBY_JOB_ID = re.compile(r"[A-Za-z0-9_-]+")
_LEVER_JOB_ID = re.compile(r"[A-Za-z0-9_-]+")
def parse_ashby_url(url: str) -> AshbyRef | None:
    """Return the Ashby org slug and optional job id from a public Ashby job URL."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or parts.hostname != _ASHBY_HOST:
        return None
    segments = [segment for segment in parts.path.split("/") if segment]
    if len(segments) == 1:
        org, job_id = segments[0], None
    elif len(segments) == 2:
        org, job_id = segments
    else:
        return None
    if not _TOKEN.fullmatch(org.lower()):
        return None
    if job_id is not None and not _ASHBY_JOB_ID.fullmatch(job_id):
        return None
    return AshbyRef(org=org.lower(), job_id=job_id)


def parse_lever_url(url: str) -> LeverRef | None:
    """Return the Lever site slug, optional job id and host region from a public Lever URL."""
    try:
        parts = urlsplit(url)
        host = parts.hostname
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or host not in (_LEVER_HOST, _LEVER_EU_HOST):
        return None
    segments = [segment for segment in parts.path.split("/") if segment]
    if len(segments) == 1:
        site, job_id = segments[0], None
    elif len(segments) == 2:
        site, job_id = segments
    else:
        return None
    if not _TOKEN.fullmatch(site.lower()):
        return None
    if job_id is not None and not _LEVER_JOB_ID.fullmatch(job_id):
        return None
    return LeverRef(site=site.lower(), job_id=job_id, eu=host == _LEVER_EU_HOST)

