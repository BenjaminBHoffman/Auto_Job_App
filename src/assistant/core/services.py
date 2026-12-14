"""Starting the assistant's services from the home folder.

Why: the voice server, the Terminal chat, the brief, and every command need the same services, built the same way
from the same settings. ``start`` does that once.

Guarantees:
- ``.env`` is loaded first (never overriding the environment), then the settings, so a configuration problem is a
  ``ConfigError`` before anything starts.
- Capabilities are loaded by name (the built-ins by module path, others by entry point), so the core never imports
  one (NFR-8.1); one that fails to load becomes a warning (NFR-7.2).
- ``announce`` tells the owner something in every open window and as a notification (FR-B5, FR-E1); a failing
  window or notification channel never stops the caller.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from .actionlog import ActionLog
from .artifacts import Artifacts
from .decisions import Decisions
from .goals import Goals
from .learning import Learning, LearningError
from .llm import LLM, Backend, LocalBackend
from .claude_models import AnthropicMessages, ClaudeCodeCLI
from .memory import Memory
from .notify import Notifier
from .ollama_models import OllamaChat
from .openai_models import CodexCLI, OpenAIResponses
from .plugin import EntryPointLike, Metric, Plugin, PluginContext, Reply, load_plugins
from .remote import Devices
from .settings import CoreSettings, Home, load_dotenv, load_settings
from .tasks import TaskRunner
from .telemetry import Telemetry

log = logging.getLogger(__name__)

BUILTIN_PLUGINS: dict[str, str | type[Plugin]] = {
    "jobs": "assistant.plugins.jobs.plugin:JobsPlugin",
    "research": "assistant.plugins.research.plugin:ResearchPlugin",
}


MAGNITUDE_URL = "http://127.0.0.1:10100/inference/v1"


def default_backends() -> dict[str, Backend]:
    return {
        "local": LocalBackend(), "openai": OpenAIResponses(), "codex": CodexCLI(), "ollama": OllamaChat(),
        "magnitude": LocalBackend(env_var="MAGNITUDE_URL", default_url=MAGNITUDE_URL, label="Magnitude"),
        "anthropic": AnthropicMessages(), "claude-code": ClaudeCodeCLI(),
    }


@dataclass
class Services:
    home: Home
    settings: CoreSettings
    log: ActionLog
    telemetry: Telemetry
    llm: LLM
    memory: Memory | None
    goals: Goals
    artifacts: Artifacts
    devices: Devices
    notifier: Notifier
    tasks: TaskRunner
    plugins: list[Plugin] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    learning: Any = None
    _listeners: list[Callable[[str, str], None]] = field(default_factory=list)

    def metrics(self) -> list[Metric]:
        found: list[Metric] = []
        for plugin in self.plugins:
            try:
                found.extend(plugin.metrics())
            except Exception:
                log.exception("The %s capability's metrics failed.", plugin.name)
        return found

    def listen(self, listener: Callable[[str, str], None]) -> None:
        """Register a window (or anything else) to hear announcements."""
        self._listeners.append(listener)

    def announce(self, say: str, show: str = "", *, urgent: bool = False) -> None:
        for listener in list(self._listeners):
            try:
                listener(say, show)
            except Exception:
                log.exception("An announcement listener failed.")
        problems = self.notifier.send(self.settings.name, say, urgent=urgent)
        for problem in problems:
            log.warning("Notification: %s", problem)


def start(
    home: Home,
    *,
    settings: CoreSettings | None = None,
    backends: Mapping[str, Backend] | None = None,
    builtin: Mapping[str, str | type[Plugin]] = BUILTIN_PLUGINS,
    entry_points: Callable[[], Iterable[EntryPointLike]] | None = None,
    notifier: Notifier | None = None,
    hindsight: Callable[[str], Any] | None = None,
) -> Services:
    load_dotenv(home)
    chosen = settings or load_settings(home)
    for folder in (home.data, home.logs, home.briefs, home.artifacts):
        folder.mkdir(parents=True, exist_ok=True)
    action_log = ActionLog(home.actions)
    telemetry = Telemetry(home.telemetry, enabled=chosen.telemetry.enabled)
    llm = LLM(backends if backends is not None else default_backends(), telemetry=telemetry)
    memory = Memory(home.memory_db, home.memory_md, log=action_log) if chosen.memory.enabled else None
    holder: list[Services] = []
    tasks = TaskRunner(max_parallel=chosen.tasks.max_parallel, on_done=lambda name, reply: _task_done(holder[0], reply))
    services = Services(
        home=home, settings=chosen, log=action_log, telemetry=telemetry, llm=llm, memory=memory,
        goals=Goals(home.goals, log=action_log), artifacts=Artifacts(home.artifacts, log=action_log),
        devices=Devices(home.devices, home.pairing, log=action_log),
        notifier=notifier or Notifier(desktop=chosen.notify.desktop, ntfy_topic=chosen.notify.ntfy_topic),
        tasks=tasks,
    )
    holder.append(services)
    if chosen.learning.enabled:
        options = {"memory": memory, "insights": home.insights, "every_days": chosen.learning.reflect_every_days}
        try:
            services.learning = (Learning(hindsight(chosen.learning.url), **options) if hindsight is not None
                                 else Learning.connect(chosen.learning.url, **options))
        except LearningError as exc:
            services.warnings.append(str(exc))
    context = PluginContext(home=home.root, log=action_log, llm=llm, memory=memory, telemetry=telemetry,
                            announce=lambda say, show: services.announce(say, show),
                            decisions=Decisions(telemetry=telemetry), artifacts=services.artifacts,
                            learning=services.learning)
    loaded = load_plugins(chosen.plugins, context, builtin=builtin, entry_points=entry_points)
    services.plugins = loaded.plugins
    services.warnings += loaded.warnings
    for warning in services.warnings:
        log.warning("%s", warning)
    return services


def _task_done(services: Services, reply: Reply) -> None:
    services.announce(reply.say, reply.show)
