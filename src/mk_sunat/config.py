"""Library configuration, built by the caller from its own secret store."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr


class SunatConfig(BaseModel):
    """Which providers to use, and their credentials."""

    # A refused value is left out of the error text, since it can be a credential.
    model_config = ConfigDict(frozen=True, hide_input_in_errors=True)

    providers: tuple[Literal["perunio", "sol"], ...] = ("perunio", "sol")
    #: The SOL portal route is unofficial, so it is off by default.
    sol_enabled: bool = False
    perunio_api_key: SecretStr | None = None
    #: For ``validate_document``.
    apiperu_token: SecretStr | None = None
    sol_ruc: SecretStr | None = None
    sol_user: SecretStr | None = None
    sol_password: SecretStr | None = None
    #: The API credentials generated in SOL for the SIRE.
    sire_client_id: SecretStr | None = None
    sire_client_secret: SecretStr | None = None
    timeout_seconds: float = Field(default=20, gt=0, allow_inf_nan=False)
