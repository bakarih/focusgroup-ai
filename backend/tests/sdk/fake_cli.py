"""A stand-in for the Claude Code CLI subprocess: a claude_agent_sdk Transport
that answers the control protocol and plays back a scripted response.

It lets the real ClaudeSDKClient run in a test with no subprocess, no API key,
and no model calls. The messages are the JSON the CLI would write to stdout.
"""

import asyncio
import json
from dataclasses import dataclass, field
from typing import Any

import anyio
from claude_agent_sdk import Transport


@dataclass
class HookEvent:
    """Fire every hook the SDK registered for `event`, the way the CLI does before a tool runs."""

    event: str
    input: dict[str, Any]
    tool_use_id: str | None = None


def init(session_id="sess-1"):
    return {"type": "system", "subtype": "init", "session_id": session_id}


def assistant(blocks, message_id="msg_1", session_id="sess-1"):
    return {
        "type": "assistant",
        "message": {
            "id": message_id, "model": "claude-fake", "role": "assistant", "content": blocks,
            "usage": {"input_tokens": 10, "output_tokens": 5},
        },
        "parent_tool_use_id": None,
        "session_id": session_id,
    }


def text(value):
    return {"type": "text", "text": value}


def tool_use(tool_use_id, name, tool_input):
    return {"type": "tool_use", "id": tool_use_id, "name": name, "input": tool_input}


def result(final="Recommendation: Option A", session_id="sess-1", is_error=False):
    return {
        "type": "result", "subtype": "success", "duration_ms": 10, "duration_api_ms": 5, "is_error": is_error,
        "num_turns": 1, "session_id": session_id, "total_cost_usd": 0.01, "result": final,
    }


@dataclass
class FakeCLI(Transport):
    script: list[Any]
    written: list[dict[str, Any]] = field(default_factory=list)
    hook_outputs: list[dict[str, Any]] = field(default_factory=list)

    def __post_init__(self):
        self._send, self._receive = anyio.create_memory_object_stream[dict[str, Any]](max_buffer_size=1000)
        self._ready = False
        self._position = 0
        self._waiting_on: set[str] = set()
        self._hook_requests = 0
        self.connected_in: asyncio.Task | None = None
        self.closed_in: asyncio.Task | None = None  # the SDK needs this to be the task that connected

    # --- what the SDK asked for ------------------------------------------------

    @property
    def initialize_request(self) -> dict[str, Any]:
        return next(m["request"] for m in self.written if m.get("request", {}).get("subtype") == "initialize")

    @property
    def prompts(self) -> list[str]:
        return [m["message"]["content"] for m in self.written if m.get("type") == "user"]

    # --- Transport -------------------------------------------------------------

    async def connect(self) -> None:
        self.connected_in = asyncio.current_task()
        self._ready = True

    async def write(self, data: str) -> None:
        message = json.loads(data)
        self.written.append(message)
        kind = message.get("type")
        if kind == "control_request":  # the SDK's initialize handshake
            await self._send.send({
                "type": "control_response",
                "response": {"subtype": "success", "request_id": message["request_id"], "response": {}},
            })
        elif kind == "user":  # the prompt: start playing the script
            await self._play()
        elif kind == "control_response":  # the SDK's answer to one of our hook callbacks
            response = message["response"]
            self.hook_outputs.append(response.get("response") or {"error": response.get("error")})
            self._waiting_on.discard(response["request_id"])
            if not self._waiting_on:
                await self._play()

    async def _play(self) -> None:
        while self._position < len(self.script):
            item = self.script[self._position]
            self._position += 1
            if isinstance(item, HookEvent):
                matchers = (self.initialize_request.get("hooks") or {}).get(item.event, [])
                for callback_id in [cid for m in matchers for cid in m["hookCallbackIds"]]:
                    self._hook_requests += 1
                    request_id = f"cli_{self._hook_requests}"
                    self._waiting_on.add(request_id)
                    await self._send.send({
                        "type": "control_request",
                        "request_id": request_id,
                        "request": {
                            "subtype": "hook_callback", "callback_id": callback_id,
                            "input": item.input, "tool_use_id": item.tool_use_id,
                        },
                    })
                if self._waiting_on:
                    return  # carry on once every hook has answered
            elif isinstance(item, BaseException):
                self._failure = item
                await self._send.aclose()
                return
            else:
                await self._send.send(item)

    async def read_messages(self):
        async for message in self._receive:
            yield message
        if getattr(self, "_failure", None) is not None:
            raise self._failure

    async def close(self) -> None:
        if self._ready:
            self.closed_in = asyncio.current_task()
        self._ready = False
        await self._send.aclose()

    def is_ready(self) -> bool:
        return self._ready

    async def end_input(self) -> None:
        pass
