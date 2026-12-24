"""Normas que un documento reproduce dentro de otra, declaradas a mano."""

from __future__ import annotations

from dataclasses import dataclass


class AntecedentNotApplicable(Exception):
    pass


@dataclass(frozen=True)
class Antecedent:
    kind: str
    number: str

    returns_to: tuple[str, str]

    own_article_body: int

    rationale: str

    @property
    def identity(self) -> tuple[str, str]:
        return (self.kind, self.number)


@dataclass(frozen=True)
class Host:
    kind: str
    number: str

    minimum_article_body: int

    promulgation_prefix: str | None

    expected_promulgations: tuple[str, ...]

    minimum_statuses: tuple[tuple[str, int], ...]

    @property
    def identity(self) -> tuple[str, str]:
        return (self.kind, self.number)


@dataclass(frozen=True)
class Reproductions:
    document: int
    antecedents: tuple[Antecedent, ...]
    hosts: tuple[Host, ...]

    removes: tuple[tuple[str, str], ...]

    rationale: str

    @property
    def reproduced_identities(self) -> frozenset[tuple[str, str]]:
        return frozenset(a.identity for a in self.antecedents)

    def antecedent_of(self, identity: tuple[str, str]) -> Antecedent | None:
        return next((a for a in self.antecedents if a.identity == identity), None)

    def host_of(self, identity: tuple[str, str]) -> Host | None:
        return next((h for h in self.hosts if h.identity == identity), None)

    def check(self) -> None:
        if not self.antecedents:
            raise ValueError(
                f"documento {self.document}: no declara ningún antecedente, así que no "
                "dice qué reproduce el documento; una entrada que no declara nada no va "
                "en la tabla"
            )
        hosts = {h.identity for h in self.hosts}
        destinations = {a.returns_to for a in self.antecedents}
        if hosts & self.reproduced_identities:
            raise ValueError(
                f"documento {self.document}: "
                f"{sorted(hosts & self.reproduced_identities)} "
                "están declarados a la vez antecedente y anfitrión"
            )
        if destinations - hosts:
            raise ValueError(
                f"documento {self.document}: {sorted(destinations - hosts)} "
                "aparecen en `returns_to` y no están declarados como anfitrión"
            )
        if hosts - destinations:
            raise ValueError(
                f"documento {self.document}: {sorted(hosts - destinations)} "
                "están declarados anfitrión y no reciben la cola de ningún antecedente"
            )
        identities = [a.identity for a in self.antecedents]
        for identity in identities:
            if identities.count(identity) > 1:
                raise ValueError(f"documento {self.document}: {identity} declarado dos veces")
        host_identities = [h.identity for h in self.hosts]
        for identity in host_identities:
            if host_identities.count(identity) > 1:
                raise ValueError(
                    f"documento {self.document}: {identity} declarado dos veces como anfitrión"
                )
        for declared in self.hosts:
            prefix = declared.promulgation_prefix
            expected_ones = declared.expected_promulgations
            if (prefix is None) != (not expected_ones):
                raise ValueError(
                    f"documento {self.document}: {declared.identity} declara "
                    f"prefijo_promulgatorio={prefix!r} y expected_promulgations="
                    f"{expected_ones!r}; o van los dos o no va ninguno"
                )
            foreign_ones = [n for n in expected_ones if not n.startswith(f"{prefix}-")]
            if foreign_ones:
                raise ValueError(
                    f"documento {self.document}: {declared.identity} espera {foreign_ones}, "
                    f"que no empiezan por el prefijo {prefix!r} que la declaración aplica"
                )
        without_removing = sorted(
            a.identity
            for a in self.antecedents
            if a.own_article_body == 0 and a.identity not in self.removes
        )
        if without_removing:
            raise ValueError(
                f"documento {self.document}: {without_removing} no se queda con ningún artículo "
                "propio y no está en `retira`, así que su fila sobreviviría vacía"
            )
        foreign = sorted(set(self.removes) - self.reproduced_identities)
        if foreign:
            raise ValueError(
                f"documento {self.document}: {foreign} está en `retira` y no está declarado "
                "antecedente; solo se retira del corpus lo que el documento reproduce"
            )


DECLARATIONS: tuple[Reproductions, ...] = (
    Reproductions(
        document=60,
        antecedents=(
            Antecedent(
                kind="LEY",
                number="23403",
                returns_to=("DECRETO LEGISLATIVO", "295"),
                own_article_body=2,
                rationale="ley habilitante de 1982 reproducida como antecedente",
            ),
            Antecedent(
                kind="DECRETO SUPREMO",
                number="95",
                returns_to=("DECRETO LEGISLATIVO", "295"),
                own_article_body=0,
                rationale="decreto de 1965 reproducido como antecedente",
            ),
        ),
        hosts=(
            Host(
                kind="DECRETO LEGISLATIVO",
                number="295",
                minimum_article_body=2000,
                promulgation_prefix="PROM",
                expected_promulgations=("PROM-1", "PROM-2"),
                minimum_statuses=(("derogado", 28), ("modificado", 150)),
            ),
        ),
        removes=(("DECRETO SUPREMO", "95"),),
        rationale=(
            "El documento 60 es el Código Civil. Su portada declara tres normas "
            "y las tres son declaraciones legítimas, pero solo una es la norma "
            "del paquete: el articulado que va detrás de los dos antecedentes es "
            "el anexo que el DECRETO LEGISLATIVO 295 promulga ('Promúlgase el "
            "CÓDIGO CIVIL ... según el texto adjunto'), no el articulado del "
            "decreto de 1965 que lo precede. Sin esta declaración, 2.089 "
            "artículos correctos se citan como 'DECRETO SUPREMO 95 art. N', que "
            "es una fuente que no existe: 26 de 197 citas verificadas (13,2 %)."
        ),
    ),
)


def validate_declarations() -> None:
    documents = [d.document for d in DECLARATIONS]
    for document in documents:
        if documents.count(document) > 1:
            raise ValueError(
                f"el documento {document} tiene más de una declaración; va una sola "
                "entrada por documento, con todos sus antecedentes dentro"
            )
    for declaration in DECLARATIONS:
        declaration.check()


validate_declarations()


def document_reproductions(external_id: int) -> Reproductions | None:
    return next((d for d in DECLARATIONS if d.document == external_id), None)
