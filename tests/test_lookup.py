"""Step 9: RUC lookup over a source of padrón rows."""

import asyncio
from dataclasses import fields, replace
from datetime import UTC, datetime

import pytest

from mk_sunat.config import SunatConfig
from mk_sunat.errors import InvalidRuc, NotFound, ProviderUnavailable
from mk_sunat.lookup import PadronMatch, lookup_ruc
from mk_sunat.padron import Contribuyente, LocalAnexo
from mk_sunat.types import Establishment, Taxpayer

RUC = "20000000001"
OTHER_RUC = "20000000009"
BAD_CHECK_DIGIT = "20000000002"
NOMBRE = "Empresa Ejemplo"
DESCARGADO_AT = datetime(2026, 12, 1, 8, 30, tzinfo=UTC)
CONFIG = SunatConfig()


def make_contribuyente(ruc: str = RUC) -> Contribuyente:
    vacio = Contribuyente(**{field.name: "" for field in fields(Contribuyente)})
    return replace(
        vacio,
        ruc=ruc,
        razon_social=NOMBRE,
        estado="ACTIVO",
        condicion="HABIDO",
        tipo_via="AV.",
        nombre_via="EJEMPLO",
        numero="100",
    )


def make_local(numero: str, ubigeo: str = "150101") -> LocalAnexo:
    vacio = LocalAnexo(**{field.name: "" for field in fields(LocalAnexo)})
    return replace(
        vacio,
        ruc=RUC,
        ubigeo=ubigeo,
        tipo_via="CAL.",
        nombre_via="MUESTRA",
        numero=numero,
    )


def make_match(
    *locales: LocalAnexo,
    ruc: str = RUC,
    descargado_at: datetime = DESCARGADO_AT,
) -> PadronMatch:
    return PadronMatch(
        contribuyente=make_contribuyente(ruc),
        locales=locales,
        descargado_at=descargado_at,
    )


class FakeSource:
    """Answers with one match, or fails or stalls, and records each call."""

    def __init__(
        self,
        match: PadronMatch | None = None,
        *,
        error: Exception | None = None,
        delay_seconds: float = 0,
    ) -> None:
        self.match = match
        self.error = error
        self.delay_seconds = delay_seconds
        self.calls: list[str] = []

    async def buscar(self, ruc: str) -> PadronMatch | None:
        self.calls.append(ruc)
        await asyncio.sleep(self.delay_seconds)
        if self.error is not None:
            raise self.error
        return self.match


async def test_full_match_gives_the_taxpayer() -> None:
    """Step 9: every field comes from the match, and the locales keep their order."""
    source = FakeSource(make_match(make_local("2"), make_local("1")))

    taxpayer = await lookup_ruc(CONFIG, RUC, source=source)

    assert taxpayer == Taxpayer(
        ruc=RUC,
        razon_social=NOMBRE,
        estado="ACTIVO",
        condicion="HABIDO",
        direccion_fiscal="AV. EJEMPLO NRO. 100",
        establishments=(
            Establishment(
                codigo=None,
                tipo=None,
                direccion="CAL. MUESTRA NRO. 2",
                ubigeo="150101",
            ),
            Establishment(
                codigo=None,
                tipo=None,
                direccion="CAL. MUESTRA NRO. 1",
                ubigeo="150101",
            ),
        ),
        source="padron",
        fetched_at=DESCARGADO_AT,
    )
    assert source.calls == [RUC]


async def test_no_locales_gives_no_establishments() -> None:
    """Step 9: a RUC without anexo rows has no establishments."""
    taxpayer = await lookup_ruc(CONFIG, RUC, source=FakeSource(make_match()))

    assert taxpayer.establishments == ()


@pytest.mark.parametrize(
    "ubigeo",
    ["", "-", "15010", "1501011", "15010A", "١٥٠١٠١", "150101\n"],
)
async def test_ubigeo_that_is_not_six_digits_is_none(ubigeo: str) -> None:
    """Step 9: only 6 ASCII digits count as a ubigeo."""
    source = FakeSource(make_match(make_local("1", ubigeo)))

    taxpayer = await lookup_ruc(CONFIG, RUC, source=source)

    assert taxpayer.establishments[0].ubigeo is None


async def test_wrong_check_digit_never_reaches_the_source() -> None:
    """Step 9: an invalid RUC is refused before the source is called."""
    source = FakeSource()

    with pytest.raises(InvalidRuc, match="invalid RUC") as caught:
        await lookup_ruc(CONFIG, BAD_CHECK_DIGIT, source=source)

    assert BAD_CHECK_DIGIT not in str(caught.value)
    assert source.calls == []


async def test_no_match_is_not_found() -> None:
    """Step 9: a source without the RUC means NotFound, with no RUC in the message."""
    with pytest.raises(NotFound, match="padrón") as caught:
        await lookup_ruc(CONFIG, RUC, source=FakeSource())

    assert RUC not in str(caught.value)


async def test_slow_source_is_unavailable() -> None:
    """Step 9: cfg.timeout_seconds bounds the call to the source."""
    config = SunatConfig(timeout_seconds=0.01)
    source = FakeSource(make_match(), delay_seconds=10)

    with pytest.raises(ProviderUnavailable, match="timed out") as caught:
        await lookup_ruc(config, RUC, source=source)

    assert caught.value.may_have_billed is False
    assert caught.value.__context__ is None
    assert caught.value.__cause__ is None


@pytest.mark.parametrize(
    ("match", "message"),
    [
        (make_match(ruc=OTHER_RUC), "another RUC"),
        (make_match(descargado_at=datetime(2026, 12, 1, 8, 30)), "timezone"),
    ],
    ids=["other-ruc", "naive-date"],
)
async def test_bad_match_is_refused(match: PadronMatch, message: str) -> None:
    """Step 9: another RUC's match or a naive date is the caller's bug."""
    with pytest.raises(ValueError, match=message) as caught:
        await lookup_ruc(CONFIG, RUC, source=FakeSource(match))

    text = str(caught.value)
    assert RUC not in text
    assert OTHER_RUC not in text
    assert NOMBRE not in text


async def test_another_rucs_local_is_refused() -> None:
    """Step 9: a local of another RUC makes the whole match another RUC's."""
    local = replace(make_local("1"), ruc=OTHER_RUC)

    with pytest.raises(ValueError, match="another RUC"):
        await lookup_ruc(CONFIG, RUC, source=FakeSource(make_match(local)))


async def test_source_error_passes_through() -> None:
    """Step 9: the source's own error reaches the caller unchanged."""
    error = RuntimeError("synthetic source failure")

    with pytest.raises(RuntimeError, match="synthetic") as caught:
        await lookup_ruc(CONFIG, RUC, source=FakeSource(error=error))

    assert caught.value is error


async def test_source_timeout_error_passes_through() -> None:
    """Step 9: a TimeoutError of the source's own is not our deadline."""
    error = TimeoutError("synthetic source timeout")

    with pytest.raises(TimeoutError, match="synthetic") as caught:
        await lookup_ruc(CONFIG, RUC, source=FakeSource(error=error))

    assert caught.value is error
