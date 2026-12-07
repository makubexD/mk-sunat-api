"""Step 7: fetch_document and the public surface."""

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

import mk_sunat
from mk_sunat import (
    AuthFailed,
    DocKey,
    FileKind,
    NotFound,
    ProviderUnavailable,
    SunatConfig,
    fetch_document,
)

KEY = DocKey(
    ruc_emisor="20000000001", tipo="01", serie="F001", numero=7, modo="recibido"
)
CONFIG = SunatConfig(perunio_api_key=SecretStr("synthetic-key"))
BODIES = {"pdf": b"%PDF-1.7 ejemplo", "xml": b"<ejemplo/>", "cdr": b"<cdr/>"}
CREDITS = "X-Perunio-Descargas-Restantes"
ALL_KINDS = frozenset({FileKind.cdr, FileKind.pdf, FileKind.xml})
TWO_KINDS = frozenset({FileKind.pdf, FileKind.xml})

AsyncHandler = Callable[[httpx.Request], Awaitable[httpx.Response]]


class Perunio:
    """Fake Perunio: serves each kind, except the request numbers given a status or a delay."""

    def __init__(
        self, fail_on: dict[int, int] | None = None, slow_on: int | None = None
    ) -> None:
        self.kinds: list[str] = []
        self.fail_on = fail_on or {}
        self.slow_on = slow_on
        self.waiting = asyncio.Event()

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        kind = request.url.path.rsplit("/", 1)[-1]
        self.kinds.append(kind)
        number = len(self.kinds)
        if number == self.slow_on:
            self.waiting.set()
            await asyncio.sleep(10)
        if number in self.fail_on:
            return httpx.Response(
                self.fail_on[number],
                json={"error": {"codigo": "COMPROBANTE_NO_ENCONTRADO"}},
            )
        return httpx.Response(
            200, content=BODIES[kind], headers={CREDITS: str(10 - number)}
        )


def make_client(handler: AsyncHandler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


async def test_default_is_one_pdf() -> None:
    """Step 7: by default only the pdf is fetched, and the result is complete."""
    perunio = Perunio()

    async with make_client(perunio) as client:
        fetched = await fetch_document(CONFIG, KEY, client=client)

    assert [file.kind for file in fetched.files] == [FileKind.pdf]
    assert fetched.key == KEY
    assert fetched.provider == "perunio"
    assert fetched.fetched_at.utcoffset() == timedelta(0)
    assert abs(datetime.now(UTC) - fetched.fetched_at) < timedelta(minutes=1)
    assert fetched.credits_left == 9


async def test_kinds_are_fetched_in_order() -> None:
    """Step 7: pdf, xml, cdr in turn; the downloads left come from the last one."""
    perunio = Perunio()

    async with make_client(perunio) as client:
        fetched = await fetch_document(CONFIG, KEY, ALL_KINDS, client=client)

    assert perunio.kinds == ["pdf", "xml", "cdr"]
    assert [file.kind.value for file in fetched.files] == ["pdf", "xml", "cdr"]
    assert fetched.credits_left == 7


@pytest.mark.parametrize(
    ("status", "error_class", "may_have_billed"),
    [(404, NotFound, False), (502, ProviderUnavailable, True)],
)
async def test_first_failure_ends_the_call_with_paid_files(
    status: int,
    error_class: type[NotFound] | type[ProviderUnavailable],
    may_have_billed: bool,
) -> None:
    """Step 7: the failure carries the files already paid for, and nothing more is asked."""
    perunio = Perunio(fail_on={2: status})

    async with make_client(perunio) as client:
        with pytest.raises(error_class) as caught:
            await fetch_document(CONFIG, KEY, ALL_KINDS, client=client)

    assert [file.content for file in caught.value.paid_files] == [BODIES["pdf"]]
    assert caught.value.may_have_billed is may_have_billed
    assert perunio.kinds == ["pdf", "xml"]


async def test_timeout_is_billed_and_keeps_paid_files() -> None:
    """Step 7: when the whole call expires, the pending download may have been charged."""
    perunio = Perunio(slow_on=2)
    cfg = CONFIG.model_copy(update={"timeout_seconds": 0.05})

    async with make_client(perunio) as client:
        with pytest.raises(ProviderUnavailable) as caught:
            await fetch_document(cfg, KEY, TWO_KINDS, client=client)

    assert caught.value.may_have_billed is True
    assert caught.value.__context__ is None
    assert [file.kind for file in caught.value.paid_files] == [FileKind.pdf]


async def test_cancellation_propagates() -> None:
    """Step 7: the caller's cancellation is not turned into an error."""
    perunio = Perunio(slow_on=1)

    async with make_client(perunio) as client:
        task = asyncio.create_task(fetch_document(CONFIG, KEY, client=client))
        await perunio.waiting.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task


async def test_foreign_exception_keeps_its_type_and_carries_paid_files() -> None:
    """ERP review: an error that is not a SunatError still carries the paid files."""
    perunio = Perunio()

    async def handler(request: httpx.Request) -> httpx.Response:
        response = await perunio(request)
        if len(perunio.kinds) == 2:
            raise RuntimeError("ejemplo")
        return response

    async with make_client(handler) as client:
        with pytest.raises(RuntimeError, match="ejemplo") as caught:
            await fetch_document(CONFIG, KEY, ALL_KINDS, client=client)

    paid = getattr(caught.value, "paid_files", ())
    assert [file.kind for file in paid] == [FileKind.pdf]
    assert perunio.kinds == ["pdf", "xml"]


async def test_failing_client_close_carries_paid_files(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ERP review: an error after the last download, closing the client, loses no file."""
    real_client = httpx.AsyncClient

    class FailingClose(real_client):
        async def __aexit__(self, *args: object) -> None:
            raise RuntimeError("ejemplo")

    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda **_: FailingClose(transport=httpx.MockTransport(Perunio())),
    )

    with pytest.raises(RuntimeError, match="ejemplo") as caught:
        await fetch_document(CONFIG, KEY, TWO_KINDS)

    paid = getattr(caught.value, "paid_files", ())
    assert [file.kind for file in paid] == [FileKind.pdf, FileKind.xml]


async def test_cancellation_carries_paid_files() -> None:
    """ERP review: a cancelled call still hands over the files already paid for."""
    perunio = Perunio(slow_on=2)

    async with make_client(perunio) as client:
        task = asyncio.create_task(
            fetch_document(CONFIG, KEY, TWO_KINDS, client=client)
        )
        await perunio.waiting.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError) as caught:
            await task

    paid = getattr(caught.value, "paid_files", ())
    assert [file.kind for file in paid] == [FileKind.pdf]


async def test_outer_timeout_keeps_paid_files_on_its_cause() -> None:
    """ERP review: under a caller's own timeout, the files are on the TimeoutError's cause."""
    perunio = Perunio(slow_on=2)

    async with make_client(perunio) as client:
        with pytest.raises(TimeoutError) as caught:
            async with asyncio.timeout(0.05):
                await fetch_document(CONFIG, KEY, TWO_KINDS, client=client)

    paid = getattr(caught.value.__cause__, "paid_files", ())
    assert [file.kind for file in paid] == [FileKind.pdf]


class ClosingStream(httpx.AsyncByteStream):
    """A complete body whose close then blocks or fails."""

    def __init__(self, body: bytes, error: Exception | None) -> None:
        self.body = body
        self.error = error
        self.closing = asyncio.Event()

    async def __aiter__(self) -> AsyncIterator[bytes]:
        yield self.body

    async def aclose(self) -> None:
        self.closing.set()
        if self.error is not None:
            raise self.error
        await asyncio.sleep(10)


@pytest.mark.parametrize(
    ("close_error", "raised"),
    [
        (None, asyncio.CancelledError),
        (RuntimeError("ejemplo"), RuntimeError),
        (httpx.ReadError("ejemplo"), ProviderUnavailable),
    ],
)
async def test_file_read_before_a_failed_close_is_paid(
    close_error: Exception | None, raised: type[BaseException]
) -> None:
    """ERP review: a file read in full is kept, whatever happens while its response closes."""
    stream = ClosingStream(BODIES["pdf"], close_error)

    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, stream=stream)

    async with make_client(handler) as client:
        task = asyncio.create_task(fetch_document(CONFIG, KEY, client=client))
        await stream.closing.wait()
        if close_error is None:
            task.cancel()
        with pytest.raises(raised) as caught:
            await task

    paid = getattr(caught.value, "paid_files", ())
    assert [file.content for file in paid] == [BODIES["pdf"]]


async def test_foreign_exception_before_any_file_has_empty_paid_files() -> None:
    """ERP review: with nothing downloaded, paid_files is there and empty."""

    async def handler(request: httpx.Request) -> httpx.Response:
        raise RuntimeError("ejemplo")

    async with make_client(handler) as client:
        with pytest.raises(RuntimeError) as caught:
            await fetch_document(CONFIG, KEY, client=client)

    assert getattr(caught.value, "paid_files", None) == ()


@pytest.mark.parametrize(
    ("cfg", "kinds", "error_class", "message"),
    [
        (CONFIG, frozenset[FileKind](), ValueError, "kinds"),
        (
            CONFIG.model_copy(update={"providers": ("sol",)}),
            TWO_KINDS,
            ValueError,
            "providers",
        ),
        (SunatConfig(), TWO_KINDS, AuthFailed, "API key"),
        (SunatConfig(perunio_api_key=SecretStr("")), TWO_KINDS, AuthFailed, "API key"),
        (CONFIG, frozenset({FileKind.pdf, "otro"}), ValueError, "kinds"),
        (
            SunatConfig(perunio_api_key=SecretStr("synthetic-key\n")),
            TWO_KINDS,
            AuthFailed,
            "key",
        ),
        (
            SunatConfig(perunio_api_key=SecretStr("synthetic-ñ")),
            TWO_KINDS,
            AuthFailed,
            "key",
        ),
    ],
    ids=[
        "no-kinds",
        "sol-only",
        "no-key",
        "empty-key",
        "unknown-kind",
        "newline",
        "non-ascii",
    ],
)
async def test_bad_call_sends_no_request(
    cfg: SunatConfig,
    kinds: frozenset[FileKind],
    error_class: type[Exception],
    message: str,
) -> None:
    """Step 7: a call that cannot work fails before any request."""
    perunio = Perunio()

    async with make_client(perunio) as client:
        with pytest.raises(error_class, match=message):
            await fetch_document(cfg, KEY, kinds, client=client)

    assert perunio.kinds == []


@pytest.mark.parametrize("fail_on", [{}, {1: 404}], ids=["success", "failure"])
async def test_owned_client_is_closed(
    monkeypatch: pytest.MonkeyPatch, fail_on: dict[int, int]
) -> None:
    """Step 7: a client created for the call is closed, also on failure."""
    created: list[httpx.AsyncClient] = []
    options: list[dict[str, Any]] = []
    transport = httpx.MockTransport(Perunio(fail_on=fail_on))

    class RecordingClient(httpx.AsyncClient):
        def __init__(self, **kwargs: Any) -> None:
            options.append(kwargs)
            super().__init__(transport=transport, **kwargs)
            created.append(self)

    monkeypatch.setattr("mk_sunat.fetch.httpx.AsyncClient", RecordingClient)

    if fail_on:
        with pytest.raises(NotFound):
            await fetch_document(CONFIG, KEY)
    else:
        await fetch_document(CONFIG, KEY)

    [client] = created
    assert client.is_closed
    assert options == [{"timeout": CONFIG.timeout_seconds}]


async def test_caller_client_stays_open() -> None:
    """Step 7: a caller's client is never closed."""
    async with make_client(Perunio(fail_on={2: 404})) as client:
        await fetch_document(CONFIG, KEY, client=client)
        with pytest.raises(NotFound):
            await fetch_document(CONFIG, KEY, client=client)

        assert not client.is_closed


def test_public_names_import() -> None:
    """Step 7: every name in __all__ is exported."""
    assert len(mk_sunat.__all__) == 25
    for name in mk_sunat.__all__:
        assert hasattr(mk_sunat, name), name
