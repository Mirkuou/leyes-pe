"""La API: chat por SSE, sesiones y saldo. Es la única parte que conoce HTTP."""

from __future__ import annotations

import logging
import math
import threading
import time
import uuid
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any

import anyio
from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, StringConstraints
from sqlalchemy.orm import Session

from leyes_pe.api.auth import (
    COOKIE_NAME,
    HttpClient,
    InputError,
    cookie_attributes,
    create_state,
    deletion_attributes,
    exchange_code,
    no_credentials_reason,
    open_session,
    revoke_session,
    sign_in_or_register,
    sign_in_url,
    validate_session,
    validate_state,
)
from leyes_pe.api.events import (
    articles_event,
    error_event,
    final_events,
    format_sse,
    stage_event,
)
from leyes_pe.api.prices import query_charge
from leyes_pe.api.sessions import (
    balance,
    balance_as_text,
    create_conversation,
    delete_conversation,
    delete_turn,
    fetch_conversation,
    list_conversations,
    load,
    register_query,
    register_turn,
    standalone_question,
    transaction_entries_of,
    turns_of,
)
from leyes_pe.config import Config
from leyes_pe.db.models import Article
from leyes_pe.engine import Judge, Observer, QueryMode, Writer, respond
from leyes_pe.llm import Telemetry
from leyes_pe.retrieval.embeddings import Embedder

record = logging.getLogger(__name__)

# Genérico a propósito: la excepción podría contener la pregunta o una clave.
GENERIC_REASON = "La consulta no se pudo completar."

NO_SESSION_REASON = "Hace falta iniciar sesión."

NO_BALANCE_REASON = "Tu saldo se agotó — recarga para seguir consultando."

PATH_AFTER_FAILURE = "/?login=error"

CUT_INTERVAL = 0.05

_QUERY_ID_IN_HEADER = "X-Query-Id"

# El id viaja en una cabecera HTTP: solo caracteres seguros.
_PATTERN_QUERY_ID = r"^[A-Za-z0-9_-]{1,64}$"


@dataclass(frozen=True)
class SessionUser:
    id: int
    name: str
    email: str
    photo_url: str | None


class Query(BaseModel):
    question: str
    query_id: Annotated[str, StringConstraints(pattern=_PATTERN_QUERY_ID)] | None = None
    literal: bool = False


def create_app(
    *,
    session_factory: Callable[[], Session],
    embedder: Embedder,
    make_llm: Callable[[], tuple[Writer, Judge, Telemetry]],
    config: Config,
    google_client: HttpClient,
    static_files: Path | None = None,
) -> FastAPI:
    app = FastAPI(title="leyes-pe")
    app.state.queries_in_flight = {}

    def current_user(http_request: Request, answer: Response) -> SessionUser:
        token = http_request.cookies.get(COOKIE_NAME, "")
        with session_factory() as session:
            user = validate_session(session, token, config)
            if user is None:
                raise HTTPException(status_code=401, detail=NO_SESSION_REASON)
            who = SessionUser(
                id=user.id,
                name=user.name,
                email=user.email,
                photo_url=user.photo_url,
            )
            session.commit()
        answer.set_cookie(value=token, **cookie_attributes(config))
        return who

    @app.get("/auth/sign-in")
    def sign_in() -> RedirectResponse:
        reason = no_credentials_reason(config)
        if reason is not None:
            raise HTTPException(status_code=503, detail=reason)
        return RedirectResponse(sign_in_url(config, create_state(config)), status_code=302)

    @app.get("/auth/callback")
    def callback(code: str = "", state: str = "") -> RedirectResponse:
        if not validate_state(config, state):
            record.warning("callback con un `state` que no validamos")
            return RedirectResponse(PATH_AFTER_FAILURE, status_code=303)

        if not code:
            record.info("callback sin `code`: la entrada se canceló o no llegó a hacerse")
            return RedirectResponse(PATH_AFTER_FAILURE, status_code=303)

        try:
            claims = exchange_code(config, code, google_client)
        except InputError as error:
            record.warning("no se pudo completar la entrada: %s", error)
            return RedirectResponse(PATH_AFTER_FAILURE, status_code=303)

        with session_factory() as session:
            user = sign_in_or_register(session, claims)
            token = open_session(session, user, config)
            session.commit()

        returned_text = RedirectResponse("/", status_code=303)
        returned_text.set_cookie(value=token, **cookie_attributes(config))
        return returned_text

    @app.get("/auth/me")
    def me(user: SessionUser = Depends(current_user)) -> dict[str, Any]:
        return {
            "name": user.name,
            "email": user.email,
            "photo_url": user.photo_url,
        }

    @app.post("/auth/sign-out", status_code=204)
    def sign_out(http_request: Request, answer: Response) -> None:
        token = http_request.cookies.get(COOKIE_NAME, "")
        if token:
            with session_factory() as session:
                revoke_session(session, token)
                session.commit()
        answer.delete_cookie(**deletion_attributes(config))

    @app.get("/account")
    def account(user: SessionUser = Depends(current_user)) -> dict[str, Any]:
        with session_factory() as session:
            micros = balance(session, user.id)
            return {
                "balance_micros": micros,
                "balance_text": balance_as_text(micros),
                "transactions": [
                    {**transaction_entry, "created_at": transaction_entry["created_at"].isoformat()}
                    for transaction_entry in transaction_entries_of(session, user.id)
                ],
            }

    @app.post("/conversations", status_code=201)
    def new_conversation(
        user: SessionUser = Depends(current_user),
    ) -> dict[str, int]:
        with session_factory() as session:
            conversation = create_conversation(session, user.id)
            identifier = conversation.id
            session.commit()
        return {"id": identifier}

    @app.get("/conversations")
    def list_the_conversations(
        user: SessionUser = Depends(current_user),
    ) -> list[dict[str, Any]]:
        with session_factory() as session:
            rows = list_conversations(session, user.id)
            return [{**row, "created_at": row["created_at"].isoformat()} for row in rows]

    @app.get("/conversations/{conversation_id}")
    def read_conversation(
        conversation_id: int, user: SessionUser = Depends(current_user)
    ) -> dict[str, Any]:
        with session_factory() as session:
            conversation = fetch_conversation(session, conversation_id, user.id)
            if conversation is None:
                raise HTTPException(status_code=404, detail="No existe esa conversación.")
            return {
                "id": conversation.id,
                "created_at": conversation.created_at.isoformat(),
                "turns": [
                    {
                        "order": turn.order,
                        "question": turn.question,
                        "rewritten_question": turn.rewritten_question,
                        "answer": turn.answer,
                        "citations": turn.citations,
                        "retrieved_articles": turn.retrieved_articles,
                        "created_at": turn.created_at.isoformat(),
                    }
                    for turn in turns_of(session, conversation_id)
                ],
            }

    @app.delete("/conversations/{conversation_id}", status_code=204)
    def delete_the_conversation(
        conversation_id: int, user: SessionUser = Depends(current_user)
    ) -> None:
        with session_factory() as session:
            if not delete_conversation(session, conversation_id, user.id):
                raise HTTPException(status_code=404, detail="No existe esa conversación.")
            session.commit()

    @app.delete("/conversations/{conversation_id}/turns/{order}", status_code=204)
    def delete_the_turn(
        conversation_id: int, order: int, user: SessionUser = Depends(current_user)
    ) -> None:
        with session_factory() as session:
            if not delete_turn(session, conversation_id, order, user.id):
                raise HTTPException(status_code=404, detail="No existe ese turno.")
            session.commit()

    @app.delete("/query/{query_id}", status_code=204)
    def cancel(query_id: str, user: SessionUser = Depends(current_user)) -> None:
        entry = app.state.queries_in_flight.get(query_id)
        if entry is None or entry[1] != user.id:
            raise HTTPException(status_code=404, detail="Esa consulta no está en vuelo.")
        entry[0].set()

    @app.post("/conversations/{conversation_id}/query")
    def ask(
        conversation_id: int,
        body: Query,
        http_request: Request,
        answer: Response,
        user: SessionUser = Depends(current_user),
    ) -> StreamingResponse:
        writer, judge, telemetry = make_llm()
        beginning = time.monotonic()
        with session_factory() as session:
            if fetch_conversation(session, conversation_id, user.id) is None:
                raise HTTPException(status_code=404, detail="No existe esa conversación.")
            # Después de comprobar el dueño y antes de gastar en el LLM.
            if balance(session, user.id) <= 0:
                raise HTTPException(status_code=402, detail=NO_BALANCE_REASON)
            standalone, rewritten = standalone_question(
                session, conversation_id, body.question, judge=judge, literal=body.literal
            )

        query_id = body.query_id or uuid.uuid4().hex
        cancelled = threading.Event()
        reservation = (cancelled, user.id)
        # `setdefault` es atómico: dos peticiones a la vez no pueden reservar el mismo id.
        if app.state.queries_in_flight.setdefault(query_id, reservation) is not reservation:
            raise HTTPException(status_code=409, detail="Ese id de consulta ya está en vuelo.")

        try:
            stream = StreamingResponse(
                _stream(
                    app=app,
                    http_request=http_request,
                    session_factory=session_factory,
                    embedder=embedder,
                    writer=writer,
                    judge=judge,
                    telemetry=telemetry,
                    conversation_id=conversation_id,
                    question=body.question,
                    standalone=standalone,
                    rewritten=rewritten,
                    query_id=query_id,
                    cancelled=cancelled,
                    beginning=beginning,
                    user_id=user.id,
                    config=config,
                ),
                media_type="text/event-stream",
                headers={
                    "cache-control": "no-cache",
                    _QUERY_ID_IN_HEADER: query_id,
                },
            )
            stream.headers.raw.extend(answer.headers.raw)
            return stream
        except BaseException:
            app.state.queries_in_flight.pop(query_id, None)
            raise

    if static_files is not None:
        app.mount("/", StaticFiles(directory=static_files, html=True), name="ui")

    return app


class _Bridge:
    def __init__(self, send) -> None:
        self._send = send

    def stage(self, name: str, **data) -> None:
        self._push("stage", stage_event(name, **data))

    def articles(self, articles: list[Article], mode: QueryMode) -> None:
        self._push("articles", articles_event(articles, mode))

    def _push(self, name: str, payload: dict[str, Any]) -> None:
        try:
            anyio.from_thread.run_sync(self._send.send_nowait, (name, payload))
        except Exception:  # noqa: BLE001
            record.debug("hito %s descartado: el stream ya no está", name, exc_info=True)


def _latency_key(name: str, payload: dict[str, Any]) -> str | None:
    if name == "stage":
        return payload["stage"]
    return "articulos" if name == "articles" else None


async def _stream(
    *,
    app: FastAPI,
    http_request: Request,
    session_factory: Callable[[], Session],
    embedder: Embedder,
    writer: Writer,
    judge: Judge,
    telemetry: Telemetry,
    conversation_id: int,
    question: str,
    standalone: str,
    rewritten: str | None,
    query_id: str,
    cancelled: threading.Event,
    beginning: float,
    user_id: int,
    config: Config,
) -> AsyncIterator[str]:
    # Sin límite: con uno, un cliente lento bloquearía el hilo del motor.
    send, receive = anyio.create_memory_object_stream(math.inf)
    issued_ones: list[tuple[str, dict[str, Any]]] = []
    latencies: dict[str, int] = {}
    result: dict[str, Any] = {}

    def _milliseconds() -> int:
        return int((time.monotonic() - beginning) * 1000)

    def _note_down(name: str, payload: dict[str, Any]) -> str:
        issued_ones.append((name, payload))
        key = _latency_key(name, payload)
        if key is not None:
            latencies.setdefault(key, _milliseconds())
        return format_sse(name, payload)

    def _run_the_engine() -> None:
        observer: Observer = _Bridge(send)
        with session_factory() as session:
            answer = respond(
                session,
                embedder,
                standalone,
                writer=writer,
                judge=judge,
                observer=observer,
            )
            result["final"] = final_events(answer)
            result["mode"] = str(answer.mode)
            result["retries"] = answer.retries

    async def _watch() -> None:
        try:
            await anyio.to_thread.run_sync(_run_the_engine, abandon_on_cancel=True)
        except Exception as error:  # noqa: BLE001
            record.exception("la consulta %s reventó dentro del motor", query_id)
            result["error"] = type(error).__name__
        finally:
            send.close()

    truncated = False
    try:
        if rewritten is not None:
            yield _note_down("stage", stage_event("reformulando", question=rewritten))

        async with receive, anyio.create_task_group() as group:
            group.start_soon(_watch)
            while True:
                with anyio.move_on_after(CUT_INTERVAL) as wait_time:
                    try:
                        name, payload = await receive.receive()
                    except anyio.EndOfStream:
                        break
                if wait_time.cancelled_caught:
                    if cancelled.is_set() or await http_request.is_disconnected():
                        truncated = True
                        break
                    continue
                yield _note_down(name, payload)
            group.cancel_scope.cancel()

        if truncated:
            return

        if "error" in result:
            yield _note_down("error", error_event(GENERIC_REASON))
        else:
            for name, payload in result["final"]:
                yield _note_down(name, payload)

        latencies["total"] = _milliseconds()
        _persist(
            session_factory=session_factory,
            writer=writer,
            judge=judge,
            telemetry=telemetry,
            conversation_id=conversation_id,
            question=question,
            rewritten=rewritten,
            issued_ones=issued_ones,
            latencies=latencies,
            result=result,
            user_id=user_id,
            config=config,
        )
    finally:
        app.state.queries_in_flight.pop(query_id, None)


def _payload(issued_ones: list[tuple[str, dict[str, Any]]], name: str) -> dict[str, Any] | None:
    for issued, payload in issued_ones:
        if issued == name:
            return payload
    return None


def _model_name(role: object) -> str:
    return getattr(role, "model", type(role).__name__)


def _persist(
    *,
    session_factory: Callable[[], Session],
    writer: Writer,
    judge: Judge,
    telemetry: Telemetry,
    conversation_id: int,
    question: str,
    rewritten: str | None,
    issued_ones: list[tuple[str, dict[str, Any]]],
    latencies: dict[str, int],
    result: dict[str, Any],
    user_id: int,
    config: Config,
) -> None:
    articles = _payload(issued_ones, "articles")
    answer = _payload(issued_ones, "answer")
    no_answer = _payload(issued_ones, "no_answer")
    repealed = _payload(issued_ones, "repealed")
    failed = (answer or no_answer or {}).get("failed", [])
    citations = (answer or {}).get("citations", [])

    with session_factory() as session:
        register_turn(
            session,
            conversation_id,
            question=question,
            rewritten_question=rewritten,
            answer=answer["text"] if answer else None,
            citations=answer["citations"] if answer else None,
            retrieved_articles=articles["articles"] if articles else None,
        )
        if "error" not in result:
            failed_by_reason: dict[str, int] = {}
            for failed_row in failed:
                failed_by_reason[failed_row["reason"]] = (
                    failed_by_reason.get(failed_row["reason"], 0) + 1
                )
            entry, output, by_stage = _add_up_tokens(telemetry)
            receipt = register_query(
                session,
                mode=articles["mode"] if articles else result["mode"],
                n_expanded_terms=len(_expanded_terms(issued_ones)),
                n_retrieved_articles=len(articles["articles"]) if articles else 0,
                issued_citations=len(citations) + len(failed),
                verified_citations=len(citations),
                failed_by_reason=failed_by_reason,
                retries=result["retries"],
                had_answer=answer is not None,
                repealed=repealed is not None,
                latency_ms_by_stage=latencies,
                writer_model=_model_name(writer),
                judge_model=_model_name(judge),
                input_tokens=entry,
                output_tokens=output,
                tokens_by_stage=by_stage,
                user_id=user_id,
            )
            cost_micros, breakdown = query_charge(by_stage, config)
            if cost_micros:
                load(
                    session,
                    user_id,
                    cost_micros,
                    detail=breakdown,
                    query_log_id=receipt.id,
                )
        session.commit()


def _add_up_tokens(telemetry: Telemetry) -> tuple[int, int, dict[str, dict[str, int]]]:
    entry = output = 0
    by_stage: dict[str, dict[str, int]] = {}
    for call_made in telemetry.calls:
        entry += call_made.input_tokens
        output += call_made.output_tokens
        running_total = by_stage.setdefault(call_made.stage, {"entrada": 0, "salida": 0})
        running_total["entrada"] += call_made.input_tokens
        running_total["salida"] += call_made.output_tokens
    return entry, output, by_stage


def _expanded_terms(issued_ones: list[tuple[str, dict[str, Any]]]) -> list[str]:
    for name, payload in issued_ones:
        if name == "stage" and payload["stage"] == "expandiendo":
            return payload["terms"]
    return []


# Arranque real: uvicorn leyes_pe.api.app:real_app --factory
def real_app() -> FastAPI:
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from leyes_pe.config import Config
    from leyes_pe.llm.openai import create_sdk_client, create_writer_and_judge
    from leyes_pe.retrieval.embeddings import Bgem3Embedder

    logging.basicConfig(level=logging.INFO)
    config = Config()
    db_engine = create_engine(config.database_url)
    make = sessionmaker(bind=db_engine)

    started = time.monotonic()
    embedder = _SerializedEmbedder(Bgem3Embedder(config))
    embedder.embed(["calentando"])
    record.info("BGE-M3 (%s) cargado en %.1f s", embedder.name, time.monotonic() - started)

    sdk = create_sdk_client(config)

    def make_llm() -> tuple[Writer, Judge, Telemetry]:
        telemetry = Telemetry()
        writer, judge = create_writer_and_judge(config, telemetry=telemetry, sdk=sdk)
        return writer, judge, telemetry

    make_llm()

    record.info("redactor=%s juez=%s", config.llm_model, config.llm_fast_model)

    import httpx

    if no_credentials_reason(config) is not None:
        record.warning("%s", no_credentials_reason(config))

    static_files = Path(__file__).resolve().parents[3] / "web" / "dist"
    return create_app(
        session_factory=make,
        embedder=embedder,
        make_llm=make_llm,
        config=config,
        google_client=httpx.Client(),
        static_files=static_files if static_files.is_dir() else None,
    )


class _SerializedEmbedder:
    def __init__(self, wrapped: Embedder) -> None:
        self._wrapped = wrapped
        self._lock = threading.Lock()

    @property
    def name(self) -> str:
        return self._wrapped.name

    @property
    def dimensions(self) -> int:
        return self._wrapped.dimensions

    def embed(self, texts: list[str]) -> list[list[float]]:
        with self._lock:
            return self._wrapped.embed(texts)
