import pytest
from doubles import ExplodingJudge, JudgeWithRewriting

from leyes_pe.api.follow_up import is_reliable, resolve, stands_alone

INHERITANCE = (
    "¿Qué establece el artículo 660 del Código Civil respecto a la transmisión sucesoria?",
    "Desde la muerte de una persona, la herencia se trasmite a sus sucesores.",
)
GUARANTEE = (
    "¿Qué es la garantía legal de un producto?",
    "El proveedor responde por la idoneidad del producto, según el artículo 97 de la Ley 29571.",
)


@pytest.mark.parametrize(
    "question",
    [
        "Inteligencia artificial", "vacaciones", "delito de extorsión", "derechos de autor",
        "impuesto a la renta", "Ley 29571", "artículo 1969 del Código Civil",
        "¿Qué dice el artículo 2 de la Constitución?", "hola", "Buenos días", "gracias",
    ],
)  # fmt: skip
def test_a_new_topic_is_searched_as_is_without_calling_the_model(question):
    assert resolve(question, [INHERITANCE], judge=ExplodingJudge()) == (question, None)


@pytest.mark.parametrize(
    "question",
    [
        "¿y si son cuatro días?", "y la ley 29571", "requisitos", "plazo", "la sanción",
        "¿cómo se calcula?", "explícame mejor", "si renuncio", "cuatro días",
        "¿el artículo 25 de la Ley 29571 aplica en este caso?", "¿y eso?", "",
    ],
)  # fmt: skip
def test_what_may_depend_on_the_previous_is_decided_by_the_model(question):
    assert not stands_alone(question)


@pytest.mark.parametrize(
    ("question", "rewritten"),
    [
        ("¿Inteligencia artificial?", "¿Qué establece el artículo 660 sobre la sucesión?"),
        ("¿protección de datos personales?", "¿Qué pena tiene el robo agravado?"),
        (
            "¿Cuánto dura el periodo de prueba?",
            "¿Cuánto dura el periodo de prueba del artículo 660?",
        ),
        ("¿quién decide la fecha?", "El trabajador decide la fecha."),
    ],
)
def test_a_rewriting_that_changes_the_question_is_dropped(question, rewritten):
    judge = JudgeWithRewriting({question: rewritten})

    assert not is_reliable(question, rewritten)
    assert resolve(question, [INHERITANCE], judge=judge) == (question, question)


@pytest.mark.parametrize(
    ("question", "rewritten"),
    [
        ("¿y el artículo siguiente?", "¿Qué establece el artículo 661 del Código Civil?"),
        ("¿cuál es la sanción?", "¿Cuál es la sanción del artículo 661 del Código Civil?"),
        (
            "¿cuál es la sanción por ocultarlos?",
            "¿Cuál es la sanción por ocultar los bienes hereditarios?",
        ),
        ("explícame mejor", "¿Qué significa que la herencia se trasmita a los sucesores?"),
    ],
)
def test_a_rewriting_that_completes_the_question_is_used(question, rewritten):
    judge = JudgeWithRewriting({question: rewritten})

    assert resolve(question, [INHERITANCE], judge=judge) == (rewritten, rewritten)


@pytest.mark.parametrize("rewritten", ["¿y si ya lo usé?", "¿Qué pasa si ya lo usé?"])
def test_what_starts_with_y_is_not_searched_without_its_topic(rewritten):
    judge = JudgeWithRewriting({"¿y si ya lo usé?": rewritten})

    searched, view = resolve("¿y si ya lo usé?", [GUARANTEE], judge=judge)

    assert searched == view == "¿Qué es la garantía legal de un producto? ¿y si ya lo usé?"


def test_the_previous_question_is_not_dragged_without_limit():
    long = ("¿palabra? " * 60, "respuesta")

    searched, _ = resolve("¿y eso?", [long], judge=JudgeWithRewriting({}))

    assert searched == "¿y eso?"


def test_without_previous_conversation_the_model_is_not_called():
    assert resolve("¿y eso?", [], judge=ExplodingJudge()) == ("¿y eso?", None)
