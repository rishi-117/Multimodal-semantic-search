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
from starlette.concurrency import run_in_threadpool

from .storage import S3Store

logger = logging.getLogger(__name__)
MAX_FILE_SIZE = 50 * 1024 * 1024


@asynccontextmanager
async def lifespan(app: FastAPI):
    bucket = os.getenv("S3_BUCKET", "")
    region = os.getenv("AWS_REGION", "")
    if bool(bucket) != bool(region):
        raise RuntimeError("Set both S3_BUCKET and AWS_REGION, or leave both unset.")
    app.state.store = S3Store(region, bucket) if bucket else None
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
    async def upload(request: Request, filename: str = "", store=Depends(get_store)):
        if store is None:
            raise HTTPException(503, "Storage is not configured on the server.")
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
            key = f"uploads/{uuid4().hex}-{safe_name(filename)}"
            content_type = request.headers.get("content-type") or "application/octet-stream"
            try:
                # boto3 is synchronous; keep the event loop free during the upload.
                await run_in_threadpool(store.put, key, file, content_type)
            except Exception:
                logger.exception("Failed to upload to S3")
                raise HTTPException(502, "Could not upload to storage. Check the server configuration.") from None
        return {"key": key}

    return app


def safe_name(name: str) -> str:
    name = PurePosixPath(name.replace("\\", "/")).name
    cleaned = "".join(char if char.isalnum() or char in ".-_" else "_" for char in name).strip(".")
    return cleaned or "file"


app = create_app()
