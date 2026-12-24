import ast
import inspect
import math
import re

import pytest

from leyes_pe.config import Config
from leyes_pe.db.models import VECTOR_DIMENSIONS, Article, ArticleStatus, Law
from leyes_pe.engine import respond
from leyes_pe.engine.citations import PATTERN_MARK, verify_mechanically
from leyes_pe.engine.models import (
    Expansion,
    FailedCitation,
    FailureReason,
    QueryMode,
    Verdict,
)
from leyes_pe.llm import STAGES, LlmCall, Telemetry
from leyes_pe.llm import openai as openai_client
from leyes_pe.llm.openai import (
    DEFAULT_EXPLANATION,
    FAILURE_EXPLANATION,
    MAX_TOKENS_EXPAND,
    PRICES,
    PROMPT_EXPAND,
    PROMPT_RETRY,
    PROMPT_SPLIT,
    PROMPT_WRITER,
    SUBQUESTIONS_HEADER,
    TERMS_HEADER,
    JudgeOpenAi,
    WriterOpenAi,
    _read_verdict,
    check_credentials,
    cost_dollars,
    create_writer_and_judge,
    format_failures,
)
from leyes_pe.retrieval.embeddings import Variant, embed_corpus
from tests.doubles import FakeSdk

MODEL = "gpt-4.1-mini"


def _article(number: str = "5", text: str = "La sociedad responde.") -> Article:
    law = Law(kind="LEY", number="26887", summary="Ley General de Sociedades")
    return Article(number=number, text=text, status=ArticleStatus.IN_FORCE, law=law)


def _judge(sdk: FakeSdk, **kwargs) -> JudgeOpenAi:
    return JudgeOpenAi(client=sdk, model=MODEL, **kwargs)


def _writer(sdk: FakeSdk, **kwargs) -> WriterOpenAi:
    return WriterOpenAi(client=sdk, model=MODEL, **kwargs)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("SOSTIENE", Verdict.SUPPORTS),
        ("NO_SOSTIENE", Verdict.DOES_NOT_SUPPORT),
        ("NO_SE", Verdict.WITHOUT_VERDICT),
        ("  sostiene\n", Verdict.SUPPORTS),
        ("no_sostiene.", Verdict.DOES_NOT_SUPPORT),
        ("", Verdict.WITHOUT_VERDICT),
        ("Si, el articulo sostiene la afirmacion", Verdict.WITHOUT_VERDICT),
        ("SOSTIENE_PARCIALMENTE", Verdict.WITHOUT_VERDICT),
        ("QUIZAS", Verdict.WITHOUT_VERDICT),
    ],
)
def test_only_the_three_words_produce_a_verdict(raw, expected):
    assert _read_verdict(raw) is expected


def test_does_not_support_is_not_read_as_supports():
    assert _read_verdict("NO_SOSTIENE") is Verdict.DOES_NOT_SUPPORT
    assert _read_verdict("NO_SOSTIENE") is not Verdict.SUPPORTS


def test_when_in_doubt_it_never_approves():
    for raw in ["claro que si", "SOSTIENE?", "1", "yes", "SI", "afirmativo", "¡SOSTIENE!"]:
        assert _read_verdict(raw) is not Verdict.SUPPORTS, raw


def test_the_judge_prompt_asks_for_the_words_the_parser_knows():
    asked = re.search(r"Responde UNA palabra: (.+)\.", openai_client.PROMPT_JUDGE)[1]
    assert set(re.split(r", | o ", asked)) == set(openai_client.VERDICTS)


def test_an_api_failure_is_no_verdict_and_not_an_exception():
    sdk = FakeSdk(error=RuntimeError("429 rate limit"))

    verdict = _judge(sdk).supports("La sociedad responde", _article())

    assert verdict is Verdict.WITHOUT_VERDICT


def test_a_failure_expanding_leaves_the_query_unexpanded():
    sdk = FakeSdk(error=RuntimeError("timeout"))

    assert _judge(sdk).expand("me pueden despedir por faltar tres dias?") == Expansion()


def test_a_failure_composing_returns_no_made_up_prose():
    sdk = FakeSdk(error=RuntimeError("500"))

    assert _writer(sdk).compose("responsabilidad del gerente", [_article()]) == ""


def test_the_swallowed_failure_is_recorded():
    sdk = FakeSdk(error=RuntimeError("429 rate limit"))
    telemetry = Telemetry()

    _judge(sdk, telemetry=telemetry).supports("X", _article())

    assert len(telemetry.calls) == 1
    assert telemetry.calls[0].error is not None
    assert "RuntimeError" in telemetry.calls[0].error
    assert telemetry.failed == 1


def test_an_answer_outside_the_vocabulary_is_counted_separately():
    sdk = FakeSdk(answers=["Pues depende del caso"])
    telemetry = Telemetry()

    verdict = _judge(sdk, telemetry=telemetry).supports("X", _article())

    assert verdict is Verdict.WITHOUT_VERDICT
    assert telemetry.out_of_vocabulary == 1


def test_the_prompt_numbering_is_the_one_resolving_the_marks():
    articles = [
        _article("5", text="PRIMERO. La sociedad responde."),
        _article("6", text="SEGUNDO. El plazo es de treinta dias."),
        _article("7", text="TERCERO. El gerente responde."),
    ]
    sdk = FakeSdk(answers=["Responde [1]."])

    _writer(sdk).compose("responsabilidad", articles)

    prompt = sdk.prompts[0]
    for position, article in enumerate(articles, start=1):
        assert f"[{position}]" in prompt
        assert prompt.index(f"[{position}]") < prompt.index(article.text)
        if position < len(articles):
            assert prompt.index(article.text) < prompt.index(f"[{position + 1}]")
    assert "[0]" not in prompt
    assert f"[{len(articles) + 1}]" not in prompt


def test_the_judge_sees_neither_the_question_nor_the_other_citations():
    sdk = FakeSdk()
    article = _article("190", text="El gerente responde ante la sociedad.")

    _judge(sdk).supports("El gerente responde por negligencia grave", article)

    prompt = sdk.prompts[0]
    assert "El gerente responde por negligencia grave" in prompt
    assert "El gerente responde ante la sociedad." in prompt
    assert "gerente de una sociedad anonima" not in prompt.lower()
    assert "26887" not in prompt


def test_the_writer_prompt_asks_for_one_assertion_per_citation():
    sdk = FakeSdk(answers=["Responde [1]."])

    _writer(sdk).compose("transmision sucesoria", [_article("5")])

    prompt = sdk.prompts[0]
    assert "UNA AFIRMACIÓN POR CITA" in prompt
    assert "se parte en dos frases, cada una con su marca" in prompt
    assert "viajan SIN marca" in prompt


def test_the_writer_prompt_takes_the_marks_out_of_headings_and_examples():
    sdk = FakeSdk(answers=["Responde [1]."])

    _writer(sdk).compose("transmision sucesoria", [_article("5")])

    prompt = sdk.prompts[0]
    assert "NUNCA una marca dentro de un encabezado" in prompt
    assert 'por "Ejemplo:"' in prompt
    assert "en una frase aparte, después del ejemplo, con su marca" in prompt


@pytest.mark.parametrize(
    ("name", "template"),
    [
        ("PROMPT_REDACTOR", PROMPT_WRITER),
        ("PROMPT_REINTENTO", PROMPT_RETRY),
        ("PROMPT_PARTIR", PROMPT_SPLIT),
    ],
)
def test_no_example_in_the_prompts_is_a_citable_mark(name, template):
    assert PATTERN_MARK.search(template) is None, f"{name}: {template}"


def test_the_retry_orders_splitting_the_sentence_and_not_just_fixing_the_citation():
    for reason in (FailureReason.NOT_SUPPORTED, FailureReason.JUDGE_WITHOUT_VERDICT):
        failures = [
            FailedCitation(
                mark=1,
                reason=reason,
                assertion="Si pese a ello celebran el matrimonio, este es nulo",
            )
        ]
        sdk = FakeSdk(answers=["Responde [1]."])

        _writer(sdk).compose("impedimentos matrimoniales", [_article("5")], failures)

        block = sdk.prompts[0].split("Tu respuesta anterior")[1]
        assert "PÁRTELA" in block, reason
        assert "una frase por afirmación" in block, reason
        assert block.index("PÁRTELA") < block.index("quítala"), reason
        assert block.index("PÁRTELA") < block.index("Reescribe la RESPUESTA"), reason


def test_a_made_up_mark_does_not_ask_to_split_anything():
    failures = [
        FailedCitation(
            mark=9,
            reason=FailureReason.NOT_RETRIEVED,
            assertion="El plazo es de treinta dias",
        )
    ]
    sdk = FakeSdk(answers=["Responde [1]."])

    _writer(sdk).compose("responsabilidad", [_article("5")], failures)

    block = sdk.prompts[0].split("Tu respuesta anterior")[1]
    assert "PÁRTELA" not in block
    assert "El plazo es de treinta dias" in block
    assert "Reescribe la RESPUESTA" in block


def test_the_retry_tells_the_model_what_failed():
    articles = [_article("5")]
    sdk = FakeSdk(answers=["Responde [1]."])
    failures = [
        FailedCitation(
            mark=9,
            reason=FailureReason.NOT_RETRIEVED,
            assertion="El plazo es de treinta dias",
        ),
    ]

    writer = _writer(sdk)
    writer.compose("responsabilidad", articles)
    writer.compose("responsabilidad", articles, failures)

    first, second = sdk.prompts
    assert "El plazo es de treinta dias" not in first
    assert "El plazo es de treinta dias" in second
    assert "9" in second.split("Tu respuesta anterior")[1]


@pytest.mark.parametrize("explanation", [*FAILURE_EXPLANATION.values(), DEFAULT_EXPLANATION])
def test_no_failure_explanation_has_a_mark_or_an_unfilled_gap(explanation):
    assert "[" not in explanation, explanation
    assert "{" not in explanation, explanation


@pytest.mark.parametrize("reason", list(FailureReason))
def test_the_retry_does_not_hand_the_model_a_citable_sentence(reason):
    failures = [FailedCitation(mark=8, reason=reason, assertion="El plazo es de treinta dias")]
    sdk = FakeSdk(answers=["Responde [1]."])

    writer = _writer(sdk)
    writer.compose("robo con arma blanca", [_article("5")], failures)

    block = sdk.prompts[0].split("Tu respuesta anterior")[1]
    assert PATTERN_MARK.search(block) is None, block


@pytest.mark.parametrize("reason", list(FailureReason))
def test_the_literal_echo_of_the_retry_no_longer_yields_an_empty_assertion(reason):
    failures = [FailedCitation(mark=8, reason=reason, assertion="El plazo es de treinta dias")]
    articles = [_article(str(n)) for n in range(1, 11)]
    sdk = FakeSdk(answers=["Responde [1]."])

    _writer(sdk).compose("robo", articles, failures)
    echo = sdk.prompts[0].split("Tu respuesta anterior")[1]

    citations, failed = verify_mechanically(echo, articles)
    assert citations == [] and failed == []


def test_a_reason_that_does_not_exist_yet_does_not_give_away_a_mark():
    failures = [FailedCitation(mark=8, reason="recorte_del_articulo", assertion="El plazo")]

    line = format_failures(failures)

    assert PATTERN_MARK.search(line) is None, line
    assert "8" in line


def test_expand_returns_one_term_per_line_and_drops_the_garbage():
    sdk = FakeSdk(answers=["inasistencia injustificada\n\nfalta grave\n  \nabandono de trabajo\n"])

    expansion = _judge(sdk).expand("me pueden despedir por faltar tres dias?")

    assert expansion == Expansion(
        terms=["inasistencia injustificada", "falta grave", "abandono de trabajo"]
    )


def test_expand_separates_the_terms_from_the_subquestions():
    raw = (
        "TÉRMINOS\n"
        "sucesión a título universal\n"
        "orden sucesorio\n"
        "SUB-PREGUNTAS\n"
        "¿en qué momento se transmiten los bienes del causante?\n"
        "¿quiénes heredan y en qué orden?\n"
    )
    sdk = FakeSdk(answers=[raw])

    expansion = _judge(sdk).expand("¿qué factores determinan la transmisión sucesoria?")

    assert expansion == Expansion(
        terms=["sucesión a título universal", "orden sucesorio"],
        subquestions=[
            "¿en qué momento se transmiten los bienes del causante?",
            "¿quiénes heredan y en qué orden?",
        ],
    )


def test_the_empty_subquestions_block_is_a_valid_answer():
    sdk = FakeSdk(answers=["TÉRMINOS\ninasistencia injustificada\nfalta grave\nSUB-PREGUNTAS\n"])

    expansion = _judge(sdk).expand("me pueden despedir por faltar tres dias?")

    assert expansion == Expansion(terms=["inasistencia injustificada", "falta grave"])


def test_the_header_is_recognized_even_dressed_in_markdown():
    sdk = FakeSdk(answers=["**Términos:**\norden sucesorio\n**Sub-preguntas:**\n¿quién hereda?\n"])

    expansion = _judge(sdk).expand("¿qué es la sucesión?")

    assert expansion == Expansion(terms=["orden sucesorio"], subquestions=["¿quién hereda?"])


def test_expand_asks_for_its_own_token_ceiling_and_not_the_class_one():
    sdk = FakeSdk(answers=["TÉRMINOS\nfalta grave\n"])

    _judge(sdk).expand("me pueden despedir por faltar tres dias?")

    assert sdk.calls[0]["max_completion_tokens"] == MAX_TOKENS_EXPAND
    assert MAX_TOKENS_EXPAND != _judge(sdk).max_tokens


def test_the_expand_prompt_asks_for_both_things_and_allows_not_decomposing():
    assert TERMS_HEADER in PROMPT_EXPAND
    assert SUBQUESTIONS_HEADER in PROMPT_EXPAND
    assert "VACÍO" in PROMPT_EXPAND
    one_off = PROMPT_EXPAND.split("Ejemplo de pregunta puntual:")[1]
    one_off = one_off.split("Ejemplo de pregunta que se explica por partes:")[0]
    after_the_header = one_off.split(SUBQUESTIONS_HEADER)[1]
    assert after_the_header.strip() == ""


def test_rewrite_sends_the_previous_turn_and_returns_only_the_question():
    sdk = FakeSdk(answers=["  pueden reducirse las vacaciones a cuatro dias?\n"])

    standalone = _judge(sdk).rewrite(
        "y si son cuatro dias?", [("vacaciones anuales?", "30 dias [1]...")]
    )

    assert standalone == "pueden reducirse las vacaciones a cuatro dias?"
    prompt = sdk.prompts[0]
    assert "vacaciones anuales?" in prompt
    assert "30 dias [1]..." in prompt
    assert "y si son cuatro dias?" in prompt


@pytest.mark.parametrize(
    "sdk",
    [FakeSdk(error=RuntimeError("timeout")), FakeSdk(answers=[" \n"])],
    ids=["la llamada fallo", "el modelo no dijo nada"],
)
def test_a_rewriting_that_does_not_arrive_leaves_the_question_as_it_was(sdk):
    assert _judge(sdk).rewrite("y si son cuatro dias?", [("a", "b")]) == "y si son cuatro dias?"


def test_without_history_the_model_is_not_called_to_rewrite():
    sdk = FakeSdk()

    assert _judge(sdk).rewrite("plazo de prescripcion?", []) == "plazo de prescripcion?"
    assert sdk.calls == []


def test_rewrite_does_not_use_the_verdict_ceiling():
    sdk = FakeSdk(answers=["pueden reducirse las vacaciones a cuatro dias?"])

    _judge(sdk).rewrite("y si son cuatro dias?", [("a", "b")])

    assert sdk.calls[0]["max_completion_tokens"] == 120


def test_the_very_long_article_is_trimmed_and_it_says_so():
    long = "A" * 50_000
    sdk = FakeSdk()

    _judge(sdk, max_article_characters=6_000).supports("X", _article(text=long))

    prompt = sdk.prompts[0]
    assert len(prompt) < 8_000
    assert "[texto recortado" in prompt


def test_temperature_and_reasoning_do_not_travel_together():
    without_reasoning = FakeSdk()
    _judge(without_reasoning).supports("X", _article())
    assert without_reasoning.calls[0]["temperature"] == 0
    assert "reasoning_effort" not in without_reasoning.calls[0]

    reasoning = FakeSdk()
    _judge(reasoning, effort="low").supports("X", _article())
    assert reasoning.calls[0]["reasoning_effort"] == "low"
    assert "temperature" not in reasoning.calls[0]

    is_off = FakeSdk()
    _judge(is_off, effort="none").supports("X", _article())
    assert is_off.calls[0] == {**is_off.calls[0], "reasoning_effort": "none", "temperature": 0}


def test_stages_names_all_that_call_the_model():
    tree = ast.parse(inspect.getsource(openai_client))

    stages = set()
    for node in ast.walk(tree):
        if not (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "_fill_in"
        ):
            continue
        assert node.args, "se espera `_fill_in(etapa, ...)` con la etapa delante"
        assert isinstance(node.args[0], ast.Constant), ast.dump(node.args[0])
        stages.add(node.args[0].value)

    assert stages == set(STAGES)


def test_a_model_without_price_does_not_cost_zero():
    known = LlmCall(
        stage="juzgar",
        model="gpt-4.1-mini",
        input_tokens=1_000_000,
        output_tokens=1_000_000,
        seconds=1.0,
    )
    assert cost_dollars(known) == pytest.approx(
        PRICES["gpt-4.1-mini"][0] + PRICES["gpt-4.1-mini"][1]
    )

    unknown = LlmCall(
        stage="juzgar",
        model="modelo-que-no-esta-en-la-tabla",
        input_tokens=1000,
        output_tokens=1000,
        seconds=1.0,
    )
    assert cost_dollars(unknown) is None


def test_the_telemetry_breaks_down_by_stage():
    telemetry = Telemetry()
    telemetry.register(LlmCall("redactar", "gpt-5.4", 2000, 300, 3.0))
    telemetry.register(LlmCall("juzgar", MODEL, 400, 5, 0.8))
    telemetry.register(LlmCall("juzgar", MODEL, 500, 5, 0.9))

    by_stage = telemetry.by_stage()

    assert set(by_stage) == {"redactar", "juzgar"}
    assert by_stage["juzgar"].calls == 2
    assert by_stage["juzgar"].input_tokens == 900
    assert by_stage["redactar"].seconds == pytest.approx(3.0)


def test_the_telemetry_withstands_judges_in_parallel():
    from concurrent.futures import ThreadPoolExecutor

    telemetry = Telemetry()
    with ThreadPoolExecutor(max_workers=8) as pool:
        list(
            pool.map(
                lambda i: telemetry.register(LlmCall("juzgar", MODEL, 1, 1, 0.0)),
                range(400),
            )
        )

    assert len(telemetry.calls) == 400
    assert telemetry.by_stage()["juzgar"].calls == 400


def test_emptying_takes_what_was_noted_and_does_not_delete_it_from_the_asker():
    telemetry = Telemetry()
    telemetry.register(LlmCall("redactar", MODEL, 10, 2, 0.1))

    first_row = telemetry.empty_out()
    telemetry.register(LlmCall("juzgar", MODEL, 20, 1, 0.2))

    assert [ll.stage for ll in first_row] == ["redactar"]
    assert [ll.stage for ll in telemetry.calls] == ["juzgar"]


def test_a_bad_key_is_detected_before_spending_the_measurement():
    healthy = _judge(FakeSdk())
    assert check_credentials(healthy, _writer(FakeSdk())) is None

    broken = _judge(FakeSdk(error=RuntimeError("401 Incorrect API key provided")))
    problem = check_credentials(broken, _writer(FakeSdk()))
    assert problem is not None
    assert "401" in problem


def test_the_probe_tests_both_roles_with_their_model_and_parameters():
    good_sdk = FakeSdk()
    broken_sdk = FakeSdk(error=RuntimeError("400 temperature does not support 0"))

    problem = check_credentials(_judge(good_sdk), _writer(broken_sdk))

    assert problem is not None
    assert "redactor" in problem.lower()
    assert "400" in problem

    problem = check_credentials(_judge(broken_sdk), _writer(good_sdk))
    assert problem is not None
    assert "juez" in problem.lower()


def test_the_probe_sends_the_parameters_of_each_role_and_not_the_other_one():
    judge_sdk, writer_sdk = FakeSdk(), FakeSdk()

    assert check_credentials(_judge(judge_sdk), _writer(writer_sdk, effort="none")) is None

    (writer_call,) = writer_sdk.calls
    assert writer_call["reasoning_effort"] == "none"
    assert writer_call["temperature"] == 0

    (judge_call,) = judge_sdk.calls
    assert "reasoning_effort" not in judge_call


def _test_config(**changes) -> Config:
    base = {"llm_model": "modelo-capaz", "llm_fast_model": "modelo-rapido"}
    return Config(**{**base, **changes})


def test_create_writer_and_judge_reuses_the_given_sdk():
    sdk = FakeSdk(answers=[])

    writer, judge = create_writer_and_judge(_test_config(), sdk=sdk)

    assert writer.client is sdk
    assert judge.client is sdk
    assert writer.telemetry is judge.telemetry


def test_the_borrowed_sdk_does_not_skip_the_config_validations():
    with pytest.raises(RuntimeError, match="LLM_MODEL"):
        create_writer_and_judge(_test_config(llm_model=""), sdk=FakeSdk())


class _ConstantEmbedder:
    @property
    def name(self) -> str:
        return "constante"

    @property
    def dimensions(self) -> int:
        return VECTOR_DIMENSIONS

    def embed(self, texts: list[str]) -> list[list[float]]:
        vector = [0.0] * VECTOR_DIMENSIONS
        vector[0] = math.cos(0.3)
        vector[1] = math.sin(0.3)
        return [list(vector) for _ in texts]


def test_a_bursting_judge_does_not_take_the_query_down(session):
    law = Law(kind="LEY", number="26887", summary="Ley General de Sociedades")
    law.articles.append(Article(number="190", text="El gerente responde ante la sociedad."))
    session.add(law)
    session.flush()
    session.commit()
    embedder = _ConstantEmbedder()
    embed_corpus(session, embedder, Variant.ONLY, run_batch=4)

    is_down = _judge(FakeSdk(error=RuntimeError("429 rate limit")))
    writer = _writer(FakeSdk(answers=["El gerente responde ante la sociedad [1]."]))

    answer = respond(session, embedder, "responsabilidad del gerente", writer=writer, judge=is_down)

    assert answer.text is None
    assert answer.retrieved_articles
    assert [f.reason for f in answer.failed] == [FailureReason.JUDGE_WITHOUT_VERDICT]
    assert answer.mode is QueryMode.TECHNICAL
