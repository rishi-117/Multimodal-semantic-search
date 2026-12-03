"""Run with `python -m app.worker` from Backend, separately from FastAPI."""
import json
import logging
from pathlib import Path
import re
import sys
import tempfile
import threading
import time
from uuid import uuid4

from .config import load_config
from .database import MetadataStore
from .processing import LocalModels, process_file
from .queue import JobQueue, LocalQueue, publish_pending
from .storage import S3Store

logger = logging.getLogger(__name__)


class LeaseHeartbeat:
    def __init__(self, queue, metadata, receipt, file_id, owner):
        self.queue, self.metadata, self.receipt = queue, metadata, receipt
        self.file_id, self.owner = file_id, owner
        self.stop_event = threading.Event()
        self.lost = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True)

    def _run(self):
        while not self.stop_event.wait(45):
            try:
                if not self.metadata.renew_lease(self.file_id, self.owner):
                    self.lost.set()
                    return
                self.queue.extend(self.receipt)
            except Exception:
                logger.exception("Could not renew processing lease")
                self.lost.set()
                return

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *args):
        self.stop_event.set()
        self.thread.join(timeout=35)


def process_message(message, queue, metadata, storage, vectors, models):
    receipt = message["ReceiptHandle"]
    file_id = None
    owner = uuid4().hex
    claimed = False
    try:
        payload = json.loads(message["Body"])
        file_id = payload["file_id"]
        if not isinstance(file_id, str) or not re.fullmatch(r"[0-9a-f]{32}", file_id):
            raise ValueError("Invalid file ID")
        job = metadata.get_job(file_id)
        if job is None or payload.get("object_key") != job[0] or payload.get("mime_type") != job[1]:
            raise ValueError("Message does not match a stored job")
        object_key, mime_type, status = job
        if status == "INDEXED":
            queue.acknowledge(receipt)
            return
        claimed = metadata.claim_job(file_id, owner)
        if not claimed:
            # Another worker owns the lease; don't remove its message.
            return
        with LeaseHeartbeat(queue, metadata, receipt, file_id, owner) as heartbeat:
            with tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / "source"
                storage.download(object_key, path)
                counters = {"text": 0, "image": 0}
                for space, vector, location in process_file(path, mime_type, models):
                    if heartbeat.lost.is_set():
                        raise RuntimeError("Processing lease was lost")
                    vectors.upsert(file_id, object_key, space, counters[space], vector, location)
                    counters[space] += 1
                if sum(counters.values()) == 0:
                    raise ValueError("File produced no searchable content")
            if heartbeat.lost.is_set() or not metadata.finish_job(file_id, owner):
                raise RuntimeError("Processing lease was lost before completion")
        queue.acknowledge(receipt)
        logger.info("Indexed file %s", file_id)
    except Exception:
        logger.exception("Processing failed; the job will be retried")
        if claimed:
            try:
                metadata.fail_job(file_id, owner)
            except Exception:
                logger.exception("Could not update failure status")
            if isinstance(queue, LocalQueue):
                queue.defer(file_id)


def main():
    logging.basicConfig(level=logging.INFO)
    config = load_config()
    required = ("AWS_REGION", "S3_BUCKET", "TURSO_DATABASE_URL", "TURSO_AUTH_TOKEN", "QDRANT_URL")
    missing = [name for name in required if not config.get(name)]
    if missing:
        logger.error("Missing required configuration: %s", ", ".join(missing))
        return 1
    from .vectors import VectorStore
    metadata = MetadataStore(config["TURSO_DATABASE_URL"], config["TURSO_AUTH_TOKEN"])
    profile = config.get("AWS_PROFILE") or None
    sqs_configured = bool(config.get("SQS_QUEUE_URL"))
    queue = JobQueue(config["AWS_REGION"], config["SQS_QUEUE_URL"], profile_name=profile) if sqs_configured else LocalQueue(metadata)
    storage = S3Store(config["AWS_REGION"], config["S3_BUCKET"], profile_name=profile)
    vectors = VectorStore(config["QDRANT_URL"], config.get("QDRANT_API_KEY"))
    metadata.initialize()
    vectors.initialize()
    models = LocalModels()
    logger.info("Worker started using %s", "SQS" if sqs_configured else "local outbox polling")
    while True:
        try:
            if sqs_configured:
                publish_pending(metadata, queue)
            for message in queue.receive():
                process_message(message, queue, metadata, storage, vectors, models)
        except Exception:
            logger.exception("Queue polling failed; retrying")
            time.sleep(5)


if __name__ == "__main__":
    sys.exit(main())
