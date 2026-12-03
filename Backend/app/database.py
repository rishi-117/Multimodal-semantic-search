"""File metadata stored in a remote Turso libSQL database."""
from contextlib import closing
import time

import libsql


class MetadataStore:
    def __init__(self, url: str, token: str):
        self.url = url
        self.token = token

    def _connect(self):
        # Create and close a connection in the same thread as each operation.
        return libsql.connect(database=self.url, auth_token=self.token)

    def initialize(self):
        with closing(self._connect()) as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS files (
                    id TEXT PRIMARY KEY,
                    s3_key TEXT NOT NULL UNIQUE,
                    filename TEXT NOT NULL,
                    content_type TEXT NOT NULL,
                    size_bytes INTEGER NOT NULL,
                    status TEXT NOT NULL,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS processing_jobs (
                    file_id TEXT PRIMARY KEY,
                    object_key TEXT NOT NULL,
                    mime_type TEXT NOT NULL,
                    published INTEGER NOT NULL DEFAULT 0,
                    lease_owner TEXT,
                    lease_until INTEGER
                )
            """)
            db.commit()

    def create_file(self, file_id, s3_key, filename, content_type, size_bytes):
        with closing(self._connect()) as db:
            db.execute(
                "INSERT INTO files (id, s3_key, filename, content_type, size_bytes, status) VALUES (?, ?, ?, ?, ?, ?)",
                (file_id, s3_key, filename, content_type, size_bytes, "uploading"),
            )
            db.commit()

    def set_status(self, file_id, status):
        with closing(self._connect()) as db:
            db.execute("UPDATE files SET status = ? WHERE id = ?", (status, file_id))
            db.commit()

    def file_details(self):
        with closing(self._connect()) as db:
            rows = db.execute("SELECT s3_key, id, filename, status FROM files").fetchall()
            return {key: {"file_id": file_id, "filename": filename, "status": status}
                    for key, file_id, filename, status in rows}

    def get_file(self, file_id):
        with closing(self._connect()) as db:
            return db.execute(
                "SELECT s3_key, content_type, status FROM files WHERE id = ?", (file_id,)
            ).fetchone()

    def queue_file(self, file_id, object_key, mime_type):
        """Save the outbox entry and upload status in the same transaction."""
        with closing(self._connect()) as db:
            db.execute("BEGIN")
            db.execute("UPDATE files SET status = ? WHERE id = ?", ("queued", file_id))
            db.execute(
                "INSERT INTO processing_jobs (file_id, object_key, mime_type) VALUES (?, ?, ?)",
                (file_id, object_key, mime_type),
            )
            db.commit()

    def pending_jobs(self, limit=20):
        with closing(self._connect()) as db:
            return db.execute(
                "SELECT file_id, object_key, mime_type FROM processing_jobs WHERE published = 0 LIMIT ?",
                (limit,),
            ).fetchall()

    def mark_published(self, file_id):
        with closing(self._connect()) as db:
            db.execute("UPDATE processing_jobs SET published = 1 WHERE file_id = ?", (file_id,))
            db.commit()

    def get_job(self, file_id):
        with closing(self._connect()) as db:
            return db.execute(
                "SELECT j.object_key, j.mime_type, f.status FROM processing_jobs j JOIN files f ON f.id = j.file_id WHERE j.file_id = ?",
                (file_id,),
            ).fetchone()

    def indexed_files(self, file_ids):
        if not file_ids:
            return {}
        placeholders = ",".join("?" for _ in file_ids)
        with closing(self._connect()) as db:
            rows = db.execute(
                f"SELECT id, filename FROM files WHERE status = 'INDEXED' AND id IN ({placeholders})",
                tuple(file_ids),
            ).fetchall()
            return dict(rows)

    def claim_job(self, file_id, owner, lease_seconds=180):
        now = int(time.time())
        with closing(self._connect()) as db:
            db.execute("BEGIN")
            claimed = db.execute(
                "UPDATE processing_jobs SET lease_owner = ?, lease_until = ? "
                "WHERE file_id = ? AND (lease_until IS NULL OR lease_until < ?) "
                "AND EXISTS (SELECT 1 FROM files WHERE id = ? AND status != 'INDEXED') RETURNING file_id",
                (owner, now + lease_seconds, file_id, now, file_id),
            ).fetchone()
            if claimed:
                db.execute("UPDATE files SET status = 'processing' WHERE id = ?", (file_id,))
            db.commit()
            return bool(claimed)

    def renew_lease(self, file_id, owner, lease_seconds=180):
        now = int(time.time())
        with closing(self._connect()) as db:
            row = db.execute(
                "UPDATE processing_jobs SET lease_until = ? WHERE file_id = ? AND lease_owner = ? AND lease_until >= ? RETURNING file_id",
                (now + lease_seconds, file_id, owner, now),
            ).fetchone()
            db.commit()
            return bool(row)

    def finish_job(self, file_id, owner):
        now = int(time.time())
        with closing(self._connect()) as db:
            db.execute("BEGIN")
            row = db.execute(
                "UPDATE files SET status = 'INDEXED' WHERE id = ? AND EXISTS "
                "(SELECT 1 FROM processing_jobs WHERE file_id = ? AND lease_owner = ? AND lease_until >= ?) RETURNING id",
                (file_id, file_id, owner, now),
            ).fetchone()
            db.commit()
            return bool(row)

    def fail_job(self, file_id, owner):
        with closing(self._connect()) as db:
            db.execute("BEGIN")
            row = db.execute(
                "UPDATE processing_jobs SET lease_owner = NULL, lease_until = NULL "
                "WHERE file_id = ? AND lease_owner = ? RETURNING file_id", (file_id, owner),
            ).fetchone()
            if row:
                db.execute("UPDATE files SET status = 'processing_failed' WHERE id = ? AND status != 'INDEXED'", (file_id,))
            db.commit()
