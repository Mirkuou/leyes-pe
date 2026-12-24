"""El cliente de OpenAI y sus instrucciones."""

from __future__ import annotations

import time
import unicodedata
from dataclasses import dataclass, field, replace

from leyes_pe.config import Config
from leyes_pe.db.models import Article
from leyes_pe.engine.models import Expansion, FailedCitation, Verdict
from leyes_pe.llm.telemetry import LlmCall, Telemetry

PROMPT_WRITER = """Eres un asistente jurídico que responde sobre normativa peruana.

Responde la pregunta usando ÚNICAMENTE los artículos numerados de abajo.

REGLAS QUE NO PUEDES ROMPER:
1. Cita SOLO con marcas [n], donde n es el número del artículo en esta lista.
2. NUNCA escribas una referencia legal en prosa ("el artículo 400 de la Ley
   General de Sociedades"). Si quieres citar, usa la marca.
3. Si los artículos NO responden la pregunta, dilo. No completes con lo que
   sepas de derecho peruano: lo que no está abajo, no existe para esta
   respuesta.
4. Si un artículo está MODIFICADO, dilo al usarlo, con su fecha.
5. UNA AFIRMACIÓN POR CITA. Cada frase que lleve una marca afirma UNA sola
   cosa: la que dice ESE artículo y nada más. Una frase que necesite dos
   artículos se parte en dos frases, cada una con su marca.
     mal:  El heredero sucede desde la muerte del causante, salvo que haya
           sido declarado indigno [n].
     bien: El heredero sucede desde la muerte del causante [n]. No sucede
           quien ha sido declarado indigno [m].
6. La síntesis y los conectores viajan SIN marca. Lo que ata dos artículos, lo
   que ordena la respuesta y lo que la resume es tuyo, no de un artículo: va
   como prosa, sin marca. Marcar una frase de síntesis es pedirle a un
   artículo que sostenga algo que no dice.
7. NUNCA una marca dentro de un encabezado, ni dentro de una línea que empiece
   por "Ejemplo:". Un ejemplo es un caso que te inventas tú, y no lo dice
   ningún artículo: ilustra, no cita. Si hace falta decir qué artículo lo
   regula, ponlo en una frase aparte, después del ejemplo, con su marca.

ARTÍCULOS:
{articles}

PREGUNTA: {query}"""

PROMPT_RETRY = """
Tu respuesta anterior tenía citas que no se pudieron verificar. Por cada una,
la frase que escribiste y qué le pasó:

{failures}

Reescríbela con LOS MISMOS artículos, corrigiendo esas citas.
{split}
Si una afirmación no la sostiene ningún artículo de la lista, quítala.

Reescribe la RESPUESTA, no este aviso: el usuario no lo ha visto y no debe
leer nada sobre citas, marcas ni correcciones. Cada frase con marca tiene que
poder leerse sola y decir algo de derecho."""

PROMPT_SPLIT = """
Antes de quitar nada: mira si esa frase afirmaba DOS cosas. Casi siempre es
eso -- dos plazos, la regla y su excepción, dos requisitos -- en una sola
frase. PÁRTELA: una frase por afirmación, y en cada frase la marca del
artículo que dice ESA afirmación. Partir es lo primero que hay que probar.
"""

REASONS_FIXED_BY_SPLITTING = frozenset({"no_sostenida", "juez_sin_veredicto"})

PROMPT_JUDGE = """¿El siguiente artículo sostiene esta afirmación?

AFIRMACIÓN: {assertion}

ARTÍCULO: {article_text}

Responde UNA palabra: SOSTIENE, NO_SOSTIENE o NO_SE.
Responde NO_SE si no puedes decidirlo con el artículo delante."""

# Lo usan la instrucción y el lector: si difieren, se pierde la expansión.
TERMS_HEADER = "TÉRMINOS"
SUBQUESTIONS_HEADER = "SUB-PREGUNTAS"

PROMPT_EXPAND = f"""Prepara esta pregunta para buscar en la normativa peruana.

Devuelve DOS bloques con estas cabeceras exactas, y nada más:

{TERMS_HEADER}
De 2 a 4 términos con los que la normativa peruana nombraría lo que se
pregunta, uno por línea, sin numerar ni explicar.

{SUBQUESTIONS_HEADER}
Las preguntas atómicas en las que se descompone, una por línea, sin numerar.
Atómica quiere decir que se contesta con UN artículo. De 2 a 5 cuando la
pregunta es de las que se explican por partes.
**Si la pregunta es puntual y se contesta con un solo artículo, deja este
bloque VACÍO**: inventar sub-preguntas donde no las hay solo mete ruido.

Ejemplo de pregunta puntual:
  pregunta: ¿me pueden despedir por faltar tres días?
  {TERMS_HEADER}
  inasistencia injustificada
  falta grave
  abandono de trabajo
  {SUBQUESTIONS_HEADER}

Ejemplo de pregunta que se explica por partes:
  pregunta: ¿qué factores determinan la transmisión sucesoria?
  {TERMS_HEADER}
  sucesión a título universal
  orden sucesorio
  indignidad para suceder
  {SUBQUESTIONS_HEADER}
  ¿en qué momento se transmiten los bienes del causante?
  ¿quiénes heredan y en qué orden?
  ¿quién queda excluido de la herencia?
  ¿cómo se acepta o se renuncia a una herencia?

PREGUNTA: {{query}}"""

MAX_TOKENS_EXPAND = 300

PROMPT_REWRITE = """Reescribe la última pregunta para que se entienda sola,
sin necesidad de la conversación anterior.

CONVERSACIÓN ANTERIOR
Pregunta: {previous_question}
Respuesta: {previous_answer}

ÚLTIMA PREGUNTA: {question}

Hay dos casos:
1. Depende de la conversación anterior (le falta de qué o de quién habla):
   reescríbela entera con el tema que le falta.
2. Cambia de tema, o ya se entiende sola: devuélvela tal cual, sin añadirle nada
   de la conversación anterior, aunque sean solo una o dos palabras.

Ejemplo, si antes se hablaba del alquiler de una casa:
«¿y si debe dos meses?» -> ¿Qué pasa si el inquilino debe dos meses de alquiler?
«licencia de conducir» -> licencia de conducir

Devuelve SOLO la pregunta, en una línea, sin comillas ni explicaciones."""

FAILURE_EXPLANATION = {
    "no_recuperada": "la lista no tiene ningún artículo con ese número",
    "no_sostenida": "ese artículo no dice lo que se le atribuye",
    "juez_sin_veredicto": "no se pudo comprobar contra ese artículo",
}

DEFAULT_EXPLANATION = "no se pudo verificar"


VERDICTS = {
    "SOSTIENE": Verdict.SUPPORTS,
    "NO_SOSTIENE": Verdict.DOES_NOT_SUPPORT,
    "NO_SE": Verdict.WITHOUT_VERDICT,
}

ORNAMENTS = " \t\r\n.*`\"'"


def _read_verdict(answer: str) -> Verdict:
    return VERDICTS.get(answer.strip(ORNAMENTS).upper(), Verdict.WITHOUT_VERDICT)


def _bare(line: str) -> str:
    without_accents = unicodedata.normalize("NFKD", line)
    return "".join(c for c in without_accents if c.isalnum()).upper()


HEADERS = {
    _bare(TERMS_HEADER): "terms",
    _bare(SUBQUESTIONS_HEADER): "subquestions",
}


def _read_expansion(raw: str) -> Expansion:
    blocks: dict[str, list[str]] = {"terms": [], "subquestions": []}
    destination = blocks["terms"]
    for line in raw.splitlines():
        clean = line.strip()
        if not clean:
            continue
        name = HEADERS.get(_bare(clean))
        if name is not None:
            destination = blocks[name]
            continue
        destination.append(clean)
    return Expansion(terms=blocks["terms"], subquestions=blocks["subquestions"])


PRICES: dict[str, tuple[float, float]] = {
    "gpt-5.6-sol": (5.00, 30.00),
    "gpt-5.6-terra": (2.00, 12.00),
    "gpt-5.6-luna": (0.20, 1.20),
    "gpt-5.5": (5.00, 30.00),
    "gpt-5.4": (2.50, 15.00),
    "gpt-5.4-mini": (0.75, 4.50),
    "gpt-5.4-nano": (0.20, 1.25),
    "gpt-4.1": (2.00, 8.00),
    "gpt-4.1-mini": (0.40, 1.60),
    "gpt-4.1-nano": (0.10, 0.40),
}

PER_MILLION = 1_000_000


def cost_dollars(call_made: LlmCall) -> float | None:
    price = PRICES.get(call_made.model)
    if price is None:
        return None
    entry, output = price
    return (call_made.input_tokens * entry + call_made.output_tokens * output) / PER_MILLION


def total_cost(calls: list[LlmCall]) -> tuple[float, int]:
    known = 0.0
    without_rate = 0
    for call_made in calls:
        cost = cost_dollars(call_made)
        if cost is None:
            without_rate += 1
        else:
            known += cost
    return known, without_rate


TRIM_MARK = "\n[texto recortado: el artículo continúa]"


def trim(text: str, maximum: int) -> str:
    if len(text) <= maximum:
        return text
    return text[:maximum].rstrip() + TRIM_MARK


def format_articles(articles: list[Article], maximum: int) -> str:
    blocks = []
    for position, article in enumerate(articles, start=1):
        law = article.law
        header = f"[{position}] {law.kind} {law.number}, art. {article.number} ({article.status})"
        blocks.append(f"{header}\n{trim(article.text or '', maximum)}")
    return "\n\n".join(blocks)


def format_failures(failures: list[FailedCitation]) -> str:
    lines = []
    for failure in failures:
        reason = FAILURE_EXPLANATION.get(str(failure.reason), DEFAULT_EXPLANATION)
        lines.append(f'- "{failure.assertion}" -> artículo {failure.mark} de la lista: {reason}.')
    return "\n".join(lines)


def block_to_split(failures: list[FailedCitation]) -> str:
    if any(str(failure.reason) in REASONS_FIXED_BY_SPLITTING for failure in failures):
        return PROMPT_SPLIT
    return ""


@dataclass
class _ClientOpenAi:
    client: object
    model: str
    telemetry: Telemetry = field(default_factory=Telemetry)
    max_article_characters: int = 6000
    effort: str = ""

    def _model_parameters(self) -> dict[str, object]:
        if self.effort and self.effort != "none":
            return {"reasoning_effort": self.effort}
        if self.effort:
            return {"reasoning_effort": self.effort, "temperature": 0}
        return {"temperature": 0}

    def _fill_in(self, stage: str, prompt: str, max_tokens: int) -> str | None:
        startup = time.perf_counter()
        try:
            answer = self.client.chat.completions.create(
                model=self.model,
                messages=[{"role": "user", "content": prompt}],
                max_completion_tokens=max_tokens,
                **self._model_parameters(),
            )
        except Exception as error:  # noqa: BLE001
            self.telemetry.register(
                LlmCall(
                    stage=stage,
                    model=self.model,
                    input_tokens=0,
                    output_tokens=0,
                    seconds=time.perf_counter() - startup,
                    error=f"{type(error).__name__}: {error}",
                )
            )
            return None

        usage = answer.usage
        self.telemetry.register(
            LlmCall(
                stage=stage,
                model=self.model,
                input_tokens=usage.prompt_tokens,
                output_tokens=usage.completion_tokens,
                seconds=time.perf_counter() - startup,
            )
        )
        return answer.choices[0].message.content or ""


@dataclass
class WriterOpenAi(_ClientOpenAi):
    max_tokens: int = 1500

    def compose(
        self,
        query: str,
        articles: list[Article],
        failures: list[FailedCitation] | None = None,
    ) -> str:
        prompt = PROMPT_WRITER.format(
            articles=format_articles(articles, self.max_article_characters),
            query=query,
        )
        if failures:
            prompt += PROMPT_RETRY.format(
                failures=format_failures(failures),
                split=block_to_split(failures),
            )

        return self._fill_in("redactar", prompt, self.max_tokens) or ""


@dataclass
class JudgeOpenAi(_ClientOpenAi):
    max_tokens: int = 16

    def expand(self, query: str) -> Expansion:
        raw = self._fill_in("expandir", PROMPT_EXPAND.format(query=query), MAX_TOKENS_EXPAND)
        if raw is None:
            return Expansion()
        return _read_expansion(raw)

    def supports(self, assertion: str, article: Article) -> Verdict:
        prompt = PROMPT_JUDGE.format(
            assertion=assertion,
            article_text=trim(article.text or "", self.max_article_characters),
        )
        raw = self._fill_in("juzgar", prompt, self.max_tokens)
        if raw is None:
            # Un fallo de red no cuenta como cita correcta.
            return Verdict.WITHOUT_VERDICT

        if raw.strip(ORNAMENTS).upper() not in VERDICTS:
            self.telemetry.mark_out_of_vocabulary()
        return _read_verdict(raw)

    def rewrite(self, question: str, history: list[tuple[str, str]]) -> str:
        if not history:
            return question
        previous_question, previous_answer = history[-1]
        raw = self._fill_in(
            "reformular",
            PROMPT_REWRITE.format(
                previous_question=previous_question,
                previous_answer=previous_answer,
                question=question,
            ),
            120,
        )
        if raw is None or not raw.strip():
            return question
        return raw.strip()


def create_sdk_client(config: Config):
    from openai import OpenAI

    if not config.openai_api_key:
        raise RuntimeError(
            "OPENAI_API_KEY está vacía. El motor no puede llamar al modelo sin clave; "
            "ponla en .env (ver .env.example)."
        )
    return OpenAI(
        api_key=config.openai_api_key,
        timeout=config.llm_timeout_sec,
        max_retries=config.llm_sdk_retries,
    )


_PROBE_ARTICLE = Article(number="1", text="ping")


def check_credentials(judge: JudgeOpenAi, writer: WriterOpenAi) -> str | None:
    roles = (
        ("redactor", writer, lambda probe: probe.compose("ping", [])),
        ("juez", judge, lambda probe: probe.supports("ping", _PROBE_ARTICLE)),
    )
    for role, client, ask_question in roles:
        telemetry = Telemetry()
        ask_question(replace(client, telemetry=telemetry))
        if not telemetry.calls:
            return f"la sonda del {role} no llegó a registrar ninguna llamada"
        if telemetry.calls[0].error:
            return f"{role} ({client.model}): {telemetry.calls[0].error}"
    return None


def create_writer_and_judge(
    config: Config | None = None,
    telemetry: Telemetry | None = None,
    sdk=None,
) -> tuple[WriterOpenAi, JudgeOpenAi]:
    config = config or Config()
    if config.llm_provider != "openai":
        raise RuntimeError(
            f"LLM_PROVIDER={config.llm_provider!r}, y aquí solo está implementado 'openai'."
        )
    if not config.llm_model or not config.llm_fast_model:
        raise RuntimeError(
            "LLM_MODEL y LLM_FAST_MODEL están vacíos a propósito en el código: "
            "rellénalos en .env con los modelos a los que tu clave tenga acceso."
        )

    sdk = sdk if sdk is not None else create_sdk_client(config)
    telemetry = telemetry if telemetry is not None else Telemetry()
    common = {
        "client": sdk,
        "telemetry": telemetry,
        "max_article_characters": config.llm_max_article_characters,
    }
    return (
        WriterOpenAi(
            model=config.llm_model,
            max_tokens=config.llm_writer_max_tokens,
            effort=config.llm_writer_effort,
            **common,
        ),
        JudgeOpenAi(
            model=config.llm_fast_model,
            max_tokens=config.llm_judge_max_tokens,
            effort=config.llm_judge_effort,
            **common,
        ),
    )
