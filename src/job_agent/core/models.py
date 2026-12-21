    ashby_org: str | None = None
    lever_site: str | None = None
class AshbyRef(BaseModel):
    """An Ashby org slug, and a job id when the link points at one job."""

    org: str
    job_id: str | None = None


class LeverRef(BaseModel):
    """A Lever site slug, optional job id and whether the EU host was used."""

    site: str
    job_id: str | None = None
    eu: bool = False

