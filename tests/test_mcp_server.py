import asyncio
import json
import socket
import threading
import time
from datetime import date

import httpx
import pytest
from mcp import Client
from sqlalchemy import select
from sqlalchemy import text as sql_text
from sqlalchemy.exc import InternalError, OperationalError
from sqlalchemy.orm import sessionmaker

from leyes_pe import mcp_server
from leyes_pe.config import Config
from leyes_pe.db.models import (
    VECTOR_DIMENSIONS,
    Article,
    ArticleRuling,
    ArticleStatus,
    FactScope,
    Law,
    RulingEffect,
    TcRuling,
    ValidityAction,
    ValidityFact,
)
from leyes_pe.mcp_server import (
    BGE_M_3_FINGERPRINT,
    MAXIMUM_IN_SEARCH,
    OllamaEmbedder,
    create_server,
    read_only_sessions,
)


class _FakeEmbedder:
    name = "falso"
    dimensions = VECTOR_DIMENSIONS

    def embed(self, texts):
        return [[1.0] * VECTOR_DIMENSIONS for _ in texts]


def _call(server, tool, **arguments):
    async def round_trip():
        async with Client(server) as client:
            return await client.call_tool(tool, arguments)

    result = asyncio.run(round_trip())
    return result.is_error, result.content[0].text


@pytest.fixture
def sessions(session):
    civil = Law(
        kind="DECRETO LEGISLATIVO",
        number="295",
        summary="CÓDIGO CIVIL",
        source_url="https://oficial.example/60",
        consolidation_date=date(2025, 1, 23),
    )
    civil.articles += [
        Article(
            number="1969",
            text="Aquel que por dolo o culpa causa un daño a otro está obligado a indemnizarlo.",
            status=ArticleStatus.AMENDED,
        ),
        Article(number="DCF-Primera", text="Disposición final. " + "extensa " * 1000),
    ]
    children = Law(kind="LEY", number="27337", summary="CÓDIGO DE LOS NIÑOS")
    repealed = Article(
        number="121",
        text="(*) Artículo derogado por el Decreto Legislativo N° 1297.",
        status=ArticleStatus.REPEALED,
        in_force_until=date(2016, 12, 30),
    )
    children.articles.append(repealed)
    constitution = Law(kind="CONSTITUCION POLITICA DEL PERU", number="1993", summary="")
    constitution.articles.append(Article(number="121", text="Los ministros, reunidos."))
    without_text = Law(kind="LEY", number="30364", summary="Está en el catálogo y sin articulado")
    session.add_all([civil, children, constitution, without_text])
    session.flush()
    session.add(
        ValidityFact(
            article_id=repealed.id,
            action=ValidityAction.REPEALED,
            scope=FactScope.FULL_ARTICLE,
            ambit="Artículo",
            source_law_kind="DECRETO LEGISLATIVO",
            source_law_number="1297",
            date_value=date(2016, 12, 30),
            note_text="(*) Artículo derogado por el Decreto Legislativo N° 1297.",
            note_offset=0,
        )
    )
    session.flush()
    return sessionmaker(bind=session.connection(), join_transaction_mode="create_savepoint")


@pytest.fixture
def server(sessions):
    return create_server(sessions, _FakeEmbedder())


@pytest.fixture
def real_sessions(engine):
    sessions = read_only_sessions(Config().test_database_url)
    yield sessions
    sessions.kw["bind"].dispose()


def test_publishes_two_read_only_tools(server):
    async def list_all():
        async with Client(server) as client:
            return (await client.list_tools()).tools

    tools = asyncio.run(list_all())

    assert {h.name for h in tools} == {"search_articles", "read_article"}
    assert all(h.annotations.read_only_hint for h in tools)


def test_the_cited_article_comes_first_with_reference_validity_and_source(server):
    error, output = _call(server, "search_articles", query="artículo 1969 del Código Civil")

    assert not error
    assert output.startswith("DECRETO LEGISLATIVO 295, art. 1969 (vigente, texto modificado)\n")
    assert "Código Civil" in output
    assert "está obligado a indemnizarlo" in output
    assert "https://oficial.example/60 (texto actualizado al 23/01/2025)" in output
    assert "AVISO" not in output


@pytest.mark.parametrize(
    ("query", "notice"),
    [
        (
            "artículo 121 de la Ley 27337",
            "LEY 27337, art. 121 está DEROGADO por DECRETO LEGISLATIVO 1297 (30/12/2016).",
        ),
        ("artículo 121 de la Ley 30364", "LEY 30364 no está en esta base"),
        ("artículo 121 de la Ley 99999", "LEY 99999 no está en esta base"),
        ("artículo 121 del Código Civil", "DECRETO LEGISLATIVO 295 no tiene en esta base"),
    ],
)
def test_if_it_cannot_give_what_is_cited_it_says_so_first(server, query, notice):
    error, output = _call(server, "search_articles", query=query)

    assert not error
    assert output.startswith(f"AVISO: {notice}")
    assert "CONSTITUCION POLITICA DEL PERU 1993, art. 121 (vigente)" in output


def test_a_long_article_is_trimmed_in_the_search_and_whole_when_read(server):
    _, sought = _call(server, "search_articles", query="disposición extensa")
    _, read_one = _call(
        server,
        "read_article",
        law="Código Civil",
        article="Primera Disposición Complementaria Final",
    )

    assert "[recortado: faltan " in sought
    assert "léelo entero con read_article]" in sought
    assert len(sought) < MAXIMUM_IN_SEARCH + 500
    assert "recortado" not in read_one
    assert read_one.count("extensa") == 1000


def test_without_results_it_does_not_stay_silent(server):
    error, output = _call(server, "search_articles", query="xilófono")

    assert not error
    assert output == "No hay ningún artículo en la base de leyes."


@pytest.mark.parametrize("law", ["Código Civil", "d. leg. 295", "DECRETO LEGISLATIVO 295"])
@pytest.mark.parametrize("article", ["1969", "art. 1969", "Artículo 1969", 1969])
def test_an_article_is_read_by_the_name_people_use(server, law, article):
    error, output = _call(server, "read_article", law=law, article=article)

    assert not error
    assert output.startswith("DECRETO LEGISLATIVO 295, art. 1969 (")


@pytest.mark.parametrize("article", ["DCF-Primera", "Primera Disposición Complementaria Final"])
def test_a_provision_is_requested_and_cited_by_its_real_name(server, article):
    _, output = _call(server, "read_article", law="Código Civil", article=article)

    assert output.startswith(
        "DECRETO LEGISLATIVO 295, Primera Disposición Complementaria Final (vigente)"
    )


def test_a_resolution_with_a_slash_in_the_number_is_read(server, session):
    resolution = Law(kind="RESOLUCION", number="039-2013-SUNARP/SN", summary="")
    resolution.articles.append(Article(number="1", text="Objeto del reglamento."))
    session.add(resolution)
    session.flush()

    _, output = _call(server, "read_article", law="Resolución 039-2013-SUNARP/SN", article="1")

    assert output.startswith("RESOLUCION 039-2013-SUNARP/SN, art. 1 (vigente)")


def test_a_repealed_one_can_be_read_and_is_marked(server):
    _, output = _call(server, "read_article", law="Ley 27337", article="121")

    assert output.startswith("LEY 27337, art. 121 (DEROGADO)\n")


@pytest.mark.parametrize(
    ("effect", "header"),
    [
        (RulingEffect.ANNULLED, "(ANULADO)\nANULADO por el Tribunal Constitucional"),
        (
            RulingEffect.PARTLY_ANNULLED,
            "(vigente, texto modificado)\nANULADO EN PARTE por el Tribunal Constitucional",
        ),
        (
            RulingEffect.INTERPRETED,
            "(vigente, texto modificado)\nINTERPRETADO por el Tribunal Constitucional",
        ),
    ],
)
def test_what_the_court_said_goes_before_the_text(server, session, effect, header):
    session.add(
        TcRuling(
            case_file="00001-2026-PI/TC",
            date_value=date(2026, 1, 23),
            url="https://tc.example/1.pdf",
            effects=[
                ArticleRuling(
                    article=session.scalar(select(Article).where(Article.number == "1969")),
                    effect=effect,
                    detail="Anuló la culpa.",
                )
            ],
        )
    )
    session.flush()

    _, output = _call(server, "read_article", law="Código Civil", article="1969")

    assert output.startswith(
        f"DECRETO LEGISLATIVO 295, art. 1969 {header} (Exp. 00001-2026-PI/TC, 23/01/2026): "
        "Anuló la culpa. Sentencia: https://tc.example/1.pdf\n"
    )


def test_missing_law_and_missing_article_are_stated_differently(server):
    _, in_catalog = _call(server, "read_article", law="Ley 30364", article="1")
    _, unknown = _call(server, "read_article", law="ley de la selva", article="1")
    _, without_article = _call(server, "read_article", law="Código Civil", article="7")

    assert "LEY 30364 no está en esta base, que tiene el texto de 3 normas." in in_catalog
    assert "«ley de la selva» no está en esta base" in unknown
    assert "no significa que no exista" in in_catalog
    assert without_article.startswith(
        "DECRETO LEGISLATIVO 295 tiene 2 artículos en esta base y ninguno es «7»."
    )


class _LocalEmbedder(_FakeEmbedder):
    def __init__(self, fits=True):
        self.fits = fits
        self.times = 0

    def embed(self, texts):
        self.times += 1
        if not self.fits:
            raise OSError("[WinError 1455] El archivo de paginación es demasiado pequeño")
        return super().embed(texts)


class _Ollama:
    def __init__(self, fingerprint=BGE_M_3_FINGERPRINT, switched_on=True, status=200):
        self.fingerprint, self.switched_on, self.status = fingerprint, switched_on, status
        self.requested = []
        self.client = httpx.Client(
            base_url="http://ollama.test", transport=httpx.MockTransport(self._answer)
        )

    def _answer(self, http_request):
        self.requested.append(http_request.url.path)
        if not self.switched_on:
            raise httpx.ConnectError("connection refused")
        if http_request.url.path == "/api/tags":
            other = {"name": "qwen3.5:2b", "digest": "0" * 64}
            return httpx.Response(
                200, json={"models": [other, {"name": "bge-m3:latest", "digest": self.fingerprint}]}
            )
        self.model = json.loads(http_request.content)["model"]
        return httpx.Response(self.status, json={"embeddings": [[2.0] * VECTOR_DIMENSIONS]})


def test_with_ollama_on_no_model_is_loaded_here():
    ollama, local = _Ollama(), _LocalEmbedder()

    vectors = OllamaEmbedder(local, ollama.client).embed(["despido"])

    assert vectors == [[2.0] * VECTOR_DIMENSIONS]
    assert ollama.model == "bge-m3:latest"
    assert local.times == 0


@pytest.mark.parametrize("ollama", [_Ollama(switched_on=False), _Ollama(fingerprint="f" * 64)])
def test_without_ollama_or_with_another_model_the_local_is_used_and_it_is_not_asked_again(ollama):
    local = _LocalEmbedder()
    embedder = OllamaEmbedder(local, ollama.client)

    embedder.embed(["uno"])
    embedder.embed(["dos"])

    assert local.times == 2
    assert ollama.requested == ["/api/tags"]


def test_if_ollama_is_up_and_fails_no_other_model_is_loaded_on_top():
    local = _LocalEmbedder()

    with pytest.raises(httpx.HTTPStatusError):
        OllamaEmbedder(local, _Ollama(status=500).client).embed(["despido"])

    assert local.times == 0


def test_if_the_local_model_did_not_fit_starting_ollama_fixes_it_without_restarting():
    ollama = _Ollama(switched_on=False)
    embedder = OllamaEmbedder(_LocalEmbedder(fits=False), ollama.client)
    with pytest.raises(OSError, match="1455"):
        embedder.embed(["despido"])

    ollama.switched_on = True

    assert embedder.embed(["despido"]) == [[2.0] * VECTOR_DIMENSIONS]


def test_with_the_database_off_it_says_how_to_start_it():
    def switched_off():
        raise OperationalError("SELECT 1", {}, Exception("connection refused"))

    server = create_server(switched_off, _FakeEmbedder())

    for tool, arguments in (
        ("search_articles", {"query": "despido arbitrario"}),
        ("read_article", {"law": "Código Civil", "article": "1969"}),
    ):
        error, output = _call(server, tool, **arguments)
        assert error
        assert "docker start leyes-pe-db" in output


def test_a_database_that_is_really_off_is_noticed_in_seconds(monkeypatch):
    monkeypatch.setattr(mcp_server, "WAITS_FOR_THE_DATABASE", 1)
    with socket.socket() as reserved:
        reserved.bind(("127.0.0.1", 0))
        closed_port = reserved.getsockname()[1]
        switched_off = read_only_sessions(
            f"postgresql+psycopg://nadie@127.0.0.1:{closed_port}/nada"
        )
        server = create_server(switched_off, _FakeEmbedder())

        started = time.perf_counter()
        error, output = _call(server, "read_article", law="Código Civil", article="1969")

    assert error
    assert "docker start leyes-pe-db" in output
    assert time.perf_counter() - started < 10


def test_without_memory_for_the_model_it_says_so_and_reading_still_works(sessions):
    server = create_server(sessions, _LocalEmbedder(fits=False))

    error, output = _call(server, "search_articles", query="despido arbitrario")
    assert error
    assert "falta de memoria" in output

    error, _ = _call(server, "read_article", law="Código Civil", article="1969")
    assert not error


def test_two_simultaneous_searches_do_not_enter_the_model_together(real_sessions):
    class Counter(_FakeEmbedder):
        def __init__(self):
            self.inside = self.maximum = self.times = 0
            self._lock = threading.Lock()

        def embed(self, texts):
            with self._lock:
                self.inside += 1
                self.times += 1
                self.maximum = max(self.maximum, self.inside)
            time.sleep(0.05)
            with self._lock:
                self.inside -= 1
            return super().embed(texts)

    counter = Counter()
    server = create_server(real_sessions, counter)

    async def at_once():
        async with Client(server) as client:
            await asyncio.gather(
                *(client.call_tool("search_articles", {"query": c}) for c in ("uno", "dos"))
            )

    asyncio.run(at_once())

    assert counter.times == 2
    assert counter.maximum == 1


def test_a_write_is_rejected_by_postgres(real_sessions):
    with real_sessions() as session, pytest.raises(InternalError, match="read-only transaction"):
        session.execute(sql_text("DELETE FROM articulo"))
