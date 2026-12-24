from datetime import UTC, datetime
from decimal import Decimal
from unittest.mock import ANY

import pytest
from sqlalchemy import event, func, select
from sqlalchemy import text as sql_text
from sqlalchemy.exc import IntegrityError
from typer.testing import CliRunner

from leyes_pe.api.sessions import (
    MICROS_PER_DOLLAR,
    amount_as_text,
    balance,
    balance_as_text,
    create_conversation,
    delete_conversation,
    delete_turn,
    deposit_credit,
    fetch_conversation,
    list_conversations,
    load,
    register_query,
    register_turn,
    standalone_question,
    transaction_entries_of,
    turns_of,
)
from leyes_pe.cli import CEILING_DEPOSIT_USD
from leyes_pe.cli import app as cli
from leyes_pe.db.models import (
    Conversation,
    QueryLog,
    TransactionEntry,
    TransactionKind,
    Turn,
    User,
)
from tests.doubles import ExplodingJudge, JudgeWithRewriting

runner = CliRunner()

MINIMUM_TELEMETRY = {
    "mode": "exacta",
    "n_expanded_terms": 0,
    "n_retrieved_articles": 2,
    "issued_citations": 1,
    "verified_citations": 1,
    "failed_by_reason": {},
    "retries": 0,
    "had_answer": True,
    "repealed": False,
    "latency_ms_by_stage": {"articulos": 900, "total": 12000},
    "writer_model": "gpt-5.4",
    "judge_model": "gpt-5-nano",
    "input_tokens": 2400,
    "output_tokens": 310,
    "tokens_by_stage": {"redactar": {"entrada": 2000, "salida": 300}},
}


def _account(session, sub: str, mail: str | None = None) -> User:
    user = User(
        google_sub=sub,
        email=mail or f"{sub}@example.com",
        name=f"quien-{sub}",
    )
    session.add(user)
    session.flush()
    return user


@pytest.fixture
def owner(session) -> User:
    return _account(session, "111")


@pytest.fixture
def foreign_one(session) -> User:
    return _account(session, "222")


def _conversation_with_turn(
    session,
    user_id: int | None,
    *,
    question: str,
    answer: str | None,
    rewritten: str | None = None,
    order: int = 0,
) -> Conversation:
    conversation = Conversation(user_id=user_id)
    session.add(conversation)
    session.flush()
    session.add(
        Turn(
            conversation_id=conversation.id,
            order=order,
            question=question,
            rewritten_question=rewritten,
            answer=answer,
        )
    )
    session.flush()
    return conversation


def _add_turn(
    session,
    conversation: Conversation,
    *,
    order: int,
    question: str,
    answer: str | None = None,
) -> None:
    session.add(
        Turn(
            conversation_id=conversation.id,
            order=order,
            question=question,
            answer=answer,
        )
    )
    session.flush()


class TestRewrite:
    def test_without_previous_turn_it_is_not_rewritten(self, session):
        judge = ExplodingJudge()

        assert standalone_question(
            session, conversation_id=None, question="¿plazo?", judge=judge
        ) == ("¿plazo?", None)

    def test_with_a_previous_turn_it_rewrites_and_returns_the_rewritten(self, session, owner):
        conversation = _conversation_with_turn(
            session, owner.id, question="¿vacaciones anuales?", answer="30 días [1]..."
        )
        judge = JudgeWithRewriting(
            {"¿y si son cuatro días?": "¿pueden reducirse las vacaciones a cuatro días?"}
        )

        standalone, rewritten = standalone_question(
            session, conversation.id, "¿y si son cuatro días?", judge=judge
        )

        assert standalone == "¿pueden reducirse las vacaciones a cuatro días?"
        assert rewritten == standalone
        assert judge.got_history == [("¿vacaciones anuales?", "30 días [1]...")]

    def test_a_conversation_without_turns_does_not_rewrite_either(self, session, owner):
        conversation = create_conversation(session, owner.id)
        judge = ExplodingJudge()

        assert standalone_question(session, conversation.id, "¿plazo?", judge=judge) == (
            "¿plazo?",
            None,
        )

    def test_a_turn_without_answer_is_not_context(self, session, owner):
        conversation = _conversation_with_turn(
            session, owner.id, question="¿vacaciones anuales?", answer=None
        )
        judge = ExplodingJudge()

        assert standalone_question(session, conversation.id, "¿plazo?", judge=judge) == (
            "¿plazo?",
            None,
        )

    def test_the_history_jumps_to_the_last_one_that_answered(self, session, owner):
        conversation = _conversation_with_turn(
            session, owner.id, question="¿vacaciones anuales?", answer="30 días [1]..."
        )
        _add_turn(session, conversation, order=1, question="¿y en el sector público?")
        judge = JudgeWithRewriting({})

        standalone_question(session, conversation.id, "¿y si son cuatro días?", judge=judge)

        assert judge.got_history == [("¿vacaciones anuales?", "30 días [1]...")]

    def test_the_history_is_the_last_turn_and_not_the_first(self, session, owner):
        conversation = _conversation_with_turn(
            session, owner.id, question="¿vacaciones anuales?", answer="30 días [1]..."
        )
        _add_turn(
            session,
            conversation,
            order=1,
            question="¿y la gratificación?",
            answer="Dos al año [2]...",
        )
        judge = JudgeWithRewriting({})

        standalone_question(session, conversation.id, "¿y si es a plazo fijo?", judge=judge)

        assert judge.got_history == [("¿y la gratificación?", "Dos al año [2]...")]

    def test_the_history_carries_the_already_standalone_question_of_the_previous_turn(
        self, session, owner
    ):
        conversation = _conversation_with_turn(
            session,
            owner.id,
            question="¿y si son cuatro días?",
            rewritten="¿pueden reducirse las vacaciones a cuatro días?",
            answer="No: el mínimo son 30 días [1].",
        )
        judge = JudgeWithRewriting({})

        standalone_question(session, conversation.id, "¿y si el trabajador acepta?", judge=judge)

        assert judge.got_history == [
            (
                "¿pueden reducirse las vacaciones a cuatro días?",
                "No: el mínimo son 30 días [1].",
            )
        ]

    def test_the_rewritten_is_returned_even_if_equal_to_the_question(self, session, owner):
        conversation = _conversation_with_turn(
            session, owner.id, question="¿vacaciones anuales?", answer="30 días [1]..."
        )
        judge = JudgeWithRewriting({})

        assert standalone_question(
            session, conversation.id, "¿qué dice el artículo 1?", judge=judge
        ) == ("¿qué dice el artículo 1?", "¿qué dice el artículo 1?")


class TestTheVerbs:
    def test_creating_a_conversation_returns_the_row_with_its_id(self, session, owner):
        conversation = create_conversation(session, owner.id)

        assert conversation.id is not None
        assert session.get(Conversation, conversation.id) is conversation

    def test_turns_of_returns_them_in_order(self, session, owner):
        conversation = create_conversation(session, owner.id)
        _add_turn(session, conversation, order=2, question="la tercera")
        _add_turn(session, conversation, order=0, question="la primera")
        _add_turn(session, conversation, order=1, question="la segunda")

        assert [t.question for t in turns_of(session, conversation.id)] == [
            "la primera",
            "la segunda",
            "la tercera",
        ]

    def test_turns_of_does_not_mix_conversations(self, session, owner):
        one = _conversation_with_turn(session, owner.id, question="la de una", answer=None)
        another = _conversation_with_turn(session, owner.id, question="la de la otra", answer=None)

        assert [t.question for t in turns_of(session, one.id)] == ["la de una"]
        assert [t.question for t in turns_of(session, another.id)] == ["la de la otra"]

    def test_deleting_a_conversation_takes_its_turns_and_only_its_own(self, session, owner):
        conversation = _conversation_with_turn(
            session, owner.id, question="la primera", answer="respondida"
        )
        _add_turn(session, conversation, order=1, question="la segunda")
        neighbor = _conversation_with_turn(session, owner.id, question="la de al lado", answer=None)

        assert delete_conversation(session, conversation.id, owner.id) is True
        assert turns_of(session, conversation.id) == []
        assert session.get(Conversation, conversation.id) is None
        assert len(turns_of(session, neighbor.id)) == 1

    def test_deleting_a_nonexistent_conversation_refuses(self, session, owner):
        conversation = create_conversation(session, owner.id)
        delete_conversation(session, conversation.id, owner.id)

        assert delete_conversation(session, conversation.id, owner.id) is False

    def test_deleting_a_turn_deletes_that_one_and_leaves_the_rest(self, session, owner):
        conversation = _conversation_with_turn(
            session, owner.id, question="la primera", answer=None
        )
        _add_turn(session, conversation, order=1, question="la segunda")

        assert delete_turn(session, conversation.id, 0, owner.id) is True
        assert [t.question for t in turns_of(session, conversation.id)] == ["la segunda"]

    def test_deleting_a_nonexistent_turn_refuses(self, session, owner):
        conversation = _conversation_with_turn(
            session, owner.id, question="la primera", answer=None
        )

        assert delete_turn(session, conversation.id, 7, owner.id) is False

    def test_deleting_a_turn_addresses_within_its_conversation(self, session, owner):
        one = _conversation_with_turn(session, owner.id, question="la de una", answer=None)
        another = _conversation_with_turn(session, owner.id, question="la de la otra", answer=None)

        assert delete_turn(session, another.id, 0, owner.id) is True
        assert [t.question for t in turns_of(session, one.id)] == ["la de una"]

    def test_fetch_conversation_tells_the_missing_one_apart(self, session, owner):
        conversation = create_conversation(session, owner.id)

        assert fetch_conversation(session, conversation.id, owner.id) is conversation
        assert fetch_conversation(session, conversation.id + 1000, owner.id) is None


class TestTheOwner:
    def test_creating_a_conversation_stamps_the_owner(self, session, owner):
        conversation = create_conversation(session, owner.id)
        session.expire(conversation)

        assert conversation.user_id == owner.id

    def test_someone_elses_conversation_does_not_open(self, session, owner, foreign_one):
        its = create_conversation(session, foreign_one.id)

        assert fetch_conversation(session, its.id, owner.id) is None
        assert fetch_conversation(session, its.id, foreign_one.id) is its

    def test_nobody_opens_the_ownerless_conversation(self, session, owner, foreign_one):
        orphan = _conversation_with_turn(session, None, question="de antes", answer=None)

        assert fetch_conversation(session, orphan.id, owner.id) is None
        assert fetch_conversation(session, orphan.id, foreign_one.id) is None

    def test_listing_only_brings_the_owner_ones(self, session, owner, foreign_one):
        mine = create_conversation(session, owner.id)
        create_conversation(session, foreign_one.id)
        _conversation_with_turn(session, None, question="de antes", answer=None)

        assert [f["id"] for f in list_conversations(session, owner.id)] == [mine.id]

    def test_deleting_someone_elses_conversation_refuses_and_leaves_it_alone(
        self, session, owner, foreign_one
    ):
        its = _conversation_with_turn(session, foreign_one.id, question="la suya", answer=None)

        assert delete_conversation(session, its.id, owner.id) is False
        assert session.get(Conversation, its.id) is not None

    def test_deleting_the_ownerless_conversation_refuses_too(self, session, owner):
        orphan = _conversation_with_turn(session, None, question="de antes", answer=None)

        assert delete_conversation(session, orphan.id, owner.id) is False
        assert session.get(Conversation, orphan.id) is not None

    def test_deleting_a_turn_of_someone_elses_conversation_refuses(
        self, session, owner, foreign_one
    ):
        its = _conversation_with_turn(session, foreign_one.id, question="la suya", answer=None)

        assert delete_turn(session, its.id, 0, owner.id) is False
        assert [t.question for t in turns_of(session, its.id)] == ["la suya"]

    def test_registering_a_query_stamps_the_customer(self, session, owner):
        row = register_query(session, **MINIMUM_TELEMETRY, user_id=owner.id)
        session.expire(row)

        assert row.user_id == owner.id


class TestRegisterTheTurn:
    def test_the_first_turn_of_a_conversation_is_zero(self, session, owner):
        conversation = create_conversation(session, owner.id)

        turn = register_turn(session, conversation.id, question="¿plazo?")

        assert turn.order == 0

    def test_the_order_is_the_maximum_plus_one_and_not_the_count(self, session, owner):
        conversation = create_conversation(session, owner.id)
        _add_turn(session, conversation, order=0, question="la primera")
        _add_turn(session, conversation, order=2, question="la tercera")

        turn = register_turn(session, conversation.id, question="la nueva")

        assert turn.order == 3
        assert [t.order for t in turns_of(session, conversation.id)] == [0, 2, 3]

    def test_the_maximum_is_that_of_its_conversation(self, session, owner):
        neighbor = create_conversation(session, owner.id)
        _add_turn(session, neighbor, order=0, question="la de al lado")
        _add_turn(session, neighbor, order=1, question="y otra")
        conversation = create_conversation(session, owner.id)

        assert register_turn(session, conversation.id, question="la mía").order == 0

    def test_stores_both_questions_and_what_was_emitted(self, session, owner):
        conversation = create_conversation(session, owner.id)

        turn = register_turn(
            session,
            conversation.id,
            question="¿y si son cuatro días?",
            rewritten_question="¿pueden reducirse las vacaciones a cuatro días?",
            answer="No: el mínimo son 30 días [1].",
            citations=[{"mark": 1, "assertion": "el mínimo son 30 días"}],
            retrieved_articles=[{"id": 7, "number": "25"}],
        )
        session.expire(turn)

        assert turn.question == "¿y si son cuatro días?"
        assert turn.rewritten_question == "¿pueden reducirse las vacaciones a cuatro días?"
        assert turn.answer == "No: el mínimo son 30 días [1]."
        assert turn.citations == [{"mark": 1, "assertion": "el mínimo son 30 días"}]
        assert turn.retrieved_articles == [{"id": 7, "number": "25"}]

    def test_the_database_keeps_its_spanish_keys(self, session, owner):
        conversation = create_conversation(session, owner.id)
        turn = register_turn(
            session,
            conversation.id,
            question="¿plazo?",
            citations=[{"mark": 1, "article": {"number": "25", "hierarchy": {"titulo": "I"}}}],
        )

        stored = session.scalar(sql_text("SELECT citas FROM turno WHERE id = :id"), {"id": turn.id})

        assert stored == [{"marca": 1, "articulo": {"numero": "25", "jerarquia": {"titulo": "I"}}}]

    def test_a_turn_without_answer_leaves_the_three_gaps_null(self, session, owner):
        conversation = create_conversation(session, owner.id)

        turn = register_turn(session, conversation.id, question="¿plazo?")
        session.expire(turn)

        assert turn.answer is None
        assert turn.citations is None
        assert turn.retrieved_articles is None

    def test_a_taken_order_clashes_and_is_not_hidden(self, session, owner):
        conversation = create_conversation(session, owner.id)
        register_turn(session, conversation.id, question="la primera")
        with session.no_autoflush:
            session.add(Turn(conversation_id=conversation.id, order=1, question="la colada"))
            with pytest.raises(IntegrityError):
                register_turn(session, conversation.id, question="la que llega tarde")


class TestRegisterTheQuery:
    def test_writes_the_row_with_its_counters(self, session, owner):
        row = register_query(session, **MINIMUM_TELEMETRY, user_id=owner.id)
        session.expire(row)

        assert session.get(QueryLog, row.id) is row
        assert row.mode == "exacta"
        assert row.failed_by_reason == {}
        assert row.latency_ms_by_stage == {"articulos": 900, "total": 12000}

    def test_the_two_flags_are_not_the_same(self, session, owner):
        row = register_query(
            session,
            **{**MINIMUM_TELEMETRY, "had_answer": False, "repealed": True},
            user_id=owner.id,
        )

        assert row.had_answer is False
        assert row.repealed is True

    def test_there_is_no_parameter_to_put_text_through(self, session, owner):
        with pytest.raises(TypeError):
            register_query(session, **MINIMUM_TELEMETRY, user_id=owner.id, question="¿plazo?")


class TestListConversations:
    def test_lists_the_recent_first_with_its_label(self, session, owner):
        old = create_conversation(session, owner.id)
        register_turn(session, old.id, question="la primera pregunta")
        register_turn(session, old.id, question="la segunda")
        new_row = create_conversation(session, owner.id)
        register_turn(session, new_row.id, question="otra cosa")

        rows = list_conversations(session, owner.id)

        assert [f["id"] for f in rows] == [new_row.id, old.id]
        assert rows[1]["label"] == "la primera pregunta"
        assert rows[1]["turns"] == 2
        assert rows[0]["label"] == "otra cosa"
        assert rows[0]["turns"] == 1

    def test_a_conversation_without_turns_is_listed_with_a_null_label(self, session, owner):
        c = create_conversation(session, owner.id)

        rows = list_conversations(session, owner.id)

        assert rows[0] == {"id": c.id, "created_at": ANY, "label": None, "turns": 0}

    def test_the_label_is_the_turn_with_the_minimum_order_and_not_zero(self, session, owner):
        conversation = create_conversation(session, owner.id)
        register_turn(session, conversation.id, question="la que se borra")
        register_turn(session, conversation.id, question="la que queda")
        delete_turn(session, conversation.id, 0, owner.id)

        rows = list_conversations(session, owner.id)

        assert rows[0]["label"] == "la que queda"
        assert rows[0]["turns"] == 1


RECEIPT_THAT_DOES_NOT_EXIST = 4242


BREAKDOWN = {
    "redactar": {
        "input_tokens": 1530,
        "output_tokens": 38,
        "precio_entrada_micros_millon": 200_000,
        "precio_salida_micros_millon": 1_200_000,
    },
    "margen_milesimas": 3500,
}


def _receipt(session, user_id: int) -> QueryLog:
    return register_query(session, **MINIMUM_TELEMETRY, user_id=user_id)


def _charge(session, user_id: int, amount_micros: int) -> TransactionEntry:
    transaction_entry = TransactionEntry(
        user_id=user_id,
        kind=TransactionKind.CHARGE.value,
        amount_micros=amount_micros,
        detail={"margen_milesimas": 3500},
        query_log_id=RECEIPT_THAT_DOES_NOT_EXIST,
    )
    session.add(transaction_entry)
    session.flush()
    return transaction_entry


class TestTheBalance:
    def test_without_transactions_the_balance_is_zero(self, session, owner):
        assert balance(session, owner.id) == 0

    def test_adds_the_deposits_and_subtracts_the_charges(self, session, owner):
        deposit_credit(session, owner.id, 10_000_000)
        _charge(session, owner.id, -2_000)
        _charge(session, owner.id, -18_000)

        assert balance(session, owner.id) == 9_980_000

    def test_the_transactions_of_another_do_not_reach_my_balance(self, session, owner, foreign_one):
        deposit_credit(session, owner.id, 10_000_000)
        deposit_credit(session, foreign_one.id, 500_000_000)
        _charge(session, foreign_one.id, -400_000_000)

        assert balance(session, owner.id) == 10_000_000
        assert balance(session, foreign_one.id) == 100_000_000

    def test_the_balance_can_go_negative(self, session, owner):
        deposit_credit(session, owner.id, 1_000)
        _charge(session, owner.id, -3_000)

        assert balance(session, owner.id) == -2_000


class TestDeposit:
    def test_writes_the_transaction_with_its_kind_sign_and_empty_detail(self, session, owner):
        transaction_entry = deposit_credit(session, owner.id, 10_000_000)

        assert transaction_entry.user_id == owner.id
        assert transaction_entry.kind == TransactionKind.DEPOSIT.value
        assert transaction_entry.amount_micros == 10_000_000
        assert transaction_entry.detail == {}
        assert transaction_entry.query_log_id is None

    def test_returns_the_row_with_its_id(self, session, owner):
        transaction_entry = deposit_credit(session, owner.id, 10_000_000)

        assert transaction_entry.id is not None

    @pytest.mark.parametrize("amount_micros", [0, -1, -10_000_000])
    def test_rejects_what_is_not_a_deposit_and_leaves_no_row(self, session, owner, amount_micros):
        with pytest.raises(ValueError):
            deposit_credit(session, owner.id, amount_micros)

        assert session.scalar(select(func.count()).select_from(TransactionEntry)) == 0

    def test_the_deposit_raises_the_balance_of_its_owner_only(self, session, owner, foreign_one):
        deposit_credit(session, owner.id, 10_000_000)

        assert balance(session, owner.id) == 10_000_000
        assert balance(session, foreign_one.id) == 0


class TestLoad:
    def test_flips_the_sign_of_the_cost_and_writes_the_five_columns(self, session, owner):
        receipt = _receipt(session, owner.id)

        transaction_entry = load(
            session, owner.id, 1_764, detail=BREAKDOWN, query_log_id=receipt.id
        )

        assert transaction_entry.user_id == owner.id
        assert transaction_entry.kind == TransactionKind.CHARGE.value
        assert transaction_entry.amount_micros == -1_764
        assert transaction_entry.detail == BREAKDOWN
        assert transaction_entry.query_log_id == receipt.id

    def test_returns_the_row_with_its_id(self, session, owner):
        receipt = _receipt(session, owner.id)

        transaction_entry = load(
            session, owner.id, 1_764, detail=BREAKDOWN, query_log_id=receipt.id
        )

        assert transaction_entry.id is not None

    @pytest.mark.parametrize("cost_micros", [0, -1, -1_764])
    def test_rejects_what_is_not_a_cost_and_leaves_no_row(self, session, owner, cost_micros):
        receipt = _receipt(session, owner.id)

        with pytest.raises(ValueError):
            load(
                session,
                owner.id,
                cost_micros,
                detail=BREAKDOWN,
                query_log_id=receipt.id,
            )

        assert session.scalar(select(func.count()).select_from(TransactionEntry)) == 0

    def test_the_charge_lowers_the_balance_of_its_owner_only(self, session, owner, foreign_one):
        receipt = _receipt(session, owner.id)
        deposit_credit(session, owner.id, 10_000_000)
        deposit_credit(session, foreign_one.id, 10_000_000)

        load(session, owner.id, 1_764, detail=BREAKDOWN, query_log_id=receipt.id)

        assert balance(session, owner.id) == 9_998_236
        assert balance(session, foreign_one.id) == 10_000_000

    def test_the_breakdown_returns_from_the_database_with_its_integers_intact(self, session, owner):
        receipt = _receipt(session, owner.id)
        transaction_entry = load(
            session, owner.id, 1_764, detail=BREAKDOWN, query_log_id=receipt.id
        )

        session.expire(transaction_entry)

        gone_back = transaction_entry.detail
        assert gone_back == BREAKDOWN
        for value in gone_back["redactar"].values():
            assert type(value) is int
        assert type(gone_back["margen_milesimas"]) is int


class TestTheTransactions:
    def test_without_transactions_the_list_is_empty(self, session, owner):
        assert transaction_entries_of(session, owner.id) == []

    def test_the_most_recent_goes_first_even_if_its_id_is_lower(self, session, owner):
        first = deposit_credit(session, owner.id, 1_000_000)
        second = deposit_credit(session, owner.id, 2_000_000)
        first.created_at = datetime(2026, 8, 18, 10, 0, tzinfo=UTC)
        second.created_at = datetime(2026, 8, 17, 10, 0, tzinfo=UTC)
        session.flush()

        rows = transaction_entries_of(session, owner.id)

        assert [f["amount_micros"] for f in rows] == [1_000_000, 2_000_000]

    def test_two_entries_of_the_same_transaction_are_ordered_by_id(self, session, owner):
        deposit_credit(session, owner.id, 10_000_000)
        receipt = _receipt(session, owner.id)
        load(session, owner.id, 1_764, detail=BREAKDOWN, query_log_id=receipt.id)

        rows = transaction_entries_of(session, owner.id)

        assert [f["kind"] for f in rows] == ["cargo", "deposito"]

    def test_the_deposit_has_no_query_and_says_so_with_a_null(self, session, owner):
        deposit_credit(session, owner.id, 10_000_000)

        assert transaction_entries_of(session, owner.id) == [
            {
                "kind": TransactionKind.DEPOSIT.value,
                "amount_micros": 10_000_000,
                "amount_text": "US$ +10,000000",
                "created_at": ANY,
                "query": None,
            }
        ]

    def test_the_charge_brings_the_receipt_of_its_query_and_not_the_one_next_to_it(
        self, session, owner
    ):
        register_query(
            session,
            **{**MINIMUM_TELEMETRY, "mode": "natural", "input_tokens": 11, "output_tokens": 22},
            user_id=owner.id,
        )
        receipt = register_query(
            session,
            **{**MINIMUM_TELEMETRY, "mode": "exacta", "input_tokens": 1799, "output_tokens": 66},
            user_id=owner.id,
        )
        load(session, owner.id, 1_764, detail=BREAKDOWN, query_log_id=receipt.id)

        [row] = transaction_entries_of(session, owner.id)

        assert row["kind"] == TransactionKind.CHARGE.value
        assert row["amount_micros"] == -1_764
        assert row["amount_text"] == "US$ -0,001764"
        assert row["query"] == {
            "mode": "exacta",
            "input_tokens": 1799,
            "output_tokens": 66,
        }

    def test_a_charge_whose_receipt_is_gone_still_appears_in_the_ledger(self, session, owner):
        _charge(session, owner.id, -2_000)

        assert transaction_entries_of(session, owner.id) == [
            {
                "kind": TransactionKind.CHARGE.value,
                "amount_micros": -2_000,
                "amount_text": "US$ -0,002000",
                "created_at": ANY,
                "query": None,
            }
        ]

    def test_the_transactions_of_another_do_not_enter_this_list(self, session, owner, foreign_one):
        deposit_credit(session, owner.id, 10_000_000)
        deposit_credit(session, foreign_one.id, 500_000_000)
        receipt = _receipt(session, foreign_one.id)
        load(session, foreign_one.id, 9_000, detail=BREAKDOWN, query_log_id=receipt.id)

        assert [f["amount_micros"] for f in transaction_entries_of(session, owner.id)] == [
            10_000_000
        ]
        assert [f["amount_micros"] for f in transaction_entries_of(session, foreign_one.id)] == [
            -9_000,
            500_000_000,
        ]

    def test_the_cap_leaves_the_most_recent_ones(self, session, owner):
        for n in range(1, 6):
            deposit_credit(session, owner.id, n * 1_000_000)

        rows = transaction_entries_of(session, owner.id, limit=2)

        assert [f["amount_micros"] for f in rows] == [5_000_000, 4_000_000]

    def test_the_default_is_fifty(self, session, owner):
        for n in range(1, 52):
            deposit_credit(session, owner.id, n * 1_000)

        rows = transaction_entries_of(session, owner.id)

        assert len(rows) == 50
        assert rows[0]["amount_micros"] == 51_000
        assert rows[-1]["amount_micros"] == 2_000

    def test_the_whole_list_comes_out_in_one_statement(self, session, owner):
        for _ in range(5):
            receipt = _receipt(session, owner.id)
            load(session, owner.id, 1_764, detail=BREAKDOWN, query_log_id=receipt.id)
        session.flush()

        captured: list[str] = []
        engine = session.get_bind()

        @event.listens_for(engine, "before_cursor_execute")
        def _capture(conn, cursor, statement, parameters, context, executemany):
            captured.append(statement)

        try:
            rows = transaction_entries_of(session, owner.id)
        finally:
            event.remove(engine, "before_cursor_execute", _capture)

        assert len(captured) == 1, captured
        assert [f["query"]["input_tokens"] for f in rows] == [2400] * 5


class TestAmountAsText:
    def test_the_charge_is_stated_down_to_the_last_micro(self):
        assert amount_as_text(-1_764) == "US$ -0,001764"
        assert balance_as_text(-1_764) == "US$ -0,00"

    def test_the_deposit_carries_its_sign_in_front_too(self):
        assert amount_as_text(10_000_000) == "US$ +10,000000"

    @pytest.mark.parametrize(
        ("micros", "said"),
        [
            (1, "US$ +0,000001"),
            (-1, "US$ -0,000001"),
            (999_999, "US$ +0,999999"),
            (-2_147_483_648, "US$ -2147,483648"),
        ],
    )
    def test_not_a_single_micro_is_lost_on_the_way(self, micros, said):
        assert amount_as_text(micros) == said


class TestBalanceAsText:
    def test_two_decimals_and_decimal_comma(self):
        assert balance_as_text(9_980_000) == "US$ 9,98"

    def test_zero_is_stated_whole(self):
        assert balance_as_text(0) == "US$ 0,00"

    @pytest.mark.parametrize(
        ("micros", "text"),
        [(9_985_000, "US$ 9,99"), (9_984_999, "US$ 9,98"), (5_000, "US$ 0,01")],
    )
    def test_the_tie_rounds_up(self, micros, text):
        assert balance_as_text(micros) == text

    @pytest.mark.parametrize(
        ("micros", "text"),
        [(-1_500_000, "US$ -1,50"), (-2_000, "US$ -0,00")],
    )
    def test_a_negative_balance_keeps_its_sign(self, micros, text):
        assert balance_as_text(micros) == text


class TestOperatorDeposit:
    @staticmethod
    def _run(monkeypatch, session, *arguments: str):
        monkeypatch.setattr("leyes_pe.cli._open_session", lambda: session)
        return runner.invoke(cli, ["deposito", *arguments])

    def test_credits_and_states_the_resulting_balance(self, session, monkeypatch):
        account = _account(session, "111", mail="ada@example.com")
        deposit_credit(session, account.id, 2_340_000)

        result = self._run(monkeypatch, session, "--email", "ada@example.com", "--monto-usd", "10")

        assert result.exit_code == 0, result.stdout
        assert result.stdout.strip() == (
            "Depositado US$ +10,000000 a ada@example.com — saldo: US$ 12,34"
        )

    def test_a_deposit_below_one_cent_is_stated_whole(self, session, monkeypatch):
        _account(session, "112", mail="grace@example.com")

        result = self._run(
            monkeypatch, session, "--email", "grace@example.com", "--monto-usd", "0.004"
        )

        assert result.exit_code == 0, result.stdout
        assert result.stdout.strip() == (
            "Depositado US$ +0,004000 a grace@example.com — saldo: US$ 0,00"
        )

    @pytest.mark.parametrize(
        ("amount_usd", "micros"),
        [
            ("10", 10_000_000),
            ("0.01", 10_000),
            ("0.1", 100_000),
            ("2.01", 2_010_000),
            ("999.99", 999_990_000),
        ],
    )
    def test_the_conversion_to_micros_is_exact(self, session, monkeypatch, amount_usd, micros):
        account = _account(session, "111", mail="ada@example.com")

        result = self._run(
            monkeypatch, session, "--email", "ada@example.com", "--monto-usd", amount_usd
        )

        assert result.exit_code == 0, result.stdout
        assert session.scalars(select(TransactionEntry)).one().amount_micros == micros
        assert balance(session, account.id) == micros

    def test_a_nonexistent_mail_is_not_signed_up(self, session, monkeypatch):
        _account(session, "111", mail="ada@example.com")

        result = self._run(monkeypatch, session, "--email", "ade@example.com", "--monto-usd", "10")

        assert result.exit_code == 2
        assert "ade@example.com" in result.stdout
        assert session.scalar(select(func.count()).select_from(User)) == 1
        assert session.scalar(select(func.count()).select_from(TransactionEntry)) == 0

    def test_two_accounts_with_the_same_mail_do_not_break_the_tie_alone(self, session, monkeypatch):
        _account(session, "111", mail="ada@example.com")
        _account(session, "222", mail="ada@example.com")

        result = self._run(monkeypatch, session, "--email", "ada@example.com", "--monto-usd", "10")

        assert result.exit_code == 2
        assert "2" in result.stdout
        assert session.scalar(select(func.count()).select_from(TransactionEntry)) == 0

    @pytest.mark.parametrize("amount_usd", ["0", "0.00", "-10", "1000.01", "5000"])
    def test_an_amount_out_of_range_writes_nothing(self, session, monkeypatch, amount_usd):
        _account(session, "111", mail="ada@example.com")

        result = self._run(
            monkeypatch, session, "--email", "ada@example.com", "--monto-usd", amount_usd
        )

        assert result.exit_code == 2
        assert str(CEILING_DEPOSIT_USD) in result.stdout
        assert session.scalar(select(func.count()).select_from(TransactionEntry)) == 0

    def test_the_exact_ceiling_does_get_in(self, session, monkeypatch):
        _account(session, "111", mail="ada@example.com")

        result = self._run(
            monkeypatch, session, "--email", "ada@example.com", "--monto-usd", "1000"
        )

        assert result.exit_code == 0, result.stdout
        assert session.scalars(select(TransactionEntry)).one().amount_micros == 1_000_000_000

    def test_a_fraction_of_a_micro_is_not_silently_truncated(self, session, monkeypatch):
        _account(session, "111", mail="ada@example.com")

        result = self._run(
            monkeypatch, session, "--email", "ada@example.com", "--monto-usd", "0.0000001"
        )

        assert result.exit_code == 2
        assert "micro" in result.stdout
        assert session.scalar(select(func.count()).select_from(TransactionEntry)) == 0

    def test_an_amount_that_is_not_a_number_says_which_form_to_write(self, session, monkeypatch):
        _account(session, "111", mail="ada@example.com")

        result = self._run(
            monkeypatch, session, "--email", "ada@example.com", "--monto-usd", "10,00"
        )

        assert result.exit_code == 2
        assert "PUNTO" in result.stdout
        assert session.scalar(select(func.count()).select_from(TransactionEntry)) == 0

    def test_confirms_what_it_writes(self, session, monkeypatch):
        _account(session, "111", mail="ada@example.com")
        committed: list[int] = []
        original = session.commit
        monkeypatch.setattr(session, "commit", lambda: (committed.append(1), original())[1])

        self._run(monkeypatch, session, "--email", "ada@example.com", "--monto-usd", "10")

        assert committed == [1]

    def test_the_micro_of_the_deposit_is_the_same_as_the_text_one(self, session, monkeypatch):
        _account(session, "111", mail="ada@example.com")

        result = self._run(
            monkeypatch, session, "--email", "ada@example.com", "--monto-usd", "2.01"
        )

        written = session.scalars(select(TransactionEntry)).one().amount_micros
        assert written == int(Decimal("2.01") * MICROS_PER_DOLLAR)
        assert balance_as_text(written) in result.stdout
