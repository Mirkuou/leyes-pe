import importlib.util
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import String, Text, delete, inspect
from sqlalchemy import text as sql_text
from sqlalchemy.exc import DataError, IntegrityError

from leyes_pe.db.models import (
    VECTOR_DIMENSIONS,
    Article,
    ArticleEmbedding,
    ArticleStatus,
    CitedProvision,
    Conversation,
    DiscardByClash,
    DiscardCategory,
    FactScope,
    Law,
    QueryLog,
    Relation,
    RelationKind,
    TextStatus,
    TransactionEntry,
    TransactionKind,
    Turn,
    User,
    ValidityAction,
    ValidityFact,
    WebSession,
)


def test_create_law_with_articles(session):
    law = Law(
        kind="LEY",
        number="26887",
        summary="Ley General de Sociedades",
        publication_date=date(1997, 12, 9),
        text_status=TextStatus.AVAILABLE,
    )
    law.articles.append(
        Article(
            number="1",
            text="La sociedad se constituye para el ejercicio en común de actividades económicas.",
            hierarchy={"libro": "LIBRO PRIMERO", "titulo": "TÍTULO I"},
        )
    )
    session.add(law)
    session.flush()

    retrieved = session.get(Law, law.id)
    assert len(retrieved.articles) == 1
    assert retrieved.articles[0].number == "1"
    assert retrieved.articles[0].status == ArticleStatus.IN_FORCE
    assert retrieved.articles[0].hierarchy["libro"] == "LIBRO PRIMERO"


def test_relation_between_articles(session):
    origin = Law(kind="LEY", number="30000", summary="Norma derogatoria")
    origin.articles.append(Article(number="1", text="Deróguese el artículo 5 de la Ley 26887."))
    destination = Law(kind="LEY", number="26887", summary="Ley General de Sociedades")
    destination.articles.append(Article(number="5", text="Texto original."))
    session.add_all([origin, destination])
    session.flush()

    relation = Relation(
        source_article_id=origin.articles[0].id,
        destination_article_id=destination.articles[0].id,
        kind=RelationKind.REPEALS,
        date_value=date(2013, 1, 1),
    )
    session.add(relation)
    session.flush()

    assert session.query(Relation).count() == 1


def test_number_is_stored_in_canonical_form(session):
    law = Law(kind="LEY", number="Nº 31672", summary="Con prefijo")
    session.add(law)
    session.flush()

    assert law.number == "31672"


def test_synthetic_number_survives_intact(session):
    law = Law(kind="NO IDENTIFICADA", number="EP-35-2", summary="Fragmento")
    session.add(law)
    session.flush()

    assert law.number == "EP-35-2"


def test_several_laws_share_an_origin_document(session):
    for kind, number in (("DECRETO LEGISLATIVO", "728"), ("DECRETO SUPREMO", "003-97-TR")):
        session.add(
            Law(
                kind=kind,
                number=number,
                summary=f"Norma {number}",
                external_document_id=35,
                source_url="https://ejemplo.pe/norma/35",
                consolidation_date=date(2023, 7, 8),
            )
        )
    session.flush()

    from_the_document = session.query(Law).filter_by(external_document_id=35).all()
    assert len(from_the_document) == 2
    assert {n.consolidation_date for n in from_the_document} == {date(2023, 7, 8)}


def test_two_forms_of_the_same_number_collide(session):
    session.add(Law(kind="LEY", number="31672", summary="Sin prefijo"))
    session.flush()

    with pytest.raises(IntegrityError), session.begin_nested():
        session.add(Law(kind="LEY", number="Nº 31672", summary="Con prefijo"))
        session.flush()


def _loose_article(session, number: str = "1") -> Article:
    law = Law(kind="LEY", number="29783", summary="Seguridad y salud")
    law.articles.append(Article(number=number, text="Objeto de la ley."))
    session.add(law)
    session.flush()
    return law.articles[0]


def _vector(filler: float, dimensions: int = VECTOR_DIMENSIONS) -> list[float]:
    return [filler] * dimensions


FINGERPRINT = "0" * 64


def test_an_article_without_vector_has_no_row(session):
    _loose_article(session)

    assert session.query(ArticleEmbedding).count() == 0


def test_two_models_coexist_on_the_same_article(session):
    article = _loose_article(session)

    session.add_all(
        [
            ArticleEmbedding(
                article_id=article.id,
                model="bge-m3",
                vector=_vector(0.1),
                text_fingerprint=FINGERPRINT,
            ),
            ArticleEmbedding(
                article_id=article.id,
                model="falso-1024",
                vector=_vector(0.2),
                text_fingerprint=FINGERPRINT,
            ),
        ]
    )
    session.flush()

    saved_ones = session.query(ArticleEmbedding).filter_by(article_id=article.id).all()
    assert {e.model for e in saved_ones} == {"bge-m3", "falso-1024"}


def test_the_same_model_twice_collides(session):
    article = _loose_article(session)
    session.add(
        ArticleEmbedding(
            article_id=article.id, model="bge-m3", vector=_vector(0.1), text_fingerprint=FINGERPRINT
        )
    )
    session.flush()

    with pytest.raises(IntegrityError), session.begin_nested():
        session.add(
            ArticleEmbedding(
                article_id=article.id,
                model="bge-m3",
                vector=_vector(0.9),
                text_fingerprint=FINGERPRINT,
            )
        )
        session.flush()


def test_deleting_the_article_takes_its_embedding(session):
    article = _loose_article(session)
    session.add(
        ArticleEmbedding(
            article_id=article.id, model="bge-m3", vector=_vector(0.1), text_fingerprint=FINGERPRINT
        )
    )
    session.flush()

    session.execute(delete(Article).where(Article.id == article.id))
    session.flush()

    assert session.query(ArticleEmbedding).count() == 0


def test_the_vector_is_recovered_with_its_dimensions(session):
    article = _loose_article(session)
    entry = [i / 1000 for i in range(VECTOR_DIMENSIONS)]
    session.add(
        ArticleEmbedding(
            article_id=article.id, model="bge-m3", vector=entry, text_fingerprint=FINGERPRINT
        )
    )
    session.flush()
    session.expire_all()

    saved = session.query(ArticleEmbedding).one()
    assert len(saved.vector) == VECTOR_DIMENSIONS
    assert saved.vector[0] == pytest.approx(0.0)
    assert saved.vector[-1] == pytest.approx((VECTOR_DIMENSIONS - 1) / 1000)


def test_a_vector_of_another_length_is_rejected(session):
    article = _loose_article(session)

    with pytest.raises(DataError), session.begin_nested():
        session.add(
            ArticleEmbedding(
                article_id=article.id,
                model="corto",
                vector=_vector(0.1, 128),
                text_fingerprint=FINGERPRINT,
            )
        )
        session.flush()


def _fact(article_id: int, **changes) -> ValidityFact:
    values = {
        "article_id": article_id,
        "action": ValidityAction.AMENDED,
        "scope": FactScope.FULL_ARTICLE,
        "ambit": "Artículo",
        "source_law_kind": "LEY",
        "source_law_number": "30819",
        "date_value": date(2018, 7, 13),
        "note_text": (
            "(*) Artículo modificado por el Artículo 1 de la Ley N° 30819, "
            "publicada el 13 julio 2018"
        ),
        "note_offset": 12345,
        "declared_article": "7",
    }
    values.update(changes)
    return ValidityFact(**values)


def test_a_fact_stores_its_evidence(session):
    article = _loose_article(session, number="7")
    fact = _fact(article.id)
    session.add(fact)
    session.flush()
    session.expire_all()

    saved = session.get(ValidityFact, fact.id)
    assert saved is not None
    assert saved.action == ValidityAction.AMENDED
    assert saved.scope == FactScope.FULL_ARTICLE
    assert saved.note_text.startswith("(*) Artículo modificado")
    assert saved.note_offset == 12345
    assert saved.declared_article == "7"


def test_the_same_fact_twice_collides(session):
    article = _loose_article(session)
    session.add(_fact(article.id))
    session.flush()

    with pytest.raises(IntegrityError), session.begin_nested():
        session.add(_fact(article.id, note_text="otra evidencia", note_offset=99))
        session.flush()


def test_two_identical_undated_facts_collide_too(session):
    article = _loose_article(session)
    session.add(_fact(article.id, date_value=None))
    session.flush()

    with pytest.raises(IntegrityError), session.begin_nested():
        session.add(_fact(article.id, date_value=None))
        session.flush()


def test_the_fact_dies_with_its_article(session):
    article = _loose_article(session)
    session.add(_fact(article.id))
    session.flush()

    session.execute(delete(Article).where(Article.id == article.id))
    session.flush()

    assert session.query(ValidityFact).count() == 0


class TestCitedProvision:
    def test_fk_and_textual_are_mutually_exclusive(self, session):
        host_law = Law(kind="LEY", number="99001", summary="anfitriona")
        origin = Law(kind="LEY", number="99002", summary="origen")
        session.add_all([host_law, origin])
        session.flush()

        with pytest.raises(IntegrityError) as error, session.begin_nested():
            session.add(
                CitedProvision(
                    law_id=host_law.id,
                    cited_number="45",
                    text="t",
                    order=0,
                    partial=False,
                    origin_law_id=origin.id,
                    origin_kind="LEY",
                    origin_number="99002",
                )
            )
            session.flush()

        assert "ck_citada_origen_excluyente" in str(error.value)

    def test_textual_kind_and_number_go_together(self, session):
        host_law = Law(kind="LEY", number="99003", summary="anfitriona")
        session.add(host_law)
        session.flush()

        with pytest.raises(IntegrityError) as error, session.begin_nested():
            session.add(
                CitedProvision(
                    law_id=host_law.id,
                    cited_number="45",
                    text="t",
                    order=0,
                    partial=False,
                    origin_kind="LEY",
                    origin_number=None,
                )
            )
            session.flush()

        assert "ck_citada_origen_textual_completo" in str(error.value)

    def test_without_any_origin_it_is_valid(self, session):
        host_law = Law(kind="LEY", number="99004", summary="anfitriona")
        session.add(host_law)
        session.flush()

        session.add(
            CitedProvision(law_id=host_law.id, cited_number="45", text="t", order=0, partial=False)
        )
        session.flush()

        assert session.query(CitedProvision).count() == 1

    def test_two_citations_with_the_same_number_coexist(self, session):
        host_law = Law(kind="LEY", number="99005", summary="anfitriona")
        session.add(host_law)
        session.flush()

        session.add_all(
            [
                CitedProvision(
                    law_id=host_law.id, cited_number="1", text="a", order=0, partial=False
                ),
                CitedProvision(
                    law_id=host_law.id, cited_number="1", text="b", order=1, partial=False
                ),
            ]
        )
        session.flush()

        assert {c.text for c in session.query(CitedProvision)} == {"a", "b"}

    def test_deleting_the_origin_law_does_not_delete_the_citation(self, session):
        host_law = Law(kind="LEY", number="99007", summary="anfitriona")
        origin = Law(kind="LEY", number="99008", summary="origen")
        session.add_all([host_law, origin])
        session.flush()
        citation = CitedProvision(
            law_id=host_law.id,
            cited_number="45",
            text="t",
            order=0,
            partial=False,
            origin_law_id=origin.id,
        )
        session.add(citation)
        session.flush()
        citation_id = citation.id

        session.execute(delete(Law).where(Law.id == origin.id))
        session.flush()
        session.expire_all()

        saved_row = session.query(CitedProvision).filter_by(id=citation_id).one_or_none()
        assert saved_row is not None
        assert saved_row.origin_law_id is None
        assert saved_row.text == "t"

    def test_law_gains_no_citations_collection(self, session):
        point_to_citations = {
            name
            for name, relation in inspect(Law).relationships.items()
            if relation.mapper.class_ is CitedProvision
        }

        assert point_to_citations == set()

    def test_the_origin_number_is_as_wide_as_the_fact_one(self):
        assert (
            CitedProvision.__table__.c.origen_numero.type.length
            == ValidityFact.__table__.c.norma_origen_numero.type.length
        )

    def test_the_citation_caption_is_as_wide_as_the_article_one(self):
        assert (
            CitedProvision.__table__.c.epigrafe.type.length
            == Article.__table__.c.epigrafe.type.length
        )

    @staticmethod
    def _citation_with_caption(
        session, caption: str | None, number_of_law: str = "99006"
    ) -> CitedProvision:
        host_law = Law(kind="LEY", number=number_of_law, summary="anfitriona")
        session.add(host_law)
        session.flush()
        citation = CitedProvision(
            law_id=host_law.id, cited_number="45", text="t", order=0, partial=False
        )
        citation.caption = caption
        session.add(citation)
        session.flush()
        return citation

    @pytest.mark.parametrize("caption", ["", "   "])
    def test_a_blank_caption_is_rejected_by_the_database(self, session, caption):
        with pytest.raises(IntegrityError) as error, session.begin_nested():
            self._citation_with_caption(session, caption)

        assert "ck_citada_epigrafe_no_vacio" in str(error.value)

    def test_a_caption_with_spaces_around_does_get_in(self, session):
        citation = self._citation_with_caption(session, "  Competencia de las salas laborales  ")

        assert citation.caption == "  Competencia de las salas laborales  "

    def test_a_null_caption_is_accepted(self, session):
        citation = self._citation_with_caption(session, None)

        assert citation.caption is None


class TestDiscardByClash:
    @staticmethod
    def _discard_with_caption(
        session, caption: str | None, number_of_law: str = "99401"
    ) -> DiscardByClash:
        host_law = Law(kind="LEY", number=number_of_law, summary="anfitriona")
        session.add(host_law)
        session.flush()
        discard = DiscardByClash(
            law_id=host_law.id,
            number="1",
            text="el perdedor",
            order=0,
            category=DiscardCategory.LOST,
            criterion="referencias_y_longitud",
        )
        discard.caption = caption
        session.add(discard)
        session.flush()
        return discard

    def test_the_discard_caption_is_as_wide_as_the_article_one(self):
        assert (
            DiscardByClash.__table__.c.epigrafe.type.length
            == Article.__table__.c.epigrafe.type.length
        )

    @pytest.mark.parametrize("caption", ["", "   "])
    def test_a_blank_caption_is_rejected_by_the_database(self, session, caption):
        with pytest.raises(IntegrityError) as error, session.begin_nested():
            self._discard_with_caption(session, caption)

        assert "ck_descarte_epigrafe_no_vacio" in str(error.value)

    def test_a_caption_with_spaces_around_does_get_in(self, session):
        discard = self._discard_with_caption(session, "  Registro Nacional de Regentes  ")

        assert discard.caption == "  Registro Nacional de Regentes  "

    def test_a_null_caption_is_accepted(self, session):
        discard = self._discard_with_caption(session, None)

        assert discard.caption is None

    def test_deleting_the_law_takes_its_discards(self, session):
        host_law = Law(kind="LEY", number="99402", summary="anfitriona")
        session.add(host_law)
        session.flush()
        session.add(
            DiscardByClash(
                law_id=host_law.id,
                number="1",
                text="el perdedor",
                order=0,
                category=DiscardCategory.INDEX,
                criterion="referencias_y_longitud",
            )
        )
        session.flush()

        session.execute(delete(Law).where(Law.id == host_law.id))

        assert session.query(DiscardByClash).count() == 0


class TestConversation:
    def test_the_turn_dies_with_its_conversation(self, session):
        conversation = Conversation()
        session.add(conversation)
        session.flush()
        session.add(
            Turn(
                conversation_id=conversation.id,
                order=0,
                question="¿plazo de prescripción?",
            )
        )
        session.flush()

        session.execute(delete(Conversation).where(Conversation.id == conversation.id))

        assert session.query(Turn).count() == 0

    def test_the_same_order_twice_in_the_conversation_collides(self, session):
        conversation = Conversation()
        session.add(conversation)
        session.flush()
        session.add(Turn(conversation_id=conversation.id, order=0, question="la primera"))
        session.flush()

        with pytest.raises(IntegrityError) as error, session.begin_nested():
            session.add(Turn(conversation_id=conversation.id, order=0, question="la segunda"))
            session.flush()

        assert "uq_turno_conversacion_orden" in str(error.value)

    def test_the_same_order_in_another_conversation_does_get_in(self, session):
        first_row, second_row = Conversation(), Conversation()
        session.add_all([first_row, second_row])
        session.flush()
        session.add_all(
            [
                Turn(conversation_id=first_row.id, order=0, question="la de una"),
                Turn(conversation_id=second_row.id, order=0, question="la de la otra"),
            ]
        )
        session.flush()

        assert session.query(Turn).count() == 2

    def test_the_telemetry_survives_the_deletion(self, session):
        fks = inspect(QueryLog).mapper.local_table.foreign_keys

        assert fks == set()

    def test_the_timestamps_carry_a_time_zone(self):
        marks = (
            (Conversation, "creada_en"),
            (Turn, "creado_en"),
            (QueryLog, "creado_en"),
            (User, "creado_en"),
            (User, "ultimo_acceso_en"),
            (WebSession, "creada_en"),
            (WebSession, "expira_en"),
            (WebSession, "revocada_en"),
            (TransactionEntry, "creado_en"),
        )

        for model, column in marks:
            assert model.__table__.c[column].type.timezone is True, (
                f"{model.__tablename__}.{column}"
            )

    def test_the_telemetry_has_no_text_columns(self):
        for column in QueryLog.__table__.columns:
            assert not isinstance(column.type, Text), column.name
            if isinstance(column.type, String):
                assert (column.type.length or 999) <= 64, column.name


def _user(session, sub: str = "sub-google-1", mail: str = "quien@ejemplo.pe") -> User:
    user = User(google_sub=sub, email=mail, name="Quien Sea")
    session.add(user)
    session.flush()
    return user


def _web_session(user_id: int, token_hash: str = "b" * 64, days: int = 14) -> WebSession:
    return WebSession(
        user_id=user_id,
        token_hash=token_hash,
        expires_at=datetime.now(UTC) + timedelta(days=days),
    )


def _receipt(session, user_id: int | None) -> QueryLog:
    receipt = QueryLog(
        user_id=user_id,
        mode="lenguaje_natural",
        n_expanded_terms=0,
        n_retrieved_articles=0,
        issued_citations=0,
        verified_citations=0,
        failed_by_reason={},
        retries=0,
        had_answer=True,
        repealed=False,
        latency_ms_by_stage={},
        writer_model="falso",
        judge_model="falso",
        input_tokens=0,
        output_tokens=0,
        tokens_by_stage={},
    )
    session.add(receipt)
    session.flush()
    return receipt


class TestGatekeeper:
    def test_two_accounts_do_not_share_google_sub(self, session):
        _user(session, sub="sub-repetido")

        with pytest.raises(IntegrityError), session.begin_nested():
            _user(session, sub="sub-repetido", mail="otro@ejemplo.pe")
            session.flush()

    def test_the_same_mail_with_two_subs_does_get_in(self, session):
        _user(session, sub="sub-a", mail="mismo@ejemplo.pe")
        _user(session, sub="sub-b", mail="mismo@ejemplo.pe")

        assert session.query(User).filter_by(email="mismo@ejemplo.pe").count() == 2

    def test_two_sessions_do_not_share_token_hash(self, session):
        user = _user(session)
        session.add(_web_session(user.id, token_hash="a" * 64))
        session.flush()

        with pytest.raises(IntegrityError), session.begin_nested():
            session.add(_web_session(user.id, token_hash="a" * 64))
            session.flush()

    def test_the_session_dies_with_its_user(self, session):
        user = _user(session)
        session.add(_web_session(user.id))
        session.flush()

        session.execute(delete(User).where(User.id == user.id))
        session.flush()

        assert session.query(WebSession).count() == 0

    def test_the_revoked_session_is_still_a_row(self, session):
        user = _user(session)
        web_session = _web_session(user.id)
        session.add(web_session)
        session.flush()

        web_session.revoked_at = datetime.now(UTC)
        session.flush()
        session.expire_all()

        saved_row = session.query(WebSession).one()
        assert saved_row.revoked_at is not None
        assert saved_row.user_id == user.id

    def test_deleting_the_account_takes_conversations_and_turns_and_leaves_the_receipt(
        self, session
    ):
        goes_away = _user(session, sub="sub-se-va", mail="sevá@ejemplo.pe")
        stays = _user(session, sub="sub-se-queda", mail="sequeda@ejemplo.pe")
        for user in (goes_away, stays):
            conversation = Conversation(user_id=user.id)
            session.add(conversation)
            session.flush()
            session.add(
                Turn(
                    conversation_id=conversation.id,
                    order=0,
                    question="¿plazo de prescripción?",
                )
            )
            _receipt(session, user_id=user.id)
        session.flush()

        session.execute(delete(User).where(User.id == goes_away.id))
        session.flush()

        assert session.query(Conversation).count() == 1
        assert session.query(Turn).count() == 1
        assert session.query(Conversation).one().user_id == stays.id
        assert session.query(QueryLog).count() == 2
        assert {r.user_id for r in session.query(QueryLog)} == {goes_away.id, stays.id}

    def test_the_receipt_does_not_point_to_the_user(self):
        assert QueryLog.__table__.c.usuario_id.foreign_keys == set()

    def test_both_gatekeeper_tables_exist_with_their_uniqueness(self, session):
        inspector = inspect(session.connection())

        assert {"usuario", "sesion_web"} <= set(inspector.get_table_names())
        unique = {
            table: {tuple(u["column_names"]) for u in inspector.get_unique_constraints(table)}
            for table in ("usuario", "sesion_web")
        }
        assert ("google_sub",) in unique["usuario"], unique["usuario"]
        assert ("token_hash",) in unique["sesion_web"], unique["sesion_web"]
        assert ("email",) not in unique["usuario"]

    def test_the_foreign_keys_to_the_user_delete_in_cascade(self, session):
        inspector = inspect(session.connection())

        for table in ("sesion_web", "conversacion"):
            toward_user = [
                fk
                for fk in inspector.get_foreign_keys(table)
                if fk["constrained_columns"] == ["usuario_id"]
            ]
            assert len(toward_user) == 1, f"{table}: {toward_user}"
            assert toward_user[0]["referred_table"] == "usuario", table
            assert toward_user[0]["options"].get("ondelete") == "CASCADE", table

    def test_the_rows_older_than_the_gatekeeper_may_stay_ownerless(self, session):
        inspector = inspect(session.connection())

        for table in ("conversacion", "registro_consulta"):
            columns = {c["name"]: c for c in inspector.get_columns(table)}
            assert "usuario_id" in columns, table
            assert columns["usuario_id"]["nullable"] is True, table

        session.add_all([Conversation(), _receipt(session, user_id=None)])
        session.flush()

        assert session.query(Conversation).one().user_id is None
        assert session.query(QueryLog).one().user_id is None


RECEIPT_THAT_DOES_NOT_EXIST = 4242


def _transaction_entry(
    session,
    user_id: int,
    kind: str,
    amount_micros: int,
    *,
    detail: dict | None = None,
    query_log_id: int | None = None,
) -> TransactionEntry:
    if query_log_id is None and kind != TransactionKind.DEPOSIT:
        query_log_id = RECEIPT_THAT_DOES_NOT_EXIST
    transaction_entry = TransactionEntry(
        user_id=user_id,
        kind=kind,
        amount_micros=amount_micros,
        detail={} if detail is None else detail,
        query_log_id=query_log_id,
    )
    session.add(transaction_entry)
    session.flush()
    return transaction_entry


class TestTransaction:
    @pytest.mark.parametrize(
        ("kind", "amount_micros"),
        [(TransactionKind.DEPOSIT, 10_000_000), (TransactionKind.CHARGE, -2_000)],
    )
    def test_both_kinds_of_the_vocabulary_get_in(self, session, kind, amount_micros):
        user = _user(session)

        transaction_entry = _transaction_entry(session, user.id, kind, amount_micros)

        assert transaction_entry.id is not None
        assert transaction_entry.kind == kind.value

    def test_a_kind_outside_the_vocabulary_is_rejected_by_the_database(self, session):
        user = _user(session)

        with pytest.raises(IntegrityError) as error, session.begin_nested():
            _transaction_entry(session, user.id, "regalo", 10_000_000)

        assert "ck_movimiento" in str(error.value)

    def test_the_vocabulary_constraint_is_documentation_inside_the_schema(self):
        constraints = {c.name for c in TransactionEntry.__table__.constraints}

        assert "ck_movimiento_tipo" in constraints
        assert "ck_movimiento_monto_coherente_con_tipo" in constraints
        assert "ck_movimiento_recibo_solo_en_cargos" in constraints

    def test_a_negative_deposit_is_rejected_by_the_database(self, session):
        user = _user(session)

        with pytest.raises(IntegrityError) as error, session.begin_nested():
            _transaction_entry(session, user.id, TransactionKind.DEPOSIT, -10_000_000)

        assert "ck_movimiento_monto_coherente_con_tipo" in str(error.value)

    def test_a_positive_charge_is_rejected_by_the_database(self, session):
        user = _user(session)

        with pytest.raises(IntegrityError) as error, session.begin_nested():
            _transaction_entry(session, user.id, TransactionKind.CHARGE, 2_000)

        assert "ck_movimiento_monto_coherente_con_tipo" in str(error.value)

    @pytest.mark.parametrize("kind", list(TransactionKind))
    def test_a_zero_transaction_does_not_enter_the_ledger(self, session, kind):
        user = _user(session)

        with pytest.raises(IntegrityError) as error, session.begin_nested():
            _transaction_entry(session, user.id, kind, 0)

        assert "ck_movimiento_monto_coherente_con_tipo" in str(error.value)

    def test_the_ledger_points_to_nothing(self):
        assert TransactionEntry.__table__.foreign_keys == set()

    def test_the_transaction_survives_the_removal_of_the_account(self, session):
        user = _user(session)
        _transaction_entry(session, user.id, TransactionKind.DEPOSIT, 10_000_000)

        session.execute(delete(User).where(User.id == user.id))
        session.flush()

        saved = session.query(TransactionEntry).one()
        assert saved.user_id == user.id

    def test_the_deposit_points_to_no_receipt(self, session):
        user = _user(session)

        transaction_entry = _transaction_entry(
            session, user.id, TransactionKind.DEPOSIT, 10_000_000
        )

        assert transaction_entry.query_log_id is None

    def test_the_charge_stores_the_receipt_number(self, session):
        user = _user(session)
        receipt = _receipt(session, user_id=user.id)

        charge = _transaction_entry(
            session,
            user.id,
            TransactionKind.CHARGE,
            -2_000,
            detail={"margen_milesimas": 3500},
            query_log_id=receipt.id,
        )

        assert charge.query_log_id == receipt.id

    def test_a_charge_without_its_receipt_does_not_get_in(self, session):
        user = _user(session)

        with pytest.raises(IntegrityError) as error, session.begin_nested():
            session.add(
                TransactionEntry(
                    user_id=user.id,
                    kind=TransactionKind.CHARGE,
                    amount_micros=-2_000,
                    detail={"margen_milesimas": 3500},
                )
            )
            session.flush()

        assert "ck_movimiento_recibo_solo_en_cargos" in str(error.value)

    def test_a_deposit_pointing_to_a_receipt_is_rejected_too(self, session):
        user = _user(session)
        receipt = _receipt(session, user_id=user.id)

        with pytest.raises(IntegrityError) as error, session.begin_nested():
            _transaction_entry(
                session,
                user.id,
                TransactionKind.DEPOSIT,
                10_000_000,
                query_log_id=receipt.id,
            )

        assert "ck_movimiento_recibo_solo_en_cargos" in str(error.value)

    def test_the_detail_is_mandatory_and_inherited_from_no_one(self, session):
        user = _user(session)

        with pytest.raises(IntegrityError), session.begin_nested():
            session.add(
                TransactionEntry(
                    user_id=user.id,
                    kind=TransactionKind.DEPOSIT,
                    amount_micros=10_000_000,
                )
            )
            session.flush()

    def test_the_ledger_has_no_text_column(self):
        for column in TransactionEntry.__table__.columns:
            assert not isinstance(column.type, Text), column.name
            if isinstance(column.type, String):
                assert (column.type.length or 999) <= 16, column.name

    def test_the_ledger_has_an_index_by_user(self, session):
        indexes = inspect(session.connection()).get_indexes("movimiento")

        assert any(i["column_names"] == ["usuario_id"] for i in indexes), indexes


TOKEN_COLUMNS = ("tokens_entrada", "tokens_salida", "tokens_por_etapa")

TOKENS_MIGRATION_PATH = (
    Path(__file__).resolve().parent.parent
    / "migrations"
    / "versions"
    / "4c680a3ac422_tokens_per_query.py"
)


def _tokens_migration():
    module_spec = importlib.util.spec_from_file_location(
        "migracion_4c680a3ac422", TOKENS_MIGRATION_PATH
    )
    assert module_spec is not None and module_spec.loader is not None, (
        f"no se pudo cargar {TOKENS_MIGRATION_PATH}"
    )
    module = importlib.util.module_from_spec(module_spec)
    module_spec.loader.exec_module(module)
    return module


def _telemetry_columns(session) -> dict[str, dict]:
    return {c["name"]: c for c in inspect(session.connection()).get_columns("registro_consulta")}


class TestTokensPerQuery:
    def test_the_three_columns_exist_and_do_not_admit_null(self, session):
        columns = _telemetry_columns(session)

        for name in TOKEN_COLUMNS:
            assert name in columns, f"falta {name}"
            assert columns[name]["nullable"] is False, name

    def test_the_three_columns_have_no_residual_default(self, session):
        columns = _telemetry_columns(session)

        for name in TOKEN_COLUMNS:
            assert columns[name]["default"] is None, name

    def test_the_migration_removes_the_default_it_crossed_with(self, session):
        from alembic.migration import MigrationContext
        from alembic.operations import Operations

        for name in TOKEN_COLUMNS:
            session.execute(sql_text(f"ALTER TABLE registro_consulta DROP COLUMN {name}"))
        session.flush()
        assert not (set(TOKEN_COLUMNS) & set(_telemetry_columns(session)))

        context_text = MigrationContext.configure(connection=session.connection())
        with Operations.context(context_text):
            _tokens_migration().upgrade()

        columns = _telemetry_columns(session)
        for name in TOKEN_COLUMNS:
            assert name in columns, f"la revisión no creó {name}"
            assert columns[name]["nullable"] is False, name
            assert columns[name]["default"] is None, name


class TestTextCensus:
    def test_every_text_column_is_censused(self):
        from sqlalchemy import Text as TextKind

        from leyes_pe.db.base import Base
        from leyes_pe.db.models import TEXT_SURFACES

        real = {
            (table.name, column.name)
            for table in Base.metadata.tables.values()
            for column in table.columns
            if isinstance(column.type, TextKind)
        }
        assert real == set(TEXT_SURFACES), (
            "Hay columnas de texto fuera del censo (o censadas de más). "
            "Añadirla al censo es DECIDIR si las operaciones de corpus la "
            "incluyen — no la añadas sin escribir esa decisión al lado."
        )

    def test_the_census_repeats_no_column(self):
        from leyes_pe.db.models import TEXT_SURFACES

        assert len(TEXT_SURFACES) == len(set(TEXT_SURFACES))
