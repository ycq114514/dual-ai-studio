"""Concrete agents + an extensible registry.

Adding Claude / Gemini / DeepSeek / Qwen later means registering one more factory here;
the orchestrator needs no changes.
"""
from __future__ import annotations

import sys

from typing import Any, Callable, Dict, Optional

from adapters.codex_cli_adapter import CodexCliAdapter
from adapters.manual_adapter import ManualAdapter
from adapters.mock_adapter import MockAdapter
from adapters.workbuddy_ax_adapter import WorkBuddyAxAdapter
from adapters.workbuddy_cdp_adapter import WorkBuddyCdpAdapter
from adapters.workbuddy_cli_adapter import WorkBuddyCliAdapter
from agents.base_agent import BaseAgent
from core.errors import AdapterNotReady

AgentFactory = Callable[[Dict[str, Any]], BaseAgent]
_REGISTRY: Dict[str, AgentFactory] = {}


def register_agent_type(type_name: str, factory: AgentFactory) -> None:
    _REGISTRY[type_name] = factory


def list_agent_types() -> Dict[str, str]:
    return {k: (v.__doc__ or "").strip().splitlines()[0] if v.__doc__ else k
            for k, v in _REGISTRY.items()}


class CodexAgent(BaseAgent):
    """ChatGPT / Codex desktop client through its bundled official CLI."""

    display_name = "ChatGPT (Codex CLI)"

    def __init__(self, name: str = "chatgpt", config: Optional[Dict[str, Any]] = None):
        config = config or {}
        super().__init__(name, CodexCliAdapter({**config, **(config.get("codex") or {})}), config)


class WorkBuddyAgent(BaseAgent):
    """WorkBuddy through one of: official CLI, CDP GUI bridge, Accessibility, or manual."""

    display_name = "WorkBuddy"

    def __init__(self, name: str = "workbuddy", config: Optional[Dict[str, Any]] = None):
        config = config or {}
        mode = config.get("adapter", "cli")
        adapter = _build_workbuddy_adapter(mode, config)
        super().__init__(name, adapter, config)


def _build_workbuddy_adapter(mode: str, config: Dict[str, Any]):
    if mode == "cli":
        return WorkBuddyCliAdapter(config.get("cli") or config)
    if mode == "cdp":
        return WorkBuddyCdpAdapter(config.get("cdp") or config)
    if mode == "ax":
        if sys.platform != "darwin":
            raise AdapterNotReady("WorkBuddy Accessibility is available on macOS only. Use the official CLI.")
        return WorkBuddyAxAdapter(config.get("ax") or config)
    if mode == "manual":
        return ManualAdapter(config.get("manual") or config)
    raise AdapterNotReady(f"unknown workbuddy adapter mode: {mode}")


class MockAgent(BaseAgent):
    """Simulation only. Results are always tagged mock=True."""

    display_name = "Mock"

    def __init__(self, name: str = "mock", config: Optional[Dict[str, Any]] = None):
        super().__init__(name, MockAdapter(config), config)


register_agent_type("chatgpt", lambda cfg: CodexAgent(cfg.get("name", "chatgpt"), cfg))
register_agent_type("workbuddy", lambda cfg: WorkBuddyAgent(cfg.get("name", "workbuddy"), cfg))
register_agent_type("mock", lambda cfg: MockAgent(cfg.get("name", "mock"), cfg))


def create_agent(type_name: str, config: Optional[Dict[str, Any]] = None) -> BaseAgent:
    factory = _REGISTRY.get(type_name)
    if factory is None:
        raise AdapterNotReady(f"unknown agent type '{type_name}'. Known: {sorted(_REGISTRY)}")
    return factory(config or {})
