"""Decide si una repregunta necesita la conversación anterior."""

from __future__ import annotations

import re
import unicodedata

from leyes_pe.engine import Judge

_CONNECTORS = frozenset({"y", "e", "o", "pero", "entonces"})

_PREVIOUS_MAX = 200

_MAX_TOPIC_WORDS = 6

_GREETINGS = frozenset(
    {
        "hola", "buenas", "buenos dias", "buenas tardes", "buenas noches",
        "hola buenas", "hola buenos dias", "gracias", "muchas gracias",
        "adios", "chau",
    }
)  # fmt: skip

_EMPTY = frozenset(
    """a al algo alguien alguna algun algunas algunos ante antes aqui asi aun aunque bajo bien
    cada como con contra cual cuales cualquier cuando cuanta cuantas cuanto cuantos de
    debe deben debo del desde dice dicen donde dos e el ella ellas ellos en entonces entre
    era eres es esa esas ese eso esos esta estas este esto estos fue ha han hace hacer
    hacia hasta hay la las le les lo los mas me mi mis mucho muy nada ni no nos o otra
    otras otro otros para paso pasa pero por porque pues que quien quienes se sea segun
    ser si sin sobre solo son soy su sus tal tambien tan te tener tengo tiene tienen toda
    todas todo todos tras tu tus u un una unas uno unos usted va ver y ya yo puede pueden
    puedo existe existen significa""".split()  # noqa: SIM905
)

_STARTUPS = frozenset(
    """y e o u pero entonces tambien ademas si con sin en por para segun como cuando donde cual
    cuales que quien quienes cuanto cuanta cuantos cuantas el la los las lo un una unos
    unas su sus mi mis ese esa esos esas eso este esta estos estas esto aquel aquella otro
    otra otros otras mas menos no ni ya ahora solo se me te le les nos es son era fue hay
    a al ante desde hasta""".split()  # noqa: SIM905
)

_POINT_OUT = frozenset(
    """eso esa ese esos esas esto este esta estos estas anterior anteriores siguiente siguientes
    mismo misma mismos mismas dicho dicha ahi alli otro otra otros otras mas menos mejor
    puedo puede pueden podria debo debe deben deberia tengo tiene tienen hay es son seria
    sera corresponde aplica aplican explica explicame explicalo resume resumelo resumen
    dame dime continua sigue detalla amplia aclara""".split()  # noqa: SIM905
)

_ATTRIBUTES = frozenset(
    """articulo articulos base caso casos causas clase clases concepto consecuencia consecuencias
    costo costos definicion derecho derechos detalle detalles dia dias diferencia
    diferencias documento documentos edad efecto efectos ejemplo ejemplos etapas excepcion
    excepciones fecha fechas forma formas fuente fuentes importe inciso incisos legal
    legales ley limite limites maximo maximos menor menores mes meses minimo minimos monto
    montos multa multas norma normas numeral obligacion obligaciones ano anos pago pagos
    parrafo paso pasos pena penas plazo plazos porcentaje procedimiento procedimientos
    prueba pruebas requisito requisitos responsable responsables sancion sanciones tipo
    tipos tramite tramites vigencia vigente uno dos tres cuatro cinco seis siete ocho
    nueve diez""".split()  # noqa: SIM905
)

_LAW = (
    r"(?:ley|decreto\s+(?:legislativo|supremo|ley|de\s+urgencia)|d\.?\s*leg\.?|d\.?\s*s\.?"
    r"|d\.?\s*u\.?|resolucion(?:\s+\w+){0,2})\s*(?:n\s*[.°ºo]*\s*)?\d{2,}"
)
_ARTICLE_OF = (
    r"art(?:iculo|\.)?\s*\d+\S*\s+(?:de\s+la|del|de)\s+(?:codigo|constitucion|ley|decreto|tuo)\b"
)
_WHOLE_CITATION = re.compile(rf"\b(?:{_LAW}|{_ARTICLE_OF})")


def _flat(text: str) -> str:
    without_accents = "".join(
        c for c in unicodedata.normalize("NFD", text.lower()) if unicodedata.category(c) != "Mn"
    )
    return re.sub(r"\s+", " ", without_accents).strip()


def _words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+(?:-[a-z0-9]+)*", _flat(text))


def _with_content(text: str) -> list[str]:
    return [p for p in _words(text) if p not in _EMPTY and (len(p) > 2 or p.isdigit())]


def stands_alone(question: str) -> bool:
    words = _words(question)
    if not words:
        return False
    if " ".join(words) in _GREETINGS:
        return True
    if words[0] in _CONNECTORS:
        return False
    if any(p in _POINT_OUT for p in words):
        return False
    if _WHOLE_CITATION.search(_flat(question)):
        return True
    if "?" in question or words[0] in _STARTUPS or len(words) > _MAX_TOPIC_WORDS:
        return False
    return any(p not in _ATTRIBUTES for p in _with_content(question))


def keeps_what_was_asked(question: str, rewritten: str) -> bool:
    own_rows = [p for p in _with_content(question) if p not in _POINT_OUT]
    if not own_rows:
        return True
    roots = {p[:5] for p in _words(rewritten)}
    remaining = sum(1 for p in own_rows if p[:5] in roots)
    return remaining * 2 >= len(own_rows)


def _citations(text: str) -> set[str]:
    flat = _flat(text)
    articles = re.findall(r"\barts?(?:iculos?|\.)?\s*(\d+)", flat)
    laws = [re.sub(r"\D*(\d+)$", r"\1", m.group()) for m in re.finditer(_LAW, flat)]
    return {*articles, *laws}


def adds_a_citation(question: str, rewritten: str) -> bool:
    words = _words(question)
    if not words or words[0] in _CONNECTORS or any(p in _POINT_OUT for p in words):
        return False
    own_rows = [p for p in _with_content(question) if p not in _ATTRIBUTES]
    return len(own_rows) >= 2 and bool(_citations(rewritten) - _citations(question))


def is_reliable(question: str, rewritten: str) -> bool:
    answers = "?" in question and "?" not in rewritten
    return (
        not answers
        and keeps_what_was_asked(question, rewritten)
        and not adds_a_citation(question, rewritten)
    )


def _brings_the_topic(question: str, rewritten: str, previous: tuple[str, str]) -> bool:
    before = {p[:5] for text in previous for p in _with_content(text)}
    its = {p[:5] for p in _with_content(question)}
    return any(p[:5] in before and p[:5] not in its for p in _with_content(rewritten))


def resolve(
    question: str, history: list[tuple[str, str]], *, judge: Judge
) -> tuple[str, str | None]:
    if not history or stands_alone(question):
        return question, None
    rewritten = judge.rewrite(question, history)
    if not is_reliable(question, rewritten):
        rewritten = question
    if (
        _CONNECTORS.intersection(_words(question)[:1])
        and len(history[-1][0]) <= _PREVIOUS_MAX
        and not _brings_the_topic(question, rewritten, history[-1])
    ):
        rewritten = f"{history[-1][0]} {question}"
    return rewritten, rewritten
