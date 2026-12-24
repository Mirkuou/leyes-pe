from sqlalchemy import event
from sqlalchemy import text as sql_text
from sqlalchemy.orm import sessionmaker

from leyes_pe.db.models import Article, ArticleStatus, Law
from leyes_pe.indexing.full_text import (
    STEMMER_SETTINGS,
    refresh_index,
    search_text,
    sql_document,
    sql_vector_expression,
)
from leyes_pe.retrieval.embeddings import Variant, text_to_embed


def _seed(session):
    law = Law(kind="LEY", number="26887", summary="Ley General de Sociedades")
    law.articles.extend(
        [
            Article(
                number="1",
                text="La sociedad se constituye para el ejercicio en comun de actividades economicas.",
            ),
            Article(
                number="1969",
                text="Aquel que por dolo o culpa causa un dano a otro esta obligado a indemnizarlo.",
            ),
            Article(
                number="50",
                text="Norma derogada sobre indemnizacion.",
                status=ArticleStatus.REPEALED,
            ),
        ]
    )
    session.add(law)
    session.flush()
    refresh_index(session)
    session.flush()
    return law


def test_search_finds_by_term(session):
    _seed(session)

    results = search_text(session, "indemnizar", limit=10)

    assert any(a.number == "1969" for a, _ in results)


def test_search_excludes_repealed_by_default(session):
    _seed(session)

    results = search_text(session, "indemnizacion", limit=10)

    assert all(a.status != ArticleStatus.REPEALED for a, _ in results)


def test_search_can_include_repealed_explicitly(session):
    _seed(session)

    results = search_text(session, "indemnizacion", limit=10, include_repealed=True)

    assert any(a.status == ArticleStatus.REPEALED for a, _ in results)


def test_spanish_stemming_works(session):
    _seed(session)

    results = search_text(session, "actividad", limit=10)

    assert any(a.number == "1" for a, _ in results)


def test_results_ordered_by_relevance(session):
    _seed(session)

    results = search_text(session, "sociedad", limit=10)

    scores = [p for _, p in results]
    assert scores == sorted(scores, reverse=True)


def _seed_with_accents(session):
    law = Law(kind="LEY", number="1", summary="Prueba de tildes")
    law.articles.append(
        Article(
            number="1",
            text="Quien causa un daño a otro debe la indemnización correspondiente.",
        )
    )
    session.add(law)
    session.flush()
    refresh_index(session)
    session.flush()
    return law


def _seed_without_accents(session):
    law = Law(kind="LEY", number="2", summary="Prueba de tildes inversa")
    law.articles.append(
        Article(
            number="1",
            text="Quien causa un dano a otro debe la indemnizacion correspondiente.",
        )
    )
    session.add(law)
    session.flush()
    refresh_index(session)
    session.flush()
    return law


def test_search_without_accent_finds_dano_with_accent(session):
    _seed_with_accents(session)

    results = search_text(session, "dano", limit=10)

    assert any(a.number == "1" for a, _ in results)


def test_search_without_accent_finds_indemnizacion_with_accent(session):
    _seed_with_accents(session)

    results = search_text(session, "indemnizacion", limit=10)

    assert any(a.number == "1" for a, _ in results)


def test_search_with_accent_finds_dano_without_accent(session):
    _seed_without_accents(session)

    results = search_text(session, "daño", limit=10)

    assert any(a.number == "1" for a, _ in results)


def test_search_with_accent_finds_indemnizacion_without_accent(session):
    _seed_without_accents(session)

    results = search_text(session, "indemnización", limit=10)

    assert any(a.number == "1" for a, _ in results)


def _seed_nominalization(session):
    law = Law(kind="LEY", number="3", summary="Prueba de nominalizacion")
    law.articles.extend(
        [
            Article(
                number="1",
                text="Se deroga la obligación establecida en el reglamento anterior.",
            ),
            Article(
                number="2",
                text="La derogación surte efecto al día siguiente de su publicación.",
            ),
        ]
    )
    session.add(law)
    session.flush()
    refresh_index(session)
    session.flush()
    return law


def test_nominalization_finds_the_verb(session):
    _seed_nominalization(session)

    results = search_text(session, "derogación", limit=10)

    assert any(a.number == "1" for a, _ in results)


def test_verb_finds_the_nominalization(session):
    _seed_nominalization(session)

    results = search_text(session, "derogar", limit=10)

    assert any(a.number == "2" for a, _ in results)


def test_obligacion_finds_obligar(session):
    _seed_nominalization(session)

    results = search_text(session, "obligar", limit=10)

    assert any(a.number == "1" for a, _ in results)


def test_nominalization_without_accent_still_finds_the_nominalization(session):
    _seed_nominalization(session)

    results = search_text(session, "derogacion", limit=10)

    assert any(a.number == "2" for a, _ in results)


def test_known_limit_nominalization_without_accent_against_the_verb(session):
    _seed_nominalization(session)

    results = search_text(session, "derogacion", limit=10)

    assert not any(a.number == "1" for a, _ in results)


def _seed_numbers(session):
    law = Law(kind="LEY", number="26887", summary="Prueba de busqueda por numero")
    law.articles.extend(
        [
            Article(
                number="5",
                text="Los organos de la sociedad son la junta general, el directorio y la gerencia.",
            ),
            Article(
                number="1969",
                text="Aquel que por dolo o culpa causa un dano a otro esta obligado a indemnizarlo.",
            ),
            Article(
                number="3-A",
                text="Disposicion incorporada sobre el registro de sociedades.",
            ),
            Article(
                number="77",
                text="Articulo derogado sobre plazos de prescripcion.",
                status=ArticleStatus.REPEALED,
            ),
        ]
    )
    session.add(law)
    session.flush()
    refresh_index(session)
    session.flush()
    return law


def test_search_by_explicit_number_finds_article_first(session):
    _seed_numbers(session)

    for query in ["articulo 1969", "artículo 1969", "art. 1969", "art 1969"]:
        results = search_text(session, query, limit=10)
        assert results, f"sin resultados para {query!r}"
        assert results[0][0].number == "1969", f"{query!r} no encabezo con el 1969"


def test_search_by_number_only_finds_article_first(session):
    _seed_numbers(session)

    results = search_text(session, "1969", limit=10)

    assert results
    assert results[0][0].number == "1969"


def test_search_by_number_with_letter_suffix(session):
    _seed_numbers(session)

    results = search_text(session, "3-A", limit=10)

    assert results
    assert results[0][0].number == "3-A"


def test_free_text_with_number_does_not_trigger_an_exact_match(session):
    _seed_numbers(session)

    results = search_text(session, "plazo de 5 dias habiles", limit=10)

    assert not any(a.number == "5" for a, _ in results)


def test_search_by_number_respects_the_repealed_filter(session):
    _seed_numbers(session)

    results = search_text(session, "articulo 77", limit=10)
    assert not any(a.number == "77" for a, _ in results)

    results_with_repealed = search_text(session, "articulo 77", limit=10, include_repealed=True)
    assert any(a.number == "77" for a, _ in results_with_repealed)


def test_refresh_index_persists_after_commit(engine):
    Session = sessionmaker(bind=engine)
    committed_session = Session()
    try:
        refresh_index(committed_session)
        committed_session.commit()

        with engine.connect() as verification:
            names = (
                verification.execute(
                    sql_text("SELECT indexname FROM pg_indexes WHERE tablename = 'articulo'")
                )
                .scalars()
                .all()
            )
        assert "ix_articulo_texto_gin" in names

        refresh_index(committed_session)
        committed_session.commit()
    finally:
        committed_session.close()
        with engine.begin() as cleanup:
            cleanup.execute(sql_text("DROP INDEX IF EXISTS ix_articulo_texto_gin"))


_FILLER = (
    "Disposicion de contenido neutro para la prueba de homonimos.",
    "Regla auxiliar sin vocabulario compartido con las consultas.",
    "Precepto de relleno cuyo cuerpo no aporta senal lexica alguna.",
)


def _seed_homonyms(session):
    catalog = [
        ("CONSTITUCION POLITICA DEL PERU", "1979", ["5", "106", "200"]),
        ("LEY", "27287", ["5", "38", "106", "200", "268"]),
        ("DECRETO SUPREMO", "006-2026-JUS", ["5", "106", "200", "268"]),
        ("DECRETO LEGISLATIVO", "957", ["5", "268"]),
        ("DECRETO LEGISLATIVO", "635", ["5", "106", "188"]),
        ("DECRETO SUPREMO", "003-97-TR", ["5", "38"]),
        ("DECRETO LEGISLATIVO", "295", ["5", "VII", "1969"]),
        ("CONSTITUCION POLITICA DEL PERU", "1993", ["5", "106", "200"]),
    ]
    for index, (kind, number, articles) in enumerate(catalog):
        law = Law(kind=kind, number=number, summary="ACTUALIZADA")
        law.articles.extend(
            Article(number=n, text=_FILLER[(index + position) % len(_FILLER)])
            for position, n in enumerate(articles)
        )
        session.add(law)
    companies = Law(kind="LEY", number="26887", summary="Ley General de Sociedades")
    companies.articles.extend(
        [
            Article(number="5", text="La sociedad se constituye por escritura publica."),
            Article(number="77", text="El plazo de 5 dias habiles corre desde la notificacion."),
        ]
    )
    session.add(companies)
    session.flush()
    refresh_index(session)
    session.flush()


def _identities(results):
    return [(a.law.kind, a.law.number, a.number) for a, _ in results]


def test_citation_by_colloquial_name_puts_the_cited_law_first(session):
    _seed_homonyms(session)

    results = search_text(session, "articulo 200 de la Constitucion", limit=10)

    assert results
    assert _identities(results)[0] == ("CONSTITUCION POLITICA DEL PERU", "1993", "200")


def test_citation_to_the_criminal_code_puts_the_criminal_code_first(session):
    _seed_homonyms(session)

    results = search_text(session, "art. 106 del Codigo Penal", limit=10)

    assert results
    assert _identities(results)[0] == ("DECRETO LEGISLATIVO", "635", "106")


def test_citation_to_the_criminal_procedure_code_is_not_confused_with_the_criminal(session):
    _seed_homonyms(session)

    results = search_text(session, "articulo 268 del Codigo Procesal Penal", limit=10)

    assert results
    assert _identities(results)[0] == ("DECRETO LEGISLATIVO", "957", "268")


def test_citation_by_kind_and_number_puts_the_cited_law_first(session):
    _seed_homonyms(session)

    for query in ["articulo 38 del D.S. 003-97-TR", "articulo 38 del Decreto Supremo 003-97-TR"]:
        results = search_text(session, query, limit=10)
        assert results, f"sin resultados para {query!r}"
        assert _identities(results)[0] == ("DECRETO SUPREMO", "003-97-TR", "38"), query


def test_citation_to_the_civil_code_keeps_working(session):
    _seed_homonyms(session)

    results = search_text(session, "articulo 1969 del Codigo Civil", limit=10)

    assert results
    assert _identities(results)[0] == ("DECRETO LEGISLATIVO", "295", "1969")


def test_roman_numeral_of_the_preliminary_title_keeps_working(session):
    _seed_homonyms(session)

    results = search_text(session, "articulo VII del Titulo Preliminar del Codigo Civil", 10)

    assert results
    assert _identities(results)[0] == ("DECRETO LEGISLATIVO", "295", "VII")


def test_a_cited_law_without_that_article_does_not_hide_the_homonyms(session):
    _seed_homonyms(session)

    results = search_text(session, "articulo 1969 del Codigo Penal", limit=10)

    assert ("DECRETO LEGISLATIVO", "295", "1969") in _identities(results)


def test_without_law_the_order_is_stable_against_the_limit(session):
    _seed_homonyms(session)

    long = _identities(search_text(session, "articulo 5", limit=10))
    short = _identities(search_text(session, "articulo 5", limit=3))

    assert len(short) == 3
    assert short == long[:3]
    assert long == _identities(search_text(session, "articulo 5", limit=10))


def test_without_law_the_legal_rank_breaks_the_tie_first(session):
    _seed_homonyms(session)

    results = search_text(session, "articulo 5", limit=10)

    assert _identities(results)[0] == ("CONSTITUCION POLITICA DEL PERU", "1979", "5")


def test_without_law_the_lexical_relevance_rules_over_the_rank(session):
    _seed_homonyms(session)

    results = search_text(session, "articulo 5 sociedad", limit=10)

    assert _identities(results)[0] == ("LEY", "26887", "5")


def test_free_text_with_number_does_not_trigger_the_exact_path_with_homonyms(session):
    _seed_homonyms(session)

    results = search_text(session, "plazo de 5 dias habiles", limit=10)

    assert results
    assert not any(number == "5" for _, _, number in _identities(results))


def test_pdf_ligature_is_indexed_as_a_whole_word(session):
    from leyes_pe.ingestion.article_body import parse_article_body

    raw = (
        "Articulo 1.- La \ufb01 rma digital tiene la misma validez "
        "y eficacia juridica que la \ufb01 rma manuscrita.\n"
        "Articulo 2.- El certi\ufb01 cado digital es emitido por una "
        "entidad de Certi\ufb01 cacion acreditada.\n"
    )
    law = Law(kind="LEY", number="27269", summary="Ley de Firma Digital")
    law.articles.extend(Article(number=a.number, text=a.text) for a in parse_article_body(raw))
    session.add(law)
    session.flush()
    refresh_index(session)
    session.flush()

    assert any(a.number == "1" for a, _ in search_text(session, "firma digital", limit=10))
    assert any(a.number == "2" for a, _ in search_text(session, "certificado", limit=10))
    assert any(a.number == "2" for a, _ in search_text(session, "certificacion", limit=10))


def _seed_950(session, caption="Prescripción adquisitiva", hierarchy=...):
    code = Law(kind="DECRETO LEGISLATIVO", number="295", summary="ACTUALIZADA")
    code.articles.extend(
        [
            Article(
                number="950",
                text="La propiedad inmueble se adquiere por posesión continua durante diez años.",
                caption=caption,
                hierarchy={
                    "libro": "LIBRO V",
                    "libro_nombre": "Derechos Reales",
                    "subcapitulo": "SUBCAPÍTULO V",
                    "subcapitulo_nombre": "Prescripción Adquisitiva",
                }
                if hierarchy is ...
                else hierarchy,
            ),
            Article(
                number="1969",
                text="Aquel que por dolo o culpa causa un daño a otro está obligado a indemnizarlo.",
            ),
        ]
    )
    session.add(code)
    session.flush()
    refresh_index(session)
    session.flush()
    return code


def test_the_index_finds_950_by_the_name_of_its_subchapter(session):
    _seed_950(session)

    results = search_text(session, "prescripcion adquisitiva", limit=10)

    assert [a.number for a, _ in results] == ["950"]
    assert "prescripción" not in results[0][0].text.lower()


def test_the_index_finds_by_caption_when_there_is_no_section_name(session):
    _seed_950(session, caption="Impedimentos absolutos", hierarchy=None)

    results = search_text(session, "impedimentos absolutos", limit=10)

    assert [a.number for a, _ in results] == ["950"]


def test_an_article_without_hierarchy_or_caption_is_still_in_the_index(session):
    _seed_950(session)

    results = search_text(session, "indemnizarlo", limit=10)

    assert [a.number for a, _ in results] == ["1969"]


def test_the_article_text_does_not_change_by_indexing_it(session):
    code = _seed_950(session)
    original = "La propiedad inmueble se adquiere por posesión continua durante diez años."

    search_text(session, "prescripcion adquisitiva", limit=10)
    session.expire_all()

    saved = session.query(Article).filter_by(law_id=code.id, number="950").one()
    assert saved.text == original
    assert saved.caption == "Prescripción adquisitiva"


def test_the_index_and_what_is_embedded_carry_the_same_vocabulary(session):
    code = _seed_950(session)

    for number in ("950", "1969"):
        article = session.query(Article).filter_by(law_id=code.id, number=number).one()
        embedded = text_to_embed(article, Variant.ONLY)
        equal = session.execute(
            sql_text(
                f"SELECT to_tsvector('{STEMMER_SETTINGS}', {sql_document()}) "
                f"     = to_tsvector('{STEMMER_SETTINGS}', :embebido) "
                "FROM articulo WHERE articulo.id = :id"
            ),
            {"embebido": embedded, "id": article.id},
        ).scalar()
        assert equal, f"el art. {number} se indexa distinto de como se embebe:\n{embedded}"


def _search_text_plan(session, query: str) -> str:
    session.execute(sql_text("SET LOCAL enable_seqscan = off"))
    session.execute(sql_text("SET LOCAL enable_indexscan = off"))
    session.execute(sql_text("SET LOCAL enable_indexonlyscan = off"))

    captured: list[tuple[str, object]] = []
    engine = session.get_bind()

    @event.listens_for(engine, "before_cursor_execute")
    def _capture(conn, cursor, statement, parameters, context, executemany):
        captured.append((statement, parameters))

    try:
        search_text(session, query, limit=10)
    finally:
        event.remove(engine, "before_cursor_execute", _capture)

    assert len(captured) == 1, f"se esperaba una sentencia y salieron {len(captured)}"
    ruling, parameter_values = captured[0]
    rows = session.connection().exec_driver_sql("EXPLAIN " + ruling, parameter_values).fetchall()
    return "\n".join(row[0] for row in rows)


def test_the_query_uses_the_gin_index_and_not_a_similar_expression(session):
    _seed_950(session)

    plan = _search_text_plan(session, "prescripcion adquisitiva")

    assert "Bitmap Index Scan on ix_articulo_texto_gin" in plan, plan


def _index_oid(session) -> int | None:
    return session.scalar(sql_text("SELECT to_regclass('ix_articulo_texto_gin')::oid"))


def _index_seal(session) -> str | None:
    return session.scalar(
        sql_text("SELECT obj_description(to_regclass('ix_articulo_texto_gin'), 'pg_class')")
    )


EXPRESSION_OF_ANOTHER_VERSION = (
    "to_tsvector('spanish', texto) || to_tsvector('espanol_sin_tildes', texto)"
)


def _create_index_sealed_with(session, expression: str) -> int:
    session.execute(sql_text("DROP INDEX IF EXISTS ix_articulo_texto_gin"))
    session.execute(
        sql_text(f"CREATE INDEX ix_articulo_texto_gin ON articulo USING GIN (({expression}))")
    )
    seal_literal = "'" + expression.replace("'", "''") + "'"
    session.execute(sql_text(f"COMMENT ON INDEX ix_articulo_texto_gin IS {seal_literal}"))

    oid = _index_oid(session)
    assert oid is not None
    assert _index_seal(session) == expression
    return oid


def test_refresh_index_seals_the_expression_it_created_it_with(session):
    session.execute(sql_text("DROP INDEX IF EXISTS ix_articulo_texto_gin"))

    refresh_index(session)

    assert _index_seal(session) == sql_vector_expression()


def test_refresh_index_rebuilds_one_that_indexes_something_else(session):
    session.execute(sql_text("DROP INDEX IF EXISTS ix_articulo_texto_gin"))
    session.execute(
        sql_text(
            "CREATE INDEX ix_articulo_texto_gin ON articulo USING GIN "
            f"((to_tsvector('{STEMMER_SETTINGS}', texto)))"
        )
    )
    old = _index_oid(session)
    assert old is not None and _index_seal(session) is None

    refresh_index(session)

    assert _index_oid(session) != old
    assert _index_seal(session) == sql_vector_expression()


def test_refresh_index_rebuilds_one_sealed_with_another_version_expression(session):
    assert EXPRESSION_OF_ANOTHER_VERSION != sql_vector_expression()
    old = _create_index_sealed_with(session, EXPRESSION_OF_ANOTHER_VERSION)

    refresh_index(session)

    assert _index_oid(session) != old
    assert _index_seal(session) == sql_vector_expression()


def test_refresh_index_respects_the_seal_that_already_has_the_current_expression(session):
    from_today = _create_index_sealed_with(session, sql_vector_expression())

    refresh_index(session)

    assert _index_oid(session) == from_today


def test_refresh_index_does_not_touch_an_up_to_date_one(session):
    session.execute(sql_text("DROP INDEX IF EXISTS ix_articulo_texto_gin"))
    refresh_index(session)
    first = _index_oid(session)

    refresh_index(session)

    assert _index_oid(session) == first
