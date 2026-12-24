"""`leyes doctor`: comprueba la salud de la base."""

from __future__ import annotations

import re
import tomllib
import unicodedata
from dataclasses import dataclass, field
from datetime import date
from enum import StrEnum
from pathlib import Path

from sqlalchemy import String, func, or_, select, type_coerce
from sqlalchemy import text as sql_text
from sqlalchemy.orm import Session

from leyes_pe.db.models import (
    Article,
    ArticleEmbedding,
    ArticleStatus,
    DiscardByClash,
    FactScope,
    Law,
    Relation,
    RelationKind,
    TextStatus,
    ValidityAction,
    ValidityFact,
)
from leyes_pe.indexing import cited_laws
from leyes_pe.ingestion import antecedents
from leyes_pe.normalization import normalize_law_kind, normalize_law_number

REPOSITORY_ROOT = Path(__file__).resolve().parent.parent.parent
BASELINE_PATH = REPOSITORY_ROOT / "eval" / "baseline.toml"

UNIDENTIFIED_KIND = "NO IDENTIFICADA"

SAMPLE = 5


class Verdict(StrEnum):
    OK = "OK"
    IT_FAILS = "FALLA"
    NOT_CHECKED = "NO COMPROBADO"


@dataclass(frozen=True)
class Invariant:
    name: str
    expected: str
    found: str
    verdict: Verdict
    detail: str = ""


@dataclass(frozen=True)
class Reference:
    name: str
    current: int | None
    base: int | None

    @property
    def delta(self) -> int | None:
        if self.current is None or self.base is None:
            return None
        return self.current - self.base


class UnreadableBaseline(Exception):
    pass


@dataclass(frozen=True)
class Baseline:
    date_value: str
    commit: str
    values: dict[str, int]
    registered: dict[str, int] = field(default_factory=dict)
    discarded: dict[str, str] = field(default_factory=dict)


EXPECTED_CONSTRAINTS = (
    "articulo_norma_id_fkey",
    "articulo_embedding_articulo_id_fkey",
    "ck_articulo_epigrafe_no_vacio",
    "ck_citada_epigrafe_no_vacio",
    "ck_citada_origen_excluyente",
    "ck_citada_origen_textual_completo",
    "ck_descarte_epigrafe_no_vacio",
    "ck_relacion_sin_autorreferencia",
    "hecho_vigencia_articulo_id_fkey",
    "relacion_destino_articulo_id_fkey",
    "relacion_origen_articulo_id_fkey",
    "uq_articulo_norma_numero",
    "uq_embedding_articulo_modelo",
    "uq_hecho_identidad",
    "uq_norma_tipo_numero",
    "uq_relacion_origen_destino_tipo",
)

INVISIBLE_CODES = (
    0x200B,
    0x200C,
    0x200D,
    0x2060,
    0xFEFF,
    0x00AD,
)
EXPLICIT_INVISIBLES = frozenset(chr(code) for code in INVISIBLE_CODES)

INVISIBLE_CATEGORIES = ("Cf", "Cc", "Zs", "Zl", "Zp")

LEGITIMATE_SPACE = " "


def _is_invisible(character: str) -> bool:
    if character == LEGITIMATE_SPACE:
        return False
    return (
        character in EXPLICIT_INVISIBLES or unicodedata.category(character) in INVISIBLE_CATEGORIES
    )


def _count(session: Session, query) -> int:
    return session.scalar(select(func.count()).select_from(query.subquery())) or 0


def _zero(
    name: str,
    how_many: int,
    that_are: str,
    sample: str = "",
) -> Invariant:
    return Invariant(
        name=name,
        expected=f"0 {that_are}",
        found=f"{how_many}" + (f" ({sample})" if sample and how_many else ""),
        verdict=Verdict.OK if how_many == 0 else Verdict.IT_FAILS,
    )


def _embeddings_coverage(session: Session, active_model: str) -> list[Invariant]:
    articles = session.scalar(select(func.count()).select_from(Article)) or 0
    from_the_active = (
        session.scalar(
            select(func.count())
            .select_from(ArticleEmbedding)
            .where(ArticleEmbedding.model == active_model)
        )
        or 0
    )
    other_ones = session.execute(
        select(ArticleEmbedding.model, func.count())
        .where(ArticleEmbedding.model != active_model)
        .group_by(ArticleEmbedding.model)
        .order_by(ArticleEmbedding.model)
    ).all()

    if articles == 0:
        coverage = Invariant(
            name="embeddings_del_modelo_activo",
            expected=f"un vector de `{active_model}` por articulo",
            found="no hay articulos: la cobertura no compara nada",
            verdict=Verdict.NOT_CHECKED,
        )
    else:
        coverage = Invariant(
            name="embeddings_del_modelo_activo",
            expected=f"{articles} vectores en `{active_model}`, uno por articulo",
            found=f"{from_the_active}",
            verdict=Verdict.OK if from_the_active == articles else Verdict.IT_FAILS,
            detail=(
                "Un articulo sin vector desaparece de la mitad de la busqueda hibrida "
                "y nada mas lo dice."
            ),
        )
    invariants = [coverage]

    distribution = ", ".join(f"{key}: {how_many}" for key, how_many in other_ones) or "ninguno"
    invariants.append(
        Invariant(
            name="embeddings_de_otros_modelos",
            expected="informativo: los modelos que conviven con el activo",
            found=distribution,
            verdict=Verdict.OK,
        )
    )
    return invariants


def _vectors_health(session: Session, active_model: str) -> list[Invariant]:
    rows = (
        session.scalar(
            select(func.count())
            .select_from(ArticleEmbedding)
            .where(ArticleEmbedding.model == active_model)
        )
        or 0
    )
    if rows == 0:
        empty = f"no hay vectores en `{active_model}` que mirar"
        return [
            Invariant(
                "vectores_sin_norma_cero",
                "ningun vector de norma 0",
                empty,
                Verdict.NOT_CHECKED,
            ),
            Invariant(
                "vectores_no_colapsados",
                "mas de un vector distinto",
                empty,
                Verdict.NOT_CHECKED,
            ),
        ]

    nulls = (
        session.scalar(
            sql_text(
                "SELECT count(*) FROM articulo_embedding "
                "WHERE modelo = :modelo AND vector_norm(vector) = 0"
            ),
            {"modelo": active_model},
        )
        or 0
    )
    different = (
        session.scalar(
            sql_text(
                "SELECT count(DISTINCT (vector::real[])[1:4]) FROM articulo_embedding "
                "WHERE modelo = :modelo"
            ),
            {"modelo": active_model},
        )
        or 0
    )

    return [
        _zero("vectores_sin_norma_cero", nulls, f"vectores de norma 0 en `{active_model}`"),
        Invariant(
            name="vectores_no_colapsados",
            expected=f"mas de 1 vector distinto entre los {rows} de `{active_model}`",
            found=f"{different} distintos (por los 4 primeros componentes)",
            verdict=Verdict.OK if different > 1 else Verdict.IT_FAILS,
            detail="Todos iguales = la busqueda vectorial ordena por `id` y no lo dice.",
        ),
    ]


EXPIRED_IN_THE_REPORT = 5


def _vector_freshness(session: Session, active_model: str) -> list[Invariant]:
    from leyes_pe.retrieval.embeddings import embedded_fingerprint, key_variant

    expected = f"0 vectores de `{active_model}` cuya huella no sea la del texto de hoy"

    variant = key_variant(active_model)
    if variant is None:
        return [
            _not_checked(
                "vectores_del_texto_de_hoy",
                expected,
                f"la clave `{active_model}` no dice que variante se embebio, asi que no se "
                "puede recomponer el texto que produjo cada vector",
            )
        ]

    rows = session.execute(
        select(Article, ArticleEmbedding.text_fingerprint)
        .join(ArticleEmbedding, ArticleEmbedding.article_id == Article.id)
        .where(ArticleEmbedding.model == active_model)
        .order_by(Article.id)
    ).all()
    if not rows:
        return [
            _not_checked(
                "vectores_del_texto_de_hoy",
                expected,
                f"no hay vectores en `{active_model}` que comparar",
            )
        ]

    expired = [
        f"articulo {article.id} (norma {article.law_id}, num {article.number!r})"
        for article, fingerprint in rows
        if fingerprint != embedded_fingerprint(article, variant)
    ]
    return [
        Invariant(
            name="vectores_del_texto_de_hoy",
            expected=f"{expected}, de {len(rows)}",
            found=f"{len(expired)}"
            + (f" ({'; '.join(expired[:EXPIRED_IN_THE_REPORT])})" if expired else ""),
            verdict=Verdict.OK if not expired else Verdict.IT_FAILS,
            detail=(
                "Un artículo reconsolidado conserva su `id` y su fila de vector: el conteo "
                "cuadra, la biyeccion cuadra, y la busqueda vectorial responde sobre una "
                "redaccion que ya no existe. Ejecuta `leyes embeber` para recalcularlos."
            ),
        )
    ]


def _referential_integrity(session: Session) -> list[Invariant]:
    present = set(
        session.scalars(
            sql_text(
                "SELECT conname FROM pg_constraint WHERE connamespace = 'public'::regnamespace"
            )
        ).all()
    )
    missing = [name for name in EXPECTED_CONSTRAINTS if name not in present]

    orphan_facts = _count(
        session,
        select(ValidityFact.id)
        .outerjoin(Article, Article.id == ValidityFact.article_id)
        .where(Article.id.is_(None)),
    )
    orphan_relations = _count(
        session,
        select(Relation.id).where(
            or_(
                Relation.source_article_id.notin_(select(Article.id)),
                Relation.destination_article_id.notin_(select(Article.id)),
            )
        ),
    )
    self_referencing = _count(
        session,
        select(Relation.id).where(Relation.source_article_id == Relation.destination_article_id),
    )
    orphan_articles = _count(
        session,
        select(Article.id).outerjoin(Law, Law.id == Article.law_id).where(Law.id.is_(None)),
    )

    return [
        Invariant(
            name="restricciones_de_integridad",
            expected=f"las {len(EXPECTED_CONSTRAINTS)} restricciones del esquema, presentes",
            found=(
                f"presentes las {len(EXPECTED_CONSTRAINTS)}"
                if not missing
                else f"faltan {len(missing)}: {', '.join(missing)}"
            ),
            verdict=Verdict.OK if not missing else Verdict.IT_FAILS,
            detail=(
                "Es el invariante con dientes: mientras estas restricciones existan, los "
                "cuatro contadores de huerfanos de abajo solo pueden valer cero."
            ),
        ),
        _zero("hechos_con_articulo_existente", orphan_facts, "hechos sin articulo"),
        _zero(
            "relaciones_con_articulos_existentes",
            orphan_relations,
            "relaciones con origen o destino inexistente",
        ),
        _zero(
            "relaciones_sin_autorreferencia", self_referencing, "relaciones de origen == destino"
        ),
        _zero("articulos_con_norma_existente", orphan_articles, "articulos sin norma"),
    ]


def _status_coherence(session: Session) -> list[Invariant]:
    from leyes_pe.validity import graph

    relations_that_repeal = select(Relation.destination_article_id).where(
        Relation.kind == RelationKind.REPEALS
    )
    relations_that_amend = select(Relation.destination_article_id).where(
        Relation.kind.in_((RelationKind.AMENDS, RelationKind.REPLACES))
    )
    facts_that_repeal = select(ValidityFact.article_id).where(
        ValidityFact.action == ValidityAction.REPEALED
    )
    facts_that_amend = select(ValidityFact.article_id).where(
        ValidityFact.action.in_((ValidityAction.AMENDED, ValidityAction.REPLACED))
    )

    repealed_sources = [Article.id.in_(relations_that_repeal)]
    if graph.BRANCH_REPEALED_BY_NOTE:
        repealed_sources.append(Article.id.in_(facts_that_repeal))
    branch = "encendida" if graph.BRANCH_REPEALED_BY_NOTE else "apagada"

    repealed_without_evidence = _count(
        session,
        select(Article.id).where(Article.status == ArticleStatus.REPEALED, ~or_(*repealed_sources)),
    )
    amended_without_evidence = _count(
        session,
        select(Article.id).where(
            Article.status == ArticleStatus.AMENDED,
            ~or_(
                Article.id.in_(relations_that_amend),
                Article.id.in_(relations_that_repeal),
                Article.id.in_(facts_that_amend),
            ),
        ),
    )
    until_without_repealed = _count(
        session,
        select(Article.id).where(
            Article.in_force_until.is_not(None),
            Article.status != ArticleStatus.REPEALED,
        ),
    )
    since_in_force = _count(
        session,
        select(Article.id).where(
            Article.in_force_from.is_not(None),
            Article.status == ArticleStatus.IN_FORCE,
        ),
    )

    sources = "una relacion `deroga`" + (
        " o un hecho de derogacion" if graph.BRANCH_REPEALED_BY_NOTE else ""
    )
    return [
        Invariant(
            name="derogados_con_evidencia",
            expected=f"0 derogados sin {sources} (rama por nota: {branch})",
            found=f"{repealed_without_evidence}",
            verdict=Verdict.OK if repealed_without_evidence == 0 else Verdict.IT_FAILS,
            detail=(
                "Con la rama apagada una nota NO deroga: un derogado sostenido solo por "
                "una nota significa que alguien la encendio sin decirlo."
            ),
        ),
        _zero(
            "modificados_con_evidencia",
            amended_without_evidence,
            "modificados sin relacion ni hecho que lo sostenga",
        ),
        _zero(
            "fecha_hasta_implica_derogado",
            until_without_repealed,
            "articulos con `fecha_vigencia_hasta` y estado distinto de derogado",
        ),
        _zero(
            "fecha_desde_implica_no_vigente",
            since_in_force,
            "articulos vigentes con `fecha_vigencia_desde` poblada",
        ),
    ]


BRANCH_OFF_CAUSE = "facts_repealed_branch_off"

ARTICLES_SAMPLE = 4


def _only_blanks(text: str) -> bool:
    return all(character.isspace() or _is_invisible(character) for character in text)


def _name_them(candidates: list[tuple[int, str]]) -> str:
    names = [name for _, name in sorted(candidates)[:ARTICLES_SAMPLE]]
    remaining = len(candidates) - len(names)
    return "; ".join(names) + (f"; y {remaining} mas" if remaining else "")


def _status_reflects_the_evidence(session: Session) -> list[Invariant]:
    from leyes_pe.validity import graph
    from leyes_pe.validity.notes import extract_notes, text_without_notes

    today = date.today()  # noqa: DTZ011
    risks = graph.RowRisks.from_the_database(session)

    try:
        rows = session.execute(
            select(ValidityFact, Article, Law.kind, Law.number)
            .join(Article, Article.id == ValidityFact.article_id)
            .join(Law, Law.id == Article.law_id)
            .where(ValidityFact.action == ValidityAction.REPEALED)
            .where(Article.status != ArticleStatus.REPEALED)
        ).all()
    except LookupError as error:
        reason = (
            f"un valor fuera de enumeracion impide leer `hecho_vigencia` ({error}). "
            "Lo nombra `valores_de_hecho_vigencia_alcance` o `..._accion`."
        )
        return [
            _not_checked(
                "estado_refleja_los_hechos",
                "0 derogaciones aplicables sin aplicar",
                reason,
            ),
            _not_checked(
                "derogacion_rechazada_protege_texto",
                "0 rechazos sobre una fila sin texto propio",
                reason,
            ),
        ]

    applicable: dict[int, Article] = {}
    rejected: dict[int, Article] = {}
    name_of: dict[int, str] = {}
    for fact, article, kind, number in rows:
        name_of[article.id] = f"{kind} {number} art. {article.number} (id {article.id})"
        if fact.declared_article is not None and fact.declared_article != article.number:
            continue
        if fact.date_value is not None and fact.date_value > today:
            continue
        cause = graph.rejected_repeal_cause(fact, risks)
        if cause == BRANCH_OFF_CAUSE:
            continue
        if cause is None:
            applicable[article.id] = article
        else:
            rejected[article.id] = article

    without_own_text: list[tuple[int, str]] = []
    for article_id, article in rejected.items():
        if article_id in applicable:
            continue
        rest = text_without_notes(article.text, extract_notes(article.text))
        if _only_blanks(rest):
            without_own_text.append((article_id, name_of[article_id]))

    not_reflected = [(key, name_of[key]) for key in applicable]
    branch = "encendida" if graph.BRANCH_REPEALED_BY_NOTE else "apagada"

    return [
        Invariant(
            name="estado_refleja_los_hechos",
            expected=(
                "0 articulos no derogados con una derogacion que las cinco reglas duras "
                f"dejan pasar (rama por nota: {branch})"
            ),
            found=f"{len(not_reflected)}"
            + (f" ({_name_them(not_reflected)})" if not_reflected else ""),
            verdict=Verdict.OK if not not_reflected else Verdict.IT_FAILS,
            detail=(
                "La derogacion esta en `hecho_vigencia`, pasa las cinco reglas, y el "
                "articulo se sirve como si rigiera. `leyes vigencia` no ha corrido desde "
                "que entro esa evidencia, o corrio a medias."
            ),
        ),
        Invariant(
            name="derogacion_rechazada_protege_texto",
            expected=(
                "0 articulos no derogados cuya derogacion se rechazo sobre una fila que "
                "no conserva nada propio"
            ),
            found=f"{len(without_own_text)}"
            + (f" ({_name_them(without_own_text)})" if without_own_text else ""),
            verdict=Verdict.OK if not without_own_text else Verdict.IT_FAILS,
            detail=(
                "Una regla dura rechazo la derogacion para no esconder texto en vigor, y "
                "esta fila no tiene texto que esconder: al retirarle sus notas no queda "
                "nada. Se sirve `vigente` un articulo cuyo unico contenido dice que fue "
                "derogado."
            ),
        ),
    ]


def _status_reflects_the_relations(session: Session) -> list[Invariant]:
    today = date.today()  # noqa: DTZ011
    rows = session.execute(
        select(Article.id, Law.kind, Law.number, Article.number)
        .join(Law, Law.id == Article.law_id)
        .where(Article.status != ArticleStatus.REPEALED)
        .where(
            Article.id.in_(
                select(Relation.destination_article_id).where(
                    Relation.kind == RelationKind.REPEALS,
                    or_(Relation.date_value.is_(None), Relation.date_value <= today),
                )
            )
        )
    ).all()
    candidates = [
        (article_id, f"{kind} {number} art. {article} (id {article_id})")
        for article_id, kind, number, article in rows
    ]
    return [
        Invariant(
            name="estado_refleja_las_relaciones",
            expected="0 articulos no derogados con una relacion `deroga` de fecha nula o pasada",
            found=f"{len(candidates)}" + (f" ({_name_them(candidates)})" if candidates else ""),
            verdict=Verdict.OK if not candidates else Verdict.IT_FAILS,
            detail=(
                "El recalculo aplica esas relaciones sin ninguna otra condicion, asi que "
                "una violacion aqui significa que el estado no se ha recalculado desde "
                "que entro la relacion."
            ),
        )
    ]


def _identities(session: Session) -> list[Invariant]:
    rows = session.execute(select(Law.id, Law.kind, Law.number)).all()

    with_invisibles: list[str] = []
    without_canonicalizing: list[str] = []
    for law_id, kind, number in rows:
        for field_name, value in (("tipo", kind), ("numero", number)):
            bad = sorted({f"U+{ord(c):04X}" for c in value if _is_invisible(c)})
            if bad:
                with_invisibles.append(f"norma {law_id} {field_name}={value!r} {' '.join(bad)}")
        if normalize_law_kind(kind) != kind:
            without_canonicalizing.append(f"norma {law_id} tipo={kind!r}")
        if normalize_law_number(number) != number:
            without_canonicalizing.append(f"norma {law_id} numero={number!r}")

    return [
        Invariant(
            name="identidades_sin_invisibles",
            expected=f"0 identidades con caracteres invisibles, de {len(rows)} normas",
            found=f"{len(with_invisibles)}"
            + (f" ({'; '.join(with_invisibles[:SAMPLE])})" if with_invisibles else ""),
            verdict=Verdict.OK if not with_invisibles else Verdict.IT_FAILS,
            detail=(
                "Un BOM en el `tipo` no se ve al imprimirlo y rompe toda comparacion por "
                "igualdad: la norma deja de emparejar con sus propias citas."
            ),
        ),
        Invariant(
            name="identidades_canonicas",
            expected=f"0 identidades fuera de forma canonica, de {len(rows)} normas",
            found=f"{len(without_canonicalizing)}"
            + (
                f" ({'; '.join(without_canonicalizing[:SAMPLE])})" if without_canonicalizing else ""
            ),
            verdict=Verdict.OK if not without_canonicalizing else Verdict.IT_FAILS,
            detail=(
                "Los validadores del ORM no se disparan en insercion masiva por Core, que "
                "es justo la via que usan la ingesta del catalogo y los scripts."
            ),
        ),
    ]


def _numbers_of_article(session: Session) -> list[Invariant]:
    rows = session.execute(select(Article.id, Article.law_id, Article.number)).all()
    bad: list[str] = []
    for article_id, law_id, number in rows:
        invisibles = sorted({f"U+{ord(c):04X}" for c in number if _is_invisible(c)})
        if invisibles:
            bad.append(
                f"articulo {article_id} (norma {law_id}) numero={number!r} {' '.join(invisibles)}"
            )
    return [
        Invariant(
            name="numeros_de_articulo_sin_invisibles",
            expected=f"0 numeros de articulo con caracteres invisibles, de {len(rows)}",
            found=f"{len(bad)}" + (f" ({'; '.join(bad[:SAMPLE])})" if bad else ""),
            verdict=Verdict.OK if not bad else Verdict.IT_FAILS,
            detail=(
                "La cita exacta compara `Articulo.numero` por igualdad: un invisible aqui "
                "hace que la norma se encuentre y su articulo no."
            ),
        )
    ]


ENUMERATED_COLUMNS = (
    ("norma", "estado_texto", TextStatus),
    ("articulo", "estado", ArticleStatus),
    ("relacion", "tipo", RelationKind),
    ("hecho_vigencia", "accion", ValidityAction),
    ("hecho_vigencia", "alcance", FactScope),
)


def _enumeration_values(session: Session) -> list[Invariant]:
    invariants: list[Invariant] = []
    for table, column, enumeration in ENUMERATED_COLUMNS:
        declared_ones = {member.value for member in enumeration}
        present = set(session.scalars(sql_text(f"SELECT DISTINCT {column} FROM {table}")).all())
        intruders = sorted(v for v in present if v not in declared_ones)
        invariants.append(
            Invariant(
                name=f"valores_de_{table}_{column}",
                expected=(
                    f"solo {', '.join(sorted(declared_ones))} en `{table}.{column}` "
                    f"(la columna es varchar, no un tipo enum de Postgres)"
                ),
                found=(
                    f"{len(intruders)} valores fuera del enum"
                    + (f": {', '.join(repr(v) for v in intruders[:SAMPLE])}" if intruders else "")
                ),
                verdict=Verdict.OK if not intruders else Verdict.IT_FAILS,
                detail=(
                    "Un valor fuera del enum hace que SQLAlchemy lance `LookupError` al "
                    "leerlo, y eso mataba a `doctor` entero antes de que dijera nada."
                ),
            )
        )
    return invariants


def _corpus_with_content(session: Session) -> list[Invariant]:
    articles = session.scalar(select(func.count()).select_from(Article)) or 0
    if articles:
        return [
            Invariant(
                name="corpus_con_contenido",
                expected="al menos 1 articulo: si no, no hay nada que comprobar",
                found=f"{articles} articulos",
                verdict=Verdict.OK,
            )
        ]
    return [
        Invariant(
            name="corpus_con_contenido",
            expected="al menos 1 articulo: si no, no hay nada que comprobar",
            found=(
                "0 articulos: los demas invariantes cuentan violaciones y sobre cero filas "
                "todos valen cero, asi que sus OK no afirman nada"
            ),
            verdict=Verdict.NOT_CHECKED,
            detail=(
                "Base recien migrada, base equivocada, o una ingesta que ingirio 0. "
                "Comprueba DATABASE_URL antes de creerte ningun OK de arriba."
            ),
        )
    ]


def _text_coherence(session: Session) -> list[Invariant]:
    without_articles = _count(
        session,
        select(Law.id).where(
            Law.text_status == TextStatus.AVAILABLE,
            ~Law.id.in_(select(Article.law_id)),
        ),
    )
    empty_ones = _count(
        session, select(Article.id).where(func.btrim(Article.text, " \t\n\r\f\v") == "")
    )
    return [
        _zero(
            "normas_con_texto_tienen_articulos",
            without_articles,
            "normas con `estado_texto=disponible` y ningun articulo",
        ),
        _zero("articulos_con_texto", empty_ones, "articulos con el texto vacio"),
    ]


def _last_line(column):
    return func.btrim(func.substring(column, "[^\n]*$"))


def _caption_outside_the_text(session: Session) -> list[Invariant]:
    name = "texto_del_articulo_no_lleva_su_epigrafe"
    expected = "0 articulos cuya ultima linea sea su propio epigrafe o el del articulo siguiente"
    article_body_order = (Article.order, Article.id)
    neighbor = (
        select(
            Article.id.label("id"),
            Article.number.label("number"),
            (Law.kind + " " + Law.number).label("ident"),
            Article.caption.label("caption"),
            _last_line(Article.text).label("tail"),
            func.lead(Article.caption)
            .over(partition_by=Article.law_id, order_by=article_body_order)
            .label("next_caption"),
        )
        .join(Law, Law.id == Article.law_id)
        .subquery()
    )

    own_rows, foreign = session.execute(
        select(
            func.count().filter(neighbor.c.caption.is_not(None)),
            func.count().filter(neighbor.c.next_caption.is_not(None)),
        ).select_from(neighbor)
    ).one()
    comparisons = own_rows + foreign
    if not comparisons:
        return [
            _not_checked(
                name,
                expected,
                "ningun articulo tiene epigrafe, asi que no hay ninguna cadena contra la "
                "que comparar el final del texto: 0 violaciones de 0 comparaciones. Si la "
                "migracion 74320db69f3c esta aplicada y no ha corrido "
                "`leyes ingerir --reingerir`, es eso",
            )
        ]

    violations = session.execute(
        select(
            neighbor.c.ident,
            neighbor.c.number,
            neighbor.c.tail,
            (neighbor.c.tail == neighbor.c.caption).label("is_own"),
        )
        .where(
            or_(
                neighbor.c.tail == neighbor.c.caption,
                neighbor.c.tail == neighbor.c.next_caption,
            )
        )
        .order_by(neighbor.c.ident, neighbor.c.id)
    ).all()

    of_its_own = sum(1 for row in violations if row.is_own)
    named_ones = "; ".join(
        f"{row.ident} art {row.number} acaba en {row.tail!r}"
        + (" (su propio epigrafe)" if row.is_own else " (el del siguiente)")
        for row in violations[:SAMPLE]
    )
    return [
        Invariant(
            name=name,
            expected=expected,
            found=(
                f"{len(violations)} de {comparisons} comparaciones "
                f"({own_rows} contra el epigrafe propio, {foreign} contra el del siguiente)"
                + (
                    f": {of_its_own} con el suyo, "
                    f"{len(violations) - of_its_own} con el del siguiente ({named_ones})"
                    if violations
                    else ""
                )
            ),
            verdict=Verdict.OK if not violations else Verdict.IT_FAILS,
            detail=(
                "El epigrafe del articulo siguiente colgando del final de este. Es la UNICA "
                "excepcion a que `articulo.texto` no cambie, y va en la direccion "
                "de quitar texto ajeno, no de anadir texto inventado: si vuelve, la cita "
                "que se le entrega al juez lleva pegada una frase que el documento oficial "
                "no pone ahi. Ningun otro invariante lo ve -- el texto no esta vacio, no "
                "falta ningun articulo y el vector cuadra con su huella."
            ),
        )
    ]


DISPROPORTIONATE_ARTICLE_BODY = 100
TOKEN_ARTICLE_BODY = 5


def _declared_exemption(
    doc: int,
    large: tuple[str, str],
    small: tuple[str, str],
    small_arts: int,
) -> str | None:
    declaration = antecedents.document_reproductions(doc)
    if declaration is None:
        return None
    antecedent = next(
        (a for a in declaration.antecedents if _canonical_identity(*a.identity) == small),
        None,
    )
    if antecedent is None:
        return None
    if _canonical_identity(*antecedent.returns_to) != large:
        return None
    if small_arts != antecedent.own_article_body:
        return None
    return (
        f"declarada antecedente del documento {doc} con exactamente "
        f"{antecedent.own_article_body} articulos propios, que se quedan con ella; el "
        f"resto vuelve a {antecedent.returns_to[0]} {antecedent.returns_to[1]}. "
        f"{antecedent.rationale}"
    )


def _article_body_distribution(session: Session) -> list[Invariant]:
    tally = (
        select(
            Law.external_document_id.label("doc"),
            Law.id.label("law_id"),
            Law.kind.label("kind"),
            Law.number.label("number"),
            func.count(Article.id).label("arts"),
        )
        .join(Article, Article.law_id == Law.id)
        .where(Law.external_document_id.is_not(None))
        .group_by(Law.external_document_id, Law.id)
        .subquery()
    )
    large = tally.alias("grande")
    small = tally.alias("pequena")
    couples = session.execute(
        select(
            large.c.doc,
            large.c.kind,
            large.c.number,
            large.c.arts,
            small.c.kind,
            small.c.number,
            small.c.arts,
        )
        .join(small, small.c.doc == large.c.doc)
        .where(
            large.c.law_id != small.c.law_id,
            large.c.arts >= DISPROPORTIONATE_ARTICLE_BODY,
            small.c.arts <= TOKEN_ARTICLE_BODY,
        )
        .order_by(large.c.arts.desc())
    ).all()

    suspicious: list[str] = []
    exempt: list[str] = []
    for doc, kind_g, number_g, g_arts, kind_p, number_p, p_arts in couples:
        line = (
            f"doc {doc}: {kind_g} {number_g} con {g_arts} frente a {kind_p} {number_p} con {p_arts}"
        )
        rationale = _declared_exemption(doc, (kind_g, number_g), (kind_p, number_p), p_arts)
        if rationale is None:
            suspicious.append(line)
        else:
            exempt.append(f"{line} [exenta: {rationale}]")

    named_ones = "; ".join(suspicious[:SAMPLE])
    how_many_rows = "1 pareja exenta" if len(exempt) == 1 else f"{len(exempt)} parejas exentas"
    return [
        Invariant(
            name="articulado_repartido_entre_hermanas",
            expected=(
                f"0 parejas de normas del mismo documento con una de "
                f">={DISPROPORTIONATE_ARTICLE_BODY} articulos y otra de "
                f"<={TOKEN_ARTICLE_BODY}, sin contar las que `ingestion/antecedents.py` "
                f"declara antecedente reproducido"
            ),
            found=f"{len(suspicious)}"
            + (f" ({named_ones})" if suspicious else "")
            + (f"; {how_many_rows}: {'; '.join(exempt[:SAMPLE])}" if exempt else ""),
            verdict=Verdict.OK if not suspicious else Verdict.IT_FAILS,
            detail=(
                "Es la forma de una norma que se quedo con el articulado de su hermana. "
                "El texto que se entrega es correcto y la referencia con la que se cita "
                "no existe, asi que ni `verify_mechanically` ni el juez lo cazan: los "
                "dos comprueban la afirmacion contra el articulo entregado, y se sostiene. "
                "Las exentas no quedan sin vigilar: cada una tiene su "
                "`excepcion_declarada_doc_N`, que exige su cifra por igualdad."
            ),
        )
    ]


def _canonical_identity(kind: str, number: str) -> tuple[str, str]:
    return (normalize_law_kind(kind), normalize_law_number(number))


def _articles_of(kind: str, number: str):
    canonical_law = _canonical_identity(kind, number)
    return (
        select(Article.id)
        .join(Law, Law.id == Article.law_id)
        .where(Law.kind == canonical_law[0], Law.number == canonical_law[1])
    )


def _expected_from_the_host(declared) -> str:
    pieces = [f">={declared.minimum_article_body} articulos"]
    if declared.expected_promulgations:
        pieces.append(f"con {list(declared.expected_promulgations)}")
    pieces.append("el articulo 1 sin 'Promulgase'")
    pieces.extend(f">={floor} '{status}'" for status, floor in declared.minimum_statuses)
    return f"{declared.kind} {declared.number} " + ", ".join(pieces)


def _declared_exceptions(session: Session) -> list[Invariant]:
    invariants: list[Invariant] = []
    for declaration in antecedents.DECLARATIONS:
        name = f"excepcion_declarada_doc_{declaration.document}"
        expected = "; ".join(
            [
                f"en el documento {declaration.document}: "
                + ", ".join(
                    f"{a.kind} {a.number} con {a.own_article_body} articulos propios"
                    for a in declaration.antecedents
                )
            ]
            + [_expected_from_the_host(h) for h in declaration.hosts]
            + [f"{t} {n} fuera del corpus" for t, n in declaration.removes]
        )
        from_the_document = session.execute(
            select(Law.kind, Law.number, func.count(Article.id))
            .outerjoin(Article, Article.law_id == Law.id)
            .where(Law.external_document_id == declaration.document)
            .group_by(Law.id, Law.kind, Law.number)
        ).all()
        if not from_the_document:
            invariants.append(
                _not_checked(
                    name,
                    expected,
                    f"el documento {declaration.document} no esta en el corpus: no hay "
                    "nada sobre lo que la excepcion pueda haber actuado",
                )
            )
            continue

        tallies = {(t, n): a for t, n, a in from_the_document}
        violates: list[str] = []

        for antecedent in declaration.antecedents:
            has_it = tallies.get(_canonical_identity(*antecedent.identity), 0)
            if has_it != antecedent.own_article_body:
                violates.append(
                    f"{antecedent.kind} {antecedent.number} tiene {has_it} articulos en el "
                    f"documento y la declaracion dice {antecedent.own_article_body}"
                )

        for declared in declaration.hosts:
            has_it = tallies.get(_canonical_identity(*declared.identity), 0)
            if has_it < declared.minimum_article_body:
                violates.append(
                    f"{declared.kind} {declared.number} tiene {has_it} articulos en el "
                    f"documento y la declaracion dice al menos {declared.minimum_article_body}"
                )
            canonical_law = _canonical_identity(*declared.identity)
            numbers = set(
                session.scalars(
                    select(Article.number)
                    .join(Law, Law.id == Article.law_id)
                    .where(Law.kind == canonical_law[0], Law.number == canonical_law[1])
                ).all()
            )
            missing = [n for n in declared.expected_promulgations if n not in numbers]
            if missing:
                violates.append(
                    f"{declared.kind} {declared.number} no trae {missing}: el prefijo "
                    f"{declared.promulgation_prefix!r} no se aplico"
                )
            first = session.scalar(
                select(Article.text)
                .join(Law, Law.id == Article.law_id)
                .where(
                    Law.kind == canonical_law[0],
                    Law.number == canonical_law[1],
                    Article.number == "1",
                )
            )
            if first is not None and first.lstrip().lower().startswith("promúlgase"):
                violates.append(
                    f"el articulo 1 de {declared.kind} {declared.number} empieza por "
                    "'Promulgase': el numero desnudo se lo ha quedado la clausula "
                    "promulgatoria y no el articulado"
                )
            for status_name, floor in declared.minimum_statuses:
                has_status = _count(
                    session,
                    _articles_of(declared.kind, declared.number).where(
                        Article.status == ArticleStatus(status_name)
                    ),
                )
                if has_status < floor:
                    violates.append(
                        f"{declared.kind} {declared.number} tiene {has_status} "
                        f"articulos '{status_name}' y la declaracion dice al menos "
                        f"{floor}: la cascada se llevo los hechos de vigencia y falta "
                        "`leyes hechos --reconstruir`"
                    )

        for kind, number in declaration.removes:
            removed_canonical = _canonical_identity(kind, number)
            rows = _count(
                session,
                select(Law.id).where(
                    Law.kind == removed_canonical[0],
                    Law.number == removed_canonical[1],
                ),
            )
            if rows:
                live = _count(session, _articles_of(kind, number))
                violates.append(
                    f"{kind} {number} tendria que haber salido del corpus y conserva su "
                    f"fila con {live} articulos"
                )

        invariants.append(
            Invariant(
                name=name,
                expected=expected,
                found=(
                    "cumple"
                    if not violates
                    else f"{len(violates)} incumplimientos: " + "; ".join(violates)
                ),
                verdict=Verdict.OK if not violates else Verdict.IT_FAILS,
                detail=declaration.rationale,
            )
        )
    return invariants


def _alias_with_articles(session: Session) -> list[Invariant]:
    catalog = cited_laws._ALIAS_CATALOG
    expected = f"los {len(catalog)} alias con al menos su articulado anotado"
    if not _count(session, select(Article.id)):
        return [
            _not_checked(
                "alias_con_articulado",
                expected,
                "el corpus no tiene ningun articulo: los alias no se pueden resolver",
            )
        ]

    violates: list[str] = []
    for name, kind, number, minimum in catalog:
        has_it = _count(session, _articles_of(kind, number))
        if has_it < minimum:
            violates.append(f"'{name}' -> {kind} {number}: {has_it} articulos, esperaba {minimum}")

    return [
        Invariant(
            name="alias_con_articulado",
            expected=expected,
            found=(
                "cumplen"
                if not violates
                else f"{len(violates)} de {len(catalog)} ({'; '.join(violates[:SAMPLE])})"
            ),
            verdict=Verdict.OK if not violates else Verdict.IT_FAILS,
            detail=(
                "Un alias que resuelve a una norma vacia o corta es el peor fallo de "
                "recuperacion de este producto: la consulta mas frecuente del corpus "
                "-- 'articulo N del Codigo X' -- deja de encontrar nada, o encuentra el "
                "cascaron promulgatorio, y el sistema no puede notarlo por dentro."
            ),
        )
    ]


def _citations_coherence(session: Session) -> list[Invariant]:
    name = "citas_coherentes_con_su_documento"
    expected = (
        "0 citas cuyo sello de procedencia nombre un documento distinto del que declara su norma"
    )
    rows = session.execute(
        sql_text(
            "SELECT n.tipo AS kind, n.numero AS number, dc.procedencia->>'documento' AS seal, "
            "n.id_documento_externo AS document "
            "FROM disposicion_citada dc JOIN norma n ON n.id = dc.norma_id "
            "WHERE dc.procedencia IS NOT NULL AND n.id_documento_externo IS NOT NULL "
            "ORDER BY n.tipo, n.numero, dc.orden"
        )
    ).all()

    without_key = [row for row in rows if row.seal is None]
    comparable = [row for row in rows if row.seal is not None]
    incoherent = [row for row in comparable if row.seal != str(row.document)]

    named = "; ".join(
        f"{row.kind} {row.number}: la cita dice doc {row.seal} y su norma el {row.document}"
        for row in incoherent[:SAMPLE]
    )
    not_comparable = (
        "1 sello sin la clave `documento`"
        if len(without_key) == 1
        else f"{len(without_key)} sellos sin la clave `documento`"
    )
    if not comparable:
        return [
            _not_checked(
                name,
                expected,
                "0 de 0 citas con sello comparable: no hay ninguna cita que tenga a la vez "
                "la clave `documento` en su sello y una norma que declare documento, asi "
                "que no hay nada que pueda contradecirse"
                + (f" ({not_comparable})" if without_key else ""),
            )
        ]

    return [
        Invariant(
            name=name,
            expected=expected,
            found=(
                f"{len(incoherent)} de {len(comparable)} citas con sello comparable"
                + (f" ({named})" if incoherent else "")
                + (f"; {not_comparable}, que nadie puede comparar" if without_key else "")
            ),
            verdict=Verdict.OK if not incoherent else Verdict.IT_FAILS,
            detail=(
                "Es la huella de una reingesta a medias: el articulado se reescribio y las "
                "citas se quedaron con las de la pasada anterior. El texto de esas citas es "
                "correcto y trazable a UN documento oficial, solo que no al que su norma "
                "dice, asi que ninguna comprobacion de contenido lo ve. Se arregla "
                "reingiriendo la norma entera --nunca con un UPDATE sobre el texto, que es "
                "lo que el censo `TEXT_SURFACES` deja escrito--."
            ),
        )
    ]


def database_invariants(session: Session, active_model: str) -> list[Invariant]:
    return [
        *_corpus_with_content(session),
        *_embeddings_coverage(session, active_model),
        *_vectors_health(session, active_model),
        *_vector_freshness(session, active_model),
        *_referential_integrity(session),
        *_status_coherence(session),
        *_status_reflects_the_evidence(session),
        *_status_reflects_the_relations(session),
        *_enumeration_values(session),
        *_identities(session),
        *_numbers_of_article(session),
        *_article_body_distribution(session),
        *_declared_exceptions(session),
        *_alias_with_articles(session),
        *_text_coherence(session),
        *_caption_outside_the_text(session),
        *_citations_coherence(session),
    ]


DEEP_SAMPLE = 24

# El mismo texto vuelve a dar ~1.0; por debajo, el vector es de otro texto.
MINIMUM_COSINE = 0.999


def vector_alignment(
    session: Session,
    model: str,
    *,
    sample: int = DEEP_SAMPLE,
    embedder=None,
    variant=None,
) -> Invariant:
    from leyes_pe.retrieval.embeddings import model_key, text_to_embed

    if variant is None or embedder is None:
        default_embedder, default_variant = _active_embedder()
        embedder = embedder or default_embedder
        variant = variant if variant is not None else default_variant

    expected = (
        f"coseno >= {MINIMUM_COSINE} entre el vector guardado y el reembebido, "
        f"en {sample} articulos al azar de `{model}`"
    )

    if model_key(embedder, variant) != model:
        return _not_checked(
            "vectores_alineados_con_su_articulo",
            expected,
            f"el embebedor de hoy produce `{model_key(embedder, variant)}`, "
            f"no `{model}`: reembeber compararia dos espacios distintos",
        )

    if sample < 1:
        return _not_checked(
            "vectores_alineados_con_su_articulo",
            expected,
            f"la muestra pedida es {sample}: no se ha reembebido ningun articulo",
        )

    articles = (
        session.execute(
            select(Article)
            .join(ArticleEmbedding, ArticleEmbedding.article_id == Article.id)
            .where(ArticleEmbedding.model == model)
            .order_by(func.random())
            .limit(sample)
        )
        .scalars()
        .all()
    )
    if not articles:
        return _not_checked(
            "vectores_alineados_con_su_articulo",
            expected,
            f"no hay ningun vector de `{model}` que reembeber",
        )

    try:
        vectors = embedder.embed([text_to_embed(a, variant) for a in articles])
    except Exception as error:  # noqa: BLE001
        return _not_checked(
            "vectores_alineados_con_su_articulo",
            expected,
            f"no se pudo reembeber ({type(error).__name__}: {error})",
        )

    misaligned: list[str] = []
    worst = 1.0
    for article, vector in zip(articles, vectors, strict=True):
        distance = session.scalar(
            select(ArticleEmbedding.vector.cosine_distance(vector)).where(
                ArticleEmbedding.article_id == article.id,
                ArticleEmbedding.model == model,
            )
        )
        cosine = 1.0 - float(distance)
        worst = min(worst, cosine)
        if cosine < MINIMUM_COSINE:
            misaligned.append(
                f"articulo {article.id} (norma {article.law_id}, num {article.number!r}) "
                f"coseno {cosine:.4f}"
            )

    return Invariant(
        name="vectores_alineados_con_su_articulo",
        expected=expected,
        found=(
            f"{len(misaligned)} desalineados de {len(articles)} "
            f"(peor coseno {worst:.4f})"
            + (f": {'; '.join(misaligned[:SAMPLE])}" if misaligned else "")
        ),
        verdict=Verdict.OK if not misaligned else Verdict.IT_FAILS,
        detail=(
            "Un desplazamiento de lote deja el conteo exacto y la biyeccion intacta: "
            "ninguna comprobacion solo-SQL lo ve, y la mitad vectorial de la busqueda "
            "devuelve el articulo equivocado en todas las consultas."
        ),
    )


def _active_embedder():
    import inspect

    from leyes_pe.config import Config
    from leyes_pe.retrieval.embeddings import Bgem3Embedder
    from leyes_pe.retrieval.hybrid import search_hybrid

    variant = inspect.signature(search_hybrid).parameters["variant"].default
    return Bgem3Embedder(Config()), variant


def _not_checked(name: str, expected: str, reason: str) -> Invariant:
    return Invariant(
        name=name,
        expected=expected,
        found=f"no se pudo comprobar: {reason}",
        verdict=Verdict.NOT_CHECKED,
    )


def schema_invariants(session: Session, root: Path | None = None) -> list[Invariant]:
    root = root or REPOSITORY_ROOT
    ini = root / "alembic.ini"
    expected_revision = "la revision de la base == la cabeza de `migrations/`"
    expected_check = "`alembic check`: sin operaciones pendientes"

    if not ini.is_file():
        reason = f"no existe {ini}"
        return [
            _not_checked("revision_de_alembic", expected_revision, reason),
            _not_checked("esquema_sin_cambios_pendientes", expected_check, reason),
        ]

    import io

    from alembic.config import Config as ConfigAlembic
    from alembic.script import ScriptDirectory

    settings = ConfigAlembic(str(ini), stdout=io.StringIO())
    heads = ScriptDirectory.from_config(settings).get_heads()

    try:
        in_the_database = session.scalars(sql_text("SELECT version_num FROM alembic_version")).all()
    except Exception as error:  # noqa: BLE001
        session.rollback()
        invariant_revision = _not_checked(
            "revision_de_alembic",
            expected_revision,
            f"no se pudo leer `alembic_version` ({type(error).__name__})",
        )
    else:
        match_up = sorted(in_the_database) == sorted(heads)
        invariant_revision = Invariant(
            name="revision_de_alembic",
            expected=f"la base en {', '.join(sorted(heads)) or 'ninguna cabeza'}",
            found=", ".join(sorted(in_the_database)) or "ninguna revision",
            verdict=Verdict.OK if match_up else Verdict.IT_FAILS,
        )

    return [invariant_revision, _check_autogenerate(settings, expected_check)]


def _check_autogenerate(settings, expected: str) -> Invariant:
    import io
    from contextlib import redirect_stderr, redirect_stdout

    from alembic import command
    from alembic.util.exc import AutogenerateDiffsDetected

    noise = io.StringIO()
    try:
        with redirect_stdout(noise), redirect_stderr(noise):
            command.check(settings)
    except AutogenerateDiffsDetected as differences:
        return Invariant(
            name="esquema_sin_cambios_pendientes",
            expected=expected,
            found=str(differences).replace("\n", " "),
            verdict=Verdict.IT_FAILS,
        )
    except Exception as error:  # noqa: BLE001
        return _not_checked(
            "esquema_sin_cambios_pendientes",
            expected,
            f"{type(error).__name__}: {error}",
        )
    return Invariant(
        name="esquema_sin_cambios_pendientes",
        expected=expected,
        found="sin operaciones pendientes",
        verdict=Verdict.OK,
    )


def _group_items(session: Session, column) -> dict[str, int]:
    return {
        key: how_many
        for key, how_many in session.execute(
            select(type_coerce(column, String), func.count()).group_by(column)
        ).all()
    }


def reference_values(session: Session, active_model: str) -> dict[str, int]:
    from leyes_pe.validity.graph import census_repeals

    values: dict[str, int] = {}

    values["articulos"] = session.scalar(select(func.count()).select_from(Article)) or 0
    values["normas"] = session.scalar(select(func.count()).select_from(Law)) or 0

    by_text = _group_items(session, Law.text_status)
    values["normas_con_texto"] = by_text.get(TextStatus.AVAILABLE.value, 0)

    citable = session.scalar(
        select(func.count())
        .select_from(Law)
        .where(
            Law.text_status == TextStatus.AVAILABLE,
            Law.kind != UNIDENTIFIED_KIND,
        )
    )
    values["identidades_citables_con_texto"] = citable or 0
    values["normas_no_identificadas"] = (
        session.scalar(select(func.count()).select_from(Law).where(Law.kind == UNIDENTIFIED_KIND))
        or 0
    )

    by_status = _group_items(session, Article.status)
    for status in ArticleStatus:
        values[f"articulos_{status.value}"] = by_status.get(status.value, 0)

    values["fechas_vigencia_desde"] = (
        session.scalar(
            select(func.count()).select_from(Article).where(Article.in_force_from.is_not(None))
        )
        or 0
    )
    values["fechas_vigencia_hasta"] = (
        session.scalar(
            select(func.count()).select_from(Article).where(Article.in_force_until.is_not(None))
        )
        or 0
    )

    values["descartes_por_choque"] = (
        session.scalar(select(func.count()).select_from(DiscardByClash)) or 0
    )

    values["relaciones"] = session.scalar(select(func.count()).select_from(Relation)) or 0
    by_kind = _group_items(session, Relation.kind)
    for kind in RelationKind:
        values[f"relaciones_{kind.value}"] = by_kind.get(kind.value, 0)

    values["hechos"] = session.scalar(select(func.count()).select_from(ValidityFact)) or 0
    by_action = _group_items(session, ValidityFact.action)
    for action in ValidityAction:
        values[f"hechos_{action.value}"] = by_action.get(action.value, 0)

    for key, how_many in census_repeals(session).items():
        values[f"derogaciones_{key}"] = how_many

    by_model = session.execute(
        select(ArticleEmbedding.model, func.count())
        .group_by(ArticleEmbedding.model)
        .order_by(ArticleEmbedding.model)
    ).all()
    for key, how_many in by_model:
        values[f"embeddings/{key}"] = how_many

    if values.get(f"embeddings/{active_model}"):
        values["vectores_distintos_del_modelo_activo"] = (
            session.scalar(
                sql_text(
                    "SELECT count(DISTINCT (vector::real[])[1:4]) FROM articulo_embedding "
                    "WHERE modelo = :modelo"
                ),
                {"modelo": active_model},
            )
            or 0
        )

    return values


def compare_with_the_database(
    values: dict[str, int], base: dict[str, int] | None
) -> list[Reference]:
    base = base or {}
    names = sorted(set(values) | set(base))
    return [Reference(name=name, current=values.get(name), base=base.get(name)) for name in names]


_TOML_ESCAPES = str.maketrans({"\\": "\\\\", '"': '\\"'})

_SIMPLE_KEY = re.compile(r"^[A-Za-z0-9_-]+$")


def _toml_key(name: str) -> str:
    if _SIMPLE_KEY.match(name):
        return name
    return '"' + name.translate(_TOML_ESCAPES) + '"'


def _whole(raw: dict) -> tuple[dict[str, int], dict[str, str]]:
    good: dict[str, int] = {}
    discarded: dict[str, str] = {}
    for key, value in raw.items():
        if isinstance(value, bool) or not isinstance(value, int):
            discarded[str(key)] = f"{type(value).__name__} {value!r}, se esperaba un entero"
        else:
            good[str(key)] = value
    return good, discarded


def load_baseline(route: Path = BASELINE_PATH) -> Baseline | None:
    if not route.is_file():
        return None
    try:
        with route.open("rb") as file_path:
            raw = tomllib.load(file_path)
    except (tomllib.TOMLDecodeError, OSError, UnicodeDecodeError) as error:
        raise UnreadableBaseline(f"{route}: {type(error).__name__}: {error}") from error
    if not isinstance(raw.get("valores", {}), dict):
        raise UnreadableBaseline(f"{route}: la seccion [valores] no es una tabla")
    meta = raw.get("meta", {})
    values, discarded = _whole(raw.get("valores", {}))
    return Baseline(
        date_value=str(meta.get("fecha", "")),
        commit=str(meta.get("commit", "")),
        values=values,
        registered=dict(raw.get("registrados", {})),
        discarded=discarded,
    )


def write_baseline(
    route: Path,
    values: dict[str, int],
    date_value: str,
    commit: str,
    registered: dict[str, int] | None = None,
) -> None:
    lines = [
        "# Linea base de `leyes doctor`. Cifras que cambian LEGITIMAMENTE cuando el",
        "# corpus mejora: el comando reporta la deriva contra esto y NO falla por",
        "# moverse. Lo que si falla son los invariantes, que no viven aqui.",
        "#",
        "# Se reescribe solo con `leyes doctor --fijar`, nunca en una pasada normal:",
        "# una base que se actualiza sola no es una base, es un espejo.",
        "",
        "[meta]",
        f'fecha = "{date_value}"',
        f'commit = "{commit}"',
        "",
        "[valores]",
    ]
    lines += [f"{_toml_key(name)} = {values[name]}" for name in sorted(values)]
    lines += [
        "",
        "# Cifras que NO se derivan de la base de datos: las produce `leyes ingerir`",
        "# leyendo los 155 PDFs, y recalcularlas aqui costaria minutos. Se guardan",
        "# para que quede constancia de cuanto valian y cuando; `doctor` las imprime",
        "# SIN delta, porque no las ha medido. Un delta calculado contra algo que no",
        "# se ha vuelto a medir seria una medicion inventada.",
        "#",
        "# `--fijar` las CONSERVA tal cual, nunca las recalcula. Se editan a mano,",
        "# que es lo correcto para una cifra medida con otra herramienta",
        "# (medicion sobre 27.660 articulos).",
        "[registrados]",
    ]
    registered = registered or {}
    lines += [f"{_toml_key(name)} = {registered[name]}" for name in sorted(registered)]
    route.parent.mkdir(parents=True, exist_ok=True)
    route.write_text("\n".join(lines) + "\n", encoding="utf-8")


@dataclass(frozen=True)
class Diagnostics:
    invariants: list[Invariant]
    references: list[Reference]
    registered: dict[str, int]
    base: Baseline | None
    notices: tuple[str, ...] = ()
    no_database_reason: str = ""
    deep: bool = False

    @property
    def they_fail(self) -> list[Invariant]:
        return [i for i in self.invariants if i.verdict is Verdict.IT_FAILS]

    @property
    def not_checked_ones(self) -> list[Invariant]:
        return [i for i in self.invariants if i.verdict is Verdict.NOT_CHECKED]

    @property
    def drifts(self) -> list[Reference]:
        return [r for r in self.references if r.delta != 0]

    @property
    def exit_code(self) -> int:
        if self.they_fail:
            return 1
        if self.not_checked_ones:
            return 2
        return 0

    @property
    def verdict(self) -> str:
        if self.they_fail:
            return (
                f"CORPUS ROTO: {len(self.they_fail)} de {len(self.invariants)} invariantes fallan"
            )
        if self.not_checked_ones:
            return (
                f"INCOMPLETO: {len(self.invariants) - len(self.not_checked_ones)} de "
                f"{len(self.invariants)} invariantes en pie, "
                f"{len(self.not_checked_ones)} sin comprobar"
            )
        return f"CORPUS SANO: los {len(self.invariants)} invariantes se cumplen"

    def report(self) -> str:
        lines = [self.verdict, ""]
        lines.append(self._notices_report())
        lines.append(f"INVARIANTES ({len(self.invariants)} comprobados; un fallo aqui es un fallo)")
        lines.append("")
        for invariant in self.invariants:
            lines.append(f"  [{invariant.verdict.value:<13}] {invariant.name}")
            lines.append(f"      esperaba:   {invariant.expected}")
            lines.append(f"      encontrado: {invariant.found}")
            if invariant.detail and invariant.verdict is not Verdict.OK:
                lines.append(f"      {invariant.detail}")
        lines.append("")
        lines.append(self._limits_report())
        lines.append(self._references_report())
        lines.append(self._registered_report())
        return "\n".join(lines)

    def _notices_report(self) -> str:
        if not self.notices:
            return ""
        lines = [
            f"AVISOS DEL INSTRUMENTO ({len(self.notices)}; no dicen nada del corpus)",
            "",
        ]
        lines += [f"  - {notice}" for notice in self.notices]
        lines.append("")
        return "\n".join(lines)

    def _limits_report(self) -> str:
        if self.deep:
            alignment = (
                "  - La ALINEACION de cada vector con su articulo SI se ha mirado en esta "
                "pasada (`--profundo`), sobre una MUESTRA: ver el invariante "
                "`vectores_alineados_con_su_articulo` y cuantos articulos dice haber mirado."
            )
        else:
            alignment = (
                "  - La ALINEACION de cada vector con su articulo NO se ha mirado. Los cuatro "
                "invariantes de embeddings (cobertura, norma cero, no colapsados, huella del "
                "texto) se cumplen TODOS con los vectores desplazados una posicion --el fallo "
                "de lote mas comun--: el conteo cuadra, la huella se queda con su fila, la "
                "biyeccion la sostienen la FK y "
                "`uq_embedding_articulo_modelo`, y el numero de vectores distintos no se "
                "mueve. Ninguna comprobacion solo-SQL puede verlo. `leyes doctor --profundo` "
                "reembebe una muestra y exige coseno ~1 contra el vector guardado."
            )
        from_the_pdf = (
            "  - Que el TEXTO de un articulo sea el del PDF. `doctor` solo lee la base de "
            "datos: no abre ningun PDF ni vuelve a parsear nada."
        )
        from_the_caption = (
            "  - Que el texto de un articulo no arrastre el epigrafe del siguiente PEGADO A "
            "LA LINEA DE ARRIBA. `texto_del_articulo_no_lleva_su_epigrafe` compara la ultima "
            "LINEA, y `_normalize_body` une esa linea con la de encima cuando la de "
            "encima no acaba en puntuacion de cierre. Medido sobre los 158 documentos "
            "extraidos: de las 2.502 violaciones que produce el parser anterior a ese "
            "arreglo, este invariante ve 1.732 y se le escapan 770 (el 31 %). No se amplia a "
            "esa forma porque es indistinguible de la cabecera de pagina, que el parser "
            "toma por epigrafe en 433 de 6.864 articulos: ampliarlo dejaria 395 articulos "
            "rojos sobre un corpus correcto, y un rojo permanente se lee como ruido."
        )
        asserted_fingerprint = (
            "  - Que la huella de un vector la escribiera quien lo calculo. "
            "`vectores_del_texto_de_hoy` compara la huella guardada con el texto de HOY: eso "
            "caza el texto que cambio DESPUES de escribirse la huella, y nada mas. Una huella "
            "AFIRMADA sin medir --lo que hacia el relleno de la migracion `3e49ccddbce2`-- "
            "deja el invariante en OK para siempre sobre un vector caducado, y `leyes embeber` "
            "lo cuenta como `ya al dia`. Medido en este corpus: 6 de los 122 articulos de la "
            "norma 112706 tienen un vector que no es el de su texto y su huella dice que si "
            "(peor coseno 0,7734). Solo `--profundo` los ve, y solo los que caigan en la "
            "muestra: con ~0,25 % de filas asi, una muestra de 24 sale limpia el 94 % de las "
            "veces. `leyes doctor --profundo --muestra N` la agranda."
        )
        from_the_note = (
            "  - Que la fecha o la norma de origen anotadas en un hecho de vigencia sean las "
            "que dice la nota. Se comprueba que EXISTA evidencia, no que la evidencia diga "
            "lo que se anoto."
        )
        from_the_validity = (
            "  - Que un articulo derogado no se sirva como `vigente`. Los tres invariantes "
            "de la direccion que dana (`estado_refleja_los_hechos`, "
            "`derogacion_rechazada_protege_texto`, `estado_refleja_las_relaciones`) solo ven "
            "la evidencia que YA esta en `hecho_vigencia` y en `relacion`. Son ciegos a: la "
            "nota que `extract_notes` no lee (13,3 % de las marcas del corpus, medido); la "
            "fila que conserva SOLO su epigrafe o un resto minimo --18 de los 145 candidatos "
            "de hoy dejan entre 1 y 120 caracteres, 14 de ellos una comilla de cierre "
            "suelta-- que `derogacion_rechazada_protege_texto` NO marca a proposito, porque "
            "exige que no quede nada; el ambito que la nota no nombra, que se lee como "
            "ignorancia y no como certeza (son los 2 que ese invariante marca hoy y que se "
            "dejan sin arreglar a sabiendas); y toda la accion `modificado`, que no tiene "
            "invariante en esta direccion. Tampoco dicen que una derogacion sea "
            "juridicamente cierta: dicen que el estado del corpus no corresponde con la "
            "evidencia que el corpus tiene."
        )
        lines = ["LO QUE ESTE COMANDO NO COMPRUEBA (y el veredicto de arriba no cubre)", ""]
        lines += [
            alignment,
            asserted_fingerprint,
            from_the_pdf,
            from_the_caption,
            from_the_note,
            from_the_validity,
            "",
        ]
        return "\n".join(lines)

    def _references_report(self) -> str:
        if not self.references:
            return ""
        if self.base is None:
            provenance = "  Sin línea base con la que comparar: no hay contra qué medir." + (
                f" {self.no_database_reason}"
                if self.no_database_reason
                else " `leyes doctor --fijar` la crea."
            )
        else:
            provenance = (
                f"  Línea base: {self.base.date_value}, commit {self.base.commit}"
                f"    con deriva: {len(self.drifts)}"
            )
        header = [
            f"VALORES DE REFERENCIA ({len(self.references)}; reportan deriva, NO fallan)",
            "",
            provenance,
            "",
        ]
        rows = [f"  {'valor':<44} {'actual':>10} {'base':>10} {'delta':>10}"]
        rows.append(f"  {'-' * 44} {'-' * 10} {'-' * 10} {'-' * 10}")
        for reference in self.references:
            current = "—" if reference.current is None else str(reference.current)
            base = "—" if reference.base is None else str(reference.base)
            if reference.delta is None:
                delta = "NUEVO" if reference.base is None else "YA NO"
            else:
                delta = f"{reference.delta:+d}"
            rows.append(f"  {reference.name:<44} {current:>10} {base:>10} {delta:>10}")
        return "\n".join(header + rows)

    def _registered_report(self) -> str:
        if not self.registered:
            return ""
        lines = [
            "",
            "REGISTRADOS, NO MEDIDOS AQUÍ (los produce `leyes ingerir` leyendo los PDFs)",
            "",
        ]
        for name in sorted(self.registered):
            lines.append(f"  {name:<44} {self.registered[name]!s:>10}   (sin delta)")
        lines.append(
            "  `doctor` no los recalcula: derivarlos exige releer los 155 PDFs. Un delta "
            "contra algo no medido sería una medición inventada."
        )
        return "\n".join(lines)


def active_model(config=None) -> str:
    import inspect

    from leyes_pe.config import Config
    from leyes_pe.retrieval.embeddings import Bgem3Embedder, model_key
    from leyes_pe.retrieval.hybrid import search_hybrid

    variant = inspect.signature(search_hybrid).parameters["variant"].default
    return model_key(Bgem3Embedder(config or Config()), variant)


def diagnose(
    session: Session,
    *,
    baseline_path: Path = BASELINE_PATH,
    root: Path | None = None,
    deep: bool = False,
    sample: int = DEEP_SAMPLE,
) -> Diagnostics:
    active = active_model()
    notices: list[str] = []

    invariants = [
        *database_invariants(session, active),
        *schema_invariants(session, root=root),
    ]
    if deep:
        invariants.append(vector_alignment(session, active, sample=sample))

    base: Baseline | None = None
    no_database_reason = ""
    try:
        base = load_baseline(baseline_path)
    except UnreadableBaseline as error:
        no_database_reason = "El fichero esta pero no se puede leer; hay que arreglarlo a mano."
        notices.append(f"Linea base ilegible: {error}. No se compara ninguna deriva.")
    if base is not None and base.discarded:
        detail = "; ".join(f"{k} = {v}" for k, v in sorted(base.discarded.items()))
        notices.append(
            f"{len(base.discarded)} claves de la linea base no son enteros y se han "
            f"dejado fuera de la comparacion: {detail}"
        )

    try:
        values = reference_values(session, active)
    except Exception as error:  # noqa: BLE001
        session.rollback()
        notices.append(
            f"Los valores de referencia no se pudieron calcular "
            f"({type(error).__name__}: {error}). Los invariantes de arriba SI se calcularon."
        )
        references: list[Reference] = []
    else:
        references = compare_with_the_database(values, base.values if base else None)

    return Diagnostics(
        invariants=invariants,
        references=references,
        registered=base.registered if base else {},
        base=base,
        notices=tuple(notices),
        no_database_reason=no_database_reason,
        deep=deep,
    )
