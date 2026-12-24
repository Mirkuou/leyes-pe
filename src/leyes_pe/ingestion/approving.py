"""Separa el decreto que aprueba un reglamento del reglamento."""

import re
from collections.abc import Sequence
from dataclasses import replace

from leyes_pe.ingestion.article_body import ParsedArticle

PREFIX = "PROM"
ANNEX_PREFIX = "ANX"

PATTERN_APPROVES = re.compile(r"(?i)\bapru[eé]b|\baprobar\b|\baprobaci[óo]n\b|\bprom[úu]lg[au]")
OPENING_LENGTH = 400

PATTERN_ROMAN = re.compile(r"[IVXLC]+")

PATTERN_ENDS_SENTENCE = re.compile(r"[.;:][”\"’)\s]*$")


def split_off_the_approving(articles: Sequence[ParsedArticle]) -> list[ParsedArticle]:
    articles = list(articles)
    own_ones = [i for i, a in enumerate(articles) if not a.cited]
    some_ones = [i for i in own_ones if articles[i].number == "1"]
    if len(some_ones) < 2:
        return articles

    head = [i for i in own_ones if some_ones[0] <= i < some_ones[1]]
    for position, i in enumerate(head):
        if PATTERN_ROMAN.fullmatch(articles[i].number):
            head = head[:position]
            break
    if not any(PATTERN_APPROVES.search(articles[i].text[:OPENING_LENGTH]) for i in head[:3]):
        return articles

    after = {articles[i].number for i in own_ones if i >= some_ones[1]}
    following = 1
    for i in head:
        number = articles[i].number
        if number.isdigit():
            if int(number) != following:
                articles[i] = replace(articles[i], cited=True)
                continue
            following += 1
        if number in after:
            articles[i] = replace(articles[i], number=f"{PREFIX}-{number}")
    return articles


def split_off_the_annex(articles: Sequence[ParsedArticle]) -> list[ParsedArticle]:
    articles = list(articles)
    some_ones = [i for i, a in enumerate(articles) if not a.cited and a.number == "1"]
    if len(some_ones) != 2:
        return articles

    beginning = some_ones[1]
    before = {a.number: a for a in articles[:beginning] if not a.cited}
    annex = [i for i in range(beginning, len(articles)) if articles[i].number in before]
    if len(annex) < 2 or not all(
        PATTERN_ENDS_SENTENCE.search(before[articles[i].number].text) for i in annex
    ):
        return articles

    for i in annex:
        articles[i] = replace(articles[i], number=f"{ANNEX_PREFIX}-{articles[i].number}")
    return articles
