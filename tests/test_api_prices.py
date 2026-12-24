from decimal import Decimal

import pytest

from leyes_pe.api.prices import (
    ROLE_BY_STAGE,
    THOUSANDTHS_PER_INTEGER,
    TOKENS_PER_MILLION,
    query_charge,
)
from leyes_pe.config import Config
from leyes_pe.llm import STAGES

RECEIPT_25 = {
    "juzgar": {"entrada": 124, "salida": 4},
    "redactar": {"entrada": 1530, "salida": 38},
    "reformular": {"entrada": 145, "salida": 24},
}


def _config(**extra) -> Config:
    values = {
        "database_url": "postgresql+psycopg://nadie:nada@localhost/ninguna",
        "price_writer_input_usd_million": Decimal("0.20"),
        "price_writer_output_usd_million": Decimal("1.20"),
        "price_judge_input_usd_million": Decimal("0.40"),
        "price_judge_output_usd_million": Decimal("1.60"),
        "margin_over_llm": Decimal("3.5"),
    }
    values.update(extra)
    return Config(**values)


def test_the_charge_of_receipt_25_is_the_one_computed_by_hand():
    cost, _ = query_charge(RECEIPT_25, _config())

    assert cost == 1_764


def test_both_totals_of_receipt_25_are_the_production_ones():
    assert sum(t["entrada"] for t in RECEIPT_25.values()) == 1_799
    assert sum(t["salida"] for t in RECEIPT_25.values()) == 66


@pytest.mark.parametrize(
    ("input_tokens", "expected"),
    [
        (1, 1),
        (2, 2),
        (5, 4),
        (10, 7),
    ],
)
def test_the_ceiling_rounds_up_only_when_something_is_left(input_tokens, expected):
    cost, _ = query_charge({"redactar": {"entrada": input_tokens, "salida": 0}}, _config())

    assert cost == expected


def test_the_margin_multiplies_the_provider_cost():
    without_margin, _ = query_charge(RECEIPT_25, _config(margin_over_llm=Decimal(1)))
    with_margin, _ = query_charge(RECEIPT_25, _config())

    assert without_margin == 504
    assert with_margin == 1_764


@pytest.mark.parametrize("stage", STAGES)
def test_each_stage_pays_the_rate_of_its_role(stage):
    expected = 700 if stage == "redactar" else 1_400

    cost, _ = query_charge({stage: {"entrada": 1_000, "salida": 0}}, _config())

    assert cost == expected


def test_the_mapping_names_the_four_stages_of_the_vocabulary_and_only_those():
    assert set(ROLE_BY_STAGE) == set(STAGES)


def test_a_stage_nobody_priced_is_not_silently_charged():
    with pytest.raises(ValueError) as error:
        query_charge({"resumir": {"entrada": 10, "salida": 1}}, _config())

    assert "resumir" in str(error.value)


@pytest.mark.parametrize(
    "tokens_by_stage",
    [
        {},
        {"redactar": {"entrada": 0, "salida": 0}},
    ],
)
def test_what_spent_no_tokens_costs_zero(tokens_by_stage):
    cost, _ = query_charge(tokens_by_stage, _config())

    assert cost == 0


def test_the_seal_is_enough_to_compute_the_amount_again():
    cost, detail = query_charge(RECEIPT_25, _config())

    scaled = sum(
        v["tokens_entrada"] * v["precio_entrada_micros_millon"]
        + v["tokens_salida"] * v["precio_salida_micros_millon"]
        for key, v in detail.items()
        if key != "margen_milesimas"
    )
    recomputed = -(
        -scaled * detail["margen_milesimas"] // (TOKENS_PER_MILLION * THOUSANDTHS_PER_INTEGER)
    )

    assert recomputed == cost == 1_764


def test_the_seal_carries_the_tokens_and_prices_of_each_stage():
    _, detail = query_charge(RECEIPT_25, _config())

    assert detail["redactar"] == {
        "tokens_entrada": 1530,
        "tokens_salida": 38,
        "precio_entrada_micros_millon": 200_000,
        "precio_salida_micros_millon": 1_200_000,
    }
    assert detail["juzgar"]["precio_entrada_micros_millon"] == 400_000
    assert detail["juzgar"]["precio_salida_micros_millon"] == 1_600_000
    assert detail["margen_milesimas"] == 3_500


def test_the_seal_holds_nothing_but_integers():
    _, detail = query_charge(RECEIPT_25, _config())

    assert set(detail) <= set(STAGES) | {"margen_milesimas"}
    assert isinstance(detail["margen_milesimas"], int)
    for stage in STAGES:
        if stage not in detail:
            continue
        assert set(detail[stage]) == {
            "tokens_entrada",
            "tokens_salida",
            "precio_entrada_micros_millon",
            "precio_salida_micros_millon",
        }
        for value in detail[stage].values():
            assert type(value) is int


def test_the_seal_of_a_query_without_spend_says_at_which_margin_it_cost_nothing():
    cost, detail = query_charge({}, _config())

    assert cost == 0
    assert detail == {"margen_milesimas": 3_500}


def test_a_cost_landing_exactly_on_an_integer_gains_no_micro():
    cost, _ = query_charge({"redactar": {"entrada": 20, "salida": 0}}, _config())

    assert cost == 14
