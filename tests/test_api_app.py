import json
import threading
import time
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from unittest.mock import ANY
from urllib.parse import parse_qs, urlparse

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from leyes_pe.api import app as app_module
from leyes_pe.api.app import NO_BALANCE_REASON, NO_SESSION_REASON, create_app
from leyes_pe.api.auth import (
    AUTHORIZATION_URL,
    COOKIE_NAME,
    IdTokenClaims,
    create_state,
    open_session,
    sign_in_or_register,
    validate_state,
)
from leyes_pe.api.sessions import balance, deposit_credit
from leyes_pe.config import Config
from leyes_pe.db.models import (
    VECTOR_DIMENSIONS,
    Article,
    ArticleStatus,
    Conversation,
    FactScope,
    Law,
    QueryLog,
    TransactionEntry,
    TransactionKind,
    Turn,
    User,
    ValidityAction,
    ValidityFact,
    WebSession,
)
from leyes_pe.engine.models import Verdict
from leyes_pe.llm import STAGES, LlmCall, Telemetry
from leyes_pe.retrieval.embeddings import Variant, embed_corpus
from tests.doubles import ExplodingJudge, FakeGoogle, FakeJudge, FakeWriter

QUESTION = "artículo 1969 del Código Civil"
ANSWER = "Quien causa un daño por dolo o culpa está obligado a indemnizarlo [1]."

CLIENT_ID = "1234567890-abcdefghijklmnop.apps.googleusercontent.com"

PUBLIC_ROUTES = frozenset({"/auth/sign-in", "/auth/callback", "/auth/me", "/auth/sign-out"})

HOUSE_BALANCE = 10_000_000

FILLERS = {"conversation_id": "1", "order": "0", "query_id": "la-que-sea"}


def _parse_sse(body: str) -> list[tuple[str, dict]]:
    events: list[tuple[str, dict]] = []
    for block in body.split("\n\n"):
        name = ""
        data = ""
        for line in block.split("\n"):
            if line.startswith("event:"):
                name = line[len("event:") :].strip()
            elif line.startswith("data:"):
                data += line[len("data:") :].strip()
        if not name or not data:
            continue
        events.append((name, json.loads(data)))
    return events


@dataclass
class _FixedEmbedder:
    queries: list[str] = field(default_factory=list)

    @property
    def name(self) -> str:
        return "fijo-de-prueba"

    @property
    def dimensions(self) -> int:
        return VECTOR_DIMENSIONS

    def embed(self, texts: list[str]) -> list[list[float]]:
        self.queries.extend(texts)
        return [[1.0] + [0.0] * (VECTOR_DIMENSIONS - 1) for _ in texts]


@dataclass
class _SlowWriter(FakeWriter):
    inside: threading.Event = field(default_factory=threading.Event)
    release: threading.Event = field(default_factory=threading.Event)

    def compose(self, query, articles, failures=None) -> str:
        self.inside.set()
        self.release.wait(10)
        return super().compose(query, articles, failures)


@dataclass
class _DelayedWriter(FakeWriter):
    delay: float = 0.3

    def compose(self, query, articles, failures=None) -> str:
        if not self.calls:
            time.sleep(self.delay)
        return super().compose(query, articles, failures)


@dataclass
class _MeasuringWriter(FakeWriter):
    telemetry: Telemetry | None = None
    input_tokens: int = 70
    output_tokens: int = 7

    def compose(self, query, articles, failures=None) -> str:
        if self.telemetry is not None:
            self.telemetry.register(
                LlmCall(
                    stage="redactar",
                    model=self.model,
                    input_tokens=self.input_tokens,
                    output_tokens=self.output_tokens,
                    seconds=0.0,
                )
            )
        return super().compose(query, articles, failures)


@dataclass
class _RewritingJudge(FakeJudge):
    rewritings: dict[str, str] = field(default_factory=dict)

    def rewrite(self, question: str, history: list[tuple[str, str]]) -> str:
        return self.rewritings.get(question, question)


def _config(**extra) -> Config:
    values = {
        "database_url": "postgresql+psycopg://nadie:nada@localhost/ninguna",
        "price_writer_input_usd_million": "0.20",
        "price_writer_output_usd_million": "1.20",
        "price_judge_input_usd_million": "0.40",
        "price_judge_output_usd_million": "1.60",
        "margin_over_llm": "3.5",
        "google_client_id": CLIENT_ID,
        "google_client_secret": "GOOGLE-SECRETO-DE-PRUEBA",
        "google_redirect_uri": "http://127.0.0.1:8000/auth/callback",
        "session_secret": "FIRMA-DE-PRUEBA",
        "session_days": 14,
        "secure_cookie": False,
    }
    values.update(extra)
    return Config(**values)


CONFIG = _config()


@dataclass(frozen=True)
class _Account:
    id: int
    token: str


class _Make:
    def __init__(self, connection) -> None:
        self._create = sessionmaker(bind=connection, join_transaction_mode="create_savepoint")
        self._lock = threading.Lock()
        self._live = 0
        self.owner = self.open_account("111")

    def open_account(self, sub: str, *, balance_micros: int = HOUSE_BALANCE) -> _Account:
        with self.for_the_test() as session:
            user = sign_in_or_register(
                session,
                IdTokenClaims(
                    sub=sub,
                    email=f"quien{sub}@example.com",
                    name=f"Cuenta {sub}",
                    photo_url=None,
                ),
            )
            identifier = user.id
            token = open_session(session, user, CONFIG)
            if balance_micros:
                deposit_credit(session, identifier, balance_micros)
            session.commit()
        return _Account(id=identifier, token=token)

    def for_the_test(self) -> Session:
        return self._create()

    def __call__(self) -> Session:
        session = self._create()
        close_it = session.close

        def close_and_count(*args, **kwargs):
            try:
                return close_it(*args, **kwargs)
            finally:
                with self._lock:
                    self._live -= 1

        with self._lock:
            self._live += 1
        session.close = close_and_count
        return session

    def wait_until_they_close(self, limit: float = 10.0) -> None:
        end = time.monotonic() + limit
        while time.monotonic() < end:
            with self._lock:
                if self._live == 0:
                    return
            time.sleep(0.01)
        raise AssertionError(f"quedan {self._live} sesiones abiertas")


@pytest.fixture
def make(engine):
    connection = engine.connect()
    transaction = connection.begin()
    f = _Make(connection)
    yield f
    f.wait_until_they_close()
    transaction.rollback()
    connection.close()


@pytest.fixture
def session_of_the_test(make):
    with make.for_the_test() as session:
        yield session


@pytest.fixture
def corpus(session_of_the_test):
    civil = Law(kind="DECRETO LEGISLATIVO", number="295", summary="DECRETO SUPREMO")
    civil.articles.append(
        Article(
            number="1969",
            text="Aquel que por dolo o culpa causa un daño a otro está obligado a indemnizarlo.",
        )
    )
    civil.articles.append(
        Article(number="1970", text="Aquel que mediante un bien riesgoso causa un daño.")
    )
    session_of_the_test.add(civil)
    session_of_the_test.commit()
    embed_corpus(session_of_the_test, _FixedEmbedder(), Variant.ONLY, run_batch=2)
    session_of_the_test.commit()
    return civil


def _seed_repealed(session) -> None:
    law = Law(kind="LEY", number="27337", summary="Código de los Niños")
    law.articles.append(
        Article(
            number="121",
            text="El adolescente infractor mayor de catorce años.",
            status=ArticleStatus.REPEALED,
            in_force_until=date(2016, 12, 30),
        )
    )
    session.add(law)
    session.flush()
    session.add(
        ValidityFact(
            article_id=law.articles[0].id,
            action=ValidityAction.REPEALED,
            scope=FactScope.FULL_ARTICLE,
            ambit="Artículo",
            source_law_kind="DECRETO LEGISLATIVO",
            source_law_number="1297",
            date_value=date(2016, 12, 30),
            note_text=(
                "(*) Artículo derogado por la primera disposición complementaria "
                "derogatoria del Decreto Legislativo N 1297."
            ),
            note_offset=0,
        )
    )
    session.commit()


def _test_app(
    make, *, writer=None, judge=None, telemetry=None, static_files=None, config=None, google=None
):
    the_writer = writer if writer is not None else FakeWriter([ANSWER])
    the_judge = judge if judge is not None else FakeJudge()

    def make_llm():
        return (
            the_writer,
            the_judge,
            telemetry if telemetry is not None else Telemetry(),
        )

    return create_app(
        session_factory=make,
        embedder=_FixedEmbedder(),
        make_llm=make_llm,
        config=config if config is not None else CONFIG,
        google_client=google if google is not None else FakeGoogle(),
        static_files=static_files,
    )


def _cookie(account: _Account) -> dict[str, str]:
    return {COOKIE_NAME: account.token}


def _client(make, *, account=None, **how) -> TestClient:
    return TestClient(
        _test_app(make, **how),
        cookies=_cookie(make.owner if account is None else account),
    )


def _routes_of(app) -> list[tuple[str, str, str]]:
    routes = []
    for route in app.routes:
        if not isinstance(route, APIRoute):
            continue
        concrete = route.path
        for name, value in FILLERS.items():
            concrete = concrete.replace("{" + name + "}", value)
        assert "{" not in concrete, f"parámetro sin relleno en {route.path}: añádelo a RELLENOS"
        for method in sorted(route.methods - {"HEAD", "OPTIONS"}):
            routes.append((route.path, method, concrete))
    return routes


def _app_to_enumerate():
    def forbidden_session():
        raise AssertionError("montar la app no puede abrir ninguna sesión")

    return create_app(
        session_factory=forbidden_session,
        embedder=_FixedEmbedder(),
        make_llm=lambda: (FakeWriter([]), FakeJudge(), Telemetry()),
        config=CONFIG,
        google_client=FakeGoogle(),
    )


ROUTES = _routes_of(_app_to_enumerate())
PROTECTED = [route for route in ROUTES if route[0] not in PUBLIC_ROUTES]


def _ask(client, conversation_id: int, question: str = QUESTION, **body):
    with client.stream(
        "POST",
        f"/conversations/{conversation_id}/query",
        json={"question": question, **body},
    ) as r:
        assert r.status_code == 200
        raw = b"".join(r.iter_bytes()).decode("utf-8")
    return _parse_sse(raw)


def _new_conversation(client) -> int:
    answer = client.post("/conversations")
    assert answer.status_code == 201
    return answer.json()["id"]


class TestTheStream:
    def test_the_events_arrive_in_order_and_articles_before_answer(self, make, corpus):
        client = _client(make)
        conversation = _new_conversation(client)

        events = _ask(client, conversation)

        names = [n for n, _ in events]
        assert names.index("articles") < names.index("answer")
        assert "error" not in names
        assert [(name, payload.get("stage")) for name, payload in events] == [
            ("stage", "clasificando"),
            ("stage", "recuperando"),
            ("articles", None),
            ("stage", "redactando"),
            ("stage", "verificando"),
            ("stage", "verificando"),
            ("answer", None),
        ]
        verifying = [p for n, p in events if p.get("stage") == "verificando"]
        assert [(v["done"], v["total"]) for v in verifying] == [(0, 1), (1, 1)]
        _, articles = events[names.index("articles")]
        assert articles["mode"] == "exacta"
        assert articles["articles"][0]["number"] == "1969"
        _, answer = events[-1]
        assert answer["text"] == ANSWER
        assert [c["mark"] for c in answer["citations"]] == [1]

    def test_no_answer_is_not_an_error(self, make, corpus, session_of_the_test):
        client = _client(
            make,
            writer=FakeWriter([ANSWER, ANSWER]),
            judge=FakeJudge(by_default=Verdict.DOES_NOT_SUPPORT),
        )
        conversation = _new_conversation(client)

        events = _ask(client, conversation)

        names = [n for n, _ in events]
        assert names[-1] == "no_answer"
        assert "error" not in names
        assert "answer" not in names
        final = events[-1][1]
        assert final["reason"] == "citas_no_verificables"
        assert [a["number"] for a in final["articles"]] == ["1969", "1970"]
        assert [f["reason"] for f in final["failed"]] == ["no_sostenida"]
        row = session_of_the_test.query(QueryLog).one()
        assert row.issued_citations == 1
        assert row.verified_citations == 0
        assert row.failed_by_reason == {"no_sostenida": 1}
        assert row.issued_citations == row.verified_citations + sum(row.failed_by_reason.values())
        assert row.had_answer is False
        assert row.repealed is False
        assert row.retries == 1
        turn = session_of_the_test.query(Turn).one()
        assert turn.question == QUESTION
        assert turn.answer is None
        assert turn.citations is None
        assert len(turn.retrieved_articles) == 2

    def test_the_turn_is_persisted_with_what_was_emitted(self, make, corpus, session_of_the_test):
        client = _client(make)
        conversation = _new_conversation(client)

        events = _ask(client, conversation)

        issued = dict(events)
        turn = session_of_the_test.query(Turn).one()
        assert turn.conversation_id == conversation
        assert turn.order == 0
        assert turn.question == QUESTION
        assert turn.rewritten_question is None
        assert turn.answer == issued["answer"]["text"]
        assert turn.citations == issued["answer"]["citations"]
        assert turn.retrieved_articles == issued["articles"]["articles"]

    def test_the_telemetry_is_written_and_carries_no_text(self, make, corpus, session_of_the_test):
        telemetry = Telemetry()
        telemetry.register(
            LlmCall(stage="redactar", model="m", input_tokens=100, output_tokens=40, seconds=0.1)
        )
        client = _client(make, telemetry=telemetry)
        conversation = _new_conversation(client)

        _ask(client, conversation)

        row = session_of_the_test.query(QueryLog).one()
        assert row.mode == "exacta"
        assert row.n_expanded_terms == 0
        assert row.n_retrieved_articles == 2
        assert row.issued_citations == 1
        assert row.verified_citations == 1
        assert row.failed_by_reason == {}
        assert row.retries == 0
        assert row.had_answer is True
        assert row.repealed is False
        assert row.writer_model == "redactor-doble"
        assert row.judge_model == "juez-doble"
        assert set(row.latency_ms_by_stage) == {
            "clasificando",
            "recuperando",
            "articulos",
            "redactando",
            "verificando",
            "total",
        }
        assert row.latency_ms_by_stage["articulos"] <= row.latency_ms_by_stage["total"]
        assert set(row.tokens_by_stage) <= set(STAGES)
        charge = (
            session_of_the_test.query(TransactionEntry)
            .filter_by(kind=TransactionKind.CHARGE.value)
            .one()
        )
        for dump in (str(row.__dict__), str(charge.__dict__)):
            assert QUESTION not in dump
            assert "1969" not in dump
            assert "indemnizarlo" not in dump

    def test_the_rewriting_only_travels_when_there_was_one(self, make, corpus, session_of_the_test):
        client = _client(make)
        conversation = _new_conversation(client)

        first = _ask(client, conversation)
        assert "reformulando" not in [p.get("stage") for _, p in first]

        follow_up = "¿y si hubo dolo?"
        rewritten = "¿qué dice el artículo 1969 del Código Civil sobre el dolo?"
        client = _client(make, judge=_RewritingJudge(rewritings={follow_up: rewritten}))
        second = _ask(client, conversation, follow_up)

        stages = [p for n, p in second if n == "stage"]
        assert stages[0] == {"stage": "reformulando", "question": rewritten}
        turn = session_of_the_test.query(Turn).filter_by(order=1).one()
        assert turn.question == follow_up
        assert turn.rewritten_question == rewritten

        third = _ask(client, conversation, follow_up, literal=True)
        assert "reformulando" not in [p.get("stage") for _, p in third]
        turn = session_of_the_test.query(Turn).filter_by(order=2).one()
        assert turn.question == follow_up
        assert turn.rewritten_question is None

    def test_repealed_is_not_an_error_and_draws_no_stages(self, make, corpus, session_of_the_test):
        _seed_repealed(session_of_the_test)
        client = _client(make)
        conversation = _new_conversation(client)

        events = _ask(client, conversation, question="artículo 121 de la Ley 27337")

        assert [n for n, _ in events] == ["repealed"]
        assert events[0][1]["provenance"] == "nota_del_editor"
        assert events[0][1]["repealed_by"] == "DECRETO LEGISLATIVO 1297"
        row = session_of_the_test.query(QueryLog).one()
        assert row.repealed is True
        assert row.had_answer is False
        assert row.n_retrieved_articles == 0
        turn = session_of_the_test.query(Turn).one()
        assert turn.answer is None
        assert turn.retrieved_articles is None

    def test_a_retry_repeats_composing_and_the_latencies_do_not_move(
        self, make, corpus, session_of_the_test
    ):
        writer = _DelayedWriter(["Algo que no existe [99].", ANSWER])
        client = _client(make, writer=writer)
        conversation = _new_conversation(client)

        events = _ask(client, conversation)

        stages = [p["stage"] for n, p in events if n == "stage"]
        assert stages.count("redactando") == 2
        assert stages.count("verificando") == 4
        assert [n for n, _ in events][-1] == "answer"
        row = session_of_the_test.query(QueryLog).one()
        assert row.retries == 1
        latencies = row.latency_ms_by_stage
        assert latencies["verificando"] - latencies["redactando"] >= 200

    def test_the_engine_error_does_not_leak_the_detail(self, make, corpus, session_of_the_test):
        class _BurstingWriter:
            model = "redactor-que-revienta"

            def compose(self, query, articles, failures=None) -> str:
                raise RuntimeError(f"la clave del proveedor es sk-secreta y {query!r} falló")

        app = _test_app(make, writer=_BurstingWriter())
        client = TestClient(app, cookies=_cookie(make.owner))
        conversation = _new_conversation(client)

        events = _ask(client, conversation)

        assert events[-1][0] == "error"
        reason = events[-1][1]["reason"]
        assert "sk-secreta" not in reason
        assert QUESTION not in reason
        assert session_of_the_test.query(QueryLog).count() == 0
        turn = session_of_the_test.query(Turn).one()
        assert turn.question == QUESTION
        assert turn.answer is None
        assert len(turn.retrieved_articles) == 2
        assert app.state.queries_in_flight == {}

    def test_the_expansion_counts_the_terms_and_does_not_store_them(
        self, make, corpus, session_of_the_test
    ):
        client = _client(make, judge=FakeJudge(expansion=["responsabilidad extracontractual"]))
        conversation = _new_conversation(client)

        events = _ask(client, conversation, question="¿quién paga el daño causado?")

        expanding = [p for n, p in events if p.get("stage") == "expandiendo"]
        assert expanding == [
            {"stage": "expandiendo", "terms": ["responsabilidad extracontractual"]}
        ]
        row = session_of_the_test.query(QueryLog).one()
        assert row.mode == "natural"
        assert row.n_expanded_terms == 1
        assert "responsabilidad" not in str(row.__dict__)

    def test_the_subquestions_travel_in_the_same_milestone_and_make_up_no_new_one(
        self, make, corpus, session_of_the_test
    ):
        client = _client(
            make,
            judge=FakeJudge(
                expansion=["responsabilidad extracontractual"],
                subquestions=["¿quién responde por el daño?", "¿cómo se calcula?"],
            ),
        )
        conversation = _new_conversation(client)

        events = _ask(client, conversation, question="¿quién paga el daño causado?")

        stages = [p["stage"] for n, p in events if n == "stage"]
        assert stages.count("expandiendo") == 1
        assert [p for n, p in events if p.get("stage") == "expandiendo"] == [
            {
                "stage": "expandiendo",
                "terms": ["responsabilidad extracontractual"],
                "subquestions": ["¿quién responde por el daño?", "¿cómo se calcula?"],
            }
        ]
        assert session_of_the_test.query(QueryLog).one().n_expanded_terms == 1


class TestPersistedTokens:
    def test_the_telemetry_tokens_end_up_in_the_row(self, make, corpus, session_of_the_test):
        telemetry = Telemetry()
        telemetry.register(
            LlmCall(stage="redactar", model="m", input_tokens=100, output_tokens=40, seconds=0.1)
        )
        telemetry.register(
            LlmCall(stage="juzgar", model="m", input_tokens=30, output_tokens=2, seconds=0.1)
        )
        client = _client(make, telemetry=telemetry)
        conversation = _new_conversation(client)

        _ask(client, conversation)

        row = session_of_the_test.query(QueryLog).one()
        assert row.input_tokens == 130
        assert row.output_tokens == 42
        assert row.tokens_by_stage == {
            "redactar": {"entrada": 100, "salida": 40},
            "juzgar": {"entrada": 30, "salida": 2},
        }

    def test_two_queries_do_not_share_telemetry(self, make, corpus, session_of_the_test):
        def make_llm():
            telemetry = Telemetry()
            return (
                _MeasuringWriter([ANSWER], telemetry=telemetry),
                FakeJudge(),
                telemetry,
            )

        app = create_app(
            session_factory=make,
            embedder=_FixedEmbedder(),
            make_llm=make_llm,
            config=CONFIG,
            google_client=FakeGoogle(),
            static_files=None,
        )
        client = TestClient(app, cookies=_cookie(make.owner))
        conversation = _new_conversation(client)

        _ask(client, conversation)
        _ask(client, conversation)

        rows = session_of_the_test.query(QueryLog).order_by(QueryLog.id).all()
        assert len(rows) == 2
        assert [f.input_tokens for f in rows] == [70, 70]
        assert [f.output_tokens for f in rows] == [7, 7]
        assert [f.tokens_by_stage for f in rows] == [
            {"redactar": {"entrada": 70, "salida": 7}},
            {"redactar": {"entrada": 70, "salida": 7}},
        ]

    def test_the_repealed_path_leaves_a_measured_zero(self, make, corpus, session_of_the_test):
        _seed_repealed(session_of_the_test)
        client = _client(make)
        conversation = _new_conversation(client)

        events = _ask(client, conversation, question="artículo 121 de la Ley 27337")

        assert [n for n, _ in events] == ["repealed"]
        row = session_of_the_test.query(QueryLog).one()
        assert row.input_tokens == 0
        assert row.output_tokens == 0
        assert row.tokens_by_stage == {}


class TestTheRoutes:
    def test_the_new_conversation_returns_its_id(self, make):
        client = _client(make)

        answer = client.post("/conversations")

        assert answer.status_code == 201
        assert isinstance(answer.json()["id"], int)

    def test_reading_the_conversation_returns_its_turns(self, make, corpus):
        client = _client(make)
        conversation = _new_conversation(client)
        events = dict(_ask(client, conversation))

        body = client.get(f"/conversations/{conversation}").json()

        assert body["id"] == conversation
        assert len(body["turns"]) == 1
        turn = body["turns"][0]
        assert set(turn) == {
            "order",
            "question",
            "rewritten_question",
            "answer",
            "citations",
            "retrieved_articles",
            "created_at",
        }
        assert turn["order"] == 0
        assert turn["answer"] == events["answer"]["text"]
        assert turn["retrieved_articles"] == events["articles"]["articles"]

    def test_listing_the_conversations_gives_them_recent_first(self, make, corpus):
        client = _client(make)
        first_row = _new_conversation(client)
        _ask(client, first_row)
        second_row = _new_conversation(client)

        answer = client.get("/conversations")

        assert answer.status_code == 200
        rows = answer.json()
        assert [f["id"] for f in rows] == [second_row, first_row]
        assert rows[0] == {"id": second_row, "created_at": ANY, "label": None, "turns": 0}
        assert rows[1]["label"] == QUESTION
        assert rows[1]["turns"] == 1
        assert (
            rows[1]["created_at"]
            == json.loads(client.get(f"/conversations/{first_row}").text)["created_at"]
        )

    def test_the_three_routes_of_a_nonexistent_conversation_give_404(self, make):
        client = _client(make)

        assert client.get("/conversations/9999").status_code == 404
        assert client.delete("/conversations/9999").status_code == 404
        assert (
            client.post("/conversations/9999/query", json={"question": QUESTION}).status_code == 404
        )

    def test_without_static_files_nothing_is_mounted(self, make):
        client = _client(make)

        assert client.get("/").status_code == 404

    def test_with_static_files_the_root_serves_the_index(self, make, tmp_path):
        (tmp_path / "index.html").write_text("<h1>la ui</h1>", encoding="utf-8")
        client = _client(make, static_files=tmp_path)

        root = client.get("/")

        assert root.status_code == 200
        assert "la ui" in root.text
        assert client.post("/conversations").status_code == 201


class TestDeletion:
    def test_deleting_the_conversation_deletes_turns_and_leaves_the_telemetry(
        self, make, corpus, session_of_the_test
    ):
        client = _client(make)
        conversation = _new_conversation(client)
        _ask(client, conversation)
        assert session_of_the_test.query(Turn).count() == 1

        deleted = client.delete(f"/conversations/{conversation}")

        assert deleted.status_code == 204
        assert client.get(f"/conversations/{conversation}").status_code == 404
        session_of_the_test.expire_all()
        assert session_of_the_test.query(Turn).count() == 0
        assert session_of_the_test.query(QueryLog).count() == 1

    def test_delete_a_specific_turn(self, make, corpus, session_of_the_test):
        client = _client(make)
        conversation = _new_conversation(client)
        _ask(client, conversation)
        _ask(client, conversation)

        deleted = client.delete(f"/conversations/{conversation}/turns/0")

        assert deleted.status_code == 204
        assert client.delete(f"/conversations/{conversation}/turns/0").status_code == 404
        body = client.get(f"/conversations/{conversation}").json()
        assert [t["order"] for t in body["turns"]] == [1]


class TestCancellation:
    def test_delete_on_ask_marks_the_query_in_flight(self, make, corpus, session_of_the_test):
        writer = _SlowWriter([ANSWER])
        app = _test_app(make, writer=writer)
        client = TestClient(app, cookies=_cookie(make.owner))
        conversation = _new_conversation(client)
        output: dict[str, list] = {}

        def ask_for():
            output["events"] = _ask(client, conversation, query_id="la-mia")

        thread = threading.Thread(target=ask_for)
        thread.start()
        assert writer.inside.wait(10), "el motor no llegó a redactar"

        assert client.delete("/query/la-mia").status_code == 204

        thread.join(10)
        assert not thread.is_alive()
        names = [n for n, _ in output["events"]]
        assert "answer" not in names
        assert "error" not in names
        assert names == ["stage", "stage", "articles", "stage"]

        assert session_of_the_test.query(Turn).count() == 0
        assert session_of_the_test.query(QueryLog).count() == 0
        session_of_the_test.rollback()

        writer.release.set()
        make.wait_until_they_close()

        assert session_of_the_test.query(Turn).count() == 0
        assert session_of_the_test.query(QueryLog).count() == 0
        assert app.state.queries_in_flight == {}

    def test_cancelling_a_query_not_in_flight_gives_404(self, make):
        client = _client(make)

        assert client.delete("/query/la-que-no-existe").status_code == 404

    def test_an_account_cannot_cancel_the_query_of_another(self, make, corpus):
        writer = _SlowWriter([ANSWER])
        app = _test_app(make, writer=writer)
        from_b = TestClient(app, cookies=_cookie(make.owner))
        another = make.open_account("222")
        from_a = TestClient(app, cookies=_cookie(another))
        conversation = _new_conversation(from_b)
        output: dict[str, list] = {}

        thread = threading.Thread(
            target=lambda: output.update(events=_ask(from_b, conversation, query_id="la-de-b"))
        )
        thread.start()
        assert writer.inside.wait(10), "el motor no llegó a redactar"

        foreign = from_a.delete("/query/la-de-b")

        assert foreign.status_code == 404
        assert foreign.json() == from_a.delete("/query/la-que-no-existe").json()
        assert not app.state.queries_in_flight["la-de-b"][0].is_set()

        writer.release.set()
        thread.join(10)
        assert not thread.is_alive()
        assert "answer" in [name for name, _ in output["events"]]

    def test_a_malformed_query_id_is_rejected_and_reserves_nothing(self, make):
        app = _test_app(make)
        client = TestClient(app, cookies=_cookie(make.owner))
        conversation = _new_conversation(client)
        route = f"/conversations/{conversation}/query"

        for bad in ["café-☕", "a\r\nX-Colado: si", "con espacio", "x" * 65, ""]:
            answer = client.post(route, json={"question": QUESTION, "query_id": bad})

            assert answer.status_code == 422, bad
            assert app.state.queries_in_flight == {}, bad

    def test_if_the_answer_is_not_built_the_reservation_is_withdrawn(self, make, monkeypatch):
        app = _test_app(make)
        client = TestClient(app, raise_server_exceptions=False, cookies=_cookie(make.owner))
        conversation = _new_conversation(client)

        def bursts(*args, **kwargs):
            raise RuntimeError("la respuesta no se pudo construir")

        monkeypatch.setattr("leyes_pe.api.app.StreamingResponse", bursts)

        answer = client.post(
            f"/conversations/{conversation}/query",
            json={"question": QUESTION, "query_id": "la-mia"},
        )

        assert answer.status_code == 500
        assert app.state.queries_in_flight == {}

    def test_the_header_says_which_id_the_query_has(self, make, corpus):
        client = _client(make)
        conversation = _new_conversation(client)

        with client.stream(
            "POST", f"/conversations/{conversation}/query", json={"question": QUESTION}
        ) as r:
            query_id = r.headers["x-query-id"]
            r.read()

        assert query_id
        assert client.delete(f"/query/{query_id}").status_code == 404


def test_the_record_of_queries_in_flight_does_not_grow(make, corpus):
    app = _test_app(make)
    client = TestClient(app, cookies=_cookie(make.owner))
    conversation = _new_conversation(client)

    _ask(client, conversation, query_id="una")
    _ask(client, conversation, query_id="otra")

    assert app.state.queries_in_flight == {}


def test_two_queries_with_the_same_id_do_not_overwrite_each_other(make, corpus):
    writer = _SlowWriter([ANSWER])
    client = _client(make, writer=writer)
    conversation = _new_conversation(client)
    thread = threading.Thread(target=lambda: _ask(client, conversation, query_id="repetida"))
    thread.start()
    assert writer.inside.wait(10)

    clash = client.post(
        f"/conversations/{conversation}/query",
        json={"question": QUESTION, "query_id": "repetida"},
    )

    assert clash.status_code == 409
    writer.release.set()
    thread.join(10)


def _claims(**extra) -> dict:
    now = int(time.time())
    base = {
        "iss": "https://accounts.google.com",
        "aud": CLIENT_ID,
        "sub": "110169484474386276334",
        "email": "ada@example.com",
        "name": "Ada Lovelace",
        "picture": "https://lh3.googleusercontent.com/a/falsa",
        "iat": now,
        "exp": now + 3600,
    }
    base.update(extra)
    return base


class TestNoRouteWithoutSession:
    @pytest.mark.parametrize(
        ("path_taken", "method", "concrete"),
        PROTECTED,
        ids=[f"{method} {path_taken}" for path_taken, method, _ in PROTECTED],
    )
    def test_without_cookie_the_route_answers_401(self, make, path_taken, method, concrete):
        client = TestClient(_test_app(make))

        answer = client.request(method, concrete)

        assert answer.status_code == 401
        assert answer.json()["detail"] == NO_SESSION_REASON

    def test_the_split_between_public_and_protected_is_the_declared_one(self):
        paths_taken = {path_taken for path_taken, _, _ in ROUTES}

        assert paths_taken & PUBLIC_ROUTES == PUBLIC_ROUTES
        assert {path_taken for path_taken, _, _ in PROTECTED} == {
            "/conversations",
            "/conversations/{conversation_id}",
            "/conversations/{conversation_id}/turns/{order}",
            "/conversations/{conversation_id}/query",
            "/query/{query_id}",
            "/account",
        }
        assert len(PROTECTED) == 8

    def test_a_made_up_cookie_does_not_get_in(self, make):
        client = TestClient(_test_app(make), cookies={COOKIE_NAME: "esto-no-lo-firmamos-nosotros"})
        without_anything = TestClient(_test_app(make))

        made_up = client.get("/conversations")

        assert made_up.status_code == 401
        assert made_up.json() == without_anything.get("/conversations").json()

    def test_the_static_files_have_no_gatekeeper(self, make, tmp_path):
        (tmp_path / "index.html").write_text("<h1>la ui</h1>", encoding="utf-8")
        client = TestClient(_test_app(make, static_files=tmp_path))

        assert client.get("/").status_code == 200


class TestTheSlidingCookie:
    def test_every_route_with_session_reissues_the_cookie(self, make, corpus):
        app = _test_app(make)
        client = TestClient(app, cookies=_cookie(make.owner))
        conversation = _new_conversation(client)
        another = _new_conversation(client)
        app.state.queries_in_flight["fantasma"] = (threading.Event(), make.owner.id)

        cases = [
            ("/auth/me", "GET", "/auth/me", None),
            ("/conversations", "POST", "/conversations", None),
            ("/conversations", "GET", "/conversations", None),
            ("/conversations/{conversation_id}", "GET", f"/conversations/{conversation}", None),
            (
                "/conversations/{conversation_id}/query",
                "POST",
                f"/conversations/{conversation}/query",
                {"question": QUESTION},
            ),
            (
                "/conversations/{conversation_id}/turns/{order}",
                "DELETE",
                f"/conversations/{conversation}/turns/0",
                None,
            ),
            ("/query/{query_id}", "DELETE", "/query/fantasma", None),
            ("/conversations/{conversation_id}", "DELETE", f"/conversations/{another}", None),
            ("/account", "GET", "/account", None),
        ]
        assert {(path_taken, method) for path_taken, method, _, _ in cases} == {
            (path_taken, method) for path_taken, method, _ in PROTECTED
        } | {("/auth/me", "GET")}

        for path_taken, method, url, body in cases:
            answer = client.request(method, url, json=body)

            assert answer.status_code < 300, (path_taken, answer.status_code)
            cookie = answer.headers.get("set-cookie", "")
            assert COOKIE_NAME in cookie, path_taken
            assert "httponly" in cookie.lower(), path_taken
            assert "Max-Age=" in cookie, path_taken
            assert "samesite=lax" in cookie.lower(), path_taken

    def test_the_row_is_pushed_and_committed(self, make, session_of_the_test, monkeypatch):
        client = _client(make)
        session_of_the_test.expire_all()
        before = session_of_the_test.query(WebSession).one().expires_at
        monkeypatch.setattr("leyes_pe.api.auth._now", lambda: datetime.now(UTC) + timedelta(days=3))

        assert client.get("/auth/me").status_code == 200

        session_of_the_test.expire_all()
        assert session_of_the_test.query(WebSession).one().expires_at > before + timedelta(days=2)

    def test_an_error_response_does_not_reissue_the_cookie(self, make):
        client = _client(make)

        answer = client.get("/conversations/999999")

        assert answer.status_code == 404
        assert "set-cookie" not in answer.headers


class TestAuthMe:
    def test_with_session_it_gives_name_mail_and_photo(self, make):
        client = _client(make)

        answer = client.get("/auth/me")

        assert answer.status_code == 200
        assert answer.json() == {
            "name": "Cuenta 111",
            "email": "quien111@example.com",
            "photo_url": None,
        }

    def test_without_session_it_is_401_and_does_not_blow_up(self, make):
        client = TestClient(_test_app(make))

        answer = client.get("/auth/me")

        assert answer.status_code == 401
        assert answer.json()["detail"] == NO_SESSION_REASON


class TestSignIn:
    def test_redirects_to_google_with_its_state(self, make):
        client = TestClient(_test_app(make))

        answer = client.get("/auth/sign-in", follow_redirects=False)

        assert answer.status_code == 302
        destination = urlparse(answer.headers["location"])
        assert f"{destination.scheme}://{destination.netloc}{destination.path}" == AUTHORIZATION_URL
        parameter_values = parse_qs(destination.query)
        assert parameter_values["client_id"] == [CLIENT_ID]
        assert parameter_values["redirect_uri"] == ["http://127.0.0.1:8000/auth/callback"]
        assert parameter_values["response_type"] == ["code"]
        assert validate_state(CONFIG, parameter_values["state"][0]) is True

    def test_without_credentials_it_is_503_and_says_what_is_missing(self, make):
        client = TestClient(
            _test_app(make, config=_config(google_client_id="", google_client_secret=""))
        )

        answer = client.get("/auth/sign-in", follow_redirects=False)

        assert answer.status_code == 503
        detail = answer.json()["detail"]
        assert "GOOGLE_CLIENT_ID" in detail
        assert "GOOGLE_CLIENT_SECRET" in detail
        assert "docs/GOOGLE-LOGIN.md" in detail

    def test_without_credentials_the_spa_is_still_served(self, make, tmp_path):
        (tmp_path / "index.html").write_text("<h1>la ui</h1>", encoding="utf-8")
        client = TestClient(
            _test_app(
                make,
                static_files=tmp_path,
                config=_config(google_client_id="", google_client_secret=""),
            )
        )

        assert client.get("/").status_code == 200


class TestCallback:
    def test_the_whole_flow_leaves_the_cookie_and_works_for_requests(
        self, make, session_of_the_test
    ):
        google = FakeGoogle(claims=_claims())
        client = TestClient(_test_app(make, google=google))

        returned_text = client.get(
            f"/auth/callback?code=EL-CODIGO&state={create_state(CONFIG)}", follow_redirects=False
        )

        assert returned_text.status_code == 303
        assert returned_text.headers["location"] == "/"
        cookie = returned_text.headers["set-cookie"]
        assert COOKIE_NAME in cookie
        assert "httponly" in cookie.lower()
        assert "samesite=lax" in cookie.lower()
        assert "Max-Age=" in cookie
        assert google.calls[0]["data"]["code"] == "EL-CODIGO"
        assert google.calls[0]["data"]["grant_type"] == "authorization_code"
        created = session_of_the_test.query(User).filter_by(google_sub=_claims()["sub"]).one()
        assert created.email == "ada@example.com"
        assert created.name == "Ada Lovelace"
        assert client.get("/auth/me").json()["email"] == "ada@example.com"
        assert client.post("/conversations").status_code == 201

    @pytest.mark.parametrize(
        ("case", "query", "google"),
        [
            ("state ajeno", "code=X&state=me.lo.invento", FakeGoogle(claims=_claims())),
            ("sin state", "code=X", FakeGoogle(claims=_claims())),
            ("sin code", f"state={create_state(_config())}", FakeGoogle(claims=_claims())),
            (
                "google dice que no",
                f"code=X&state={create_state(_config())}",
                FakeGoogle(status=400),
            ),
            (
                "un id_token de otra aplicacion",
                f"code=X&state={create_state(_config())}",
                FakeGoogle(claims=_claims(aud="otra-app.apps.googleusercontent.com")),
            ),
        ],
    )
    def test_what_fails_returns_to_the_spa_without_saying_why(
        self, make, session_of_the_test, case, query, google
    ):
        client = TestClient(_test_app(make, google=google))

        returned_text = client.get(f"/auth/callback?{query}", follow_redirects=False)

        assert returned_text.status_code == 303, case
        assert returned_text.headers["location"] == "/?login=error", case
        assert "set-cookie" not in returned_text.headers, case
        assert session_of_the_test.query(User).count() == 1, case
        assert session_of_the_test.query(WebSession).count() == 1, case

    def test_a_state_signed_with_another_secret_does_not_open(self, make):
        foreign_one = create_state(_config(session_secret="OTRO-SECRETO"))
        client = TestClient(_test_app(make, google=FakeGoogle(claims=_claims())))

        returned_text = client.get(
            f"/auth/callback?code=X&state={foreign_one}", follow_redirects=False
        )

        assert returned_text.headers["location"] == "/?login=error"

    def test_an_invalid_state_never_gets_to_talk_to_google(self, make):
        google = FakeGoogle(claims=_claims())
        client = TestClient(_test_app(make, google=google))

        client.get("/auth/callback?code=X&state=falsificado", follow_redirects=False)

        assert google.calls == []


class TestSignOut:
    def test_revokes_the_session_and_the_cookie_stops_working(self, make, session_of_the_test):
        client = _client(make)
        assert client.get("/auth/me").status_code == 200

        output = client.post("/auth/sign-out")

        assert output.status_code == 204
        session_of_the_test.expire_all()
        assert session_of_the_test.query(WebSession).one().revoked_at is not None
        again = TestClient(_test_app(make), cookies=_cookie(make.owner))
        assert again.get("/auth/me").status_code == 401

    def test_the_deletion_cookie_carries_the_same_attributes(self, make):
        client = _client(make)

        cookie = client.post("/auth/sign-out").headers["set-cookie"]

        assert COOKIE_NAME in cookie
        assert "Max-Age=0" in cookie
        assert "Path=/" in cookie
        assert "httponly" in cookie.lower()
        assert "samesite=lax" in cookie.lower()

    def test_signing_out_twice_is_no_error_and_does_not_move_the_date(
        self, make, session_of_the_test
    ):
        client = _client(make)
        client.post("/auth/sign-out")
        session_of_the_test.expire_all()
        when = session_of_the_test.query(WebSession).one().revoked_at

        again = TestClient(_test_app(make), cookies=_cookie(make.owner))
        assert again.post("/auth/sign-out").status_code == 204

        session_of_the_test.expire_all()
        assert session_of_the_test.query(WebSession).one().revoked_at == when

    def test_signing_out_without_session_also_deletes_the_cookie(self, make):
        client = TestClient(_test_app(make))

        output = client.post("/auth/sign-out")

        assert output.status_code == 204
        assert COOKIE_NAME in output.headers["set-cookie"]


class TestEachConversationWithItsOwner:
    def test_the_conversation_is_born_with_its_owner(self, make, session_of_the_test):
        client = _client(make)

        conversation = _new_conversation(client)

        assert session_of_the_test.get(Conversation, conversation).user_id == make.owner.id

    def test_a_does_not_see_b_rows_in_its_list(self, make):
        another = make.open_account("222")
        from_b = _client(make, account=another)
        its = _new_conversation(from_b)
        from_a = _client(make)
        mine = _new_conversation(from_a)

        items = from_a.get("/conversations").json()

        assert [row["id"] for row in items] == [mine]
        assert its not in [row["id"] for row in items]

    def test_foreign_and_nonexistent_are_answered_alike(self, make, corpus):
        another = make.open_account("222")
        from_b = _client(make, account=another)
        its = _new_conversation(from_b)
        _ask(from_b, its)
        from_a = _client(make)
        phantom = its + 10_000

        for method, mold, body in [
            ("GET", "/conversations/{}", None),
            ("DELETE", "/conversations/{}", None),
            ("DELETE", "/conversations/{}/turns/0", None),
            ("POST", "/conversations/{}/query", {"question": QUESTION}),
        ]:
            foreign = from_a.request(method, mold.format(its), json=body)
            nonexistent = from_a.request(method, mold.format(phantom), json=body)

            assert foreign.status_code == 404, mold
            assert (foreign.status_code, foreign.json()) == (
                nonexistent.status_code,
                nonexistent.json(),
            ), mold

        whole = from_b.get(f"/conversations/{its}")
        assert whole.status_code == 200
        assert len(whole.json()["turns"]) == 1

    def test_nobody_sees_the_ownerless_conversation(self, make, session_of_the_test):
        with make.for_the_test() as session:
            orphan = Conversation(user_id=None)
            session.add(orphan)
            session.commit()
            orphan_id = orphan.id
        another = make.open_account("222")

        for client in (_client(make), _client(make, account=another)):
            assert client.get("/conversations").json() == []
            assert client.get(f"/conversations/{orphan_id}").status_code == 404
            assert client.delete(f"/conversations/{orphan_id}").status_code == 404

        session_of_the_test.expire_all()
        assert session_of_the_test.get(Conversation, orphan_id) is not None

    def test_the_receipt_carries_the_customer_number(self, make, corpus, session_of_the_test):
        client = _client(make)
        conversation = _new_conversation(client)

        _ask(client, conversation)

        row = session_of_the_test.query(QueryLog).one()
        assert row.user_id == make.owner.id


def _telemetry_of_receipt_25() -> Telemetry:
    telemetry = Telemetry()
    for stage, entry, output in (
        ("juzgar", 124, 4),
        ("redactar", 1530, 38),
        ("reformular", 145, 24),
    ):
        telemetry.register(
            LlmCall(stage=stage, model="m", input_tokens=entry, output_tokens=output, seconds=0.1)
        )
    return telemetry


def _charges(session) -> list[TransactionEntry]:
    return list(
        session.query(TransactionEntry)
        .filter_by(kind=TransactionKind.CHARGE.value)
        .order_by(TransactionEntry.id)
    )


class TestTheChargeOfEachQuery:
    def test_the_query_leaves_its_charge_sealed_and_tied_to_its_receipt(
        self, make, corpus, session_of_the_test
    ):
        client = _client(make, telemetry=_telemetry_of_receipt_25())
        conversation = _new_conversation(client)

        _ask(client, conversation)

        receipt = session_of_the_test.query(QueryLog).one()
        charge = _charges(session_of_the_test)
        assert len(charge) == 1
        assert charge[0].amount_micros == -1_764
        assert charge[0].user_id == make.owner.id
        assert charge[0].query_log_id == receipt.id
        assert balance(session_of_the_test, make.owner.id) == HOUSE_BALANCE - 1_764

    def test_the_sealed_breakdown_is_the_one_of_that_query(self, make, corpus, session_of_the_test):
        client = _client(make, telemetry=_telemetry_of_receipt_25())
        conversation = _new_conversation(client)

        _ask(client, conversation)

        receipt = session_of_the_test.query(QueryLog).one()
        detail = _charges(session_of_the_test)[0].detail
        assert detail["redactar"] == {
            "tokens_entrada": 1530,
            "tokens_salida": 38,
            "precio_entrada_micros_millon": 200_000,
            "precio_salida_micros_millon": 1_200_000,
        }
        assert detail["margen_milesimas"] == 3_500
        assert {
            stage: {"entrada": v["tokens_entrada"], "salida": v["tokens_salida"]}
            for stage, v in detail.items()
            if stage != "margen_milesimas"
        } == receipt.tokens_by_stage

    def test_a_query_that_spent_no_tokens_writes_no_charge(self, make, corpus, session_of_the_test):
        _seed_repealed(session_of_the_test)
        client = _client(make)
        conversation = _new_conversation(client)

        _ask(client, conversation, question="artículo 121 de la Ley 27337")

        assert session_of_the_test.query(QueryLog).one().input_tokens == 0
        assert _charges(session_of_the_test) == []
        assert balance(session_of_the_test, make.owner.id) == HOUSE_BALANCE

    def test_the_query_that_bursts_is_paid_by_the_house(self, make, corpus, session_of_the_test):
        class _BurstingWriter:
            model = "redactor-que-revienta"

            def compose(self, query, articles, failures=None) -> str:
                raise RuntimeError("se cayó a mitad")

        client = _client(make, writer=_BurstingWriter(), telemetry=_telemetry_of_receipt_25())
        conversation = _new_conversation(client)

        _ask(client, conversation)

        assert session_of_the_test.query(QueryLog).count() == 0
        assert _charges(session_of_the_test) == []
        assert balance(session_of_the_test, make.owner.id) == HOUSE_BALANCE
        assert session_of_the_test.query(Turn).one().answer is None

    def test_the_turn_the_receipt_and_the_charge_are_one_transaction(
        self, make, corpus, session_of_the_test, monkeypatch
    ):
        def bursts(*args, **kwargs):
            raise RuntimeError("el cargo no se pudo escribir")

        monkeypatch.setattr("leyes_pe.api.app.load", bursts)
        client = _client(make, telemetry=_telemetry_of_receipt_25())
        conversation = _new_conversation(client)

        with pytest.raises(RuntimeError):
            _ask(client, conversation)

        assert session_of_the_test.query(Turn).count() == 0
        assert session_of_the_test.query(QueryLog).count() == 0
        assert _charges(session_of_the_test) == []
        assert balance(session_of_the_test, make.owner.id) == HOUSE_BALANCE

    def test_the_three_rows_are_written_in_the_same_session(self, make, corpus, monkeypatch):
        sessions = {}

        def spy_on(name, real):
            def spy(session, *args, **kwargs):
                sessions[name] = session
                return real(session, *args, **kwargs)

            return spy

        for key, verb in (
            ("turno", "register_turn"),
            ("recibo", "register_query"),
            ("cargo", "load"),
        ):
            monkeypatch.setattr(app_module, verb, spy_on(key, getattr(app_module, verb)))
        client = _client(make, telemetry=_telemetry_of_receipt_25())
        conversation = _new_conversation(client)

        _ask(client, conversation)

        assert set(sessions) == {"turno", "recibo", "cargo"}
        assert sessions["turno"] is sessions["recibo"] is sessions["cargo"]

    def test_the_charge_of_a_does_not_appear_in_the_ledger_of_b(
        self, make, corpus, session_of_the_test
    ):
        another = make.open_account("222")
        from_a = _client(make, telemetry=_telemetry_of_receipt_25())
        conversation = _new_conversation(from_a)

        _ask(from_a, conversation)

        charges = _charges(session_of_the_test)
        assert [c.user_id for c in charges] == [make.owner.id]
        assert balance(session_of_the_test, make.owner.id) == HOUSE_BALANCE - 1_764
        assert balance(session_of_the_test, another.id) == HOUSE_BALANCE


class TestTheBalanceGate:
    def _no_balance(self, make) -> _Account:
        return make.open_account("777", balance_micros=0)

    def _conversation_with_history(self, make, account: _Account) -> int:
        with make.for_the_test() as session:
            conversation = Conversation(user_id=account.id)
            session.add(conversation)
            session.flush()
            session.add(
                Turn(
                    conversation_id=conversation.id,
                    order=0,
                    question="la de antes",
                    answer="lo que se contestó entonces",
                )
            )
            identifier = conversation.id
            session.commit()
        return identifier

    def test_without_balance_the_query_is_402_and_spends_not_one_token(
        self, make, corpus, session_of_the_test
    ):
        poor = self._no_balance(make)
        conversation = self._conversation_with_history(make, poor)
        client = _client(make, account=poor, judge=ExplodingJudge())

        answer = client.post(
            f"/conversations/{conversation}/query", json={"question": "¿y si hubo dolo?"}
        )

        assert answer.status_code == 402
        assert answer.json()["detail"] == NO_BALANCE_REASON
        assert session_of_the_test.query(QueryLog).count() == 0
        assert _charges(session_of_the_test) == []
        assert session_of_the_test.query(Turn).filter_by(conversation_id=conversation).count() == 1

    def test_with_a_negative_balance_too(self, make, corpus, session_of_the_test):
        poor = self._no_balance(make)
        with make.for_the_test() as session:
            deposit_credit(session, poor.id, 1_000)
            session.add(
                TransactionEntry(
                    user_id=poor.id,
                    kind=TransactionKind.CHARGE.value,
                    amount_micros=-3_000,
                    detail={"margen_milesimas": 3500},
                    query_log_id=4242,
                )
            )
            session.commit()
        client = _client(make, account=poor)
        conversation = _new_conversation(client)

        answer = client.post(f"/conversations/{conversation}/query", json={"question": QUESTION})

        assert balance(session_of_the_test, poor.id) == -2_000
        assert answer.status_code == 402

    def test_a_single_micro_lets_it_through(self, make, corpus, session_of_the_test):
        exact_fit = make.open_account("888", balance_micros=1)
        client = _client(make, account=exact_fit, telemetry=_telemetry_of_receipt_25())
        conversation = _new_conversation(client)

        events = _ask(client, conversation)

        assert [n for n, _ in events][-1] == "answer"
        assert balance(session_of_the_test, exact_fit.id) == 1 - 1_764

    def test_without_session_it_is_401_even_without_balance(self, make, corpus):
        client = TestClient(_test_app(make, judge=ExplodingJudge()))

        answer = client.post("/conversations/1/query", json={"question": QUESTION})

        assert answer.status_code == 401
        assert answer.json()["detail"] == NO_SESSION_REASON

    def test_someone_elses_conversation_is_still_404_without_balance(self, make, corpus):
        poor = self._no_balance(make)
        from_another = _client(make)
        foreign = _new_conversation(from_another)
        client = _client(make, account=poor, judge=ExplodingJudge())

        answer = client.post(f"/conversations/{foreign}/query", json={"question": QUESTION})

        assert answer.status_code == 404


class TestTheAccount:
    def test_the_account_without_transactions_says_zero_and_an_empty_list(self, make):
        fresh = make.open_account("909", balance_micros=0)
        client = _client(make, account=fresh)

        body = client.get("/account").json()

        assert body == {"balance_micros": 0, "balance_text": "US$ 0,00", "transactions": []}

    def test_the_balance_text_is_composed_by_the_server(self, make):
        body = _client(make).get("/account").json()

        assert body["balance_micros"] == HOUSE_BALANCE
        assert body["balance_text"] == "US$ 10,00"

    def test_after_a_query_the_account_shows_the_charge_with_its_receipt(
        self, make, corpus, session_of_the_test
    ):
        client = _client(make, telemetry=_telemetry_of_receipt_25())
        conversation = _new_conversation(client)
        _ask(client, conversation)

        body = client.get("/account").json()

        assert body["balance_micros"] == HOUSE_BALANCE - 1_764
        assert body["balance_text"] == "US$ 10,00"
        assert body["transactions"] == [
            {
                "kind": "cargo",
                "amount_micros": -1_764,
                "amount_text": "US$ -0,001764",
                "created_at": ANY,
                "query": {"mode": "exacta", "input_tokens": 1799, "output_tokens": 66},
            },
            {
                "kind": "deposito",
                "amount_micros": HOUSE_BALANCE,
                "amount_text": "US$ +10,000000",
                "created_at": ANY,
                "query": None,
            },
        ]
        assert datetime.fromisoformat(body["transactions"][0]["created_at"]).tzinfo is not None

    def test_the_sealed_breakdown_does_not_leave_through_this_route(
        self, make, corpus, session_of_the_test
    ):
        client = _client(make, telemetry=_telemetry_of_receipt_25())
        _ask(client, _new_conversation(client))

        raw = client.get("/account").text

        assert "margen" not in raw
        assert "precio" not in raw
        assert _charges(session_of_the_test)[0].detail["margen_milesimas"] == 3_500

    def test_the_account_of_a_does_not_show_a_single_transaction_of_b(
        self, make, corpus, session_of_the_test
    ):
        another = make.open_account("333")
        from_a = _client(make, telemetry=_telemetry_of_receipt_25())
        _ask(from_a, _new_conversation(from_a))

        from_b = _client(make, account=another).get("/account").json()

        assert from_b["balance_micros"] == HOUSE_BALANCE
        assert [m["kind"] for m in from_b["transactions"]] == ["deposito"]
        assert [m["kind"] for m in from_a.get("/account").json()["transactions"]] == [
            "cargo",
            "deposito",
        ]
