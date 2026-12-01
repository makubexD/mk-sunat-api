"""Step 1: the package scaffold."""

from importlib.metadata import version

import mk_sunat


def test_version_is_declared() -> None:
    """Step 1: the package declares version 0.1.0."""
    assert mk_sunat.__version__ == "0.1.0"


def test_installed_metadata_matches() -> None:
    """Step 1: the build reads the version from __version__."""
    assert version("mk-sunat-api") == mk_sunat.__version__
