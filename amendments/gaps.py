"""Busca cambios publicados que el PDF consolidado no recogió."""

import argparse
import json
import re
import sys
import unicodedata
from collections import Counter, defaultdict
from datetime import UTC, date, datetime
from pathlib import Path

import gazette
import httpx
from sqlalchemy import create_engine
from sqlalchemy import text as sql_text
from sqlalchemy.orm import Session

from leyes_pe.config import Config

OF_STATUTE_RANK = ("LEY", "DECRETO LEGISLATIVO", "DECRETO DE URGENCIA")
WITH_RANK_OF_LAW = (*OF_STATUTE_RANK, "DECRETO LEY", "CONSTITUCION POLITICA DEL PERU")
ORIGINAL = {
    ("DECRETO SUPREMO", "006-2026-JUS"): ("LEY", "27444"),
    ("DECRETO SUPREMO", "017-93-JUS"): ("DECRETO LEGISLATIVO", "767"),
    ("RESOLUCION MINISTERIAL", "010-93-JUS"): ("DECRETO LEGISLATIVO", "768"),
    ("DECRETO SUPREMO", "133-2013-EF"): ("DECRETO LEGISLATIVO", "816"),
    ("DECRETO SUPREMO", "156-2004-EF"): ("DECRETO LEGISLATIVO", "776"),
    ("DECRETO SUPREMO", "018-2008-JUS"): ("LEY", "26979"),
    ("DECRETO SUPREMO", "021-2019-JUS"): ("LEY", "27806"),
    ("DECRETO SUPREMO", "011-2019-JUS"): ("LEY", "27584"),
    ("DECRETO SUPREMO", "001-97-TR"): ("DECRETO LEGISLATIVO", "650"),
    ("DECRETO SUPREMO", "003-97-TR"): ("DECRETO LEGISLATIVO", "728"),
    ("DECRETO SUPREMO", "007-2002-TR"): ("DECRETO LEGISLATIVO", "854"),
    ("DECRETO SUPREMO", "010-2003-TR"): ("DECRETO LEY", "25593"),
    ("DECRETO SUPREMO", "013-2013-PRODUCE"): ("LEY", "28015"),
    ("DECRETO SUPREMO", "003-2021-JUS"): ("DECRETO LEGISLATIVO", "654"),
    ("DECRETO SUPREMO", "004-2020-MIMP"): ("LEY", "30364"),
    ("DECRETO SUPREMO", "001-2026-PRODUCE"): ("DECRETO LEGISLATIVO", "85"),
    ("DECRETO SUPREMO", "016-2009-MTC"): ("DECRETO SUPREMO", "033-2001-MTC"),
    ("NO IDENTIFICADA", "EP-51-2"): ("DECRETO SUPREMO", "012-2001-PE"),
}
NAMES = {
    ("DECRETO LEGISLATIVO", "635"): r"codigo penal(?! militar)",
    ("DECRETO LEGISLATIVO", "957"): r"codigo procesal penal",
    ("DECRETO LEGISLATIVO", "295"): r"codigo civil",
    ("RESOLUCION MINISTERIAL", "010-93-JUS"): r"codigo procesal civil",
    ("DECRETO SUPREMO", "133-2013-EF"): r"codigo tributario",
    ("DECRETO SUPREMO", "003-2021-JUS"): r"codigo de ejecucion penal",
    ("LEY", "27337"): r"codigo de los ninos y adolescentes",
    ("LEY", "29571"): r"codigo de proteccion y defensa del consumidor",
    ("CONSTITUCION POLITICA DEL PERU", "1993"): r"constitucion politica del",
}
WITH_ACCENTS = {
    ("DECRETO LEGISLATIVO", "635"): '"código penal"',
    ("DECRETO LEGISLATIVO", "957"): '"código procesal penal"',
    ("DECRETO LEGISLATIVO", "295"): '"código civil"',
    ("RESOLUCION MINISTERIAL", "010-93-JUS"): '"código procesal civil"',
    ("DECRETO SUPREMO", "133-2013-EF"): '"código tributario"',
    ("DECRETO SUPREMO", "003-2021-JUS"): '"código de ejecución penal"',
    ("LEY", "27337"): '"código de los niños y adolescentes"',
    ("LEY", "29571"): '"código de protección y defensa del consumidor"',
}
CHANGES = re.compile(
    r"modific|incorpor|derog|sustituy|sin efecto|precis|adecu|texto unico ordenado|reglament"
)
OF_PROCEDURE = re.compile(
    r"transferencia|credito|estado de emergencia|declara|autoriza|ratifica|endeudamiento|nombra"
    r"|prorroga|valor(?:es)? unitarios|valor de la u|indices|expropia|donacion|politica nacional"
    r"|\bplan\b|estrategia|arancel|escala|monto|convenio|acuerdo|contrato|concesion|consulado"
    r"|texto unico de procedimientos|\btupa\b|presupuesto|categoriz|reconoce|bonificacion"
    r"|aguinaldo|zona reservada|cuadro|organizacion y funciones|crea[n]? (?:el|la) comision"
)
VERB = re.compile(
    r"\b(?:(?:modifi(?:ca|can|que|quen)|incorpor(?:a|an|e|en)|derog(?:a|an|ue|uen)"
    r"|sustitu(?:ye|yen|ya|yan)|agreg(?:a|an|ue|uen)|adicion(?:a|an|e|en)|inclu(?:ye|yen)"
    r"|suprim(?:a|an|e|en)|restituy(?:a|an|e|en)|reempla(?:za|zan|ce|cen)|dej(?:a|an|e|en))"
    r"(?:se|nse)\b"
    r"|se (?:modifica|incorpora|deroga|sustituye|agrega|adiciona|incluye|suprime|restituye"
    r"|reemplaza|deja)n?\b"
    r"|(?:modificar|incorporar|derogar|sustituir|agregar|adicionar|incluir|suprimir|restituir"
    r"|reemplazar|dejar sin efecto)\b"
    r"|(?:modificacion|incorporacion|derogacion|sustitucion)(?:es)? (?:de|del|al|a)\b)"
)
BROKEN = {
    re.sub("[áéíóúñ]", "\ufffd", p): p
    for p in [
        "artículo",
        "artículos",
        "párrafo",
        "párrafos",
        "capítulo",
        "título",
        "disposición",
        "única",
        "séptima",
        "décima",
        "undécima",
        "duodécima",
        "vigésima",
        "trigésima",
        "decimoséptima",
        "código",
        "constitución",
        "política",
        "república",
        "público",
        "pública",
        "resolución",
        "legislación",
        "modifícase",
        "modifícanse",
        "modifíquese",
        "modifíquense",
        "incorpórase",
        "incorpóranse",
        "incorpórese",
        "incorpórense",
        "derógase",
        "deróganse",
        "deróguese",
        "deróguense",
        "sustitúyase",
        "sustitúyanse",
        "sustitúyese",
        "agrégase",
        "agréganse",
        "agréguese",
        "adiciónase",
        "adiciónanse",
        "adiciónese",
        "inclúyase",
        "inclúyese",
        "suprímase",
        "déjase",
        "déjanse",
        "déjese",
        "déjense",
        "penal",
        "niños",
        "protección",
        "ejecución",
        "tránsito",
    ]
}
RESOLVES = re.compile(
    r"\bdecretan?:|ha dado (?:la|el|los) [a-z ]{0,40}siguientes?|\b(?:se )?resuelven?:|\bresuelve\b"
)
FROM_THE_REGULATION = re.compile(
    r"\breglamentos? (?:general |nacional )?(?:de la |del |de )[^,;]*$"
)
ANOTHER_LAW = re.compile(
    r"\b(?:ley(?:es)?|decretos? (?:legislativos?|supremos?|de urgencia|leyes|ley)|"
    r"resolucion(?:es)? [a-z. ]{0,40})(?:n\.|[^.;\"a-z]|n[°º]){0,8}\d{3,5}[\w./-]*"
)
PURPOSE = re.compile(
    r"\bfinalidad|\ba fin de|\ba efectos?|conformidad|conforme|\bsegun|marco de|acuerdo con"
    r"|en concordancia|en virtud|\bobjeto|establecid|previst|regulad|dispuest|\brefiere"
    r"|\bque (?:modifica|incorpora|deroga|sustituye|aprueba|regula|establece)"
)
OBJ = re.compile(
    r"\W*(?:(?:en|a|de|del|al|el|la|los|las|lo|un|una|unos|dos|tres|cuatro|cinco|"
    r"seis|siete|ocho|nueve|diez|\d+|diversos|varios|sus)\b\W*)*(?:(?:primer|segund|tercer|cuart|"
    r"quint|sext|septim|setim|octav|noven|decim|vigesim|ultim|unic|nuev)[oa]s?\W+)*(?:articul|numeral|literal|"
    r"inciso|parrafo|disposici|capitulo|subcapitulo|titulo|anexo|definici|sumilla|denominaci|"
    r"texto|ley|decreto|codigo|reglamento|norma|resolucion|apendice|cuadro|glosario|tabla|"
    r"apartado|seccion|libro|item|acapite|nota|requisito|tipificaci|siguiente|siguientes|"
    r"redaccion|enunciado|termino|expresion|frase|palabra|epigrafe|constitucion|lineamiento|"
    r"\w+ (?:al|del|de la) (?:articulo|ley|decreto|codigo|reglamento))"
)
COMPOUND = (
    r"(?:decim[ao]|vigesim[ao]|trigesim[ao]) ?"
    r"(?:primer|segund|tercer|cuart|quint|sext|septim|setim|octav|noven)a"
)
UNIT = re.compile(r"\b(articul|numeral|literal|inciso|parrafo|disposicion|capitulo|titulo|anexo)")
NUMBER = r"\d{1,4}(?:[.]\d+)*[°º]?(?:\s?-\s?[a-zñ]\b)?"
ITEMS = re.compile(rf"\barticulos?\s+((?:{NUMBER}|[,;y°ºe]|\s|al?|los?|el|articulos?)+)")
ORDINALS = [
    "unica",
    "primera",
    "segunda",
    "tercera",
    "cuarta",
    "quinta",
    "sexta",
    "septima",
    "octava",
    "novena",
    "decima",
    "undecima",
    "duodecima",
    "decimoprimera",
    "decimosegunda",
    "decimotercera",
    "decimocuarta",
    "decimoquinta",
    "vigesima",
    "trigesima",
]


def flat(t: str) -> str:
    t = t.lower()
    if "\ufffd" in t:
        t = re.sub(r"(?<=\d)\ufffd|\bn\ufffd", lambda m: "°" if len(m[0]) == 1 else "n°", t)
        t = re.sub(r"[\w\ufffd]+", lambda m: BROKEN.get(m[0], m[0]), t)
    t = re.sub("(ﬁ|ﬂ) ?", lambda m: {"ﬁ": "fi", "ﬂ": "fl"}[m[1]], t)
    t = re.sub(r"-\n(?=[a-záéíóúñ])", "", t)
    t = unicodedata.normalize("NFD", t.replace("ñ", "\0"))
    t = "".join(c for c in t if not unicodedata.combining(c)).replace("\0", "ñ")
    t = re.sub(r"[“”«»\"]", '"', t).replace("–", "-").replace("‑", "-")
    return re.sub(r"\s+", " ", t)


def citation(kind: str, number: str) -> str:
    if kind == "LEY":
        return rf"\bley(?:es)?\b(?:n\.|[^.;\"]){{0,12}}?\b0*{re.escape(number)}(?![\d-])"
    if kind in ("DECRETO LEGISLATIVO", "DECRETO LEY"):
        name = r"(?:decretos? legislativos?|d\. ?leg\.?|d\. ?l\.?|decretos? ley(?:es)?)"
        return rf"\b{name}(?:n\.|[^.;\"]){{0,8}}?\b{re.escape(number)}(?![\d-])"
    parts = re.split(r"[-/ ]", flat(number))
    parts[0] = parts[0].lstrip("0") or "0"
    return r"\b0*" + r"\s?[-/]\s?".join(re.escape(p) for p in parts) + r"\b"


MONTHS = "enero febrero marzo abril mayo junio julio agosto setiembre octubre noviembre diciembre"
MONTH_NUMBER = {m: i for i, m in enumerate(MONTHS.split(), 1)} | {"septiembre": 9}


def note_dates(flat_text: str) -> list[date]:
    return [
        date(int(a), MONTH_NUMBER[m], int(d))
        for d, m, a in re.findall(
            r"publicad[oa]s? (?:en (?:la )?edicion extraordinaria )?el (\d{1,2}) de ([a-z]+) "
            r"(?:de |del )?(\d{4})",
            flat_text,
        )
        if m in MONTH_NUMBER and 1 <= int(d) <= 31
    ]


STATUSES = ["consta", "cambio posterior", "no está", "SIN NOTA"]


class Target:
    def __init__(self, row, articles, notes):
        self.key = (row.kind, row.number)
        self.document, self.consolidated = row.document, row.consolidated
        self.articles = {self.unlock_key(n): flat(t) for n, t in articles}
        self.everything = " ".join(self.articles.values())
        self.notes = notes
        citations = [citation(*self.key)] if row.kind != "CONSTITUCION POLITICA DEL PERU" else []
        if self.key in ORIGINAL:
            citations.append(citation(*ORIGINAL[self.key]))
        if self.key in NAMES:
            citations.append(NAMES[self.key])
        self.pattern = re.compile("|".join(f"(?:{c})" for c in citations))
        self.is_equivalent: dict[str, str] = {}
        if self.key in ORIGINAL:
            from_the_original = citation(*ORIGINAL[self.key])
            for own, t in self.articles.items():
                for m in re.finditer(
                    r"(?:\(articulo|texto segun el articulo) (\d+(?:[.-][a-z])?)\b[^()]{0,40}?"
                    rf"(?:en|de|del) (?:el |la )?(?:{from_the_original})",
                    t,
                ):
                    self.is_equivalent.setdefault(m[1].replace(".", "-"), own)
        year = re.match(r"\d+-(\d{2,4})-", row.number)
        self.since = int(year[1]) if year else 0
        if 0 < self.since < 100:
            self.since += 1900

    @staticmethod
    def unlock_key(number: str) -> str:
        return uniform_ordinal(re.sub(r"[°º\s]", "", flat(number)))

    def names_it(self, flat_text: str, kind: str, number: str) -> bool:
        return re.search(citation(kind, number), flat_text) is not None

    def _equivalents(self, unit: str) -> tuple[str, ...]:
        candidate_rows = [unit, self.is_equivalent.get(unit, unit)]
        prefix, _, rest = unit.partition("-")
        if rest and not any(u in self.articles for u in candidate_rows):
            for other in SIBLING_PREFIXES.get(prefix, ()):
                candidate_rows.append(f"{other}-{rest}")
        return tuple(dict.fromkeys(candidate_rows))

    def text(self, unit: str) -> str:
        return " ".join(self.articles.get(u, "") for u in self._equivalents(unit))

    def status(self, unit: str, kind: str, number: str, date_value: date) -> str:
        return min(
            (self._status(u, kind, number, date_value) for u in self._equivalents(unit)),
            key=STATUSES.index,
        )

    def _status(self, unit: str, kind: str, number: str, date_value: date) -> str:
        if unit not in self.articles:
            return "no está"
        if self.names_it(self.articles[unit], kind, number):
            return "consta"
        dates = [*self.notes.get(unit, ()), *note_dates(self.articles[unit])]
        if any(f and f >= date_value for f in dates):
            return "cambio posterior"
        return "SIN NOTA"


SIBLING_PREFIXES = {
    "dct": ("dt", "dc"),
    "dcf": ("df", "dc"),
    "dcm": ("dm", "dc"),
    "dcd": ("dd", "dc"),
    "dt": ("dct",),
    "df": ("dcf",),
    "dm": ("dcm",),
    "dd": ("dcd",),
    "dc": ("dcf", "dct", "dcm", "dcd"),
}


def uniform_ordinal(o: str) -> str:
    o = re.sub(r"\s", "", o).replace("decimo", "decima").replace("setima", "septima")
    return {"undecima": "decimaprimera", "duodecima": "decimasegunda"}.get(o, o)


def units(fragment: str) -> list[str]:
    seen: dict[str, None] = {}
    for m in ITEMS.finditer(fragment):
        for n in re.findall(NUMBER, m[1]):
            seen.setdefault(re.sub(r"[°º\s]", "", n).split(".")[0])
    for m in re.finditer(
        rf"\b((?:(?:{COMPOUND}|{'|'.join(ORDINALS)})[ ,y]*)+)(?:disposicion(?:es)? )?"
        r"(?:disposicion(?:es)? )?(?:complementarias? )?(finale?s?|transitorias?|modificatorias?)",
        fragment,
    ):
        acronym = {"f": "dcf", "t": "dct", "m": "dcm"}[m[2][0]]
        for o in re.findall(rf"{COMPOUND}|\w+", m[1]):
            if o in ORDINALS or re.fullmatch(COMPOUND, o):
                seen.setdefault(f"{acronym}-{uniform_ordinal(o)}")
    return list(seen)


def operative_part(flat_text: str) -> str:
    m = RESOLVES.search(flat_text)
    return flat_text[m.end() :] if m else flat_text


def already_says_so(operative: str, unit: str, in_the_database: str) -> float | None:
    groups = []
    for m in re.finditer(rf'"[^a-z0-9"]*(?:articulo )?{re.escape(unit)}[°º]?\s?[.:-]', operative):
        new_one = re.split(r'"|\barticulo [\d°º]+(?:-[a-zñ])?[.]? ?-', operative[m.end() :][:6000])[
            0
        ]
        words = re.findall(r"[a-zñ0-9\ufffd]+", new_one)
        groups += [
            " ".join(g)
            for g in zip(*(words[i:] for i in range(4)), strict=False)
            if not any("\ufffd" in p for p in g)
        ]
    if len(groups) < 5:
        return None
    base = " ".join(re.findall(r"[a-zñ0-9]+", in_the_database))
    return sum(g in base for g in groups) / len(groups)


def with_their_names(whole: str, target: Target) -> re.Pattern:
    number = target.pattern.pattern
    names = set()
    for m in re.finditer(
        rf"\b((?:codigo|reglamento|ley|texto unico ordenado|lineamientos|estatuto)\b[^,.;\"()]{{6,130}}),?"
        rf" (?:aprobad[oa]|promulgad[oa]) (?:por|mediante|con) (?:el |la )?(?:{number})",
        whole,
    ):
        names.add(m[1])
    for m in re.finditer(
        rf"(?:{number})[,(\s-]{{1,4}}((?:ley|codigo)\b[^,.;\"()\d]{{8,130}}?)(?=[,.;\"()]| y )",
        whole,
    ):
        names.add(m[1])
    for m in re.finditer(
        rf"(?:{number})[^.;]{{0,60}}?en adelante,? \"?(?:el|la|los) ([a-z ]{{6,60}})", whole
    ):
        names.add(m[1].strip())
    own_ones = [re.escape(n) for n in names if not ANOTHER_LAW.search(n) and " articulo" not in n]
    return re.compile("|".join([number, *(rf"\b{n}\b" for n in own_ones)]))


def in_the_title(summary: str, pattern: re.Pattern, is_decree: bool) -> bool:
    c = pattern.search(summary)
    if not c or not re.search(r"modific|incorpor|derog|sustituy|sin efecto", summary[: c.start()]):
        return False
    return is_decree or not FROM_THE_REGULATION.search(summary[: c.start()][-90:])


def clauses(
    operative: str, target: Target, pattern: re.Pattern | None = None
) -> list[tuple[str, list[str]]]:
    pattern = pattern or target.pattern
    located_rows = []
    for c in pattern.finditer(operative):
        before = operative[max(0, c.start() - 900) : c.start()]
        before = re.split(r'"|\barticulo [\d°º]+[.]? ?-(?![a-zñ]\b)|;', before)[-1]
        verbs = list(VERB.finditer(before))
        if not verbs:
            continue
        v = verbs[-1]
        if re.search(r"(?:ley|decreto|norma|resolucion)[^.;]{0,40} que $", before[: v.start()]):
            continue
        if re.search(r"(?:objeto|finalidad|fin de|efectos? de)\W*$", before[: v.start()]):
            continue
        between = before[v.start() :]
        if before[v.end() :].strip() and not OBJ.match(before[v.end() :]):
            continue
        if (
            target.key[0] != "DECRETO SUPREMO" or target.key in ORIGINAL
        ) and FROM_THE_REGULATION.search(between[-90:]):
            continue
        others = [m for m in ANOTHER_LAW.finditer(between) if not pattern.search(m[0])]
        own = between[others[-1].end() :] if others else between
        if others and (
            PURPOSE.search(own)
            or not (UNIT.search(own) or re.search(r"aprobad|^[^a-z]*(?:y|e)? ?$", own))
        ):
            continue
        after = operative[c.end() : c.end() + 260].split('"')[0]
        after = re.split(r"\barticulo \d+[°º]?(?:-[a-zñ])?[.]? ?-", after)[0]
        approved = re.match(r"\W*aprobad[oa]s? (?:mediante|por|con) (?:el |la )?", after)
        if approved:
            another = ANOTHER_LAW.match(after, approved.end())
            if another and not pattern.search(another[0]):
                continue
        if UNIT.search(between):
            chunk = own if UNIT.search(own) else between
        elif len(between) < 160 and (UNIT.search(after) or between.startswith("derog")):
            chunk = between + operative[c.start() : c.end()] + after
        else:
            continue
        located_rows.append((between + operative[c.start() : c.end()] + after[:90], units(chunk)))
    return located_rows


def load(session: Session, only: str | None) -> list[Target]:
    rows = session.execute(
        sql_text(
            "select id, tipo as kind, numero as number, id_documento_externo as document, "
            "fecha_consolidacion as consolidated from norma "
            "where id in (select norma_id from articulo)"
        )
    ).all()
    articles, notes = defaultdict(list), defaultdict(lambda: defaultdict(list))
    for n, a, t in session.execute(sql_text("select norma_id, numero, texto from articulo")):
        articles[n].append((a, t))
    for n, a, f in session.execute(
        sql_text(
            "select a.norma_id, a.numero, h.fecha from hecho_vigencia h "
            "join articulo a on a.id = h.articulo_id"
        )
    ):
        notes[n][Target.unlock_key(a)].append(f)
    by_key = {(f.kind, f.number): f.id for f in rows}
    for (kind, number), destination in ORIGINAL.items():
        if kind == "NO IDENTIFICADA" and (kind, number) in by_key and destination in by_key:
            from_, a = by_key[kind, number], by_key[destination]
            articles[a] += articles.pop(from_)
            notes[a].update(notes.pop(from_, {}))
            rows = [f for f in rows if f.id != from_]
    all_of_them = [Target(f, articles[f.id], notes[f.id]) for f in rows]
    return [o for o in all_of_them if only in (None, " ".join(o.key))]


def citing_it(targets: list[Target], since: str) -> tuple[dict, list[str]]:
    located: dict[tuple[str, str], dict] = {}
    rejected: list[str] = []
    today = datetime.now(UTC).date()

    def search(*query):
        try:
            return gazette.search(*query)
        except httpx.HTTPError as e:
            rejected.append(f"{query}: {e!r}"[:200])
            return []

    def point_at(items):
        for h in items:
            if h.get("op"):
                located.setdefault((h["tipoPublicacion"], h["op"]), h)

    for i, o in enumerate(targets, 1):
        print(f"\r{i}/{len(targets)} {' '.join(o.key)[:50]:<50}", end="", file=sys.stderr)
        searched = {o.key, ORIGINAL.get(o.key, o.key)}
        for kind, number in searched:
            if kind == "CONSTITUCION POLITICA DEL PERU":
                queries = [('"reforma constitucional"', ("LEY",))]
            elif kind in (*OF_STATUTE_RANK, "DECRETO LEY"):
                queries = [(f'"{number}"', OF_STATUTE_RANK)]
            elif kind == "DECRETO SUPREMO":
                queries = [(f'"{number}"', ("DECRETO SUPREMO",))]
            else:
                queries = [(f'"{number}"', ("",))]
            if (kind, number) in NAMES and o.key[0] != "CONSTITUCION POLITICA DEL PERU":
                queries.append((WITH_ACCENTS[kind, number], OF_STATUTE_RANK))
            for p, kinds in queries:
                for t in kinds:
                    for edition in ("NL", "EX"):
                        until = f"{today:%Y%m%d}" if since else ""
                        point_at(search(p, edition, t, since, until))
    for year in range(max(2014, int(since[:4] or 0)), today.year + 1):
        for t in (*OF_STATUTE_RANK, "DECRETO SUPREMO"):
            for h in search("ley", "SE", t, f"{year}0101", f"{year}1231"):
                summary = flat(h.get("sumilla") or "")
                is_plan = re.search(
                    r"politica nacional|\bplan\b|arancel|estrategia|decision n", summary
                )
                is_law = h.get("tipoDispositivo") in (*OF_STATUTE_RANK, "DECRETO SUPREMO")
                if is_law and not is_plan and h["fechaPublicacion"] >= since:
                    point_at([h])
    print(file=sys.stderr)
    return located, rejected


def identities(h: dict, body: str) -> list[tuple[str, str]]:
    kind = flat(h.get("tipoDispositivo") or "").upper()
    number = h.get("numeroDispositivo") or gazette.number(h, body) or ""
    if kind in OF_STATUTE_RANK:
        return [(kind, n) for n in re.findall(r"\d[\d-]*\d", number)] or [(kind, "¿?")]
    m = re.search(r"\d+-\d{2,4}(?:[-/][\w./]+)*", number)
    return [(kind, m[0] if m else number.strip() or "¿?")]


def can_amend(h: dict) -> bool:
    kind, summary = flat(h.get("tipoDispositivo") or "").upper(), flat(h.get("sumilla") or "")
    if kind in OF_STATUTE_RANK or CHANGES.search(summary):
        return True
    return kind == "DECRETO SUPREMO" and not OF_PROCEDURE.search(summary)


def review(targets: list[Target], citing: dict) -> tuple[list[dict], list, list]:
    candidates, failures, empty = [], [], []
    for i, ((edition, ref), h) in enumerate(sorted(citing.items()), 1):
        print(f"\r{i}/{len(citing)} {edition}/{ref:<14}", end="", file=sys.stderr)
        try:
            original = gazette.text(edition, ref)
        except Exception as e:  # noqa: BLE001
            failures.append((edition, ref, repr(e)[:120]))
            continue
        whole, summary = flat(original), flat(h.get("sumilla") or "")
        body = operative_part(whole)
        if len(body) < 200:
            empty.append((edition, ref))
            continue
        date_value, own_rows = gazette.date_value(h), identities(h, original)
        of_statute = any(kind in OF_STATUTE_RANK for kind, _ in own_rows)
        for o in targets:
            if o.key in own_rows or date_value.year < o.since:
                continue
            if not of_statute and o.key[0] in WITH_RANK_OF_LAW:
                continue
            if (
                all(t.startswith("RESOLUCION") for t, _ in own_rows)
                and o.key[0] == "DECRETO SUPREMO"
            ):
                continue
            if not o.pattern.search(whole) and not o.pattern.search(summary):
                continue
            pattern = with_their_names(whole, o)
            chunks = clauses(body, o, pattern)
            if in_the_title(summary, pattern, o.key[0] == "DECRETO SUPREMO"):
                chunks.append((f"[título] {summary}", []))
            if not chunks:
                continue
            on_record = any(o.names_it(o.everything, *p) for p in own_rows)
            statuses = {
                u: min(
                    (o.status(u, *p, date_value) for p in own_rows),
                    key=STATUSES.index,
                )
                for _, us in chunks
                for u in us
            }
            pending = {}
            for u, e in statuses.items():
                if e in ("SIN NOTA", "no está"):
                    said = already_says_so(body, u, o.text(u))
                    if said is None or said < 0.85:
                        percentage = "" if said is None else f", dice el {said:.0%}"
                        pending[u] = e + percentage
            if on_record and not pending:
                continue
            if statuses and not pending:
                continue
            candidates.append(
                {
                    "norma": " ".join(o.key),
                    "documento": o.document,
                    "consolidada": str(o.consolidated),
                    "cambia": " / ".join(" ".join(p) for p in own_rows),
                    "fecha": str(date_value),
                    "ref": f"{edition}/{ref}",
                    "sumilla": (h.get("sumilla") or "")[:200],
                    "la_nombra": on_record,
                    "pendientes": pending,
                    "clausulas": [t[:700] for t, _ in chunks][:6],
                }
            )
    print(file=sys.stderr)
    candidates.sort(key=lambda c: (c["norma"], c["fecha"]))
    return candidates, failures, empty


DISCARDS = Path(__file__).resolve().parent / "discards.json"


def without_the_discarded(candidates: list[dict], today: date) -> tuple[list[dict], int]:
    if not DISCARDS.exists():
        return candidates, 0
    in_force_ones = {
        (d["norma"], d["ref"])
        for d in json.loads(DISCARDS.read_text(encoding="utf-8"))
        if not d.get("revisar_desde") or date.fromisoformat(d["revisar_desde"]) > today
    }
    remaining = [c for c in candidates if (c["norma"], c["ref"]) not in in_force_ones]
    return remaining, len(candidates) - len(remaining)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument(
        "--desde", dest="since", default="", help="AAAAMMDD: solo lo publicado desde ese día"
    )
    ap.add_argument("--norma", dest="law", help='una sola, p. ej. "LEY 27972"')
    op = ap.parse_args()
    with Session(create_engine(Config().database_url)) as session:
        targets = load(session, op.law)
    citing, rejected = citing_it(targets, op.since)
    print(f"{len(citing)} normas del diario citan a alguna de las {len(targets)} de la base")

    citing = {k: h for k, h in citing.items() if can_amend(h)}
    print(f"Se leen {len(citing)}: el título de las demás dice que no cambian otras normas")

    candidates, failures, empty = review(targets, citing)
    candidates, discarded = without_the_discarded(candidates, datetime.now(UTC).date())
    if discarded:
        print(f"{discarded} candidatos ya revisados y descartados (discards.json)")
    output = gazette.CACHE / "gaps.json"
    output.write_text(json.dumps(candidates, ensure_ascii=False, indent=1), encoding="utf-8")
    without_naming = [c for c in candidates if not c["la_nombra"]]
    print(
        f"{len(candidates)} candidatos en {len({c['norma'] for c in candidates})} normas; en "
        f"{len(without_naming)} la base no nombra a la norma que hace el cambio -> {output}"
    )
    for law, n in Counter(c["norma"] for c in without_naming).most_common():
        print(f"  {n:3}  {law}")
    if rejected:
        print(f"{len(rejected)} BÚSQUEDAS RECHAZADAS por el portal, no cuentan como «sin cambios»:")
        print("  " + "\n  ".join(rejected))
    if failures or empty:
        print(f"SIN LEER, {len(failures)} con error y {len(empty)} sin texto (escaneadas):")
        print(" ", *failures, *(f"{e}/{r}" for e, r in empty))
    return 0


if __name__ == "__main__":
    sys.exit(main())
