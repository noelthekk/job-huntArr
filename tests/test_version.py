"""P1.1: the package exposes its version."""

import job_agent


def test_version_is_0_1_0() -> None:
    assert job_agent.__version__ == "0.1.0"


def test_version_is_a_string() -> None:
    assert isinstance(job_agent.__version__, str)
