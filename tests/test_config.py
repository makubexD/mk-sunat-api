"""Step 4: SunatConfig."""

import pytest
from pydantic import SecretStr, ValidationError

from mk_sunat.config import SunatConfig


def test_defaults() -> None:
    """Step 4: the defaults keep SOL off and hold no credentials."""
    config = SunatConfig()

    assert config.providers == ("perunio", "sol")
    assert config.sol_enabled is False
    assert config.perunio_api_key is None
    assert config.sol_ruc is None
    assert config.sol_user is None
    assert config.sol_password is None
    assert config.timeout_seconds == 20


@pytest.mark.parametrize("timeout", [0, float("inf")])
def test_unusable_timeout_is_refused(timeout: float) -> None:
    """Step 4: the timeout must be greater than 0 and finite."""
    with pytest.raises(ValidationError, match="timeout_seconds"):
        SunatConfig(timeout_seconds=timeout)


def test_unknown_provider_is_refused() -> None:
    """Step 4: only the known providers are accepted."""
    with pytest.raises(ValidationError, match="providers"):
        SunatConfig.model_validate({"providers": ("otro",)})


def test_repr_hides_the_key() -> None:
    """Step 4: repr of a config doesn't hold the key."""
    config = SunatConfig(perunio_api_key=SecretStr("synthetic-key"))

    assert "synthetic-key" not in repr(config)


def test_sire_credentials_default_to_none() -> None:
    """Plan sire step 2: the SIRE credentials are optional."""
    cfg = SunatConfig()
    assert cfg.sire_client_id is None
    assert cfg.sire_client_secret is None


def test_sire_secret_is_hidden_from_repr() -> None:
    """Plan sire step 2: a SIRE secret never shows in the config's repr."""
    cfg = SunatConfig(sire_client_secret="synthetic-secret")
    assert "synthetic-secret" not in repr(cfg)
