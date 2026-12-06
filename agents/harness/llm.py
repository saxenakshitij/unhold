"""Model calls: one runner wrapper, two engines.

``run_model`` runs one ADK agent turn (a coordinator classification, a specialist with
tools, or a compose) in a throwaway in-memory ADK session and returns its text and the
**real** token counts Gemini reported. The conversation itself lives in our own tables;
ADK is only the tool-calling loop.

Engines:

* ``GeminiEngine`` - ``ADK_TEXT_MODEL`` through google-genai. Needs ``GEMINI_API_KEY``.
* ``ScriptedEngine`` - an ADK custom model that plays a script. Every test uses it, so
  the real runner, the real tools and the real checkpoint are exercised; only the words
  are scripted.

Tools reach ADK through async adapters that run the (blocking) checkpoint in a worker
thread. That keeps the event loop free, and it is what makes a timeout honest: a
cancelled model run does not stop a write that is already running in its thread, which is
exactly the case the harness reconciles against the operation record.
"""
from __future__ import annotations

import asyncio
import contextvars
import functools
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any, AsyncGenerator, Callable, Protocol

from google.adk.agents import LlmAgent
from google.adk.models.base_llm import BaseLlm
from google.adk.models.llm_response import LlmResponse
from google.adk.runners import Runner
from google.adk.sessions import InMemorySessionService
from google.genai import types
from pydantic import ConfigDict

from agents.config import ADK_TEXT_MODEL, has_gemini_api_key

APP_NAME = "unstop_harness"

#: Estimated USD per million tokens (input, output). Tracker figures, not a billing
#: statement: check against your invoice. Unknown models fall back to DEFAULT_PRICE.
PRICES_USD_PER_M: dict[str, tuple[float, float]] = {
    "gemini-3.5-flash-lite": (0.15, 1.25),
    "gemini-2.5-flash-lite": (0.10, 0.40),
    "gemini-2.5-flash": (0.30, 2.50),
}
DEFAULT_PRICE = (0.30, 2.50)


def cost_usd_micros(model: str, input_tokens: int, output_tokens: int) -> int:
    """USD micros: tokens x (USD per million) is already micros."""
    price_in, price_out = PRICES_USD_PER_M.get(model, DEFAULT_PRICE)
    return int(round(input_tokens * price_in + output_tokens * price_out))


class ModelFailed(Exception):
    def __init__(self, message: str, *, transient: bool = False, timeout: bool = False):
        super().__init__(message)
        self.transient, self.timeout = transient, timeout


@dataclass
class ModelResult:
    text: str
    input_tokens: int
    output_tokens: int
    latency_ms: int
    model: str
    tool_responses: list[dict[str, Any]] = field(default_factory=list)


class Engine(Protocol):
    name: str

    def model_for(self, role: str, agent_code: str) -> Any: ...


class GeminiEngine:
    #: The real model is asked for output that matches the contract's schema, so the answer is
    #: valid JSON whatever language it is written in (a free-text answer with Devanagari in it
    #: was occasionally not). A scripted model plays its text as given.
    structured_output = True

    def __init__(self, model: str | None = None):
        self.name = model or ADK_TEXT_MODEL

    def model_for(self, role: str, agent_code: str) -> str:
        return self.name


# ---------------------------------------------------------------------------
# tools for ADK
# ---------------------------------------------------------------------------
def async_tool(fn: Callable[..., dict[str, Any]]) -> Callable[..., Any]:
    """Run a blocking checkpoint tool in a worker thread, keeping the caller's context
    (the harness tool context is a context variable)."""
    @functools.wraps(fn)
    async def adapter(*args: Any, **kwargs: Any) -> dict[str, Any]:
        ctx = contextvars.copy_context()
        return await asyncio.get_running_loop().run_in_executor(
            None, ctx.run, functools.partial(fn, *args, **kwargs))

    return adapter


def adk_tools(agent_code: str) -> list[Callable[..., Any]]:
    from agents.tools import tools_for

    return [async_tool(fn) for fn in tools_for(agent_code)]


# ---------------------------------------------------------------------------
# the runner wrapper
# ---------------------------------------------------------------------------
def _is_transient(exc: BaseException) -> bool:
    text = f"{type(exc).__name__} {exc}".upper()
    return any(marker in text for marker in (
        "429", "500", "502", "503", "504", "UNAVAILABLE", "RESOURCE_EXHAUSTED", "DEADLINE",
        "TIMEOUT", "CONNECTION", "OVERLOADED"))


def build_agent(engine: Engine, *, role: str, agent_code: str, instruction: str,
                tools: list[Callable[..., Any]] | None = None, json_mode: bool = False,
                output_schema: Any = None, temperature: float = 0.2) -> LlmAgent:
    """The ADK agent for one run. With a schema (real model only) the answer is constrained to
    the contract; tools still work with it."""
    schema = output_schema if getattr(engine, "structured_output", False) else None
    config = types.GenerateContentConfig(
        temperature=temperature,
        **({"response_mime_type": "application/json"}
           if json_mode and not tools and schema is None else {}))
    return LlmAgent(
        name=f"{role}_{agent_code}"[:60].replace("-", "_").replace(".", "_"),
        model=engine.model_for(role, agent_code),
        # A callable is used verbatim; a plain string would have {braces} read as state keys.
        instruction=lambda _ctx, _text=instruction: _text,
        tools=tools or [], generate_content_config=config,
        **({"output_schema": schema} if schema is not None else {}))


async def run_model(engine: Engine, *, role: str, agent_code: str, instruction: str,
                    user_text: str, tools: list[Callable[..., Any]] | None = None,
                    timeout_s: float, json_mode: bool = False, output_schema: Any = None,
                    temperature: float = 0.2) -> ModelResult:
    """One model run. Raises ``ModelFailed`` (with ``timeout`` / ``transient`` set)."""
    if timeout_s <= 0:
        raise ModelFailed("no time left", timeout=True)
    agent = build_agent(engine, role=role, agent_code=agent_code, instruction=instruction,
                        tools=tools, json_mode=json_mode, output_schema=output_schema,
                        temperature=temperature)
    sessions = InMemorySessionService()
    await sessions.create_session(app_name=APP_NAME, user_id="harness", session_id="turn")
    runner = Runner(agent=agent, app_name=APP_NAME, session_service=sessions)
    started = time.monotonic()
    usage_in = usage_out = 0
    texts: list[str] = []
    tool_responses: list[dict[str, Any]] = []

    async def collect() -> None:
        nonlocal usage_in, usage_out
        message = types.Content(role="user", parts=[types.Part(text=user_text)])
        async for event in runner.run_async(user_id="harness", session_id="turn",
                                            new_message=message):
            meta = getattr(event, "usage_metadata", None)
            if meta is not None:
                usage_in += int(meta.prompt_token_count or 0)
                usage_out += int(meta.candidates_token_count or 0)
            for part in (event.content.parts if event.content and event.content.parts else []):
                if part.function_response is not None:
                    tool_responses.append({"name": part.function_response.name,
                                           "response": part.function_response.response})
                elif part.text and event.is_final_response():
                    texts.append(part.text)

    try:
        await asyncio.wait_for(collect(), timeout=timeout_s)
    except asyncio.TimeoutError:
        raise ModelFailed(f"{role} timed out after {timeout_s:.1f}s", transient=True,
                          timeout=True) from None
    except (ModelFailed, AssertionError):
        # An AssertionError is a mis-scripted test, never a model failure: let it surface
        # instead of becoming a polite apology that hides the mistake.
        raise
    except Exception as exc:
        raise ModelFailed(f"{role} failed: {type(exc).__name__}", transient=_is_transient(exc)
                          ) from exc
    return ModelResult(text="\n".join(texts).strip(), input_tokens=usage_in,
                       output_tokens=usage_out,
                       latency_ms=int((time.monotonic() - started) * 1000),
                       model=engine.name, tool_responses=tool_responses)


# ---------------------------------------------------------------------------
# the scripted engine (tests, offline demos)
# ---------------------------------------------------------------------------
Step = tuple  # ("tool", name, args | callable) | ("final", text | dict | callable) | ("sleep", s) | ("raise", exc)


@dataclass
class Script:
    role: str
    steps: list[Step]
    agent: str | None = None
    tokens: tuple[int, int] = (100, 20)


class ScriptedLlm(BaseLlm):
    """An ADK model that plays one ``Script`` across the run's model calls."""

    model_config = ConfigDict(arbitrary_types_allowed=True)
    model: str = "scripted"
    engine: Any = None
    role: str = ""
    agent_code: str = ""
    cursor: int = 0
    script: Any = None

    async def generate_content_async(self, llm_request, stream: bool = False
                                     ) -> AsyncGenerator[LlmResponse, None]:
        engine: ScriptedEngine = self.engine
        if self.script is None:
            self.script = engine._next_script(self.role, self.agent_code)
            system = llm_request.config.system_instruction if llm_request.config else None
            engine.requests.append({"role": self.role, "agent": self.agent_code,
                                    "system": _text_of(system), "user": _last_user(llm_request)})
        script: Script = self.script
        previous = [p.function_response.response for c in llm_request.contents
                    for p in (c.parts or []) if p.function_response is not None]
        usage = types.GenerateContentResponseUsageMetadata(
            prompt_token_count=script.tokens[0], candidates_token_count=script.tokens[1])
        while True:
            if self.cursor >= len(script.steps):
                raise AssertionError(f"script for {self.role}/{self.agent_code} ran out of steps")
            step = script.steps[self.cursor]
            self.cursor += 1
            kind = step[0]
            if kind == "sleep":
                await asyncio.sleep(step[1])
                continue
            if kind == "raise":
                raise step[1]
            if kind == "tool":
                args = step[2](previous) if callable(step[2]) else step[2]
                part = types.Part(function_call=types.FunctionCall(name=step[1], args=args))
            else:
                value = step[1](previous) if callable(step[1]) else step[1]
                text = value if isinstance(value, str) else __import__("json").dumps(value)
                part = types.Part(text=text)
            yield LlmResponse(content=types.Content(role="model", parts=[part]),
                              usage_metadata=usage)
            return


def _text_of(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    parts = getattr(value, "parts", None) or []
    return "\n".join(p.text for p in parts if getattr(p, "text", None))


def _last_user(request: Any) -> str:
    for content in reversed(request.contents or []):
        if content.role == "user":
            texts = [p.text for p in (content.parts or []) if getattr(p, "text", None)]
            if texts:
                return "\n".join(texts)
    return ""


class ScriptedEngine:
    """Plays scripts in the order the harness asks for them, and records every prompt."""

    def __init__(self, scripts: list[Script] | None = None, name: str = "scripted"):
        self.name = name
        self.queue: deque[Script] = deque(scripts or [])
        self.requests: list[dict[str, str]] = []
        self.calls: list[tuple[str, str]] = []

    def add(self, *scripts: Script) -> "ScriptedEngine":
        self.queue.extend(scripts)
        return self

    def model_for(self, role: str, agent_code: str) -> ScriptedLlm:
        return ScriptedLlm(engine=self, role=role, agent_code=agent_code)

    def _next_script(self, role: str, agent_code: str) -> Script:
        self.calls.append((role, agent_code))
        if not self.queue:
            raise AssertionError(f"unscripted model call: {role}/{agent_code}")
        script = self.queue.popleft()
        if script.role != role or (script.agent and script.agent != agent_code):
            raise AssertionError(f"expected {script.role}/{script.agent}, "
                                 f"harness called {role}/{agent_code}")
        return script

    @property
    def exhausted(self) -> bool:
        return not self.queue


# ---------------------------------------------------------------------------
# engine selection
# ---------------------------------------------------------------------------
_OVERRIDE: Engine | None = None


def set_engine(engine: Engine | None) -> None:
    """Install an engine for the process (tests install a ScriptedEngine)."""
    global _OVERRIDE
    _OVERRIDE = engine


def get_engine() -> Engine:
    if _OVERRIDE is not None:
        return _OVERRIDE
    if not has_gemini_api_key():
        raise ModelFailed("no model is configured: set GEMINI_API_KEY", transient=False)
    return GeminiEngine()
