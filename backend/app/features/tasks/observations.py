from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from uuid import uuid4


@dataclass(frozen=True)
class TaskWatchPolicy:
    milestone_terms: tuple[str, ...] = ()
    urgent_terms: tuple[str, ...] = ()
    min_interval_seconds: int = 120
    silence_seconds: int | None = None

    @property
    def overlap_chars(self) -> int:
        lengths = [len(term) for term in (*self.milestone_terms, *self.urgent_terms)]
        return max(lengths, default=1) - 1


@dataclass
class TaskWatch:
    policy: TaskWatchPolicy
    cursor: int = 0
    last_output_at: float = field(default_factory=time.monotonic)
    overlap: str = ""
    silence_timer: asyncio.TimerHandle | None = None
    milestone_timer: asyncio.TimerHandle | None = None

    def match(self, text: str) -> tuple[str, str] | None:
        searchable = f"{self.overlap}{text}".casefold()
        overlap_chars = self.policy.overlap_chars
        self.overlap = searchable[-overlap_chars:] if overlap_chars else ""
        for term in self.policy.urgent_terms:
            if term in searchable:
                return "urgent", term
        for term in self.policy.milestone_terms:
            if term in searchable:
                return "milestone", term
        return None


@dataclass(frozen=True)
class TaskObservation:
    id: str
    run_id: str
    task_id: str
    reason: str
    channel: str
    matched_term: str
    cursor: int
    created_at: float

    @classmethod
    def create(
        cls,
        run_id: str,
        task_id: str,
        reason: str,
        *,
        channel: str = "",
        matched_term: str = "",
        cursor: int = 0,
    ) -> "TaskObservation":
        return cls(
            uuid4().hex,
            run_id,
            task_id,
            reason,
            channel,
            matched_term,
            cursor,
            time.monotonic(),
        )
