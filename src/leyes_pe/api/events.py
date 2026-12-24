"""Los eventos que recibe la web. Sin HTTP ni base de datos."""

from __future__ import annotations

import json
from typing import Any

from leyes_pe.db.models import Article
from leyes_pe.engine import (
    Answer,
    Citation,
    FailedCitation,
    QueryMode,
    RepealNotice,
    Verdict,
)


def _reference(article: Article) -> str:
    return Citation(
        mark=0, article=article, verdict=Verdict.WITHOUT_VERDICT, assertion=""
    ).reference


def serialize_article(article: Article) -> dict[str, Any]:
    return {
        "id": article.id,
        "number": article.number,
        "order": article.order,
        "text": article.text,
        "status": str(article.status),
        "hierarchy": article.hierarchy,
        "in_force_from": (article.in_force_from.isoformat() if article.in_force_from else None),
        "law": {
            "kind": article.law.kind,
            "number": article.law.number,
            "summary": article.law.summary,
            "publication_date": (
                article.law.publication_date.isoformat() if article.law.publication_date else None
            ),
            "consolidation_date": (
                article.law.consolidation_date.isoformat()
                if article.law.consolidation_date
                else None
            ),
            "source_url": article.law.source_url,
        },
        "reference": _reference(article),
    }


def _serialize_citation(citation: Citation) -> dict[str, Any]:
    return {
        "mark": citation.mark,
        "article": serialize_article(citation.article),
        "verdict": str(citation.verdict),
        "assertion": citation.assertion,
    }


def _serialize_failed(failed_row: FailedCitation) -> dict[str, Any]:
    return {
        "mark": failed_row.mark,
        "reason": str(failed_row.reason),
        "assertion": failed_row.assertion,
        "article": serialize_article(failed_row.article) if failed_row.article else None,
    }


def stage_event(name: str, **data: Any) -> dict[str, Any]:
    return {"stage": name, **data}


def articles_event(articles: list[Article], mode: QueryMode) -> dict[str, Any]:
    return {"articles": [serialize_article(a) for a in articles], "mode": str(mode)}


def answer_event(answer: Answer) -> dict[str, Any]:
    return {
        "text": answer.text,
        "citations": [_serialize_citation(c) for c in answer.citations],
        "failed": [_serialize_failed(f) for f in answer.failed],
    }


def no_answer_event(answer: Answer) -> dict[str, Any]:
    return {
        "reason": ("sin_articulos" if not answer.retrieved_articles else "citas_no_verificables"),
        "articles": [serialize_article(a) for a in answer.retrieved_articles],
        "failed": [_serialize_failed(f) for f in answer.failed],
    }


def repealed_event(notice: RepealNotice) -> dict[str, Any]:
    return {
        "article": serialize_article(notice.article),
        "provenance": str(notice.provenance),
        "repealed_by": notice.repealing_law,
        "date": notice.date_value.isoformat() if notice.date_value else None,
        "note": notice.note,
    }


def error_event(reason: str) -> dict[str, Any]:
    return {"reason": reason}


def final_events(answer: Answer) -> list[tuple[str, dict[str, Any]]]:
    if answer.repeal is not None:
        return [("repealed", repealed_event(answer.repeal))]
    if answer.text is not None:
        return [("answer", answer_event(answer))]
    return [("no_answer", no_answer_event(answer))]


def format_sse(name: str, payload: dict[str, Any]) -> str:
    return f"event: {name}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"
