"""Everything that talks to the AI model: the client, requests, and close-up inspection.

Credentials come from `.env` or the environment (ANTHROPIC_API_KEY), or from signing in with
`ant auth login`. Nothing here runs unless the AI planner or the AI inspector is chosen.
"""

from __future__ import annotations

import base64
import json
import os
from typing import Any

import anthropic
import cv2
import numpy as np
from dotenv import load_dotenv

from workcell.inspection import InspectionError, Verdict
from workcell.layout import DEFECTS, HARD_DEFECTS

DEFAULT_MODEL = "claude-sonnet-5-5"
FALLBACK_BETA = "server-side-fallback-2026-07-01"


class AIError(Exception):
    """A request to the model failed, with a message for the operator."""


def make_client() -> anthropic.Anthropic:
    """The connection to the AI, with the key from `.env` or an `ant` sign-in."""
    load_dotenv()
    if not os.environ.get("ANTHROPIC_API_KEY"):
        # An empty line in .env must not hide a sign-in with `ant auth login`.
        os.environ.pop("ANTHROPIC_API_KEY", None)
    return anthropic.Anthropic(timeout=60.0)


def planner_model() -> str:
    load_dotenv()
    return os.environ.get("PLANNER_MODEL") or DEFAULT_MODEL


def planner_effort() -> str:
    load_dotenv()
    return os.environ.get("PLANNER_EFFORT") or "medium"


def ask(client: Any, *, model: str, effort: str, messages: list, system: str,
        tools: list | None = None,
        schema: dict | None = None, cache: bool = False) -> Any:
    """One request. Raises AIError with a plain message if it fails."""
    options: dict = {"output_config": {"effort": effort}}
    if schema:
        options["output_config"]["format"] = {"type": "json_schema", "schema": schema}
    if tools:
        options["tools"] = tools
    if cache:
        options["cache_control"] = {"type": "ephemeral"}
    if "haiku" not in model:  # if safety filters decline by mistake, another model takes over
        options |= {"betas": [FALLBACK_BETA], "fallbacks": "default"}
    try:
        return client.beta.messages.create(model=model, max_tokens=16000, system=system,
                                           messages=messages, **options)
    except anthropic.APIError as error:
        raise AIError(_plainly(error, model)) from error
    except TypeError as error:  # raised by the client when it finds no credentials
        raise AIError("no AI key or sign-in was found; see .env.example") from error


def _plainly(error: anthropic.APIError, model: str) -> str:
    """What went wrong, for someone who does not know the API."""
    if isinstance(error, anthropic.APITimeoutError):
        return "the AI took too long to answer"
    if isinstance(error, anthropic.APIConnectionError):
        return "the AI could not be reached; check your internet connection"
    if not isinstance(error, anthropic.APIStatusError):
        return "the AI's answer could not be read"
    # No error code tells these two apart from other bad requests, only the message does.
    said = error.message.lower()
    if error.status_code == 402 or "credit balance" in said:
        return "your AI credit has run out"
    if isinstance(error, (anthropic.EnforcedSpendLimitReachedError,
                          anthropic.ContractSpendLimitReachedError)) or "usage limits" in said:
        return "your AI spending limit has been reached"
    if isinstance(error, anthropic.AuthenticationError):
        return "the AI did not accept the key or sign-in"
    if isinstance(error, anthropic.PermissionDeniedError):
        return "your account may not use this AI model"
    if isinstance(error, anthropic.NotFoundError):
        return f"there is no AI model called {model}"
    if isinstance(error, anthropic.RateLimitError):
        return "there were too many AI requests at once; try again in a minute"
    if isinstance(error, anthropic.InternalServerError):
        return "the AI service is down or too busy; try again later"
    return f"the AI service returned an error: {error.message}"


def usage_of(response: Any) -> dict[str, int]:
    """The tokens that one request used, by how they are billed."""
    usage = response.usage
    return {
        "input": usage.input_tokens, "output": usage.output_tokens,
        "cache_read": usage.cache_read_input_tokens or 0,
        "cache_write": usage.cache_creation_input_tokens or 0,
    }


VERDICT_SCHEMA = {
    "type": "object",
    "properties": {
        "defect": {"type": "boolean"},
        "type": {"type": "string", "enum": ["none", *DEFECTS, *HARD_DEFECTS]},
        "confidence": {"type": "number", "description": "From 0 to 1."},
        "reason": {"type": "string", "description": "What you see, in one short sentence."},
    },
    "required": ["defect", "type", "confidence", "reason"],
    "additionalProperties": False,
}

INSPECTION_PROMPT = """\
You inspect painted parts in a factory. The image is a close-up from straight above; the part \
to judge is in the center. Judge only its top face. A good part is flat and evenly painted, with \
no holes, hollows or raised areas by design.

Defects: scratch (two or three thin, pale, parallel lines), chip (a small, plain, pale patch near \
the edge where paint is missing), crack (a dark, jagged line), stain (a darker, brownish blotch \
with an uneven edge), dent (a round hollow, dark along one side and light along the other; \
it can look like a hole or a raised button). \
They can be faint.

Not defects: shadows of the robot arm, which are dark areas with a clear border and can cover \
part of the face; the darker sides of the part; the belt, table or other parts around it; a \
printed label, which is white with clear black bars; a neat, round, yellow dot, \
which shows that someone approved it."""


class AIInspector:
    """Judges close-ups with a vision-language model. Use as a robot's `inspector`."""

    slow = True  # the simulation keeps running while it works

    def __init__(self, client: Any = None, model: str | None = None) -> None:
        self._client = client or make_client()
        self.model = model or os.environ.get("VISION_MODEL") or planner_model()
        self.tokens: dict[str, int] = {}

    def __call__(self, image: np.ndarray) -> Verdict:
        _, png = cv2.imencode(".png", cv2.cvtColor(image, cv2.COLOR_RGB2BGR))
        data = base64.standard_b64encode(png.tobytes()).decode()
        content = [
            {"type": "image",
             "source": {"type": "base64", "media_type": "image/png", "data": data}},
            {"type": "text", "text": "Is this part damaged?"},
        ]
        try:
            response = ask(self._client, model=self.model, effort="low", system=INSPECTION_PROMPT,
                           schema=VERDICT_SCHEMA, messages=[{"role": "user", "content": content}])
        except AIError as error:
            raise InspectionError(str(error)) from error
        for kind, amount in usage_of(response).items():
            self.tokens[kind] = self.tokens.get(kind, 0) + amount
        if response.stop_reason != "end_turn":
            raise InspectionError(f"the AI gave no verdict: {response.stop_reason}")
        try:
            answer = json.loads([b.text for b in response.content if b.type == "text"][-1])
            defect = answer["defect"]
            return Verdict(defect, answer["type"] if defect else "none",
                           min(max(float(answer["confidence"]), 0.0), 1.0), answer["reason"])
        except (IndexError, KeyError, ValueError) as error:
            raise InspectionError("the AI's verdict could not be read") from error
