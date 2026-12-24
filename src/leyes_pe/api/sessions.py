"""Conversaciones y saldo. El saldo es la suma de los movimientos."""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from leyes_pe.api.follow_up import resolve
from leyes_pe.db.models import (
    Conversation,
    QueryLog,
    TransactionEntry,
    TransactionKind,
    Turn,
)
from leyes_pe.engine import Judge


def create_conversation(session: Session, user_id: int) -> Conversation:
    conversation = Conversation(user_id=user_id)
    session.add(conversation)
    session.flush()
    return conversation


def fetch_conversation(session: Session, conversation_id: int, user_id: int) -> Conversation | None:
    return session.scalars(
        select(Conversation).where(
            Conversation.id == conversation_id, Conversation.user_id == user_id
        )
    ).first()


def turns_of(session: Session, conversation_id: int) -> list[Turn]:
    return list(
        session.scalars(
            select(Turn).where(Turn.conversation_id == conversation_id).order_by(Turn.order)
        )
    )


def list_conversations(session: Session, user_id: int, limit: int = 100) -> list[dict]:
    label = (
        select(Turn.question)
        .where(Turn.conversation_id == Conversation.id)
        .order_by(Turn.order)
        .limit(1)
        .correlate(Conversation)
        .scalar_subquery()
    )
    rows = session.execute(
        select(
            Conversation.id,
            Conversation.created_at,
            label.label("label"),
            func.count(Turn.id).label("turns"),
        )
        .outerjoin(Turn, Turn.conversation_id == Conversation.id)
        .where(Conversation.user_id == user_id)
        .group_by(Conversation.id)
        .order_by(Conversation.created_at.desc(), Conversation.id.desc())
        .limit(limit)
    )
    return [
        {
            "id": row.id,
            "created_at": row.created_at,
            "label": row.label,
            "turns": row.turns,
        }
        for row in rows
    ]


def delete_conversation(session: Session, conversation_id: int, user_id: int) -> bool:
    deleted = session.execute(
        delete(Conversation).where(
            Conversation.id == conversation_id, Conversation.user_id == user_id
        )
    )
    return deleted.rowcount > 0


def delete_turn(session: Session, conversation_id: int, order: int, user_id: int) -> bool:
    deleted_ones = session.execute(
        delete(Turn).where(
            Turn.order == order,
            Turn.conversation_id.in_(
                select(Conversation.id).where(
                    Conversation.id == conversation_id,
                    Conversation.user_id == user_id,
                )
            ),
        )
    )
    return deleted_ones.rowcount > 0


def register_turn(
    session: Session,
    conversation_id: int,
    *,
    question: str,
    rewritten_question: str | None = None,
    answer: str | None = None,
    citations: list | None = None,
    retrieved_articles: list | None = None,
) -> Turn:
    maximum = session.scalar(
        select(func.max(Turn.order)).where(Turn.conversation_id == conversation_id)
    )
    turn = Turn(
        conversation_id=conversation_id,
        order=0 if maximum is None else maximum + 1,
        question=question,
        rewritten_question=rewritten_question,
        answer=answer,
        citations=citations,
        retrieved_articles=retrieved_articles,
    )
    session.add(turn)
    session.flush()
    return turn


def register_query(
    session: Session,
    *,
    mode: str,
    n_expanded_terms: int,
    n_retrieved_articles: int,
    issued_citations: int,
    verified_citations: int,
    failed_by_reason: dict[str, int],
    retries: int,
    had_answer: bool,
    repealed: bool,
    latency_ms_by_stage: dict[str, int],
    writer_model: str,
    judge_model: str,
    input_tokens: int,
    output_tokens: int,
    tokens_by_stage: dict[str, dict[str, int]],
    user_id: int,
) -> QueryLog:
    record = QueryLog(
        mode=mode,
        n_expanded_terms=n_expanded_terms,
        n_retrieved_articles=n_retrieved_articles,
        issued_citations=issued_citations,
        verified_citations=verified_citations,
        failed_by_reason=failed_by_reason,
        retries=retries,
        had_answer=had_answer,
        repealed=repealed,
        latency_ms_by_stage=latency_ms_by_stage,
        writer_model=writer_model,
        judge_model=judge_model,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        tokens_by_stage=tokens_by_stage,
        user_id=user_id,
    )
    session.add(record)
    session.flush()
    return record


def _last_answered_turn(session: Session, conversation_id: int) -> Turn | None:
    return session.scalars(
        select(Turn)
        .where(Turn.conversation_id == conversation_id, Turn.answer.is_not(None))
        .order_by(Turn.order.desc())
        .limit(1)
    ).first()


def standalone_question(
    session: Session,
    conversation_id: int | None,
    question: str,
    *,
    judge: Judge,
    literal: bool = False,
) -> tuple[str, str | None]:
    if literal:
        return question, None
    previous = (
        _last_answered_turn(session, conversation_id) if conversation_id is not None else None
    )
    if previous is None:
        return question, None

    assert previous.answer is not None
    history = [(previous.rewritten_question or previous.question, previous.answer)]
    return resolve(question, history, judge=judge)


MICROS_PER_DOLLAR = 1_000_000

_CENT = Decimal("0.01")


def balance(session: Session, user_id: int) -> int:
    return session.scalar(
        select(func.coalesce(func.sum(TransactionEntry.amount_micros), 0)).where(
            TransactionEntry.user_id == user_id
        )
    )


def deposit_credit(session: Session, user_id: int, amount_micros: int) -> TransactionEntry:
    if amount_micros <= 0:
        raise ValueError(
            f"un depósito tiene que ser positivo, y llegó {amount_micros} micros: "
            "el cero no acredita nada y el negativo es un cargo sin recibo"
        )
    transaction_entry = TransactionEntry(
        user_id=user_id,
        kind=TransactionKind.DEPOSIT.value,
        amount_micros=amount_micros,
        detail={},
    )
    session.add(transaction_entry)
    session.flush()
    return transaction_entry


def load(
    session: Session,
    user_id: int,
    cost_micros: int,
    *,
    detail: dict,
    query_log_id: int,
) -> TransactionEntry:
    if cost_micros <= 0:
        raise ValueError(
            f"un cargo tiene que costar algo, y llegó {cost_micros} micros: el cero "
            "no escribe movimiento (lo decide quien llama) y el negativo es un monto "
            "ya negado que aquí se negaría otra vez"
        )
    transaction_entry = TransactionEntry(
        user_id=user_id,
        kind=TransactionKind.CHARGE.value,
        amount_micros=-cost_micros,
        detail=detail,
        query_log_id=query_log_id,
    )
    session.add(transaction_entry)
    session.flush()
    return transaction_entry


def transaction_entries_of(session: Session, user_id: int, limit: int = 50) -> list[dict]:
    rows = session.execute(
        select(
            TransactionEntry.kind,
            TransactionEntry.amount_micros,
            TransactionEntry.created_at,
            QueryLog.id.label("receipt_id"),
            QueryLog.mode,
            QueryLog.input_tokens,
            QueryLog.output_tokens,
        )
        .outerjoin(QueryLog, QueryLog.id == TransactionEntry.query_log_id)
        .where(TransactionEntry.user_id == user_id)
        .order_by(TransactionEntry.created_at.desc(), TransactionEntry.id.desc())
        .limit(limit)
    )
    return [
        {
            "kind": row.kind,
            "amount_micros": row.amount_micros,
            "amount_text": amount_as_text(row.amount_micros),
            "created_at": row.created_at,
            "query": (
                None
                if row.receipt_id is None
                else {
                    "mode": row.mode,
                    "input_tokens": row.input_tokens,
                    "output_tokens": row.output_tokens,
                }
            ),
        }
        for row in rows
    ]


def balance_as_text(micros: int) -> str:
    dollars = (Decimal(micros) / MICROS_PER_DOLLAR).quantize(_CENT, rounding=ROUND_HALF_UP)
    return f"US$ {dollars}".replace(".", ",")


def amount_as_text(micros: int) -> str:
    dollars, rest = divmod(abs(micros), MICROS_PER_DOLLAR)
    return f"US$ {'-' if micros < 0 else '+'}{dollars},{rest:06d}"
