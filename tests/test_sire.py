"""Plan sire step 4: list_register over a faked SIRE. All data is synthetic."""

import asyncio
import io
import traceback
import zipfile
from collections.abc import Callable
from typing import Any
from urllib.parse import parse_qs

import httpx
import pytest

from mk_sunat import sire
from mk_sunat.config import SunatConfig
from mk_sunat.errors import AuthFailed, ProviderUnavailable, SourceChanged, SunatError
from mk_sunat.sire import list_register

RUC = "20000000001"
PERIOD = "202607"
TOKEN = "synthetic-token"
TICKET = "202600000001"
CREDENTIALS = {
    "sol_ruc": RUC,
    "sol_user": "EJEMPLO1",
    "sol_password": "synthetic-password",
    "sire_client_id": "synthetic-id",
    "sire_client_secret": "synthetic-secret",
}
SALES_HEADER = {
    0: "Ruc",
    2: "Periodo",
    4: "Fecha de emisión",
    6: "Tipo CP/Doc.",
    7: "Serie del CDP",
    8: "Nro CP o Doc. Nro Inicial (Rango)",
    9: "Nro Final (Rango)",
    10: "Tipo Doc Identidad",
    11: "Nro Doc Identidad",
    12: "Apellidos Nombres/ Razón Social",
    14: "BI Gravada",
    15: "Dscto BI",
    16: "IGV / IPM",
    17: "Dscto IGV / IPM",
    25: "Total CP",
    26: "Moneda",
}
PURCHASES_HEADER = {
    0: "Ruc",
    2: "Periodo",
    4: "Fecha de emisión",
    6: "Tipo CP/Doc.",
    7: "Serie del CDP",
    9: "Nro CP o Doc. Nro Inicial (Rango)",
    10: "Nro Final (Rango)",
    11: "Tipo Doc Identidad",
    12: "Nro Doc Identidad",
    13: "Apellidos Nombres/ Razón Social",
    14: "BI Gravado DG",
    15: "IGV / IPM DG",
    16: "BI Gravado DGNG",
    17: "IGV / IPM DGNG",
    18: "BI Gravado DNG",
    19: "IGV / IPM DNG",
    24: "Total CP",
    25: "Moneda",
}
SALE = {
    0: RUC,
    2: PERIOD,
    4: "01/07/2026",
    6: "01",
    7: "F001",
    8: "7",
    11: "20000000028",
    12: "Cliente Ejemplo",
    14: "100",
    16: "18",
    25: "118",
    26: "PEN",
}

Handler = Callable[[httpx.Request], httpx.Response]


def line(values: dict[int, str]) -> str:
    return "|".join(values.get(index, "") for index in range(41))


def proposal(header: dict[int, str], *rows: dict[int, str]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("propuesta.txt", "\n".join(map(line, [header, *rows])))
    return buffer.getvalue()


def ticket(
    state: str, *, files: int = 1, kind_key: str = "codTipoAchivoReporte"
) -> Any:
    file = {"nomArchivoReporte": "reporte.zip", kind_key: "01"}
    return {
        "registros": [
            {
                "numTicket": TICKET,
                "codEstadoProceso": state,
                "codProceso": "10",
                "archivoReporte": [file] * files,
            }
        ]
    }


class FakeSire:
    """Answers each service; a test replaces the answer it is about."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.token: Handler = lambda _: httpx.Response(
            200, json={"access_token": TOKEN, "expires_in": 3600}
        )
        self.export: Handler = lambda _: httpx.Response(200, json={"numTicket": TICKET})
        self.states = [ticket("06")]
        self.status: Handler = self._next_state
        self.download: Handler = lambda _: httpx.Response(
            200, content=proposal(SALES_HEADER, SALE)
        )

    def _next_state(self, _: httpx.Request) -> httpx.Response:
        answer = self.states.pop(0) if len(self.states) > 1 else self.states[0]
        return httpx.Response(200, json=answer)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = request.url.path
        if path.endswith("/oauth2/token/"):
            return self.token(request)
        if path.endswith("consultaestadotickets"):
            return self.status(request)
        if path.endswith("archivoreporte"):
            return self.download(request)
        return self.export(request)

    def last_segments(self) -> list[str]:
        return [r.url.path.rstrip("/").rsplit("/", 1)[-1] for r in self.requests]


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sire, "_POLL_SECONDS", 0)


@pytest.fixture
def fake() -> FakeSire:
    return FakeSire()


async def call(
    fake: FakeSire,
    register: Any = "ventas",
    period: str = PERIOD,
    *,
    cfg: SunatConfig | None = None,
    auth: tuple[str, str] | None = None,
) -> Any:
    cfg = cfg or SunatConfig(**CREDENTIALS)
    transport = httpx.MockTransport(fake)
    async with httpx.AsyncClient(transport=transport, auth=auth) as client:
        return await list_register(cfg, register, period, client=client)


async def test_sales_are_listed(fake: FakeSire) -> None:
    """Plan sire step 4: token, export, poll until ready, download, read."""
    fake.states = [ticket("05"), ticket("06")]

    [entry] = await call(fake)

    assert entry.ruc_emisor == RUC
    assert fake.last_segments() == [
        "token",
        "exportapropuesta",
        "consultaestadotickets",
        "consultaestadotickets",
        "archivoreporte",
    ]
    token_request, export_request = fake.requests[:2]
    assert parse_qs(token_request.content.decode()) == {
        "grant_type": ["password"],
        "scope": ["https://api-sire.sunat.gob.pe"],
        "client_id": ["synthetic-id"],
        "client_secret": ["synthetic-secret"],
        "username": ["20000000001EJEMPLO1"],
        "password": ["synthetic-password"],
    }
    assert "Authorization" not in token_request.headers
    assert export_request.url.host == "api-sire.sunat.gob.pe"
    assert dict(export_request.url.params) == {"codTipoArchivo": "0"}
    for request in fake.requests[1:]:
        assert request.headers["Authorization"] == f"Bearer {TOKEN}"


async def test_purchases_use_their_own_routes(fake: FakeSire) -> None:
    """Plan sire step 4: compras has its export path, book code and download."""
    fake.download = lambda _: httpx.Response(200, content=proposal(PURCHASES_HEADER))

    assert await call(fake, "compras") == []

    _, export, status, download = fake.requests
    assert export.url.path.endswith(
        f"/rce/propuesta/web/propuesta/{PERIOD}/exportacioncomprobantepropuesta"
    )
    assert dict(export.url.params) == {"codTipoArchivo": "0", "codOrigenEnvio": "2"}
    assert status.url.params["codLibro"] == "080000"
    assert dict(download.url.params) == {
        "nomArchivoReporte": "reporte.zip",
        "codTipoArchivoReporte": "01",
        "perTributario": PERIOD,
        "codProceso": "10",
        "numTicket": TICKET,
        "codLibro": "080000",
    }


@pytest.mark.parametrize("kind_key", ["codTipoArchivoReporte", "codTipoAchivoReporte"])
async def test_both_spellings_of_the_file_type(fake: FakeSire, kind_key: str) -> None:
    """Plan sire step 4: either spelling of the file type is sent on."""
    fake.states = [ticket("06", kind_key=kind_key)]

    await call(fake)

    assert fake.requests[-1].url.params["codTipoArchivoReporte"] == "01"


async def test_client_auth_is_not_sent(fake: FakeSire) -> None:
    """Plan sire step 4: the caller's client auth never reaches SUNAT."""
    await call(fake, auth=("someone", "else"))

    assert "Authorization" not in fake.requests[0].headers


@pytest.mark.parametrize(
    ("register", "period"),
    [
        ("ventas", "202613"),
        ("ventas", "2026-07"),
        ("ventas", ""),
        ("x", PERIOD),
    ],
)
async def test_bad_input_makes_no_request(
    fake: FakeSire, register: str, period: str
) -> None:
    """Plan sire step 4: a wrong register or period is refused first."""
    with pytest.raises(ValueError, match="must be"):
        await call(fake, register, period)

    assert fake.requests == []


@pytest.mark.parametrize(
    "changes",
    [{missing: None} for missing in CREDENTIALS]
    + [{"sol_ruc": "20000000002"}, {"sire_client_id": "a/b"}, {"sol_user": ""}],
)
async def test_bad_credentials_make_no_request(
    fake: FakeSire, changes: dict[str, str | None]
) -> None:
    """Plan sire step 4: a missing or malformed credential is refused first."""
    cfg = SunatConfig(**(CREDENTIALS | changes))

    with pytest.raises(AuthFailed, match="missing or malformed"):
        await call(fake, cfg=cfg)

    assert fake.requests == []


@pytest.mark.parametrize(
    ("service", "status"), [("token", 400), ("token", 401), ("export", 403)]
)
async def test_refused_credentials(fake: FakeSire, service: str, status: int) -> None:
    """Plan sire step 4: SUNAT refusing the credentials is AuthFailed."""
    setattr(fake, service, lambda _: httpx.Response(status))

    with pytest.raises(AuthFailed, match=str(status)):
        await call(fake)


def refusal(code: str) -> Handler:
    body = {"cod": "422", "errors": [{"cod": code, "msg": "Ejemplo"}]}
    return lambda _: httpx.Response(422, json=body)


@pytest.mark.parametrize("code", ["1070", "1124", "1518"])
async def test_nothing_to_export_is_empty(fake: FakeSire, code: str) -> None:
    """Plan sire step 4: SUNAT's "no documents" codes give an empty list."""
    fake.export = refusal(code)

    assert await call(fake) == []
    assert len(fake.requests) == 2


async def test_other_refusal_names_its_code(fake: FakeSire) -> None:
    """Plan sire step 4: another 422 shows the status and code, not the text."""
    fake.export = refusal("1007")

    with pytest.raises(SourceChanged, match="422 1007") as caught:
        await call(fake)

    assert "Ejemplo" not in str(caught.value)


async def test_rate_limit_gives_retry_after(fake: FakeSire) -> None:
    """Plan sire step 4: a 429 passes SUNAT's wait on."""
    fake.status = lambda _: httpx.Response(429, headers={"Retry-After": "30"})

    with pytest.raises(ProviderUnavailable) as caught:
        await call(fake)

    assert caught.value.retry_after == 30
    assert caught.value.may_have_billed is False


def cannot_connect(request: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError("no route", request=request)


@pytest.mark.parametrize(
    "handler", [lambda _: httpx.Response(500), cannot_connect], ids=["500", "connect"]
)
async def test_unavailable(fake: FakeSire, handler: Handler) -> None:
    """Plan sire step 4: a server or transport failure is ProviderUnavailable."""
    fake.export = handler

    with pytest.raises(ProviderUnavailable):
        await call(fake)


@pytest.mark.parametrize(
    ("service", "response"),
    [
        ("export", httpx.Response(302, headers={"Location": "https://x.example"})),
        ("export", httpx.Response(200, content=b"<html>")),
        ("export", httpx.Response(200, json={"numTicket": "a b"})),
        ("token", httpx.Response(200, json={"access_token": ""})),
        ("status", httpx.Response(200, json={})),
        ("export", httpx.Response(200, headers={"Content-Encoding": "gzip"})),
        ("download", httpx.Response(404)),
    ],
    ids=[
        "redirect",
        "not JSON",
        "odd ticket",
        "empty token",
        "no registros key",
        "compressed",
        "download 404",
    ],
)
async def test_unexpected_answer(
    fake: FakeSire, service: str, response: httpx.Response
) -> None:
    """Plan sire step 4: any other answer is SourceChanged."""
    setattr(fake, service, lambda _: response)

    with pytest.raises(SourceChanged):
        await call(fake)


@pytest.mark.parametrize("limit", ["_MAX_JSON_BYTES", "_MAX_ZIP_BYTES"])
async def test_oversize_answer(
    fake: FakeSire, monkeypatch: pytest.MonkeyPatch, limit: str
) -> None:
    """Plan sire step 4: an answer above its cap is refused."""
    monkeypatch.setattr(sire, limit, 10)

    with pytest.raises(SourceChanged, match="too large"):
        await call(fake)


@pytest.mark.parametrize(
    "answer",
    [ticket("03"), ticket("06", files=0), ticket("06", files=2)],
    ids=["ended with errors", "no file", "two files"],
)
async def test_unusable_ticket(fake: FakeSire, answer: Any) -> None:
    """Plan sire step 4: a finished ticket must give exactly one file."""
    fake.states = [answer]

    with pytest.raises(SourceChanged):
        await call(fake)


async def test_unfinished_export_times_out(fake: FakeSire) -> None:
    """Plan sire step 4: the total timeout ends the polling."""
    fake.states = [ticket("01")]
    cfg = SunatConfig(**CREDENTIALS, timeout_seconds=0.05)

    with pytest.raises(ProviderUnavailable, match="in time"):
        await call(fake, cfg=cfg)


@pytest.mark.parametrize("failure", ["token 401", "token junk", "connect", "timeout"])
async def test_traceback_holds_no_secret(fake: FakeSire, failure: str) -> None:
    """Plan sire step 4: no error carries a credential or the token."""
    cfg = SunatConfig(**CREDENTIALS, timeout_seconds=0.05)
    if failure == "token 401":
        fake.token = lambda _: httpx.Response(401)
    elif failure == "token junk":
        fake.token = lambda _: httpx.Response(200, json={"token": TOKEN})
    elif failure == "connect":
        fake.export = cannot_connect
    else:
        fake.states = [ticket("01")]

    transport = httpx.MockTransport(fake)
    async with httpx.AsyncClient(transport=transport) as client:
        with pytest.raises(SunatError) as caught:
            await list_register(cfg, "ventas", PERIOD, client=client)

    assert_no_secret(caught.value)


def assert_no_secret(error: BaseException) -> None:
    """The traceback, its chain and its locals hold no credential or token."""
    report = "".join(
        traceback.TracebackException.from_exception(error, capture_locals=True).format()
    ) + repr(error)
    for secret in ("synthetic-secret", "synthetic-password", TOKEN):
        assert secret not in report


async def test_closed_client_leaves_no_secret() -> None:
    """Plan sire step 4: an error that isn't httpx's carries no credential."""
    client = httpx.AsyncClient()
    await client.aclose()

    with pytest.raises(RuntimeError) as caught:
        await list_register(SunatConfig(**CREDENTIALS), "ventas", PERIOD, client=client)

    assert_no_secret(caught.value)


async def test_caller_deadline_leaves_no_secret() -> None:
    """Plan sire step 4: the caller's own deadline carries no credential."""

    async def hang(_: httpx.Request) -> httpx.Response:
        await asyncio.sleep(10)
        return httpx.Response(200)

    async with httpx.AsyncClient(transport=httpx.MockTransport(hang)) as client:
        with pytest.raises(TimeoutError) as caught:
            async with asyncio.timeout(0.05):
                await list_register(
                    SunatConfig(**CREDENTIALS), "ventas", PERIOD, client=client
                )

    assert_no_secret(caught.value)


async def test_own_client_is_closed(
    fake: FakeSire, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Plan sire step 4: without a client, one is made with the timeout and closed."""
    created: list[httpx.AsyncClient] = []
    real_client = httpx.AsyncClient

    def make(*, timeout: float) -> httpx.AsyncClient:
        transport = httpx.MockTransport(fake)
        created.append(real_client(transport=transport, timeout=timeout))
        return created[-1]

    monkeypatch.setattr(sire.httpx, "AsyncClient", make)

    await list_register(SunatConfig(**CREDENTIALS), "ventas", PERIOD)

    [client] = created
    assert client.is_closed
    assert client.timeout == httpx.Timeout(SunatConfig(**CREDENTIALS).timeout_seconds)


async def test_waits_for_its_own_ticket(fake: FakeSire) -> None:
    """Plan sire step 4: another ticket's record is skipped; a numeric state is read."""
    other = ticket("06")
    other["registros"][0]["numTicket"] = "999"
    numeric = ticket("06")
    numeric["registros"][0]["codEstadoProceso"] = 6
    fake.states = [other, numeric]

    assert len(await call(fake)) == 1


async def test_token_unfit_for_a_header(fake: FakeSire) -> None:
    """Plan sire step 4: a token with a line break is never sent."""
    fake.token = lambda _: httpx.Response(200, json={"access_token": "a\r\nb"})

    with pytest.raises(SourceChanged):
        await call(fake)

    assert len(fake.requests) == 1
