"""Celery app + background-removal task, run on the GPU worker LXC
(colocated with vLLM, reusing its GPU passthrough). Wraps the same
rembg/BiRefNet logic as the old in-process remove_bg_local() in app.py.

On completion, writes status directly back to the Job row in Postgres
(worker connects to the DB directly — see migration plan decision) so the
existing jobs_history polling UI in app.py picks up progress the same way
it already does today."""
from celery import Celery

import config
import storage
from db import SessionLocal
from models import Job

celery_app = Celery(
    "stocktool",
    broker=config.CELERY_BROKER_URL,
    backend=config.CELERY_RESULT_BACKEND,
)

_rembg_session = None


def _get_rembg_session():
    global _rembg_session
    if _rembg_session is None:
        from rembg import new_session
        _rembg_session = new_session("birefnet-general")
    return _rembg_session


@celery_app.task(name="tasks.remove_bg_task", bind=True)
def remove_bg_task(self, image_key: str, job_id: str = None) -> str:
    """Download image_key from S3/MinIO, run BiRefNet remove-bg, upload the
    result back, and (if job_id is given) update the matching Job row."""
    from rembg import remove as rembg_remove

    img_bytes = storage.download_bytes(image_key)
    result_bytes = rembg_remove(img_bytes, session=_get_rembg_session())
    result_key = image_key.rsplit(".", 1)[0] + "_nobg.png"
    storage.upload_bytes(result_key, result_bytes, content_type="image/png")

    if job_id:
        session = SessionLocal()
        try:
            job = session.get(Job, job_id)
            if job:
                job.celery_task_id = self.request.id
                job.status = "completed"
                session.commit()
        finally:
            session.close()

    return result_key
