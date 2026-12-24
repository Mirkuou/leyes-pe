"""Lo que cuesta una consulta y lo que se cobra. Solo aritmética."""

from __future__ import annotations

import math
from decimal import Decimal

from leyes_pe.api.sessions import MICROS_PER_DOLLAR
from leyes_pe.config import Config

TOKENS_PER_MILLION = 1_000_000

THOUSANDTHS_PER_INTEGER = 1_000

WRITER = "redactor"
JUDGE = "juez"

ROLE_BY_STAGE = {
    "redactar": WRITER,
    "expandir": JUDGE,
    "juzgar": JUDGE,
    "reformular": JUDGE,
}


def _scale_to_integer(value: Decimal, scale: int) -> int:
    scaled = value * scale
    assert scaled == scaled.to_integral_value(), (
        f"{value} no cabe en un entero al multiplicar por {scale}: la `Config` "
        "tenía que haberlo rechazado al arrancar"
    )
    return int(scaled)


def query_charge(tokens_by_stage: dict[str, dict[str, int]], config: Config) -> tuple[int, dict]:
    prices = {
        WRITER: (
            _scale_to_integer(config.price_writer_input_usd_million, MICROS_PER_DOLLAR),
            _scale_to_integer(config.price_writer_output_usd_million, MICROS_PER_DOLLAR),
        ),
        JUDGE: (
            _scale_to_integer(config.price_judge_input_usd_million, MICROS_PER_DOLLAR),
            _scale_to_integer(config.price_judge_output_usd_million, MICROS_PER_DOLLAR),
        ),
    }
    margin_thousandths = _scale_to_integer(config.margin_over_llm, THOUSANDTHS_PER_INTEGER)

    detail: dict = {}
    scaled = 0
    for stage, tokens in tokens_by_stage.items():
        role = ROLE_BY_STAGE.get(stage)
        if role is None:
            raise ValueError(
                f"la etapa {stage!r} no tiene tarifa en `ROLE_BY_STAGE`: quien "
                "añada una llamada al modelo decide con qué papel se tasa, o su "
                "coste no se le cobra a nadie"
            )
        input_price, output_price = prices[role]
        scaled += tokens["entrada"] * input_price + tokens["salida"] * output_price
        detail[stage] = {
            "tokens_entrada": tokens["entrada"],
            "tokens_salida": tokens["salida"],
            "precio_entrada_micros_millon": input_price,
            "precio_salida_micros_millon": output_price,
        }
    detail["margen_milesimas"] = margin_thousandths

    # Único redondeo, al final y hacia arriba.
    return math.ceil(
        Decimal(scaled * margin_thousandths) / (TOKENS_PER_MILLION * THOUSANDTHS_PER_INTEGER)
    ), detail
