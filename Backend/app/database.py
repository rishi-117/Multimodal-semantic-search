"""File metadata stored in a remote Turso libSQL database."""
from contextlib import closing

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
