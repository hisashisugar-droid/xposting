"""Review the exact X post, rewrite weak copy, and fail closed on errors."""

import hashlib
import json
import os
import re
from pathlib import Path
from typing import Callable
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


API_URL = "https://api.openai.com/v1/responses"
DEFAULT_MODEL = "gpt-5.4-mini"
MAX_REWRITES = 2
CRITERIA = ("natural", "specific", "listening_reason", "faithful", "link_flow")
PROMPT_PATH = Path(__file__).with_name("post_review_prompt.md")


class PostReviewError(RuntimeError):
    """No unreviewed copy may be posted after this error."""


def model_name() -> str:
    return os.getenv("OPENAI_REVIEW_MODEL", "").strip() or DEFAULT_MODEL


def fingerprint(context: dict, draft: str) -> str:
    value = {
        "context": context,
        "draft": draft,
        "model": model_name(),
        "prompt": PROMPT_PATH.read_text(encoding="utf-8"),
    }
    return hashlib.sha256(
        json.dumps(value, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()


def _object_schema(properties: dict) -> dict:
    return {
        "type": "object",
        "properties": properties,
        "required": list(properties),
        "additionalProperties": False,
    }


REVIEW_SCHEMA = _object_schema(
    {
        "checks": _object_schema(
            {
                name: _object_schema(
                    {"passed": {"type": "boolean"}, "reason": {"type": "string"}}
                )
                for name in CRITERIA
            }
        ),
        "source_evidence": {"type": "array", "items": {"type": "string"}},
        "listener_interest": {"type": "string"},
    }
)
REWRITE_SCHEMA = _object_schema({"hook": {"type": "string"}})


def request_json(task: str, data: dict, schema: dict) -> dict:
    api_key = os.getenv("OPENAI_API_KEY", "").strip()
    if not api_key:
        raise PostReviewError("OPENAI_API_KEYが未設定のため、投稿前審査を実行できません")
    prompt = PROMPT_PATH.read_text(encoding="utf-8")
    payload = {
        "model": model_name(),
        "store": False,
        "max_output_tokens": 4000,
        "input": [
            {"role": "system", "content": prompt},
            {
                "role": "user",
                "content": json.dumps({"task": task, "data": data}, ensure_ascii=False),
            },
        ],
        "text": {
            "format": {
                "type": "json_schema",
                "name": "x_post_" + task,
                "strict": True,
                "schema": schema,
            }
        },
    }
    request = Request(
        API_URL,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        # One attempt per operation. A failed request must not silently bill
        # repeated attempts or fall back to posting the original draft.
        with urlopen(request, timeout=50) as response:
            body = json.loads(response.read().decode("utf-8"))
    except HTTPError as exc:
        status_code = exc.code
        exc.close()
        raise PostReviewError(f"OpenAI審査APIがHTTP {status_code}で失敗しました") from None
    except (URLError, TimeoutError, OSError):
        raise PostReviewError("OpenAI審査APIとの通信に失敗しました") from None
    except (ValueError, UnicodeError):
        raise PostReviewError("OpenAI審査APIの応答を読み取れません") from None
    if not isinstance(body, dict) or body.get("status") != "completed":
        raise PostReviewError("OpenAI審査APIの応答が完了していません")
    messages = [item for item in body.get("output", []) if item.get("type") == "message"]
    content = [part for item in messages for part in item.get("content", [])]
    if any(part.get("type") == "refusal" for part in content):
        raise PostReviewError("OpenAI審査APIが審査を拒否しました")
    texts = [part.get("text", "") for part in content if part.get("type") == "output_text"]
    try:
        result = json.loads("".join(texts))
    except (ValueError, TypeError):
        raise PostReviewError("OpenAI審査APIから有効な判定JSONが返りませんでした") from None
    if not isinstance(result, dict):
        raise PostReviewError("OpenAI審査APIの判定形式が不正です")
    return result


def review_issues(result: dict, description: str) -> list[str]:
    checks = result.get("checks")
    if not isinstance(checks, dict) or set(checks) != set(CRITERIA):
        raise PostReviewError("審査項目が不足、または不正です")
    issues = []
    for name in CRITERIA:
        check = checks[name]
        if (
            not isinstance(check, dict)
            or type(check.get("passed")) is not bool
            or not isinstance(check.get("reason"), str)
            or not check["reason"].strip()
        ):
            raise PostReviewError("審査項目の判定または理由が不正です")
        if not check["passed"]:
            issues.append(f"{name}: {check['reason']}")
    interest = result.get("listener_interest")
    if not isinstance(interest, str) or not interest.strip():
        issues.append("続きを聴く具体的な理由が示されていません")
    evidence = result.get("source_evidence")
    def normalize(value: str) -> str:
        return re.sub(r"\s+", "", value)
    if (
        not isinstance(evidence, list)
        or not evidence
        or any(
            not isinstance(quote, str)
            or not normalize(quote)
            or normalize(quote) not in normalize(description)
            for quote in evidence
        )
    ):
        issues.append("投稿内容の根拠を元の概要で確認できません")
    return issues


def review_and_rewrite(
    context: dict,
    draft: str,
    compose: Callable[[str], str],
    validate: Callable[[str], list[str]],
    audit: dict,
) -> str:
    """Only return the exact candidate that passed a separate review request."""
    audit.update({"status": "held", "model": model_name(), "attempts": []})
    candidate = draft
    for attempt in range(MAX_REWRITES + 1):
        local_issues = validate(candidate)
        result = request_json(
            "review",
            {**context, "candidate": candidate, "format_issues": local_issues},
            REVIEW_SCHEMA,
        )
        issues = local_issues + review_issues(result, context["description"])
        audit["attempts"].append(
            {"candidate": candidate, "review": result, "issues": issues}
        )
        if not issues:
            audit.update({"status": "approved", "text": candidate})
            return candidate
        if attempt == MAX_REWRITES:
            raise PostReviewError("修正後も投稿前審査に合格しなかったため、投稿を保留します")
        rewritten = request_json(
            "rewrite",
            {**context, "candidate": candidate, "issues": issues},
            REWRITE_SCHEMA,
        )
        hook = rewritten.get("hook")
        if not isinstance(hook, str) or not hook.strip():
            raise PostReviewError("書き直した投稿本文が空、または不正です")
        candidate = compose(hook.strip())
    raise AssertionError("unreachable")
