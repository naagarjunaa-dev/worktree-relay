from __future__ import annotations

from typing import TYPE_CHECKING

from relay_py.adapters.antigravity import AntigravityAdapter
from relay_py.adapters.base import ProviderAdapter
from relay_py.adapters.claude import ClaudeAdapter
from relay_py.adapters.codex import CodexAdapter
from relay_py.adapters.command_code import CommandCodeAdapter
from relay_py.adapters.gemini import GeminiAdapter
from relay_py.adapters.local import LocalModelAdapter

if TYPE_CHECKING:
    from relay_py.engine.supervisor_client import SupervisorPort


def build_default_adapters(supervisor: SupervisorPort) -> dict[str, ProviderAdapter]:
    adapters: list[ProviderAdapter] = [
        AntigravityAdapter(supervisor=supervisor),
        ClaudeAdapter(supervisor=supervisor),
        CodexAdapter(supervisor=supervisor),
        CommandCodeAdapter(supervisor=supervisor),
        GeminiAdapter(supervisor=supervisor),
        LocalModelAdapter(supervisor=supervisor),
    ]
    return {adapter.runtime_id: adapter for adapter in adapters}
