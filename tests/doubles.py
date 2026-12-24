import base64
import json
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any

from leyes_pe.db.models import Article
from leyes_pe.engine.models import Expansion, FailedCitation, Verdict


@dataclass
class FakeWriter:
    answers: list[str]
    calls: list[tuple[str, list[Article], list[FailedCitation] | None]] = field(
        default_factory=list
    )
    model: str = "redactor-doble"

    def compose(self, query, articles, failures=None) -> str:
        self.calls.append((query, list(articles), failures))
        index = min(len(self.calls) - 1, len(self.answers) - 1)
        return self.answers[index]


@dataclass
class FakeJudge:
    verdicts: dict[str, Verdict] = field(default_factory=dict)
    by_default: Verdict = Verdict.SUPPORTS
    expansion: list[str] = field(default_factory=list)
    subquestions: list[str] = field(default_factory=list)
    seen_assertions: list[tuple[str, str]] = field(default_factory=list)
    model: str = "juez-doble"

    def expand(self, query: str) -> Expansion:
        return Expansion(terms=list(self.expansion), subquestions=list(self.subquestions))

    def supports(self, assertion: str, article: Article) -> Verdict:
        self.seen_assertions.append((assertion, article.number))
        return self.verdicts.get(article.number, self.by_default)

    def rewrite(self, question: str, history: list[tuple[str, str]]) -> str:
        return question


class ExplodingJudge:
    def expand(self, query: str) -> Expansion:
        raise AssertionError(f"al juez no se le debía llamar, y se llamó a expandir: {query!r}")

    def supports(self, assertion: str, article: Article) -> Verdict:
        raise AssertionError(f"al juez no se le debía llamar, y se llamó a sostiene: {assertion!r}")

    def rewrite(self, question: str, history: list[tuple[str, str]]) -> str:
        raise AssertionError(
            f"al juez no se le debía llamar, y se llamó a reformular: {question!r}"
        )


@dataclass
class JudgeWithRewriting:
    rewritings: dict[str, str] = field(default_factory=dict)
    got_history: list[tuple[str, str]] | None = None

    def rewrite(self, question: str, history: list[tuple[str, str]]) -> str:
        self.got_history = list(history)
        return self.rewritings.get(question, question)


@dataclass
class FakeSdk:
    answers: list[str] = field(default_factory=lambda: ["SOSTIENE"])
    error: Exception | None = None
    input_tokens: int = 100
    output_tokens: int = 5
    calls: list[dict] = field(default_factory=list)

    @property
    def chat(self):
        return SimpleNamespace(completions=SimpleNamespace(create=self._create))

    def _create(self, **kwargs):
        self.calls.append(kwargs)
        if self.error is not None:
            raise self.error
        index = min(len(self.calls) - 1, len(self.answers) - 1)
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=self.answers[index]))],
            usage=SimpleNamespace(
                prompt_tokens=self.input_tokens,
                completion_tokens=self.output_tokens,
            ),
        )

    @property
    def prompts(self) -> list[str]:
        return [call_made["messages"][0]["content"] for call_made in self.calls]


SIGNATURE_NOBODY_VERIFIES = "esta-firma-no-se-verifica-ver-OIDC-Core-3-1-3-7"


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def fake_id_token(payload: Any) -> str:
    header = _b64url(json.dumps({"alg": "RS256", "kid": "falso", "typ": "JWT"}).encode("utf-8"))
    body = _b64url(json.dumps(payload).encode("utf-8"))
    return f"{header}.{body}.{SIGNATURE_NOBODY_VERIFIES}"


@dataclass
class _FakeAnswer:
    status_code: int
    body: Any

    def json(self) -> Any:
        if isinstance(self.body, str):
            raise json.JSONDecodeError("no es JSON", self.body, 0)
        return self.body


@dataclass
class FakeGoogle:
    claims: dict = field(default_factory=dict)
    status: int = 200
    without_id_token: bool = False
    raw_id_token: str | None = None
    calls: list[dict] = field(default_factory=list)

    def post(self, url: str, *, data: dict, timeout: float) -> _FakeAnswer:
        self.calls.append({"url": url, "data": dict(data), "timeout": timeout})

        if self.status != 200:
            return _FakeAnswer(
                self.status,
                {"error": "invalid_grant", "error_description": "Bad Request"},
            )

        body = {
            "access_token": "ya29.TOKEN-DE-ACCESO-FALSO",
            "expires_in": 3599,
            "token_type": "Bearer",
            "scope": (
                "openid https://www.googleapis.com/auth/userinfo.email "
                "https://www.googleapis.com/auth/userinfo.profile"
            ),
        }
        if not self.without_id_token:
            body["id_token"] = (
                self.raw_id_token if self.raw_id_token is not None else fake_id_token(self.claims)
            )
        return _FakeAnswer(200, body)
