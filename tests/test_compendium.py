from dataclasses import dataclass, replace
from pathlib import Path

import pytest

from leyes_pe.ingestion.antecedents import (
    Antecedent,
    AntecedentNotApplicable,
    Host,
    Reproductions,
)
from leyes_pe.ingestion.article_body import PATTERN_ARTICLE, parse_article_body
from leyes_pe.ingestion.compendium import PATTERN_CLOSING, split_laws
from leyes_pe.ingestion.cover import DeclaredLaw, identify_declared_laws

FIXTURE = Path(__file__).parent / "fixtures" / "compendium_boundary.txt"

DECLARED = [
    DeclaredLaw(kind="LEY", number="29783", beginning=0),
    DeclaredLaw(kind="DECRETO SUPREMO", number="005-2012-TR", beginning=100),
]


def test_splits_two_laws_at_the_real_boundary():
    parts = split_laws(FIXTURE.read_text(encoding="utf-8"), DECLARED, None)

    assert len(parts) == 2


def test_assigns_identities_in_order():
    parts = split_laws(FIXTURE.read_text(encoding="utf-8"), DECLARED, None)

    assert (parts[0].kind, parts[0].number) == ("LEY", "29783")
    assert (parts[1].kind, parts[1].number) == ("DECRETO SUPREMO", "005-2012-TR")


def test_without_declaration_the_distribution_is_the_usual_one():
    parts = split_laws(FIXTURE.read_text(encoding="utf-8"), DECLARED, None)

    assert [(p.kind, p.number, p.beginning) for p in parts] == [
        ("LEY", "29783", 0),
        ("DECRETO SUPREMO", "005-2012-TR", 633),
    ]
    assert all(p.number_prefix is None for p in parts)


def test_a_declaration_foreign_to_this_document_is_not_silently_applied():
    text = FIXTURE.read_text(encoding="utf-8")

    with pytest.raises(AntecedentNotApplicable, match="ya no aparece declarada en el texto"):
        split_laws(text, DECLARED, _doc60().declaration)


def test_omitting_the_declaration_gives_an_error_and_not_the_old_distribution():
    with pytest.raises(TypeError, match="reproductions"):
        split_laws(FIXTURE.read_text(encoding="utf-8"), DECLARED)  # type: ignore[call-arg]


def test_the_text_of_each_law_does_not_invade_the_other():
    parts = split_laws(FIXTURE.read_text(encoding="utf-8"), DECLARED, None)

    assert "Objeto de la Ley" in parts[0].text
    assert "El presente Reglamento desarrolla" not in parts[0].text
    assert "El presente Reglamento desarrolla" in parts[1].text
    assert "Objeto de la Ley" not in parts[1].text


def test_the_promulgation_formula_does_not_stay_in_the_regulation():
    parts = split_laws(FIXTURE.read_text(encoding="utf-8"), DECLARED, None)

    assert "Mando se publique" not in parts[1].text


def test_document_with_a_single_law_is_not_split():
    text = "Articulo 1.- Unico articulo de esta norma.\n\nArticulo 2.- Y otro."
    declared_rows = [DeclaredLaw(kind="LEY", number="31672", beginning=0)]

    parts = split_laws(text, declared_rows, None)

    assert len(parts) == 1
    assert (parts[0].kind, parts[0].number) == ("LEY", "31672")


def test_without_declared_identities_returns_one_unidentified_part():
    text = "Articulo 1.- Texto de una norma que no supimos identificar."

    parts = split_laws(text, [], None)

    assert len(parts) == 1
    assert parts[0].kind is None
    assert parts[0].number is None
    assert "no supimos identificar" in parts[0].text


def test_more_boundaries_than_identities_loses_no_text():
    text = FIXTURE.read_text(encoding="utf-8") + (
        "\nPOR TANTO:\nMando se publique y cumpla.\n\n"
        "Tabla de Contenido\nTERCERA NORMA DEL COMPENDIO\n\n"
        "Articulo 1.- Texto de una tercera norma.\n"
    )

    parts = split_laws(text, DECLARED, None)

    assert len(parts) == 3
    assert parts[2].kind is None, "la tercera no tiene identidad declarada"
    assert "tercera norma" in parts[2].text


CONGRESS_RULES = """REGLAMENTO DEL CONGRESO DE LA REPUBLICA
RESOLUCION LEGISLATIVA DEL
CONGRESO N° 004-2025-2026-CR
(Publicada en Separata Especial del Diario Oficial El
Peruano el 13 de noviembre de 2025)
EL PRIMER VICEPRESIDENTE ENCARGADO
DE LA PRESIDENCIA DEL CONGRESO DE LA
REPUBLICA
POR CUANTO:
EL CONGRESO DE LA REPUBLICA;
Ha dado la Resolucion Legislativa del Congreso
siguiente:
TITULO PRELIMINAR
Articulo 1.- Fuerza normativa y materias de regulacion
El presente reglamento tiene fuerza de ley.
Articulo 2.- Organos parlamentarios
El Congreso se organiza en camaras.
Publiquese, comuniquese y cumplase.
Dada en el Palacio del Congreso, en Lima, a los siete
dias del mes de noviembre de dos mil veinticinco.
FERNANDO MIGUEL ROSPIGLIOSI CAPURRO
Primer Vicepresidente encargado de la
Presidencia del Congreso de la Republica
"""

DEPUTIES_RULES = """Tabla de Contenido
TITULO I
DISPOSICIONES GENERALES
REGLAMENTO DE LA CAMARA DE
DIPUTADOS
RESOLUCION LEGISLATIVA DEL
CONGRESO N° 005-2025-2026-CR
POR CUANTO:
EL CONGRESO DE LA REPUBLICA;
Ha dado la Resolucion Legislativa del Congreso
siguiente:
Articulo 1.- Principios generales y aplicacion supletoria
La Camara de Diputados se rige por los principios generales.
Articulo 2.- Naturaleza del reglamento de la Camara
El presente reglamento tiene fuerza de ley organica.
Publiquese, comuniquese y cumplase.
Dada en el Palacio del Congreso, en Lima, a los siete
dias del mes de noviembre de dos mil veinticinco.
"""

SENATE_RULES = """Tabla de Contenido
TITULO I
DISPOSICIONES GENERALES
REGLAMENTO DEL SENADO
RESOLUCION LEGISLATIVA DEL
CONGRESO N° 006-2025-2026-CR
POR CUANTO:
EL CONGRESO DE LA REPUBLICA;
Ha dado la Resolucion Legislativa del Congreso
siguiente:
Articulo 1.- Principios generales del Senado
El Senado se rige por los principios generales.
Articulo 2.- Naturaleza del reglamento del Senado
El presente reglamento tiene fuerza de ley organica.
Publiquese, comuniquese y cumplase.
Dada en el Palacio del Congreso, en Lima, a los siete
dias del mes de noviembre de dos mil veinticinco.
"""

CONGRESS_SISTERS = [
    DeclaredLaw(kind="RESOLUCION LEGISLATIVA", number="004-2025-2026-CR", beginning=40),
    DeclaredLaw(kind="RESOLUCION LEGISLATIVA", number="005-2025-2026-CR", beginning=41),
    DeclaredLaw(kind="RESOLUCION LEGISLATIVA", number="006-2025-2026-CR", beginning=42),
]


def test_the_legislative_resolution_of_congress_closes_a_law():
    text = CONGRESS_RULES + "\n" + DEPUTIES_RULES

    parts = split_laws(text, CONGRESS_SISTERS[:2], None)

    assert len(parts) == 2
    assert "Fuerza normativa" in parts[0].text
    assert "Principios generales y aplicacion supletoria" not in parts[0].text
    assert "Principios generales y aplicacion supletoria" in parts[1].text


def test_three_sister_laws_produce_two_cuts():
    text = CONGRESS_RULES + "\n" + DEPUTIES_RULES + "\n" + SENATE_RULES

    parts = split_laws(text, CONGRESS_SISTERS, None)

    assert len(parts) == 3
    assert "Fuerza normativa" in parts[0].text
    assert "Naturaleza del reglamento de la Camara" in parts[1].text
    assert "Naturaleza del reglamento del Senado" in parts[2].text
    assert [(p.kind, p.number) for p in parts] == [
        ("RESOLUCION LEGISLATIVA", "004-2025-2026-CR"),
        ("RESOLUCION LEGISLATIVA", "005-2025-2026-CR"),
        ("RESOLUCION LEGISLATIVA", "006-2025-2026-CR"),
    ]


STATUTE_WITH_SBS_REGULATION = """LEY DEL CONTRATO DE SEGURO
LEY N° 29946
(Publicada en el Diario Oficial El Peruano el 27 de noviembre de 2012)
EL PRESIDENTE DE LA REPUBLICA
POR CUANTO:
EL CONGRESO DE LA REPUBLICA
Ha dado la Ley siguiente:
Articulo 1.- Ambito de aplicacion de la Ley
La presente ley se aplica al contrato de seguro.
Articulo 2.- Caracteres del contrato
El contrato de seguro es consensual.
POR TANTO:
Mando se publique y cumpla.
Dado en la Casa de Gobierno, en Lima, a los veintiseis
dias del mes de noviembre del ano dos mil doce.
OLLANTA HUMALA TASSO
Presidente Constitucional de la Republica

REGLAMENTO DEL PAGO DE PRIMAS
DE POLIZAS DE SEGURO
RESOLUCION SBS N° 3198-2013
(Publicada en Separata Especial del Diario Oficial
El Peruano el 26 de mayo de 2013)
Lima, 24 de mayo de 2013
EL SUPERINTENDENTE DE BANCA,
SEGUROS Y ADMINISTRADORAS PRIVADAS
DE FONDOS DE PENSIONES
CONSIDERANDO:
Que por Resolucion SBS N° 225-2006 se aprobo el
Reglamento del Pago de Primas de Polizas de Seguro;
RESUELVE:
Articulo 1.- Ambito de aplicacion del Reglamento
El presente reglamento se aplica a las empresas de seguros.
Articulo 2.- Definiciones del Reglamento
Para efectos del presente reglamento se entiende por prima.
Registrese, comuniquese y publiquese
DANIEL SCHYDLOWSKY ROSENBERG
Superintendente de Banca, Seguros y AFP
"""


def test_an_administrative_resolution_without_recognized_declaration_opens_a_law():
    declared_rows = [DeclaredLaw(kind="LEY", number="29946", beginning=27)]

    parts = split_laws(STATUTE_WITH_SBS_REGULATION, declared_rows, None)

    assert len(parts) == 2
    assert "Ambito de aplicacion de la Ley" in parts[0].text
    assert "Ambito de aplicacion del Reglamento" not in parts[0].text
    assert "Ambito de aplicacion del Reglamento" in parts[1].text
    assert (parts[0].kind, parts[0].number) == ("LEY", "29946")
    assert parts[1].kind is None, "la Resolución SBS no está entre las declaradas"


FORM_IN_ANNEX = """REGLAMENTO PARA LA INSCRIPCION ADMINISTRATIVA
DECRETO SUPREMO N° 013-97-JUS
(Publicado en el Diario Oficial El Peruano el 25 de abril de 1997)
EL PRESIDENTE DE LA REPUBLICA
CONSIDERANDO:
Que es necesario reglamentar la inscripcion administrativa;
Articulo 1.- Objeto del reglamento
El presente reglamento regula la inscripcion administrativa.
Articulo 2.- Ambito de aplicacion
Se aplica a los registros civiles de todo el pais.
POR TANTO:
Dado en la Casa de Gobierno, en Lima, a los veinticuatro
dias del mes de abril de mil novecientos noventa y siete.
ANEXO V
RESOLUCION DE ALCALDIA
N°
...................de..............................de...................
VISTO, el Expediente N° ........................., organizado para la
inscripcion administrativa del nacimiento del Nino -Adolescente:
CONSIDERANDO:
Que, se ha acreditado que el Nino Adolescente
................................................................................
no ha sido inscrito en el Registro del Estado Civil
dentro del termino de ley;
SE RESUELVE:
Articulo 3.- INSCRIBIR el nacimiento del Nino-Adolescente
conforme al Expediente Administrativo N°...................
Registrese, cumplase, comuniquese y archivese.
................................
Alcalde
"""


def test_the_blank_form_of_an_annex_opens_no_law():
    declared_rows = [DeclaredLaw(kind="DECRETO SUPREMO", number="013-97-JUS", beginning=45)]

    parts = split_laws(FORM_IN_ANNEX, declared_rows, None)

    assert len(parts) == 1
    assert "ANEXO V" in parts[0].text


CONSTITUTION = """Promulgada el 29 de diciembre de 1993
ACTUALIZADA
11/12/2024
NORMAS LEGALES
ACTUALIZADAS
CONSTITUCION
POLITICA
DEL PERU

2
NORMAS LEGALES ACTUALIZADAS
Constitucion Politica del Peru
Tabla de Contenido
CONSTITUCION POLITICA DEL PERU
PREAMBULO
El Congreso Constituyente Democratico, invocando a Dios
Todopoderoso, ha resuelto dar la siguiente Constitucion:
CONSTITUCION POLITICA DEL
PERU
(Publicada en el Diario Oficial El Peruano
el 30 de diciembre de 1993)
TITULO I
DE LA PERSONA Y DE LA SOCIEDAD
Articulo 1.- La defensa de la persona humana y el respeto
de su dignidad son el fin supremo de la sociedad y del Estado.
Articulo 128.- Los ministros son individualmente responsables
por sus propios actos y por los actos presidenciales que refrendan.
POR TANTO:

20
Inicio
NORMAS LEGALES ACTUALIZADAS
Constitucion Politica del Peru
Constitucion Politica del Peru
de la Constitucion o de las leyes en que incurra
el Presidente de la Republica o que se acuerden
en Consejo, aunque salven su voto, a no ser que
renuncien inmediatamente.
Articulo 129.- El Consejo de Ministros en pleno o los ministros
por separado pueden concurrir a las sesiones del Congreso.
"""


def test_the_constitution_is_not_split_by_its_page_header():
    declared_rows = identify_declared_laws(CONSTITUTION)

    parts = split_laws(CONSTITUTION, declared_rows, None)

    assert len(parts) == 1
    assert (parts[0].kind, parts[0].number) == ("CONSTITUCION POLITICA DEL PERU", "1993")
    assert "Articulo 1.- La defensa de la persona humana" in parts[0].text
    assert "Articulo 129.- El Consejo de Ministros" in parts[0].text


_COVER = """NORMAS LEGALES ACTUALIZADAS
CÓDIGO CIVIL
DECRETO LEGISLATIVO N° 295
LEY N° 23403
DECRETO SUPREMO N° 95
ÍNDICE GENERAL
TÍTULO PRELIMINAR
LIBRO PRIMERO - DERECHO DE LAS PERSONAS
LIBRO SEGUNDO - ACTO JURÍDICO
LIBRO TERCERO - DERECHO DE FAMILIA
LIBRO CUARTO - DERECHO DE SUCESIONES
LIBRO QUINTO - DERECHOS REALES
LIBRO SEXTO - LAS OBLIGACIONES
LIBRO SÉPTIMO - FUENTES DE LAS OBLIGACIONES
LIBRO OCTAVO - PRESCRIPCIÓN Y CADUCIDAD
LIBRO NOVENO - REGISTROS PÚBLICOS
LIBRO DÉCIMO - DERECHO INTERNACIONAL PRIVADO
TÍTULO FINAL
DISPOSICIONES COMPLEMENTARIAS
"""


_PROMULGATION = """CÓDIGO CIVIL
DECRETO LEGISLATIVO
N° 295
(Publicado en el Diario Oficial El Peruano el 25 de julio de 1984)
EL PRESIDENTE DE LA REPÚBLICA
POR CUANTO:
El Congreso de la República, por Ley N° 23403, ha delegado en el Poder
Ejecutivo la facultad de promulgar el Código Civil;
Ha dado el Decreto Legislativo siguiente:
Artículo 1.- Promúlgase el CÓDIGO CIVIL, aprobado por la Comisión Revisora
creada por la Ley N° 23403, según el texto adjunto.
Artículo 2.- El Código Civil entrará en vigencia el 14 de noviembre de 1984.
Dado en la Casa de Gobierno, en Lima, a los veinticuatro días del mes de
julio de mil novecientos ochenta y cuatro.
FERNANDO BELAUNDE TERRY
Presidente Constitucional de la República
"""

_STATUTE_1982 = """LEY QUE AUTORIZA AL PODER EJECUTIVO A PROMULGAR EL
CÓDIGO CIVIL Y CREA LA COMISIÓN REVISORA
LEY
N° 23403
EL PRESIDENTE DE LA REPÚBLICA
POR CUANTO:
El Congreso ha dado la Ley siguiente:
Artículo 1.- Autorízase al Poder Ejecutivo para que, mediante decreto
legislativo, promulgue el Código Civil.
Artículo 2.- La Comisión Revisora estará integrada por los miembros que
esta ley señala y por los que designe el Ministerio de Justicia.
POR TANTO:
Comuníquese al señor Presidente de la República para su promulgación.
Casa del Congreso, en Lima, a los veintisiete días del mes de mayo de mil
novecientos ochenta y dos.
Presidente del Senado
Presidente de la Cámara de Diputados
"""

_CLOSING_1965 = """Dado en la Casa de Gobierno, en Lima, al primer día del mes de marzo de
mil novecientos sesenta y cinco.
"""

_CLOSING_1965_REWORDED = """Expedido en la Casa de Gobierno, en Lima, al primer día del
mes de marzo de mil novecientos sesenta y cinco.
"""

_DECREE_1965 = (
    """DECRETO SUPREMO
N° 95
(de 1° de Marzo de 1965)
EL PRESIDENTE DE LA REPÚBLICA
CONSIDERANDO:
Que es necesario proceder a la revisión del Código Civil de 1936;
DECRETA:
1º.- Constitúyase una Comisión encargada del estudio y revisión del Código
Civil de 1936.
2º.- La Comisión a que se refiere el numeral anterior será presidida por el
Ministro de Justicia.
"""
    + _CLOSING_1965
    + """FERNANDO BELAUNDE TERRY
Presidente Constitucional de la República
Ministro de Justicia
"""
)

_CODE_HEADER = """CÓDIGO CIVIL
TÍTULO PRELIMINAR
"""

_INJECTED_CLOSING = "Regístrese, comuníquese y publíquese.\n"

_ROMANS = ("I", "II", "III", "IV", "V", "VI", "VII", "VIII", "IX", "X")

_BODIES = {
    "1": "La persona humana es sujeto de derecho desde su nacimiento.",
    "2": "La mujer puede solicitar judicialmente el reconocimiento del embarazo.",
    "1969": "Aquel que por dolo o culpa causa un daño a otro está obligado a indemnizarlo.",
}


def _articles_of_the_code() -> tuple[str, ...]:
    pieces = [f"Artículo {roman}.- Regla {roman} del Título Preliminar.\n" for roman in _ROMANS]
    pieces.append("CÓDIGO CIVIL\nLIBRO PRIMERO\nDERECHO DE LAS PERSONAS\n")
    for number in [str(n) for n in range(1, 41)] + ["1969"]:
        body = _BODIES.get(number, f"Contenido del artículo {number} del Código Civil.")
        pieces.append(f"Artículo {number}.- {body}\n")
    return tuple(pieces)


_CODE_ARTICLES = _articles_of_the_code()


def _code(closing_after: int | None = None) -> str:
    pieces = [_CODE_HEADER]
    articles = 0
    for piece in _CODE_ARTICLES:
        if closing_after is not None and articles == closing_after:
            pieces.append(_INJECTED_CLOSING)
            closing_after = None
        pieces.append(piece)
        articles += len(PATTERN_ARTICLE.findall(piece))
    return "".join(pieces)


_TEXT_DOC_60 = _COVER + _PROMULGATION + _STATUTE_1982 + _DECREE_1965 + _code()

_BLOCK_WITHOUT_IDENTITY = """REGLAMENTO INTERNO DE LA COMISIÓN REVISORA
(Publicado en el Diario Oficial El Peruano el 3 de junio de 1984)
CONSIDERANDO:
Que la Comisión Revisora requiere de un reglamento interno para sesionar;
Artículo 1.- La Comisión sesiona en el local del Ministerio de Justicia.
POR TANTO:
Regístrese, comuníquese y publíquese.
"""

_TEXT_WITH_A_FRAGMENT_WITHOUT_IDENTITY = (
    _COVER.replace("LEY N° 23403\n", "")
    + _PROMULGATION
    + _BLOCK_WITHOUT_IDENTITY
    + _DECREE_1965
    + _code()
)

_PROMULGATION_OF_THE_SECOND = """CÓDIGO PROCESAL CIVIL
DECRETO LEGISLATIVO
N° 296
(Publicado en el Diario Oficial El Peruano el 4 de marzo de 1992)
EL PRESIDENTE DE LA REPÚBLICA
POR CUANTO:
El Congreso de la República ha delegado en el Poder Ejecutivo la facultad
de promulgar el Código Procesal Civil;
Ha dado el Decreto Legislativo siguiente:
Artículo 1.- Promúlgase el CÓDIGO PROCESAL CIVIL, según el texto adjunto.
Artículo 2.- El presente decreto entrará en vigencia el 28 de julio de 1993.
Dado en la Casa de Gobierno, en Lima, a los cuatro días del mes de marzo
de mil novecientos noventa y dos.
FERNANDO BELAUNDE TERRY
Presidente Constitucional de la República
"""

_TEXT_WITH_TWO_HOSTS = (
    _COVER.replace("DECRETO SUPREMO N° 95\n", "DECRETO LEGISLATIVO N° 296\nDECRETO SUPREMO N° 95\n")
    + _PROMULGATION
    + _STATUTE_1982
    + _PROMULGATION_OF_THE_SECOND
    + _DECREE_1965
    + _code()
)

_TEXT_WITH_THE_STATUTE_IN_FRONT = _COVER + _STATUTE_1982 + _PROMULGATION + _DECREE_1965 + _code()


def _checked(declaration: Reproductions) -> Reproductions:
    declaration.check()
    return declaration


@dataclass(frozen=True)
class _Layout:
    text: str
    declared_rows: list[DeclaredLaw]
    declaration: Reproductions
    expected_articles: int

    def with_shifted_closing(self, articles: int) -> str:
        return self.text.replace(_code(), _code(closing_after=articles)).replace(
            _CLOSING_1965, _CLOSING_1965_REWORDED
        )

    def without_closing(self) -> str:
        return self.text.replace(_CLOSING_1965, "")

    def without_declaration(self) -> str:
        return self.text.replace("DECRETO SUPREMO N° 95\n", "").replace(
            "DECRETO SUPREMO\nN° 95\n", ""
        )

    def without_fragment(self) -> str:
        return self.text.replace(
            "(de 1° de Marzo de 1965)\nEL PRESIDENTE DE LA REPÚBLICA\nCONSIDERANDO:\n",
            "(de 1° de Marzo de 1965)\n",
        )

    def double_identity(self) -> str:
        return self.text.replace(_STATUTE_1982, _STATUTE_1982 + _STATUTE_1982)

    def only_the_decree_of_1965(self) -> Reproductions:
        return _checked(
            replace(
                self.declaration,
                antecedents=tuple(
                    a for a in self.declaration.antecedents if a.kind == "DECRETO SUPREMO"
                ),
            )
        )

    def only_the_statute_of_1982(self) -> Reproductions:
        return _checked(
            replace(
                self.declaration,
                antecedents=tuple(a for a in self.declaration.antecedents if a.kind == "LEY"),
                removes=(),
            )
        )


def _doc60() -> _Layout:
    declaration = _checked(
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
                    minimum_article_body=50,
                    promulgation_prefix="PROM",
                    expected_promulgations=("PROM-1", "PROM-2"),
                    minimum_statuses=(),
                ),
            ),
            removes=(("DECRETO SUPREMO", "95"),),
            rationale="maqueta del documento 60: el Código Civil bajo un decreto de 1965",
        )
    )
    return _Layout(
        text=_TEXT_DOC_60,
        declared_rows=identify_declared_laws(_TEXT_DOC_60),
        declaration=declaration,
        expected_articles=len(PATTERN_ARTICLE.findall(_TEXT_DOC_60))
        - len(PATTERN_ARTICLE.findall(_STATUTE_1982)),
    )


@pytest.fixture
def doc60() -> _Layout:
    return _doc60()


def test_the_layout_keeps_the_measured_geometry(doc60):
    parts = split_laws(doc60.text, doc60.declared_rows, None)

    assert [(p.kind, p.number) for p in parts] == [
        ("DECRETO LEGISLATIVO", "295"),
        ("LEY", "23403"),
        ("DECRETO SUPREMO", "95"),
    ]
    assert [len(parse_article_body(p.text)) for p in parts] == [2, 2, 51]

    since = doc60.text.index("DECRETO SUPREMO\nN° 95")
    assert len(PATTERN_CLOSING.findall(doc60.text, since)) == 1

    assert "1º.- Constitúyase una Comisión" in doc60.text
    assert PATTERN_ARTICLE.search(_DECREE_1965) is None


def test_the_antecedent_tail_returns_to_the_one_that_promulgates_it(doc60):
    parts = split_laws(doc60.text, doc60.declared_rows, doc60.declaration)

    assert [(p.kind, p.number) for p in parts] == [
        ("DECRETO LEGISLATIVO", "295"),
        ("LEY", "23403"),
        ("DECRETO LEGISLATIVO", "295"),
        ("DECRETO SUPREMO", "95"),
        ("DECRETO LEGISLATIVO", "295"),
    ]
    assert [p.number_prefix for p in parts] == ["PROM", None, None, None, None]

    articles = [len(parse_article_body(p.text)) for p in parts]
    assert articles == [2, 2, 0, 0, 51]
    assert sum(articles[i] for i in (0, 2, 4)) == doc60.expected_articles


def test_the_trim_removes_the_closing_hardware_from_the_antecedent(doc60):
    without_trimming = split_laws(doc60.text, doc60.declared_rows, None)
    trimmed = split_laws(doc60.text, doc60.declared_rows, doc60.declaration)

    before = parse_article_body(without_trimming[1].text)[-1]
    after = parse_article_body(trimmed[1].text)[-1]

    assert before.number == after.number == "2"
    assert len(after.text) < len(before.text)
    assert "POR TANTO" in before.text
    assert "POR TANTO" not in after.text
    assert "POR TANTO" in trimmed[2].text


@pytest.mark.parametrize(
    "mutation",
    [
        lambda t: t.replace("CÓDIGO CIVIL\n", "código civil\n"),
        lambda t: t.replace("CÓDIGO CIVIL\n", "CODIGO CIVIL\n"),
        lambda t: t.replace("CÓDIGO CIVIL\n", "CÓDIGO\nCIVIL\n"),
        lambda t: t.replace("CÓDIGO CIVIL\n", "CÓDIGO CIVIL PERUANO\n"),
        lambda t: t.replace("CÓDIGO CIVIL\n", ""),
    ],
)
def test_the_annex_title_is_not_an_anchor(doc60, mutation):
    mutated = mutation(doc60.text)
    assert mutated != doc60.text, "la mutación del título no ha tocado el texto"

    parts = split_laws(mutated, doc60.declared_rows, doc60.declaration)
    from_295 = [p for p in parts if (p.kind, p.number) == ("DECRETO LEGISLATIVO", "295")]

    assert sum(len(parse_article_body(p.text)) for p in from_295) == doc60.expected_articles


def test_the_shifted_cut_shouts(doc60):
    text = doc60.with_shifted_closing(articles=30)

    with pytest.raises(AntecedentNotApplicable, match="se queda con 30 artículos propios"):
        split_laws(text, doc60.declared_rows, doc60.declaration)


def test_the_host_floor_catches_the_undone_distribution(doc60):
    declaration = doc60.only_the_statute_of_1982()

    with pytest.raises(
        AntecedentNotApplicable,
        match="DECRETO LEGISLATIVO 295 acaba con al menos 50 artículos y se queda con 2",
    ):
        split_laws(doc60.text, doc60.declared_rows, declaration)


def test_without_statute_23403_declared_it_shouts(doc60):
    declaration = doc60.only_the_decree_of_1965()

    with pytest.raises(
        AntecedentNotApplicable,
        match=(
            "la cola de DECRETO SUPREMO 95 vuelve a LEY 23403 y la declaración dice "
            "DECRETO LEGISLATIVO 295"
        ),
    ):
        split_laws(doc60.text, doc60.declared_rows, declaration)


@pytest.mark.parametrize(
    "mutation,message",
    [
        ("without_closing", "no trae fórmula de promulgación"),
        ("without_declaration", "ya no aparece declarada en el texto"),
        ("without_fragment", "sigue declarándose en el texto pero ya no abre un fragmento"),
        ("double_identity", "aparecen en más de un fragmento"),
    ],
)
def test_the_guards_shout_with_their_reason(doc60, mutation, message):
    with pytest.raises(AntecedentNotApplicable, match=message):
        split_laws(getattr(doc60, mutation)(), doc60.declared_rows, doc60.declaration)


def test_an_antecedent_with_nobody_in_front_is_hung_from_no_one(doc60):
    declaration = _checked(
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
            ),
            hosts=(
                Host(
                    kind="DECRETO LEGISLATIVO",
                    number="295",
                    minimum_article_body=2,
                    promulgation_prefix=None,
                    expected_promulgations=(),
                    minimum_statuses=(),
                ),
            ),
            removes=(),
            rationale="la ley habilitante abre el documento",
        )
    )

    with pytest.raises(
        AntecedentNotApplicable,
        match="no hay ninguna norma identificada delante de él",
    ):
        split_laws(_TEXT_WITH_THE_STATUTE_IN_FRONT, doc60.declared_rows, declaration)


def test_a_fragment_without_identity_neither_breaks_the_distribution_nor_keeps_the_tail(doc60):
    declared_rows = identify_declared_laws(_TEXT_WITH_A_FRAGMENT_WITHOUT_IDENTITY)
    assert [(d.kind, d.number) for d in declared_rows] == [
        ("DECRETO LEGISLATIVO", "295"),
        ("DECRETO SUPREMO", "95"),
    ], "si quedara una identidad libre se la llevaría el bloque sin identidad"

    parts = split_laws(
        _TEXT_WITH_A_FRAGMENT_WITHOUT_IDENTITY,
        declared_rows,
        doc60.only_the_decree_of_1965(),
    )

    assert [(p.kind, p.number) for p in parts] == [
        ("DECRETO LEGISLATIVO", "295"),
        (None, None),
        ("DECRETO SUPREMO", "95"),
        ("DECRETO LEGISLATIVO", "295"),
    ]
    assert [len(parse_article_body(p.text)) for p in parts] == [2, 1, 0, 51]
    assert [p.number_prefix for p in parts] == ["PROM", None, None, None]


def test_the_derived_destination_must_be_the_declared_one(doc60):
    declaration = _checked(
        Reproductions(
            document=60,
            antecedents=(
                Antecedent(
                    kind="DECRETO SUPREMO",
                    number="95",
                    returns_to=("LEY", "23403"),
                    own_article_body=0,
                    rationale="decreto de 1965 reproducido como antecedente",
                ),
            ),
            hosts=(
                Host(
                    kind="LEY",
                    number="23403",
                    minimum_article_body=2,
                    promulgation_prefix=None,
                    expected_promulgations=(),
                    minimum_statuses=(),
                ),
            ),
            removes=(("DECRETO SUPREMO", "95"),),
            rationale="la cola del decreto de 1965 declarada hacia la ley habilitante",
        )
    )

    with pytest.raises(
        AntecedentNotApplicable,
        match=(
            "la cola de DECRETO SUPREMO 95 vuelve a DECRETO LEGISLATIVO 295 y la "
            "declaración dice LEY 23403"
        ),
    ):
        split_laws(_TEXT_WITH_THE_STATUTE_IN_FRONT, doc60.declared_rows, declaration)


def _test_host_law(kind: str, number: str, minimum: int) -> Host:
    return Host(
        kind=kind,
        number=number,
        minimum_article_body=minimum,
        promulgation_prefix="PROM",
        expected_promulgations=("PROM-1", "PROM-2"),
        minimum_statuses=(),
    )


def test_with_two_hosts_each_keeps_its_prefix():
    declaration = _checked(
        Reproductions(
            document=60,
            antecedents=(
                Antecedent(
                    kind="LEY",
                    number="23403",
                    returns_to=("DECRETO LEGISLATIVO", "295"),
                    own_article_body=2,
                    rationale="ley habilitante reproducida bajo el primer anfitrión",
                ),
                Antecedent(
                    kind="DECRETO SUPREMO",
                    number="95",
                    returns_to=("DECRETO LEGISLATIVO", "296"),
                    own_article_body=0,
                    rationale="decreto de 1965 reproducido bajo el segundo anfitrión",
                ),
            ),
            hosts=(
                _test_host_law("DECRETO LEGISLATIVO", "295", minimum=2),
                _test_host_law("DECRETO LEGISLATIVO", "296", minimum=50),
            ),
            removes=(("DECRETO SUPREMO", "95"),),
            rationale="dos anfitriones, cada uno con su reproducción detrás",
        )
    )
    declared_rows = identify_declared_laws(_TEXT_WITH_TWO_HOSTS)

    parts = split_laws(_TEXT_WITH_TWO_HOSTS, declared_rows, declaration)

    assert [(p.kind, p.number, p.number_prefix) for p in parts] == [
        ("DECRETO LEGISLATIVO", "295", "PROM"),
        ("LEY", "23403", None),
        ("DECRETO LEGISLATIVO", "295", None),
        ("DECRETO LEGISLATIVO", "296", "PROM"),
        ("DECRETO SUPREMO", "95", None),
        ("DECRETO LEGISLATIVO", "296", None),
    ]
    assert [len(parse_article_body(p.text)) for p in parts] == [2, 2, 0, 2, 0, 51]


def test_a_host_the_document_no_longer_brings_is_the_one_named():
    declaration = _checked(
        Reproductions(
            document=60,
            antecedents=(
                Antecedent(
                    kind="DECRETO SUPREMO",
                    number="95",
                    returns_to=("LEY", "99999"),
                    own_article_body=0,
                    rationale="decreto de 1965 reproducido como antecedente",
                ),
            ),
            hosts=(_test_host_law("LEY", "99999", minimum=2),),
            removes=(("DECRETO SUPREMO", "95"),),
            rationale="el anfitrión declarado no está en el documento",
        )
    )
    doc60 = _doc60()

    with pytest.raises(
        AntecedentNotApplicable,
        match="LEY 99999 está en la declaración y ya no aparece declarada en el texto",
    ):
        split_laws(doc60.text, doc60.declared_rows, declaration)


def test_a_host_receiving_from_nobody_does_not_blow_up_with_a_bare_error():
    orphan = Reproductions(
        document=60,
        antecedents=(
            Antecedent(
                kind="DECRETO SUPREMO",
                number="95",
                returns_to=("DECRETO LEGISLATIVO", "295"),
                own_article_body=0,
                rationale="decreto de 1965 reproducido como antecedente",
            ),
        ),
        hosts=(
            _test_host_law("DECRETO LEGISLATIVO", "295", minimum=50),
            _test_host_law("LEY", "23403", minimum=2),
        ),
        removes=(("DECRETO SUPREMO", "95"),),
        rationale="la LEY 23403 declarada anfitriona sin que nadie le devuelva nada",
    )

    with pytest.raises(ValueError, match="no reciben la cola de ningún antecedente"):
        orphan.check()

    declared_rows = identify_declared_laws(_TEXT_WITH_THE_STATUTE_IN_FRONT)
    parts = split_laws(_TEXT_WITH_THE_STATUTE_IN_FRONT, declared_rows, orphan)

    assert [(p.kind, p.number, p.number_prefix) for p in parts] == [
        ("LEY", "23403", None),
        ("DECRETO LEGISLATIVO", "295", "PROM"),
        ("DECRETO SUPREMO", "95", None),
        ("DECRETO LEGISLATIVO", "295", None),
    ]


def test_a_declaration_declaring_nothing_does_not_blow_up_with_a_bare_error():
    empty = Reproductions(document=60, antecedents=(), hosts=(), removes=(), rationale="nada")

    with pytest.raises(ValueError, match="no declara ningún antecedente"):
        empty.check()

    declared_rows = identify_declared_laws(_TEXT_DOC_60)
    assert split_laws(_TEXT_DOC_60, declared_rows, empty) == split_laws(
        _TEXT_DOC_60, declared_rows, None
    )


def test_the_publication_note_opens_the_law_even_if_the_previous_one_does_not_close():
    text = (
        "LEY N° 30714\n(Publicada en el Diario Oficial El Peruano el 30 de diciembre de 2017)\n"
        "EL PRESIDENTE DE LA REPUBLICA\nPOR CUANTO:\n"
        "Articulo 1.- Objeto de la ley\nEl regimen.\nArticulo 2.- Ambito de la ley\nTodos.\n"
        "DECRETO SUPREMO N° 003-2020-IN\n"
        "(Publicado en el Diario Oficial El Peruano el 14 de marzo de 2020)\n"
        "EL PRESIDENTE DE LA REPUBLICA\nCONSIDERANDO:\n"
        "Articulo 1.- Objeto del reglamento\nDesarrolla.\nArticulo 2.- Ambito\nTodos.\n"
    )
    declared_rows = identify_declared_laws(text)

    parts = split_laws(text, declared_rows, None)

    assert [(p.kind, p.number) for p in parts] == [
        ("LEY", "30714"),
        ("DECRETO SUPREMO", "003-2020-IN"),
    ]
    assert "Objeto del reglamento" not in parts[0].text


def test_a_regulation_without_heading_belongs_to_the_approving_decree():
    statute = (
        "DECRETO LEY N° 25977\n(Publicado en el Diario Oficial El Peruano el 22 de diciembre de 1992)\n"
        "EL PRESIDENTE DE LA REPUBLICA\nPOR CUANTO:\n"
        "Articulo 1.- Objeto\nNormar la pesca.\nArticulo 2.- Patrimonio\nDe la Nacion.\n"
        "POR TANTO:\nMando se publique y cumpla.\n"
    )
    decree = (
        "DECRETO SUPREMO N° 012-2001-PE\n"
        "(Publicado en el Diario Oficial El Peruano el 14 de marzo de 2001)\n"
        "EL PRESIDENTE DE LA REPUBLICA\nCONSIDERANDO:\n"
        "Articulo 1.- Apruebase el Reglamento de la Ley General de Pesca.\n"
        "Articulo 2.- Refrendo\nEl Ministro de Pesqueria.\n"
        "Dado en la Casa de Gobierno a los trece dias del mes de marzo del ano 2001.\n"
    )
    regulation = "Articulo 1.- Referencia\nA la Ley.\nArticulo 2.- Finalidad\nDesarrollar.\n"
    text = statute + decree + regulation

    parts = split_laws(text, identify_declared_laws(text), None)

    assert [(p.kind, p.number) for p in parts] == [
        ("DECRETO LEY", "25977"),
        ("DECRETO SUPREMO", "012-2001-PE"),
    ]
    assert "Referencia" in parts[1].text
