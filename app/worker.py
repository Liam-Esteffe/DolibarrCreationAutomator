"""Claim queued tasks and run them one at a time."""

import logging
import threading

from sqlalchemy import select

from app.config import get_settings
from app.db import SessionLocal
from app.models import Task, utcnow
from app.operations import execute_task, fail_task, finish_task

logger = logging.getLogger(__name__)


def claim_next(session) -> Task | None:
    task = session.scalar(
        select(Task).where(Task.status == "queued").order_by(Task.created_at).limit(1).with_for_update(skip_locked=True)
    )
    if task is None:
        return None
    task.status = "running"
    task.started_at = utcnow()
    task.attempts += 1
    return task


def process_one() -> bool:
    session = SessionLocal()
    try:
        task = claim_next(session)
        if task is None:
            session.rollback()
            return False
        task_id = task.id
        session.commit()
    finally:
        session.close()

    session = SessionLocal()
    try:
        task = session.get(Task, task_id)
        if task is None:
            return False
        try:
            execute_task(session, task)
        except Exception as exc:
            session.rollback()
            fail_task(session, task_id, exc)
            logger.info("task %s failed: %s", task_id, exc.__class__.__name__)
            return True
        finish_task(session, task_id)
        logger.info("task %s succeeded", task_id)
        return True
    finally:
        session.close()


def requeue_orphaned() -> None:
    """Return tasks left running by a dead process to the queue."""

    session = SessionLocal()
    try:
        stuck = session.scalars(select(Task).where(Task.status == "running")).all()
        for task in stuck:
            task.status = "queued"
            task.error = "requeued after worker restart"
        if stuck:
            session.commit()
            logger.info("requeued %s orphaned task(s)", len(stuck))
        else:
            session.rollback()
    finally:
        session.close()


def worker_loop(stop: threading.Event) -> None:
    requeue_orphaned()
    while not stop.is_set():
        try:
            worked = process_one()
        except Exception:
            logger.exception("worker iteration failed")
            worked = False
        stop.wait(0.05 if worked else get_settings().worker_poll_seconds)


def main() -> None:
    worker_loop(threading.Event())


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    main()
