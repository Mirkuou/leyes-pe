"""Prepara una corrección para `amendments.json`: la base junto al texto oficial.

python amendments/draft.py "DECRETO LEGISLATIVO" 1350 15 NL/2484948-3 [--anotar]
"""

import argparse
import json
import re
import sys
from pathlib import Path

import gazette
from apply_amendment import fingerprint
from sqlalchemy import create_engine
from sqlalchemy import text as sql_text

from leyes_pe.config import Config

MARK = "[Añadido desde el diario oficial: el PDF consolidado de El Peruano aún no lo recoge.]"
MONTHS = "enero febrero marzo abril mayo junio julio agosto setiembre octubre noviembre diciembre"
FEMININE = ("LEY", "RESOLUCION")
OPENS, CLOSES = '“"«', '”"»'
AMENDMENTS = Path(__file__).resolve().parent / "amendments.json"


def numbers_in_the_database(kind: str, number: str) -> list[str]:
    with create_engine(Config().database_url).connect() as c:
        return list(
            c.scalars(
                sql_text(
                    "select a.numero from articulo a join norma n on n.id = a.norma_id "
                    "where n.tipo = :t and n.numero = :n order by a.orden"
                ),
                {"t": kind, "n": number},
            )
        )


def after_the(article: str, numbers: list[str]) -> str:
    group = re.fullmatch(r"(D[A-Z]*)-\w.*", article)
    if group:
        of_its_category = [n for n in numbers if n.startswith(group[1] + "-")]
        return of_its_category[-1] if of_its_category else "…"
    m = re.fullmatch(r"(\d+)-([A-Z])", article.upper())
    if m:
        for letter in reversed("ABCDEFGHIJKLMNOPQRSTUVWXYZ"[: ord(m[2]) - ord("A")]):
            if f"{m[1]}-{letter}" in numbers:
                return f"{m[1]}-{letter}"
        if m[1] in numbers:
            return m[1]
    previous_ones = (
        [
            n
            for n in numbers
            if n.split("-")[0].isdigit()
            and int(n.split("-")[0]) < int(re.match(r"\d+", article)[0])
        ]
        if re.match(r"\d+", article)
        else []
    )
    return previous_ones[-1] if previous_ones else "…"


def article_in_the_database(kind: str, number: str, article: str) -> dict | None:
    with create_engine(Config().database_url).connect() as c:
        row = c.execute(
            sql_text(
                "select a.numero, a.estado, a.texto, n.fecha_consolidacion from articulo a "
                "join norma n on n.id = a.norma_id where n.tipo = :t and n.numero = :n "
                "and upper(a.numero) = upper(:a)"
            ),
            {"t": kind, "n": number, "a": article},
        ).first()
    return row._asdict() if row else None


def closing(body: str, since: int, level: int = 1) -> int:
    for i in range(since, min(len(body), since + 20000)):
        if body[i] in "“«":
            level += 1
        elif body[i] in "”»":
            level -= 1
            if level == 0:
                return i
    return min(len(body), since + 4000)


def new_wording(body: str, article: str) -> list[tuple[str, str]]:
    located = []
    ordinal = re.match(r"D\w*-(.+)", article)
    beginning = (
        rf"{re.escape(ordinal[1])}\b"
        if ordinal
        else rf"{re.escape(article)}[°º]?(?!-[A-Z]\b)\s?[.:-]"
    )
    for m in re.finditer(
        rf"(?m)(?:[{OPENS}]|^)\s*(?:Art[íi\ufffd]culo\s+)?{beginning}", body, re.IGNORECASE
    ):
        opened = body[m.start()] in OPENS
        inside = sum(c in "“«" for c in body[: m.start()]) > sum(
            c in "”»" for c in body[: m.start()]
        )
        if not opened and not (inside and re.match(r"\s*Art", m[0], re.IGNORECASE)):
            continue
        since = m.start() + 1 if opened else m.start()
        end = closing(body, since) if opened else closing(body, since, level=1)
        other = re.search(r"\n\s*Art[íi\ufffd]culo\s+\d+[°º]?(?:-[A-Z])?\s?[.:-]", body[since:end])
        if other:
            end = since + other.start()
        located.append((body[: m.start()], body[since:end].strip()))
    return located


def provision(before: str) -> str:
    before = re.sub(rf"[{OPENS}][^{CLOSES}]*[{CLOSES}]", " ", before)
    before = re.sub(rf"^[^{OPENS}]*[{CLOSES}]", " ", before)
    before = re.sub(rf"[{OPENS}][^{CLOSES}]*$", " ", before)
    art = list(re.finditer(r"(?m)^Art[íi\ufffd]culo\s+(\d+)[°º]?\s?[.:-]", before))
    prov = list(
        re.finditer(
            r"(?m)^(PRIMERA|SEGUNDA|TERCERA|CUARTA|QUINTA|SEXTA|S[EÉ]PTIMA|SETIMA|OCTAVA|NOVENA|"
            r"D[EÉ]CIMA|[ÚU]NICA)\b",
            before,
        )
    )
    if prov and (not art or prov[-1].start() > art[-1].start()):
        section = re.findall(r"DISPOSICI[OÓ]N(?:ES)? COMPLEMENTARIAS? (\w+)", before.upper())
        category = (section[-1].lower() if section else "…").rstrip("s")
        return f"la {prov[-1][1].lower()} disposición complementaria {category}"
    return f"el artículo {art[-1][1]}" if art else "el artículo …"


NUMERAL = r"\d+(?:-[A-Z])?(?:\.\d+)+"


def fit_in(in_the_database: str, new_one: str, note: str) -> str | None:
    blocks = re.findall(
        rf"(?ms)^({NUMERAL})\.?\s.*?(?=^{NUMERAL}\.?\s|^[(\[]…[)\]]|\Z)",
        new_one,
    )
    if not blocks:
        return None
    text = in_the_database
    for m in re.finditer(rf"(?ms)^({NUMERAL})\.?\s.*?(?=^{NUMERAL}\.?\s|^[(\[]…[)\]]|\Z)", new_one):
        numeral, block = m[1], m[0].strip()
        verb = "modificado"
        old = re.search(
            rf"(?ms)(?:^|(?<=[“\"]))\s*{re.escape(numeral)}\.?\s.*?"
            rf"(?=\n{NUMERAL}\.?\s|[”\"]?\s*\(\*\)|\Z)",
            text,
        )
        if old:
            text = text[: old.start()] + block + text[old.end() :]
            end = old.start() + len(block)
        else:
            verb = "incorporado"
            previous_ones = [
                x
                for x in re.finditer(rf"(?m)^({NUMERAL})\.?\s", text)
                if x[1].split(".")[0] == numeral.split(".")[0]
            ]
            if not previous_ones:
                return None
            nxt = re.search(
                rf"\n(?:{NUMERAL}\.?\s|[”\"]?\s*\(\*\))", text[previous_ones[-1].end() :]
            )
            end = previous_ones[-1].end() + (
                nxt.start() if nxt else len(text) - previous_ones[-1].end()
            )
            text = text[:end] + "\n" + block + text[end:]
            end += 1 + len(block)
        text = (
            text[:end]
            + "\n"
            + re.sub(r"^\(\*\) Artículo \w+", f"(*) Numeral {verb}", note)
            + text[end:]
        )
    return text


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("kind", metavar="tipo")
    p.add_argument("law", metavar="norma")
    p.add_argument("article", metavar="articulo")
    p.add_argument("ref", help="la norma que lo cambió, como NL/2484948-3")
    p.add_argument(
        "--anotar",
        dest="note_down",
        action="store_true",
        help="añadir el borrador a amendments.json",
    )
    p.add_argument(
        "--archivo",
        dest="archive",
        type=Path,
        default=AMENDMENTS,
        help="otro archivo donde anotar (por defecto, amendments.json)",
    )
    a = p.parse_args()

    edition, op = a.ref.split("/")
    record_card = gazette.record_card(edition, op)
    body = gazette.text(edition, op)
    if "\ufffd" in body:
        body = gazette.pdf(edition, op)
    date_value = gazette.date_value(record_card)
    number = record_card.get("numeroDispositivo") or gazette.number(record_card, body) or "…"
    without_n = re.search(
        rf"(?mi)^{re.escape(record_card.get('tipoDispositivo', ''))}\s+{re.escape(number)}", body
    )
    cited_number = number if without_n else f"N° {number}"
    kind_changes = (record_card.get("tipoDispositivo") or "").strip().title()
    feminine = kind_changes.upper().startswith(FEMININE)
    published, from_ = ("publicada", "de la") if feminine else ("publicado", "del")
    if edition == "EX":
        published += " en Edición Extraordinaria"
    when = f"{date_value.day} de {MONTHS.split()[date_value.month - 1]} de {date_value.year}"

    base = article_in_the_database(a.kind, a.law, a.article)
    annotated = json.loads(a.archive.read_text(encoding="utf-8")) if a.archive.exists() else []
    previous_row = next(
        (
            e
            for e in annotated
            if (e["tipo"], e["norma"], e["articulo"].upper()) == (a.kind, a.law, a.article.upper())
        ),
        None,
    )
    if previous_row and base:
        base = {**base, "texto": previous_row["texto"], "estado": "ya anotado en amendments.json"}
    print(f"== {a.kind} {a.law}, artículo {a.article}")
    if base:
        print(f"   en la base: {base['estado']}, PDF consolidado al {base['fecha_consolidacion']}")
        print(f"   antes: {fingerprint(base['texto'])}\n{base['texto']}\n")
    else:
        print('   no está en la base: va con "antes": null y "despues_de"\n')

    print(f"== {kind_changes} N° {number}, {when} ({a.ref}): {record_card.get('sumilla', '')}")
    for v in dict.fromkeys(
        re.findall(r"[^.]*(?:en vigencia|en vigor|rige a partir|surte efecto)[^.]*\.", body)
    ):
        print(f"   VIGENCIA: {' '.join(v.split())[:300]}")
    passages = new_wording(body, a.article)
    if not passages:
        print("   no da la redacción entre comillas: leer la norma entera")
        return 1
    for previous_one, new_one in passages:
        print(f"\n-- {previous_one[-250:].strip()}\n>> {new_one}\n")

    previous_one, new_one = passages[-1]
    if re.search(r"\w$", new_one):
        new_one += "."
    verb = (
        "incorporado" if re.search(r"incorp", previous_one[-400:], re.IGNORECASE) else "modificado"
    )
    title = re.sub(
        r"^(?:Art[íi\ufffd]culo\s+\S+|(?:PRIMER|SEGUND|TERCER|CUART|QUINT|SEXT|S[EÉ]PTIM|OCTAV|NOVEN|"
        r"D[EÉ]CIM|[ÚU]NIC)A)\s*[.:-]*\s*",
        "",
        new_one,
        flags=re.IGNORECASE,
    )
    note = (
        f"(*) Artículo {verb} por {provision(previous_one)} {from_} {kind_changes} {cited_number}, "
        f"{published} el {when}. {MARK}"
    )
    partial = re.search(r"[(\[]…[)\]]|\(\.\.\.\)", new_one)
    if partial and base:
        fitted = fit_in(base["texto"], re.sub(r"\(\.\.\.\)", "(…)", new_one), note)
        print(
            "== CAMBIO PARCIAL: "
            + ("numerales puestos en su sitio" if fitted else "encajar a mano")
        )
    draft = {
        "tipo": a.kind,
        "norma": a.law,
        "articulo": a.article,
        "fuentes": [f"{gazette.PORTAL}/dispositivo/{a.ref}"],
        "antes": previous_row["antes"]
        if previous_row
        else fingerprint(base["texto"])
        if base
        else None,
        "texto": fitted if partial and base and fitted else f"{title}\n{note}",
    }
    if base is None:
        draft["despues_de"] = after_the(a.article, numbers_in_the_database(a.kind, a.law))
    print("== borrador (revisar):")
    print(json.dumps(draft, ensure_ascii=False, indent=1))
    if a.note_down:
        if previous_row:
            previous_row["fuentes"] = list(
                dict.fromkeys(previous_row["fuentes"] + draft["fuentes"])
            )
            previous_row["texto"] = draft["texto"]
        else:
            annotated.append(draft)
        a.archive.write_text(
            json.dumps(annotated, ensure_ascii=False, indent=1) + "\n", encoding="utf-8"
        )
        print(f"== anotado en {a.archive.name} ({len(annotated)} entradas)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
