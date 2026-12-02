"""FastAPI service for file uploads and S3 object listing."""
from contextlib import asynccontextmanager
import logging
import os
from pathlib import PurePosixPath
from tempfile import TemporaryFile
from uuid import uuid4

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from dotenv import dotenv_values
from starlette.concurrency import run_in_threadpool

from .database import MetadataStore
from .storage import S3Store

logger = logging.getLogger(__name__)
MAX_FILE_SIZE = 50 * 1024 * 1024


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Process environment takes priority over the optional local .env file.
    config = {**dotenv_values(os.path.join(os.path.dirname(__file__), "..", ".env")), **os.environ}
    bucket = config.get("S3_BUCKET") or ""
    region = config.get("AWS_REGION") or ""
    if bool(bucket) != bool(region):
        raise RuntimeError("Set both S3_BUCKET and AWS_REGION, or leave both unset.")
    app.state.store = S3Store(region, bucket) if bucket else None
    url = config.get("TURSO_DATABASE_URL") or ""
    token = config.get("TURSO_AUTH_TOKEN") or ""
    if bool(url) != bool(token):
        raise RuntimeError("Set both TURSO_DATABASE_URL and TURSO_AUTH_TOKEN, or leave both unset.")
    app.state.metadata = MetadataStore(url, token) if url else None
    if app.state.metadata:
        await run_in_threadpool(app.state.metadata.initialize)
    yield


def create_app() -> FastAPI:
    app = FastAPI(title="OmniSeek API", lifespan=lifespan)
    origins = [origin.strip() for origin in os.getenv("CORS_ALLOWED_ORIGINS", "").split(",") if origin.strip()]
    app.add_middleware(
        CORSMiddleware,
        allow_origins=origins,
        allow_methods=["GET", "POST"],
        allow_headers=["Content-Type", "Authorization"],
    )

    @app.exception_handler(HTTPException)
    async def http_exception_handler(_request: Request, exc: HTTPException):
        return JSONResponse(status_code=exc.status_code, content={"error": exc.detail}, headers=exc.headers)

    def get_store(request: Request):
        return request.app.state.store

    def get_metadata(request: Request):
        return request.app.state.metadata

    @app.get("/api/health")
    def health(store=Depends(get_store)):
        return {"status": "ok", "storageConfigured": store is not None}

    @app.get("/api/files")
    def list_files(store=Depends(get_store)):
        if store is None:
            raise HTTPException(503, "Storage is not configured on the server.")
        try:
            return {"files": store.list_files()}
        except Exception:
            logger.exception("Failed to list S3 objects")
            raise HTTPException(502, "Could not load files from storage. Check the server configuration and permissions.") from None

    @app.post("/api/uploads", status_code=201)
    async def upload(request: Request, filename: str = "", store=Depends(get_store), metadata=Depends(get_metadata)):
        if store is None:
            raise HTTPException(503, "Storage is not configured on the server.")
        if metadata is None:
            raise HTTPException(503, "Metadata database is not configured on the server.")
        if not filename or len(filename.encode("utf-8")) > 255:
            raise HTTPException(400, "A valid file name is required.")
        content_length = request.headers.get("content-length")
        if content_length:
            try:
                if int(content_length) > MAX_FILE_SIZE:
                    raise HTTPException(413, "File exceeds the 50 MB limit.")
            except ValueError:
                raise HTTPException(400, "Invalid content length.") from None
        # Enforce the limit while streaming, even if Content-Length is absent.
        size = 0
        with TemporaryFile() as file:
            async for chunk in request.stream():
                size += len(chunk)
                if size > MAX_FILE_SIZE:
                    raise HTTPException(413, "File exceeds the 50 MB limit.")
                await run_in_threadpool(file.write, chunk)
            file.seek(0)
            file_id = uuid4().hex
            key = f"uploads/{file_id}-{safe_name(filename)}"
            content_type = request.headers.get("content-type") or "application/octet-stream"
            try:
                await run_in_threadpool(metadata.create_file, file_id, key, filename, content_type, size)
            except Exception:
                logger.error("Failed to create file metadata")
                raise HTTPException(502, "Could not save file metadata.") from None
            try:
                # boto3 is synchronous; keep the event loop free during the upload.
                await run_in_threadpool(store.put, key, file, content_type)
            except Exception:
                logger.exception("Failed to upload to S3")
                try:
                    await run_in_threadpool(metadata.set_status, file_id, "upload_failed")
                except Exception:
                    logger.error("Failed to update file metadata after upload failure")
                raise HTTPException(502, "Could not upload to storage. Check the server configuration.") from None
            try:
                await run_in_threadpool(metadata.set_status, file_id, "uploaded")
            except Exception:
                logger.error("Failed to update file metadata after upload")
                raise HTTPException(502, "File reached storage, but metadata could not be updated.") from None
        return {"key": key, "file_id": file_id}

    return app


def safe_name(name: str) -> str:
    name = PurePosixPath(name.replace("\\", "/")).name
    cleaned = "".join(char if char.isalnum() or char in ".-_" else "_" for char in name).strip(".")
    return cleaned or "file"


app = create_app()
