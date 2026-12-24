"""Reparte los candidatos de `gaps.py`, comprueba lo propuesto y lo junta.

python amendments/batches.py repartir 3
python amendments/batches.py articulos LEY 27972
python amendments/batches.py verificar
python amendments/batches.py juntar [--escribir]
"""

import json
import re
import sys
import unicodedata
from collections import Counter, defaultdict
from pathlib import Path

import draft
import gazette
from apply_amendment import fingerprint

HERE = Path(__file__).resolve().parent
REVISION = HERE.parent / "data" / "revision"


def read(archive: Path) -> list[dict]:
    return json.loads(archive.read_text(encoding="utf-8")) if archive.exists() else []


def save(archive: Path, data: list[dict]) -> None:
    text = json.dumps(data, ensure_ascii=False, indent=1) + "\n"
    archive.write_text(text, encoding="utf-8")


def distribute(candidates: list[dict], how_many: int) -> list[list[dict]]:
    by_law = defaultdict(list)
    for c in candidates:
        by_law[c["norma"]].append(c)
    batches: list[list[dict]] = [[] for _ in range(how_many)]
    for group in sorted(by_law.values(), key=len, reverse=True):
        min(batches, key=len).extend(sorted(group, key=lambda c: c["fecha"]))
    return batches


def simple(text: str) -> str:
    text = unicodedata.normalize("NFKD", text.lower())
    text = "".join(c for c in text if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9]+", " ", text).strip()


def foreign_lines(text: str, in_the_database: str, official_ones: list[str]) -> list[str]:
    foreign = []
    for line in text.replace(draft.MARK, "").split("\n"):
        words = simple(re.sub(r"\(\*\).*$", "", line)).split()
        if len(" ".join(words)) < 25 or " ".join(words) in in_the_database:
            continue
        chunks = [" ".join(words[i : i + 8]) for i in range(0, max(1, len(words) - 7), 4)]
        outside = [t for t in chunks if not any(t in o for o in official_ones)]
        if len(outside) > len(chunks) // 5:
            foreign.append(line)
    return foreign


def official(source: str) -> str:
    edition, op = source.rsplit("/dispositivo/", 1)[1].split("/")
    text = gazette.text(edition, op)
    return simple(gazette.pdf(edition, op) if "\ufffd" in text else text)


def problems(e: dict, new: set[str]) -> list[str]:
    bad = []
    base = draft.article_in_the_database(e["tipo"], e["norma"], e["articulo"])
    if e.get("antes") is None:
        place = e.get("despues_de")
        if base:
            bad.append("dice que es nuevo, pero ya está en la base")
        if place not in new and place not in draft.numbers_in_the_database(e["tipo"], e["norma"]):
            bad.append(f"«despues_de» {place!r} no está en la base")
    elif not base:
        bad.append("el artículo no está en la base")
    elif fingerprint(base["texto"]) != e["antes"]:
        bad.append("la huella no es la del texto de la base")
    if draft.MARK not in e["texto"]:
        bad.append("le falta la marca")
    if re.search(r"…|\ufffd", e["texto"]):
        bad.append("lleva «…» o caracteres rotos")
    in_the_database = simple(base["texto"]) if base else ""
    official_ones = [official(f) for f in e["fuentes"] if "/dispositivo/" in f]
    bad += [
        f"no está en la fuente: {line[:100]!r}"
        for line in foreign_lines(e["texto"], in_the_database, official_ones)
    ]
    return bad


def key(e: dict) -> tuple[str, str, str]:
    return e["tipo"], e["norma"], e["articulo"].upper()


def all_the_proposals() -> list[dict]:
    return [e for f in sorted(REVISION.glob("proposals-*.json")) for e in read(f)]


def verify(proposals: list[dict]) -> int:
    times = Counter(key(e) for e in proposals)
    already = {key(e) for e in read(HERE / "amendments.json")}
    with_problems = 0
    for e in proposals:
        new = {p["articulo"] for p in proposals if p["norma"] == e["norma"]}
        bad = problems(e, new - {e["articulo"]})
        if times[key(e)] > 1:
            bad.append("está en más de un lote: combínalas a mano")
        if key(e) in already:
            bad.append("ya tiene entrada en amendments.json: combínalas a mano")
        if bad:
            with_problems += 1
            print(f"{e['tipo']} {e['norma']}, {e['articulo']}")
            print("".join(f"   - {m}\n" for m in bad), end="")
    print(f"{len(proposals)} propuestas, {with_problems} con problemas")
    return with_problems


def join_up(proposals: list[dict], write: bool) -> None:
    discards = read(HERE / "discards.json")
    seen = {(d["norma"], d["ref"]) for d in discards}
    for f in sorted(REVISION.glob("discards-*.json")):
        for d in read(f):
            if (d["norma"], d["ref"]) not in seen:
                seen.add((d["norma"], d["ref"]))
                discards.append(d)
    amendments = read(HERE / "amendments.json") + proposals
    print(f"quedarían {len(amendments)} enmiendas y {len(discards)} descartes")
    if write:
        save(HERE / "amendments.json", amendments)
        save(HERE / "discards.json", discards)
        print("escrito. Ahora: python amendments/apply_amendment.py")


def main() -> int:
    order, *rest = sys.argv[1:] or [""]
    if order == "repartir":
        REVISION.mkdir(parents=True, exist_ok=True)
        if list(REVISION.glob("*-[0-9]*.json")):
            print(f"{REVISION} tiene lotes de otra revisión: muévelos antes")
            return 1
        for i, batch in enumerate(distribute(read(gazette.CACHE / "gaps.json"), int(rest[0])), 1):
            save(REVISION / f"batch-{i}.json", batch)
            print(f"batch-{i}.json: {len(batch)} candidatos")
    elif order == "articulos":
        print("  ".join(draft.numbers_in_the_database(*rest)))
    elif order == "verificar":
        return 1 if verify(all_the_proposals()) else 0
    elif order == "juntar":
        proposals = all_the_proposals()
        if verify(proposals) and "--aun-asi" not in rest:
            return 1
        join_up(proposals, "--escribir" in rest)
    else:
        print(__doc__)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
