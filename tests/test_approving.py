from leyes_pe.ingestion.approving import split_off_the_annex, split_off_the_approving
from leyes_pe.ingestion.article_body import parse_article_body

DECREE = (
    "Artículo 1.- Aprobación\nApruébese el Reglamento, que consta de tres artículos.\n"
    "Artículo 2.- Derogación\nDeróguese la Resolución Ministerial N° 097-2012-PCM.\n"
    "Artículo 3.- Refrendo\nEs refrendado por la Presidenta del Consejo de Ministros.\n"
)


def _numbers(text: str) -> list[str]:
    return [a.number for a in split_off_the_approving(parse_article_body(text))]


def test_the_regulation_keeps_the_number():
    text = DECREE + (
        "REGLAMENTO\nArtículo 1.- Objeto\nRegula.\nArtículo 2.- Finalidad\nDesarrollar.\n"
        "Artículo 3.- Ámbito\nTodos.\nArtículo 4.- Referencia\nMenciones.\n"
    )

    assert _numbers(text) == ["PROM-1", "PROM-2", "PROM-3", "1", "2", "3", "4"]


def test_what_is_not_repeated_keeps_its_number():
    text = DECREE + "REGLAMENTO\nArtículo 1.- Objeto\nRegula.\nArtículo 2.- Fin\nDesarrollar.\n"

    assert _numbers(text) == ["PROM-1", "PROM-2", "3", "1", "2"]


def test_the_preliminary_title_belongs_to_the_approved_text():
    text = (
        "Artículo 1.- Promúlgase el Código Penal.\n"
        "TÍTULO PRELIMINAR\nArtículo I.- Finalidad\nPrevenir.\nArtículo II.- Legalidad\nNadie.\n"
        "LIBRO PRIMERO\nArtículo 1.- Territorio\nSe aplica.\nArtículo 2.- Fuera\nTambién.\n"
    )

    assert _numbers(text) == ["PROM-1", "I", "II", "1", "2"]


def test_the_foreign_article_transcribed_by_the_decree_is_not_renamed():
    text = (
        "Artículo 1.- Aprobación\nApruébese el Texto Único Ordenado.\n"
        "Artículo 89.- Velocidad\nLa que se indique.\n"
        "Artículo 2.- Publicación\nEn el portal.\n"
        "Artículo 1.- Objeto\nRegula.\nArtículo 2.- Ámbito\nTodos.\n"
        "Artículo 89.- Velocidad\nOtra.\n"
    )

    assert _numbers(text) == ["PROM-1", "89", "PROM-2", "1", "2", "89"]
    assert [a.cited for a in split_off_the_approving(parse_article_body(text))] == [
        False,
        True,
        False,
        False,
        False,
        False,
    ]


def test_without_approval_nothing_is_touched():
    text = (
        "Artículo 1.- Modificación del Código Penal\nModifícanse dos artículos.\n"
        "Artículo 2.- Otra\nRige.\n"
        "Artículo 1.- Marco\nLa presente Ley desarrolla.\nArtículo 2.- Principios\nSon.\n"
    )

    assert _numbers(text) == ["1", "2", "1", "2"]


BYLAWS = (
    "Artículo 1.- El Colegio es persona jurídica.\nArtículo 2.- Son sus fines defender.\n"
    "Artículo 3.- Lo conforman los periodistas.\n"
)
ETHICS_CODE = "Artículo 1.- Proceder con honor.\nArtículo 2.- Ejercer con honestidad.\n"


def _with_annex(text: str) -> list[str]:
    return [a.number for a in split_off_the_annex(parse_article_body(text))]


def test_the_annex_that_starts_over_does_not_cover_the_main_text():
    assert _with_annex(BYLAWS + ETHICS_CODE) == ["1", "2", "3", "ANX-1", "ANX-2"]


def test_an_index_is_not_a_text_with_annex():
    index = "Artículo 1.- Objeto\nArtículo 2.- Finalidad\nArtículo 3.- Ámbito\n"

    assert _with_annex(index + BYLAWS) == ["1", "2", "3", "1", "2", "3"]
