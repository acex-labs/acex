"""The chains of models of ACE-X's own AI tasks. The environment gives each task its default chain
(ACEX_AI_OPS_CHAINS__*); for the assistant and the analysis a chain chosen in ACE-X, kept in the database, overrides it
until it is reset."""

import builtins
import logging
from contextlib import contextmanager
from typing import get_args

from acex.models.ai_agent import AIChainLevelRecord
from acex.settings.ai_ops import AIChainLevel
from acex_devkit.models.ai_chain import AIChainResponse, AIChainTask, AIChainUpdate
from acex_devkit.models.ai_ops import AiChainLevel
from sqlmodel import select

logger = logging.getLogger("acex.ai_ops")


class AIChainInvalid(ValueError):
    pass


class AIChains:
    """The chain each AI task uses: the one chosen in ACE-X for it, else the environment's. Read for every request, so
    a change reaches every API process at once."""

    #: The tasks whose chain can be chosen in ACE-X.
    TASKS: tuple[str, ...] = get_args(AIChainTask)

    def __init__(self, db, settings, audit):
        """`settings` is the installation's `Settings`: its AI settings are read when they are needed, since they can be
        replaced after this is made."""
        self.db = db
        self.settings = settings
        self.audit = audit
        self._warned: set[tuple[str, str]] = set()

    @contextmanager
    def session(self):
        session = next(self.db.get_session())
        try:
            yield session
        finally:
            session.close()

    @property
    def ai_ops(self):
        return self.settings.ai_ops

    def chain_for(self, task: str) -> builtins.list[AIChainLevel]:
        """The levels to try for `task`: the override's that can be used, else the environment's chain for the task."""
        if task in self.TASKS:
            with self.session() as session:
                usable = self.usable(task, self.stored(session, task) or [])
            if usable:
                return [AIChainLevel(provider=level.provider, model=level.model) for level in usable]
        return self.ai_ops.chain_for(task)

    def usable(self, task: str, levels: builtins.list[AiChainLevel]) -> builtins.list[AiChainLevel]:
        """The levels whose provider is configured. Each skipped level is logged once per process."""
        found = []
        for level in levels:
            if level.provider in self.ai_ops.providers:
                found.append(level)
            elif (task, f"{level.provider}/{level.model}") not in self._warned:
                self._warned.add((task, f"{level.provider}/{level.model}"))
                logger.warning(
                    f"[AI] the chain chosen for {task!r} has {level.provider}/{level.model}, but no provider named "
                    f"{level.provider!r} is configured: that level is skipped"
                )
        return found

    def default(self, task: str) -> builtins.list[AiChainLevel]:
        """The environment's chain for `task`; empty while AI is not configured."""
        try:
            chain = self.ai_ops.chain_for(task)
        except ValueError:
            return []
        return [AiChainLevel(provider=level.provider, model=level.model) for level in chain]

    @staticmethod
    def stored(session, task: str) -> builtins.list[AiChainLevel] | None:
        """The chain chosen in ACE-X for `task`, or None."""
        rows = session.exec(
            select(AIChainLevelRecord).where(AIChainLevelRecord.task == task).order_by(AIChainLevelRecord.position)
        ).all()
        return [AiChainLevel(provider=row.provider, model=row.model) for row in rows] or None

    def describe(self, task: str, override: builtins.list[AiChainLevel] | None) -> AIChainResponse:
        default = self.default(task)
        usable = self.usable(task, override or [])
        return AIChainResponse(
            task=task,
            levels=usable or default,
            default=default,
            override=override,
            unavailable=[level for level in override or [] if level not in usable],
        )

    def get(self, task: str) -> AIChainResponse:
        with self.session() as session:
            return self.describe(task, self.stored(session, task))

    def list(self) -> builtins.list[AIChainResponse]:
        return [self.get(task) for task in self.TASKS]

    def set(self, task: str, payload: AIChainUpdate, actor: str) -> AIChainResponse:
        """Choose the chain of `task`, in place of the environment's."""
        unknown = sorted({level.provider for level in payload.levels} - set(self.ai_ops.providers))
        if unknown:
            configured = ", ".join(sorted(self.ai_ops.providers)) or "none"
            raise AIChainInvalid(f"No AI provider named {', '.join(unknown)}. The providers are: {configured}.")
        with self.session() as session:
            before = self.stored(session, task)
            self.replace(session, task, payload.levels)
            self.audit.record(
                session,
                actor,
                "ai.chain.set",
                f"{actor} chose the models of the AI's {task}: {self.labels(payload.levels)}",
                subject_type="ai_chain",
                subject_id=task,
                subject_label=task,
                changes={"levels": (self.labels(before), self.labels(payload.levels))},
            )
            session.commit()
            return self.describe(task, payload.levels)

    def reset(self, task: str, actor: str) -> AIChainResponse:
        """Go back to the environment's chain for `task`."""
        with self.session() as session:
            before = self.stored(session, task)
            if before is not None:
                self.replace(session, task, [])
                self.audit.record(
                    session,
                    actor,
                    "ai.chain.reset",
                    f"{actor} set the models of the AI's {task} back to the default",
                    subject_type="ai_chain",
                    subject_id=task,
                    subject_label=task,
                    changes={"levels": (self.labels(before), None)},
                )
                session.commit()
            return self.describe(task, None)

    @staticmethod
    def replace(session, task: str, levels: builtins.list[AiChainLevel]) -> None:
        for row in session.exec(select(AIChainLevelRecord).where(AIChainLevelRecord.task == task)).all():
            session.delete(row)
        session.flush()
        for position, level in enumerate(levels):
            session.add(AIChainLevelRecord(task=task, position=position, provider=level.provider, model=level.model))

    @staticmethod
    def labels(levels: builtins.list[AiChainLevel] | None) -> str | None:
        return None if levels is None else ", ".join(f"{level.provider}/{level.model}" for level in levels)


__all__ = ["AIChainInvalid", "AIChains"]
