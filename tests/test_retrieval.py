from __future__ import annotations

import hashlib

import pytest
from typer.testing import CliRunner

from leyes_pe.cli import app
from leyes_pe.db.models import (
    VECTOR_DIMENSIONS,
    Article,
    ArticleEmbedding,
    ArticleStatus,
    Law,
)
from leyes_pe.indexing.full_text import (
    EXACT_MATCH_SCORE,
    cited_article,
    search_text,
)
from leyes_pe.retrieval.embeddings import (
    Embedder,
    Variant,
    census_pending,
    embed_corpus,
    embedded_fingerprint,
    key_variant,
    law_name,
    model_key,
    pending_articles,
    search_vector,
    text_to_embed,
)
from leyes_pe.retrieval.hybrid import K_RRF, merge_rrf, search_hybrid


class FakeEmbedder:
    def __init__(self, name: str = "falso", dimensions: int = VECTOR_DIMENSIONS) -> None:
        self._name = name
        self._dimensions = dimensions
        self.seen_texts: list[str] = []
        self.blows_up_with: str | None = None

    @property
    def name(self) -> str:
        return self._name

    @property
    def dimensions(self) -> int:
        return self._dimensions

    def embed(self, texts: list[str]) -> list[list[float]]:
        self.seen_texts.extend(texts)
        vectors = []
        for text in texts:
            if self.blows_up_with is not None and self.blows_up_with in text:
                raise ValueError(f"texto envenenado: {self.blows_up_with}")
            seed_value = (len(text) % 97) / 97
            vectors.append([seed_value] * self._dimensions)
        return vectors


class DirectedEmbedder:
    def __init__(self, angles: dict[str, float], dimensions: int = VECTOR_DIMENSIONS) -> None:
        self.angles = angles
        self._dimensions = dimensions

    @property
    def name(self) -> str:
        return "dirigido"

    @property
    def dimensions(self) -> int:
        return self._dimensions

    def embed(self, texts: list[str]) -> list[list[float]]:
        import math

        vectors = []
        for text in texts:
            angle = next(
                (a for mark, a in self.angles.items() if mark in text),
                math.pi,
            )
            vector = [0.0] * self._dimensions
            vector[0] = math.cos(angle)
            vector[1] = math.sin(angle)
            vectors.append(vector)
        return vectors


@pytest.fixture
def embedder():
    return FakeEmbedder()


def _law_with_articles(session, how_many: int, kind="LEY", number="29783", summary="X") -> Law:
    law = Law(kind=kind, number=number, summary=summary)
    for i in range(1, how_many + 1):
        law.articles.append(Article(number=str(i), text=f"Texto del articulo {i}."))
    session.add(law)
    session.flush()
    return law


def _article(session, law: Law, number: str) -> Article:
    return session.query(Article).filter_by(law_id=law.id, number=number).one()


def test_the_fake_embedder_fulfils_the_protocol(embedder):
    assert isinstance(embedder, Embedder)


def test_the_text_only_variant_embeds_the_bare_text(session):
    law = _law_with_articles(session, 1)
    article = law.articles[0]

    assert text_to_embed(article, Variant.ONLY) == "Texto del articulo 1."


def test_the_variant_with_heading_says_which_law_it_is_from(session):
    law = _law_with_articles(session, 1, kind="LEY", number="26887")
    article = law.articles[0]

    text = text_to_embed(article, Variant.WITH_HEADING_LINE)

    assert text.startswith("Ley General de Sociedades, artículo 1.")
    assert "Texto del articulo 1." in text


def test_the_law_name_prefers_the_verified_alias(session):
    law = Law(kind="DECRETO LEGISLATIVO", number="295", summary="DECRETO SUPREMO")
    session.add(law)
    session.flush()

    assert law_name(law) == "Código Civil"


def test_the_law_name_uses_the_summary_when_it_helps(session):
    law = Law(kind="LEY", number="99999", summary="Ley que regula el teletrabajo en el Peru")
    session.add(law)
    session.flush()

    assert law_name(law) == "Ley que regula el teletrabajo en el Peru"


@pytest.mark.parametrize(
    "summary", ["DECRETO SUPREMO", "ACTUALIZADA 12/03/2024", "LEY GENERAL DE", ""]
)
def test_a_useless_summary_falls_back_to_the_formal_identity(session, summary):
    law = Law(kind="LEY", number="99999", summary=summary)
    session.add(law)
    session.flush()

    assert law_name(law) == "LEY 99999"


def _article_950(session, hierarchy=..., caption="Prescripción adquisitiva") -> Article:
    law = Law(kind="DECRETO LEGISLATIVO", number="295", summary="DECRETO SUPREMO")
    law.articles.append(
        Article(
            number="950",
            text="La propiedad inmueble se adquiere por prescripción.",
            caption=caption,
            hierarchy={
                "libro": "LIBRO V",
                "libro_nombre": "Derechos Reales",
                "subcapitulo": "SUBCAPÍTULO V",
                "subcapitulo_nombre": "Prescripción Adquisitiva",
            }
            if hierarchy is ...
            else hierarchy,
        )
    )
    session.add(law)
    session.flush()
    return _article(session, law, "950")


def test_what_is_embedded_has_the_figure_in_front_and_the_text_intact(session):
    art = _article_950(session)

    embedded = text_to_embed(art, Variant.ONLY)

    assert "Prescripción Adquisitiva" in embedded
    assert "Prescripción adquisitiva" in embedded
    assert embedded.endswith(art.text)
    assert art.text == "La propiedad inmueble se adquiere por prescripción."
    assert embedded == (
        "Derechos Reales · Prescripción Adquisitiva\n"
        "Prescripción adquisitiva\n"
        "La propiedad inmueble se adquiere por prescripción."
    )


def test_the_caption_of_241_reaches_the_model_and_was_not_in_the_corpus(session):
    law = Law(kind="DECRETO LEGISLATIVO", number="295", summary="DECRETO SUPREMO")
    law.articles.append(
        Article(
            number="241",
            text="No pueden contraer matrimonio los adolescentes.",
            caption="Impedimentos Absolutos",
            hierarchy={"libro": "LIBRO III", "libro_nombre": "Derecho de Familia"},
        )
    )
    session.add(law)
    session.flush()

    embedded = text_to_embed(_article(session, law, "241"), Variant.ONLY)

    assert embedded == (
        "Derecho de Familia\n"
        "Impedimentos Absolutos\n"
        "No pueden contraer matrimonio los adolescentes."
    )


def test_the_chain_goes_down_by_levels_and_not_by_key_order(session):
    reversed_order = {
        "subcapitulo_nombre": "Prescripción Adquisitiva",
        "capitulo_nombre": "Adquisición de la propiedad",
        "libro_nombre": "Derechos Reales",
    }
    art = _article_950(session, hierarchy=reversed_order, caption=None)

    embedded = text_to_embed(art, Variant.ONLY)

    assert embedded.startswith(
        "Derechos Reales · Adquisición de la propiedad · Prescripción Adquisitiva\n"
    )


def test_an_article_does_not_inherit_the_subchapter_name_of_an_earlier_sibling(session, embedder):
    book = {"libro": "LIBRO V", "libro_nombre": "Derechos Reales"}
    law = Law(kind="DECRETO LEGISLATIVO", number="295", summary="DECRETO SUPREMO")
    law.articles.extend(
        [
            Article(
                number="946",
                text="El propietario de animal hembra adquiere la cría.",
                order=0,
                hierarchy=book | {"subcapitulo": "SUB III", "subcapitulo_nombre": "Accesión"},
            ),
            Article(
                number="947",
                text="La transferencia de propiedad de una cosa mueble se efectúa con la tradición.",
                order=1,
                hierarchy=book
                | {"subcapitulo": "SUB IV", "subcapitulo_nombre": "Trasmisión de la Propiedad"},
            ),
            Article(
                number="950",
                text="La propiedad inmueble se adquiere por prescripción.",
                order=2,
                hierarchy=book
                | {"subcapitulo": "SUB V", "subcapitulo_nombre": "Prescripción Adquisitiva"},
            ),
            Article(
                number="968",
                text="La propiedad se extingue por destrucción del bien.",
                order=3,
                hierarchy=book | {"titulo": "TÍTULO IV"},
            ),
        ]
    )
    session.add(law)
    session.commit()

    embed_corpus(session, embedder, Variant.ONLY, run_batch=4)

    seen = {t.rsplit("\n", 1)[1]: t for t in embedder.seen_texts}
    from_950 = seen["La propiedad inmueble se adquiere por prescripción."]
    from_968 = seen["La propiedad se extingue por destrucción del bien."]

    assert from_950.startswith("Derechos Reales · Prescripción Adquisitiva\n")
    assert "Accesión" not in from_950
    assert "Trasmisión" not in from_950
    assert from_968.startswith("Derechos Reales\n")
    assert "Prescripción Adquisitiva" not in from_968


def test_a_level_with_ordinal_and_without_name_adds_nothing(session):
    art = _article_950(
        session,
        hierarchy={"libro": "LIBRO V", "subcapitulo": "SUBCAPÍTULO V"},
        caption=None,
    )

    embedded = text_to_embed(art, Variant.ONLY)

    assert embedded == "La propiedad inmueble se adquiere por prescripción."


def test_an_article_without_hierarchy_or_caption_embeds_exactly_its_text(session):
    art = _article_950(session, hierarchy=None, caption=None)

    assert text_to_embed(art, Variant.ONLY) == art.text
    assert (
        embedded_fingerprint(art, Variant.ONLY)
        == hashlib.sha256(art.text.encode("utf-8")).hexdigest()
    )


def test_the_caption_without_section_names_drags_no_separator(session):
    art = _article_950(session, hierarchy={}, caption="Prescripción adquisitiva")

    embedded = text_to_embed(art, Variant.ONLY)

    assert embedded == (
        "Prescripción adquisitiva\nLa propiedad inmueble se adquiere por prescripción."
    )


def test_the_variant_with_heading_carries_the_law_and_also_the_figure(session):
    art = _article_950(session)

    embedded = text_to_embed(art, Variant.WITH_HEADING_LINE)

    assert embedded == (
        "Código Civil, artículo 950.\n"
        "Derechos Reales · Prescripción Adquisitiva\n"
        "Prescripción adquisitiva\n"
        "La propiedad inmueble se adquiere por prescripción."
    )


def test_gaining_a_caption_expires_the_vector_even_if_the_text_does_not_move(session):
    art = _article_950(session, hierarchy={}, caption=None)
    original_text = art.text
    before = embedded_fingerprint(art, Variant.ONLY)

    art.caption = "Prescripción adquisitiva"
    session.flush()

    assert art.text == original_text
    assert embedded_fingerprint(art, Variant.ONLY) != before


def test_the_model_key_tells_the_two_variants_apart(embedder):
    a = model_key(embedder, Variant.ONLY)
    b = model_key(embedder, Variant.WITH_HEADING_LINE)

    assert a != b
    assert len(a) <= 64 and len(b) <= 64


def test_embedding_persists_one_vector_per_article(session, embedder):
    _law_with_articles(session, 5)
    session.commit()

    coverage = embed_corpus(session, embedder, Variant.ONLY, run_batch=2)

    assert coverage.total_articles == 5
    assert coverage.embedded_now == 5
    assert coverage.with_vector == 5
    assert session.query(ArticleEmbedding).count() == 5


def test_embedding_is_resumable(session, embedder):
    _law_with_articles(session, 10)
    session.commit()

    first_row = embed_corpus(session, embedder, Variant.ONLY, run_batch=2, limit=4)
    assert first_row.embedded_now == 4
    assert first_row.with_vector == 4
    assert first_row.total_articles == 10

    second_row = embed_corpus(session, embedder, Variant.ONLY, run_batch=2)

    assert second_row.up_to_date == 4
    assert second_row.embedded_now == 6
    assert second_row.with_vector == 10
    assert session.query(ArticleEmbedding).count() == 10


def test_an_already_embedded_article_is_not_recomputed(session, embedder):
    law = _law_with_articles(session, 3)
    session.commit()

    embed_corpus(session, embedder, Variant.ONLY, run_batch=3)
    seen_first = list(embedder.seen_texts)
    assert len(seen_first) == 3

    embedder.seen_texts.clear()
    second_row = embed_corpus(session, embedder, Variant.ONLY, run_batch=3)

    assert embedder.seen_texts == [], "se le volvieron a pasar textos ya embebidos"
    assert second_row.embedded_now == 0
    assert second_row.up_to_date == 3
    assert session.query(ArticleEmbedding).count() == 3
    assert len(law.articles) == 3


def test_the_pending_are_those_without_a_vector_of_that_model(session, embedder):
    _law_with_articles(session, 4)
    session.commit()
    embed_corpus(session, embedder, Variant.ONLY, run_batch=4)

    ctx_key = model_key(embedder, Variant.WITH_HEADING_LINE)
    assert len(pending_articles(session, ctx_key, Variant.WITH_HEADING_LINE)) == 4

    lone_key = model_key(embedder, Variant.ONLY)
    assert len(pending_articles(session, lone_key, Variant.ONLY)) == 0


def test_the_variant_is_recovered_from_the_model_key(embedder):
    for variant in Variant:
        assert key_variant(model_key(embedder, variant)) is variant

    assert key_variant("bge-m3@5617a9f6") is None
    assert key_variant("bge-m3@5617a9f6/inventada") is None


def test_the_fingerprint_ties_the_vector_to_the_text_that_produced_it(session, embedder):
    _law_with_articles(session, 2)
    session.commit()

    embed_corpus(session, embedder, Variant.ONLY, run_batch=2)

    model = model_key(embedder, Variant.ONLY)
    for row in session.query(ArticleEmbedding).all():
        article = session.get(Article, row.article_id)
        assert row.model == model
        assert row.text_fingerprint == embedded_fingerprint(article, Variant.ONLY)


def test_the_fingerprint_tells_the_two_variants_apart(session, embedder):
    law = _law_with_articles(session, 1)
    article = _article(session, law, "1")

    assert embedded_fingerprint(article, Variant.ONLY) != embedded_fingerprint(
        article, Variant.WITH_HEADING_LINE
    )


def test_a_reconsolidated_article_is_pending_again(session, embedder):
    law = _law_with_articles(session, 3)
    session.commit()
    embed_corpus(session, embedder, Variant.ONLY, run_batch=3)
    model = model_key(embedder, Variant.ONLY)
    assert pending_articles(session, model, Variant.ONLY) == []

    reconsolidated = _article(session, law, "2")
    reconsolidated.text = "Redaccion nueva tras la modificatoria, con el mismo id."
    session.commit()

    census = census_pending(session, model, Variant.ONLY)

    assert [a.id for a in census.obsolete] == [reconsolidated.id]
    assert census.without_vector == ()
    assert census.up_to_date == 2


def test_embedding_recomputes_the_vector_of_the_reconsolidated_article(session, embedder):
    law = _law_with_articles(session, 3)
    session.commit()
    embed_corpus(session, embedder, Variant.ONLY, run_batch=3)
    model = model_key(embedder, Variant.ONLY)
    reconsolidated = _article(session, law, "2")
    row = session.query(ArticleEmbedding).filter_by(article_id=reconsolidated.id, model=model).one()
    old_vector = list(row.vector)

    reconsolidated.text = "Redaccion nueva tras la modificatoria" + "." * 40
    session.commit()
    embedder.seen_texts.clear()

    coverage = embed_corpus(session, embedder, Variant.ONLY, run_batch=3)

    assert embedder.seen_texts == [reconsolidated.text], "solo el que cambió va al modelo"
    assert coverage.recomputed == 1
    assert coverage.embedded_now == 0
    assert coverage.up_to_date == 2
    assert coverage.with_vector == 3
    assert session.query(ArticleEmbedding).count() == 3
    session.expire_all()
    row = session.query(ArticleEmbedding).filter_by(article_id=reconsolidated.id, model=model).one()
    assert list(row.vector) != old_vector
    assert row.text_fingerprint == embedded_fingerprint(reconsolidated, Variant.ONLY)


def test_the_report_separates_the_recomputed_from_the_new(session, embedder):
    law = _law_with_articles(session, 3)
    session.commit()
    embed_corpus(session, embedder, Variant.ONLY, run_batch=3)
    _article(session, law, "1").text = "Otro texto distinto y mas largo que el que habia."
    law.articles.append(Article(number="9", text="Un articulo que antes no existia."))
    session.commit()

    report = embed_corpus(session, embedder, Variant.ONLY, run_batch=4).report()

    assert "recalculados" in report
    assert "4 de 4 artículos" in report


def test_two_variants_coexist_on_the_same_articles(session, embedder):
    _law_with_articles(session, 3)
    session.commit()

    embed_corpus(session, embedder, Variant.ONLY, run_batch=3)
    embed_corpus(session, embedder, Variant.WITH_HEADING_LINE, run_batch=3)

    assert session.query(ArticleEmbedding).count() == 6
    models = {e.model for e in session.query(ArticleEmbedding).all()}
    assert len(models) == 2


def test_a_failing_article_is_counted_and_named(session, embedder):
    law = _law_with_articles(session, 4)
    _article(session, law, "3").text = "Texto ENVENENADO del articulo 3."
    session.commit()
    bad_id = _article(session, law, "3").id
    embedder.blows_up_with = "ENVENENADO"

    coverage = embed_corpus(session, embedder, Variant.ONLY, run_batch=2)

    assert [f.article_id for f in coverage.failures] == [bad_id]
    assert coverage.embedded_now == 3
    assert coverage.with_vector == 3
    assert coverage.total_articles == 4
    assert "ENVENENADO" in coverage.failures[0].reason


def test_a_bad_article_does_not_take_its_batch_down(session, embedder):
    law = _law_with_articles(session, 8)
    _article(session, law, "1").text = "ENVENENADO"
    session.commit()
    embedder.blows_up_with = "ENVENENADO"

    coverage = embed_corpus(session, embedder, Variant.ONLY, run_batch=8)

    assert len(coverage.failures) == 1
    assert coverage.with_vector == 7, "los 7 buenos del lote se perdieron con el malo"
    assert session.query(ArticleEmbedding).count() == 7


def test_the_report_says_n_of_total_and_not_a_percentage(session, embedder):
    _law_with_articles(session, 10)
    session.commit()

    coverage = embed_corpus(session, embedder, Variant.ONLY, run_batch=4, limit=6)
    report = coverage.report()

    assert "6 de 10 artículos" in report
    assert "%" not in report
    assert "sin procesar:" in report
    assert "fallidos:" in report


def _angular_corpus(session):
    law = Law(kind="LEY", number="12345", summary="Norma de prueba angular")
    law.articles.append(Article(number="1", text="MARCA_CERCA del asunto"))
    law.articles.append(Article(number="2", text="MARCA_MEDIA del asunto"))
    law.articles.append(Article(number="3", text="MARCA_LEJOS del asunto"))
    session.add(law)
    session.flush()
    session.commit()

    embedder = DirectedEmbedder(
        {
            "CONSULTA": 0.0,
            "MARCA_CERCA": 0.1,
            "MARCA_MEDIA": 0.7,
            "MARCA_LEJOS": 1.4,
        }
    )
    return law, embedder


def test_the_vector_path_orders_by_closeness(session):
    _, embedder = _angular_corpus(session)
    embed_corpus(session, embedder, Variant.ONLY, run_batch=3)

    results = search_vector(session, embedder, "CONSULTA", Variant.ONLY, limit=3)

    assert [a.number for a, _ in results] == ["1", "2", "3"]
    scores = [p for _, p in results]
    assert scores == sorted(scores, reverse=True)


def test_the_vector_path_does_not_mix_the_two_variants(session):
    _, embedder = _angular_corpus(session)
    embed_corpus(session, embedder, Variant.ONLY, run_batch=3)

    only = search_vector(session, embedder, "CONSULTA", Variant.ONLY, limit=10)
    ctx = search_vector(session, embedder, "CONSULTA", Variant.WITH_HEADING_LINE, limit=10)

    assert len(only) == 3
    assert ctx == [], "devolvió resultados de una variante que no se ha embebido"


def test_the_vector_path_excludes_repealed_by_default(session):
    law, embedder = _angular_corpus(session)
    embed_corpus(session, embedder, Variant.ONLY, run_batch=3)
    _article(session, law, "1").status = ArticleStatus.REPEALED
    session.commit()

    in_force_ones = search_vector(session, embedder, "CONSULTA", Variant.ONLY, limit=10)
    with_repealed = search_vector(
        session, embedder, "CONSULTA", Variant.ONLY, limit=10, include_repealed=True
    )

    assert [a.number for a, _ in in_force_ones] == ["2", "3"]
    assert [a.number for a, _ in with_repealed] == ["1", "2", "3"]


def _fusion_corpus(session) -> tuple[Law, Law, DirectedEmbedder]:
    civil = Law(kind="DECRETO LEGISLATIVO", number="295", summary="DECRETO SUPREMO")
    civil.articles.append(
        Article(
            number="1969",
            text=(
                "MARCA_LEJOS Aquel que por dolo o culpa causa un daño a otro "
                "está obligado a indemnizarlo."
            ),
        )
    )
    another = Law(kind="LEY", number="12345", summary="Ley que cita al Codigo Civil")
    another.articles.append(
        Article(
            number="1",
            text=(
                "SEÑUELO. La responsabilidad se rige por lo dispuesto en el "
                "artículo 1969 del Código Civil."
            ),
        )
    )
    for i in range(1, 5):
        another.articles.append(Article(number=str(i + 1), text=f"RELLENO_{i} sin relación."))
    session.add_all([civil, another])
    session.flush()
    session.commit()

    embedder = DirectedEmbedder(
        {
            "SEÑUELO": 0.05,
            "RELLENO_1": 0.3,
            "RELLENO_2": 0.5,
            "RELLENO_3": 0.7,
            "RELLENO_4": 0.9,
            "MARCA_LEJOS": 1.4,
            "Código Civil": 0.0,
        }
    )
    embed_corpus(session, embedder, Variant.ONLY, run_batch=8)
    return civil, another, embedder


def test_the_exact_citation_does_not_enter_the_merge(session):
    civil, another, embedder = _fusion_corpus(session)
    query = "artículo 1969 del Código Civil"

    vector_based = search_vector(session, embedder, query, Variant.ONLY, limit=10)
    assert (vector_based[0][0].law_id, vector_based[0][0].number) == (another.id, "1")
    assert [a.number for a, _ in vector_based][-1] == "1969"
    lexical = search_text(session, query, limit=10)
    assert (lexical[0][0].law_id, lexical[0][0].number) == (civil.id, "1969")

    results = search_hybrid(session, embedder, query, limit=10)

    first, score = results[0]
    assert (first.law_id, first.number) == (civil.id, "1969")
    assert score == EXACT_MATCH_SCORE
    assert "1" in [a.number for a, _ in results[1:]]


def test_the_cited_article_does_not_come_out_twice(session):
    _, _, embedder = _fusion_corpus(session)

    results = search_hybrid(session, embedder, "artículo 1969 del Código Civil", limit=10)

    ids = [a.id for a, _ in results]
    assert len(ids) == len(set(ids))


def test_a_citation_to_an_article_the_law_lacks_makes_nothing_up(session):
    _, _, embedder = _fusion_corpus(session)

    assert cited_article(session, "artículo 9999 del Código Civil") is None

    results = search_hybrid(session, embedder, "artículo 9999 del Código Civil", limit=10)

    assert results, "la fusión se quedó sin resultados por una cita imposible"
    assert all(p != EXACT_MATCH_SCORE for _, p in results)


def test_rrf_orders_by_the_sum_of_inverse_ranks(session):
    law = _law_with_articles(session, 5)
    a1, a2, a3, a4, a5 = (_article(session, law, str(i)) for i in range(1, 6))

    merge = merge_rrf([[a1, a2, a3], [a4, a2, a5]])

    scores = {a.number: p for a, p in merge}
    assert scores["2"] == pytest.approx(1 / (K_RRF + 2) + 1 / (K_RRF + 2))
    assert scores["1"] == pytest.approx(1 / (K_RRF + 1))
    assert scores["4"] == pytest.approx(1 / (K_RRF + 1))
    assert scores["3"] == pytest.approx(1 / (K_RRF + 3))
    assert merge[0][0].number == "2"


def test_an_article_in_both_lists_goes_up(session):
    law = _law_with_articles(session, 3)
    only_lexical, in_both, only_vector = (_article(session, law, str(i)) for i in range(1, 4))

    merge = merge_rrf([[only_lexical, in_both], [only_vector, in_both]])

    assert merge[0][0].number == in_both.number
    assert merge[0][1] > merge[1][1]


def test_the_merge_joins_what_each_path_finds_alone(session):
    law = Law(kind="LEY", number="26887", summary="Ley General de Sociedades")
    law.articles.append(Article(number="1", text="LEXICO_SOLO: la disolución de la sociedad."))
    law.articles.append(Article(number="2", text="MARCA_CERCA sin vocabulario común."))
    session.add(law)
    session.flush()
    session.commit()

    embedder = DirectedEmbedder({"LEXICO_SOLO": 3.0, "MARCA_CERCA": 0.1, "disolución": 0.0})
    embed_corpus(session, embedder, Variant.ONLY, run_batch=2)
    query = "disolución de la sociedad"

    assert [a.number for a, _ in search_text(session, query, limit=10)] == ["1"]
    assert [a.number for a, _ in search_vector(session, embedder, query, limit=10)] == [
        "2",
        "1",
    ]

    results = search_hybrid(session, embedder, query, limit=10)

    assert {a.number for a, _ in results} == {"1", "2"}


def test_the_validity_filter_applies_to_all_paths(session):
    civil, another, embedder = _fusion_corpus(session)
    query = "artículo 1969 del Código Civil"
    for law_id, number in ((civil.id, "1969"), (another.id, "1"), (another.id, "2")):
        session.query(Article).filter_by(
            law_id=law_id, number=number
        ).one().status = ArticleStatus.REPEALED
    session.commit()

    in_force_ones = search_hybrid(session, embedder, query, limit=10)
    with_repealed = search_hybrid(session, embedder, query, limit=10, include_repealed=True)

    assert all(a.status != ArticleStatus.REPEALED for a, _ in in_force_ones)
    assert not [a for a, _ in in_force_ones if a.number == "1969"]
    numbers = [a.number for a, _ in with_repealed]
    assert numbers[0] == "1969"
    assert "1" in numbers


def test_the_hybrid_respects_the_limit(session):
    _, _, embedder = _fusion_corpus(session)

    results = search_hybrid(session, embedder, "artículo 1969 del Código Civil", limit=3)

    assert len(results) == 3


def test_the_cli_hybrid_flag_really_uses_the_vector_path(session, monkeypatch):
    law = Law(kind="LEY", number="26887", summary="Ley General de Sociedades")
    law.articles.append(Article(number="7", text="MARCA_CERCA del asunto."))
    session.add(law)
    session.flush()
    session.commit()
    embedder = DirectedEmbedder({"MARCA_CERCA": 0.1, "CONSULTA_LIBRE": 0.0})
    embed_corpus(session, embedder, Variant.ONLY, run_batch=1)

    monkeypatch.setattr("leyes_pe.cli._open_session", lambda: session)
    monkeypatch.setattr("leyes_pe.retrieval.embeddings.Bgem3Embedder", lambda config=None: embedder)
    runner = CliRunner()

    lexical = runner.invoke(app, ["buscar", "CONSULTA_LIBRE"])
    hybrid = runner.invoke(app, ["buscar", "--hibrido", "CONSULTA_LIBRE"])

    assert lexical.exit_code == 0 and hybrid.exit_code == 0
    assert "Sin resultados" in lexical.stdout
    assert "art. 7" in hybrid.stdout


def test_the_report_separates_failed_from_unprocessed(session, embedder):
    law = _law_with_articles(session, 6)
    _article(session, law, "1").text = "ENVENENADO"
    session.commit()
    embedder.blows_up_with = "ENVENENADO"

    coverage = embed_corpus(session, embedder, Variant.ONLY, run_batch=2, limit=4)
    report = coverage.report()

    assert coverage.with_vector == 3
    assert len(coverage.failures) == 1
    assert "fallidos:             1" in report
    assert "sin procesar:         2" in report
    assert "FALLARON" in report
