"""Sync TenantAwarePostgresSaver enforcing FORCE RLS, live run fencing & reserved write slots (ADR-002, ADR-007).

Every operation runs inside an explicit psycopg3 transaction on `sp_app` (NOBYPASSRLS):
1. Checks for session-level GUC contamination (`app.current_tenant_id` must be empty).
2. Binds `SELECT set_config('app.current_tenant_id', %s, true)` (transaction-local).
3. On mutating `put()` / `put_writes()` when a run fence is supplied, verifies `audit_runs` still
   belongs to `(lease_owner, fencing_generation)` with live `lease_until > clock_timestamp()` and
   `cancel_requested = false` INSIDE the same transaction (Finding #13).
4. Maps LangGraph reserved write channels (`__error__`, `__scheduled__`, `__interrupt__`, `__resume__`,
   `__no_writes__`) to their official negative indices (`WRITES_IDX_MAP`) and uses `ON CONFLICT DO NOTHING`
   for regular indexed writes so reserved slots are never clobbered (Finding #18).
"""

from __future__ import annotations

import json
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any
from uuid import UUID

import psycopg
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import (
    WRITES_IDX_MAP,
    BaseCheckpointSaver,
    ChannelVersions,
    Checkpoint,
    CheckpointMetadata,
    CheckpointTuple,
    get_checkpoint_id,
)

from app.core.db.tenant import TenantContextContaminationError


@dataclass(frozen=True)
class RunWriteFence:
    run_id: UUID
    lease_owner: str
    fencing_generation: int


class RunFenceLostError(RuntimeError):
    """Raised when a worker loses its audit_runs lease fence or run is cancelled during checkpoint write."""


def _extract_tenant_and_thread(config: RunnableConfig) -> tuple[UUID, str, str]:
    conf = config.get("configurable") or {}
    raw_tid = conf.get("tenant_id")
    raw_thread = conf.get("thread_id")
    if not raw_tid:
        raise ValueError("TenantAwarePostgresSaver requires configurable.tenant_id")
    if not raw_thread:
        raise ValueError("TenantAwarePostgresSaver requires configurable.thread_id")
    return UUID(str(raw_tid)), str(raw_thread), str(conf.get("checkpoint_ns", ""))


class TenantAwarePostgresSaver(BaseCheckpointSaver[str]):
    """Synchronous psycopg3 LangGraph CheckpointSaver with mandatory RLS binding & optional run fence."""

    def __init__(self, conninfo: str, *, run_fence: RunWriteFence | None = None) -> None:
        super().__init__()
        self._conninfo = conninfo.replace("postgresql+psycopg://", "postgresql://", 1)
        self._run_fence = run_fence

    @contextmanager
    def _tenant_cursor(self, tenant_id: UUID, *, enforce_fence: bool = False):
        with psycopg.connect(self._conninfo, autocommit=False) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT current_setting('app.current_tenant_id', true)")
                row = cur.fetchone()
                if row and row[0]:
                    raise TenantContextContaminationError(
                        "Contaminated session-level app.current_tenant_id detected in LangGraph saver"
                    )
                cur.execute("SELECT set_config('app.current_tenant_id', %s, true)", (str(tenant_id),))
                if enforce_fence and self._run_fence is not None:
                    cur.execute(
                        """
                        SELECT 1 FROM audit_runs
                        WHERE tenant_id = %s
                          AND id = %s
                          AND lease_owner = %s
                          AND fencing_generation = %s
                          AND lease_until > clock_timestamp()
                          AND cancel_requested = false
                        FOR SHARE
                        """,
                        (
                            str(tenant_id),
                            str(self._run_fence.run_id),
                            self._run_fence.lease_owner,
                            self._run_fence.fencing_generation,
                        ),
                    )
                    if cur.fetchone() is None:
                        conn.rollback()
                        raise RunFenceLostError(
                            f"Lost run fence on audit_run {self._run_fence.run_id} "
                            f"(owner={self._run_fence.lease_owner}, gen={self._run_fence.fencing_generation})"
                        )
                yield cur
            conn.commit()

    def _load_blobs(
        self,
        cur,
        tenant_id: UUID,
        thread_id: str,
        checkpoint_ns: str,
        channel_versions: dict[str, Any],
    ) -> dict[str, Any]:
        if not channel_versions:
            return {}
        cur.execute(
            """
            SELECT channel, version, type, blob
            FROM langgraph.checkpoint_blobs
            WHERE tenant_id = %s AND thread_id = %s AND checkpoint_ns = %s
            """,
            (str(tenant_id), thread_id, checkpoint_ns),
        )
        blob_map = {(r[0], str(r[1])): (r[2], r[3]) for r in cur.fetchall()}
        values: dict[str, Any] = {}
        for channel, ver in channel_versions.items():
            key = (channel, str(ver))
            if key not in blob_map:
                continue
            btype, raw_bytes = blob_map[key]
            if btype == "empty" or raw_bytes is None:
                continue
            values[channel] = self.serde.loads_typed((btype, bytes(raw_bytes)))
        return values

    def _load_writes(
        self,
        cur,
        tenant_id: UUID,
        thread_id: str,
        checkpoint_ns: str,
        checkpoint_id: str,
    ) -> list[tuple[str, str, Any]]:
        cur.execute(
            """
            SELECT task_id, channel, type, blob
            FROM langgraph.checkpoint_writes
            WHERE tenant_id = %s AND thread_id = %s AND checkpoint_ns = %s AND checkpoint_id = %s
            ORDER BY task_id, idx
            """,
            (str(tenant_id), thread_id, checkpoint_ns, checkpoint_id),
        )
        out: list[tuple[str, str, Any]] = []
        for task_id, channel, wtype, blob in cur.fetchall():
            val = self.serde.loads_typed((wtype or "json", bytes(blob)))
            out.append((task_id, channel, val))
        return out

    def get_tuple(self, config: RunnableConfig) -> CheckpointTuple | None:
        tenant_id, thread_id, checkpoint_ns = _extract_tenant_and_thread(config)
        checkpoint_id = get_checkpoint_id(config)

        with self._tenant_cursor(tenant_id, enforce_fence=False) as cur:
            if checkpoint_id:
                cur.execute(
                    """
                    SELECT thread_id, checkpoint_ns, checkpoint_id, parent_checkpoint_id,
                           checkpoint, metadata
                    FROM langgraph.checkpoints
                    WHERE tenant_id = %s AND thread_id = %s AND checkpoint_ns = %s AND checkpoint_id = %s
                    """,
                    (str(tenant_id), thread_id, checkpoint_ns, checkpoint_id),
                )
            else:
                cur.execute(
                    """
                    SELECT thread_id, checkpoint_ns, checkpoint_id, parent_checkpoint_id,
                           checkpoint, metadata
                    FROM langgraph.checkpoints
                    WHERE tenant_id = %s AND thread_id = %s AND checkpoint_ns = %s
                    ORDER BY checkpoint_id DESC
                    LIMIT 1
                    """,
                    (str(tenant_id), thread_id, checkpoint_ns),
                )
            row = cur.fetchone()
            if row is None:
                return None

            t_id, ns, cp_id, parent_cp_id, cp_json, meta_json = row
            checkpoint_dict: Checkpoint = dict(cp_json)
            channel_versions = checkpoint_dict.get("channel_versions") or {}
            checkpoint_dict["channel_values"] = self._load_blobs(
                cur, tenant_id, t_id, ns, channel_versions
            )
            pending_writes = self._load_writes(cur, tenant_id, t_id, ns, cp_id)

            parent_cfg = (
                {
                    "configurable": {
                        "tenant_id": str(tenant_id),
                        "thread_id": t_id,
                        "checkpoint_ns": ns,
                        "checkpoint_id": parent_cp_id,
                    }
                }
                if parent_cp_id
                else None
            )
            return CheckpointTuple(
                config={
                    "configurable": {
                        "tenant_id": str(tenant_id),
                        "thread_id": t_id,
                        "checkpoint_ns": ns,
                        "checkpoint_id": cp_id,
                    }
                },
                checkpoint=checkpoint_dict,
                metadata=dict(meta_json or {}),
                parent_config=parent_cfg,
                pending_writes=pending_writes,
            )

    def is_ancestor(self, config: RunnableConfig, *, ancestor_checkpoint_id: str, max_hops: int = 20) -> bool:
        """Return True if `ancestor_checkpoint_id` appears in the parent chain of the latest checkpoint."""
        current = self.get_tuple(config)
        hops = 0
        while current is not None and hops <= max_hops:
            cp_id = str(current.config["configurable"]["checkpoint_id"])
            if cp_id == ancestor_checkpoint_id:
                return True
            if current.parent_config is None:
                return False
            current = self.get_tuple(current.parent_config)
            hops += 1
        return False

    def list(
        self,
        config: RunnableConfig | None,
        *,
        filter: dict[str, Any] | None = None,
        before: RunnableConfig | None = None,
        limit: int | None = None,
    ) -> Iterator[CheckpointTuple]:
        if config is None:
            return
        tenant_id, thread_id, checkpoint_ns = _extract_tenant_and_thread(config)
        lim = int(limit) if limit else 50
        before_id = get_checkpoint_id(before) if before else None

        with self._tenant_cursor(tenant_id, enforce_fence=False) as cur:
            if before_id:
                cur.execute(
                    """
                    SELECT thread_id, checkpoint_ns, checkpoint_id, parent_checkpoint_id,
                           checkpoint, metadata
                    FROM langgraph.checkpoints
                    WHERE tenant_id = %s AND thread_id = %s AND checkpoint_ns = %s AND checkpoint_id < %s
                    ORDER BY checkpoint_id DESC
                    LIMIT %s
                    """,
                    (str(tenant_id), thread_id, checkpoint_ns, before_id, lim),
                )
            else:
                cur.execute(
                    """
                    SELECT thread_id, checkpoint_ns, checkpoint_id, parent_checkpoint_id,
                           checkpoint, metadata
                    FROM langgraph.checkpoints
                    WHERE tenant_id = %s AND thread_id = %s AND checkpoint_ns = %s
                    ORDER BY checkpoint_id DESC
                    LIMIT %s
                    """,
                    (str(tenant_id), thread_id, checkpoint_ns, lim),
                )
            rows = cur.fetchall()
            for t_id, ns, cp_id, parent_cp_id, cp_json, meta_json in rows:
                if filter:
                    meta = dict(meta_json or {})
                    if any(meta.get(k) != v for k, v in filter.items()):
                        continue
                checkpoint_dict: Checkpoint = dict(cp_json)
                channel_versions = checkpoint_dict.get("channel_versions") or {}
                checkpoint_dict["channel_values"] = self._load_blobs(
                    cur, tenant_id, t_id, ns, channel_versions
                )
                pending_writes = self._load_writes(cur, tenant_id, t_id, ns, cp_id)
                yield CheckpointTuple(
                    config={
                        "configurable": {
                            "tenant_id": str(tenant_id),
                            "thread_id": t_id,
                            "checkpoint_ns": ns,
                            "checkpoint_id": cp_id,
                        }
                    },
                    checkpoint=checkpoint_dict,
                    metadata=dict(meta_json or {}),
                    parent_config=(
                        {
                            "configurable": {
                                "tenant_id": str(tenant_id),
                                "thread_id": t_id,
                                "checkpoint_ns": ns,
                                "checkpoint_id": parent_cp_id,
                            }
                        }
                        if parent_cp_id
                        else None
                    ),
                    pending_writes=pending_writes,
                )

    def put(
        self,
        config: RunnableConfig,
        checkpoint: Checkpoint,
        metadata: CheckpointMetadata,
        new_versions: ChannelVersions,
    ) -> RunnableConfig:
        tenant_id, thread_id, checkpoint_ns = _extract_tenant_and_thread(config)
        parent_cp_id = config.get("configurable", {}).get("checkpoint_id")

        cp_copy = dict(checkpoint)
        channel_values = cp_copy.pop("channel_values", {}) or {}

        with self._tenant_cursor(tenant_id, enforce_fence=True) as cur:
            for ch, ver in new_versions.items():
                if ch in channel_values:
                    btype, blob = self.serde.dumps_typed(channel_values[ch])
                else:
                    btype, blob = "empty", b""
                cur.execute(
                    """
                    INSERT INTO langgraph.checkpoint_blobs (
                        tenant_id, thread_id, checkpoint_ns, channel, version, type, blob
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (tenant_id, thread_id, checkpoint_ns, channel, version)
                    DO NOTHING
                    """,
                    (str(tenant_id), thread_id, checkpoint_ns, ch, str(ver), btype, blob),
                )

            cur.execute(
                """
                INSERT INTO langgraph.checkpoints (
                    tenant_id, thread_id, checkpoint_ns, checkpoint_id,
                    parent_checkpoint_id, type, checkpoint, metadata
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s::jsonb, %s::jsonb)
                ON CONFLICT (tenant_id, thread_id, checkpoint_ns, checkpoint_id)
                DO UPDATE SET
                    checkpoint = EXCLUDED.checkpoint,
                    metadata = EXCLUDED.metadata
                """,
                (
                    str(tenant_id),
                    thread_id,
                    checkpoint_ns,
                    checkpoint["id"],
                    parent_cp_id,
                    "jsonplus-v1",
                    json.dumps(cp_copy, default=str),
                    json.dumps(metadata or {}, default=str),
                ),
            )

        return {
            "configurable": {
                "tenant_id": str(tenant_id),
                "thread_id": thread_id,
                "checkpoint_ns": checkpoint_ns,
                "checkpoint_id": checkpoint["id"],
            }
        }

    def put_writes(
        self,
        config: RunnableConfig,
        writes: Sequence[tuple[str, Any]],
        task_id: str,
        task_path: str = "",
    ) -> None:
        tenant_id, thread_id, checkpoint_ns = _extract_tenant_and_thread(config)
        checkpoint_id = config.get("configurable", {}).get("checkpoint_id")
        if not checkpoint_id:
            return

        # Finding #18: Respect official LangGraph WRITES_IDX_MAP reserved negative indices & DO NOTHING for regular writes
        all_special = all(channel in WRITES_IDX_MAP for channel, _ in writes)
        with self._tenant_cursor(tenant_id, enforce_fence=True) as cur:
            for seq_idx, (channel, value) in enumerate(writes):
                idx = WRITES_IDX_MAP.get(channel, seq_idx)
                wtype, blob = self.serde.dumps_typed(value)
                if all_special or idx < 0:
                    cur.execute(
                        """
                        INSERT INTO langgraph.checkpoint_writes (
                            tenant_id, thread_id, checkpoint_ns, checkpoint_id,
                            task_id, idx, channel, type, blob, task_path
                        )
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                        ON CONFLICT (tenant_id, thread_id, checkpoint_ns, checkpoint_id, task_id, idx)
                        DO UPDATE SET
                            channel = EXCLUDED.channel,
                            type = EXCLUDED.type,
                            blob = EXCLUDED.blob
                        """,
                        (
                            str(tenant_id),
                            thread_id,
                            checkpoint_ns,
                            checkpoint_id,
                            task_id,
                            idx,
                            channel,
                            wtype,
                            blob,
                            task_path,
                        ),
                    )
                else:
                    cur.execute(
                        """
                        INSERT INTO langgraph.checkpoint_writes (
                            tenant_id, thread_id, checkpoint_ns, checkpoint_id,
                            task_id, idx, channel, type, blob, task_path
                        )
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                        ON CONFLICT (tenant_id, thread_id, checkpoint_ns, checkpoint_id, task_id, idx)
                        DO NOTHING
                        """,
                        (
                            str(tenant_id),
                            thread_id,
                            checkpoint_ns,
                            checkpoint_id,
                            task_id,
                            idx,
                            channel,
                            wtype,
                            blob,
                            task_path,
                        ),
                    )

    def delete_thread(self, thread_id: str, *, tenant_id: UUID | None = None) -> None:
        if tenant_id is None:
            raise ValueError("delete_thread requires explicit tenant_id")
        with self._tenant_cursor(tenant_id, enforce_fence=False) as cur:
            for tbl in ("checkpoint_writes", "checkpoint_blobs", "checkpoints"):
                cur.execute(
                    f"DELETE FROM langgraph.{tbl} WHERE tenant_id = %s AND thread_id = %s",
                    (str(tenant_id), thread_id),
                )
