from __future__ import annotations

import asyncio
import json

from sqlalchemy import select, update

from .database import SessionLocal
from .evaluation import process_evaluation_run
from .ingestion import process_ingestion_job
from .models import IngestionJob


class JobWorker:
    def __init__(self) -> None:
        self.task: asyncio.Task | None = None
        self.stopping = False

    async def start(self) -> None:
        with SessionLocal() as session:
            session.execute(
                update(IngestionJob)
                .where(IngestionJob.status == "running")
                .values(status="queued", progress=0, error=None)
            )
            session.commit()
        self.task = asyncio.create_task(self.run())

    async def stop(self) -> None:
        self.stopping = True
        if self.task:
            await self.task

    async def run(self) -> None:
        while not self.stopping:
            with SessionLocal() as session:
                job = session.scalar(
                    select(IngestionJob)
                    .where(IngestionJob.status == "queued")
                    .order_by(IngestionJob.created_at)
                    .limit(1)
                )
                job_id = job.id if job else None
                job_type = job.job_type if job else None
                payload = json.loads(job.payload_json) if job else {}
            if not job_id:
                await asyncio.sleep(0.5)
                continue
            try:
                if job_type == "evaluate":
                    await process_evaluation_run(payload["run_id"])
                    with SessionLocal() as session:
                        job = session.get(IngestionJob, job_id)
                        if job:
                            job.status = "succeeded"
                            job.progress = 100
                            session.commit()
                else:
                    await process_ingestion_job(job_id)
            except Exception:
                with SessionLocal() as session:
                    job = session.get(IngestionJob, job_id)
                    if job and job.status not in {"failed", "canceled"}:
                        job.status = "failed"
                        session.commit()


worker = JobWorker()

