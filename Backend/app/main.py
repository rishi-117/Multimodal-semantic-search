"""FastAPI service for file uploads and S3 object listing."""
from contextlib import asynccontextmanager
import logging
from pathlib import PurePosixPath
from tempfile import TemporaryFile
from typing import Literal
from uuid import uuid4

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from .config import load_config
from .database import MetadataStore
from .queue import JobQueue, publish_pending
from .storage import S3Store

logger = logging.getLogger(__name__)
MAX_FILE_SIZE = 50 * 1024 * 1024


class ChatMessage(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=2000)


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=2000)
    history: list[ChatMessage] = Field(default_factory=list, max_length=10)


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Process environment takes priority over the optional local .env file.
    config = load_config()
    bucket = config.get("S3_BUCKET") or ""
    region = config.get("AWS_REGION") or ""
    if bool(bucket) != bool(region):
        raise RuntimeError("Set both S3_BUCKET and AWS_REGION, or leave both unset.")
    profile = config.get("AWS_PROFILE") or None
    app.state.store = S3Store(region, bucket, profile_name=profile) if bucket else None
    url = config.get("TURSO_DATABASE_URL") or ""
    token = config.get("TURSO_AUTH_TOKEN") or ""
    if bool(url) != bool(token):
        raise RuntimeError("Set both TURSO_DATABASE_URL and TURSO_AUTH_TOKEN, or leave both unset.")
    app.state.metadata = MetadataStore(url, token) if url else None
    if app.state.metadata:
        await run_in_threadpool(app.state.metadata.initialize)
    queue_url = config.get("SQS_QUEUE_URL") or ""
    if queue_url and not region:
        raise RuntimeError("Set AWS_REGION when SQS_QUEUE_URL is configured.")
    app.state.queue = JobQueue(region, queue_url, profile_name=profile) if queue_url else None
    app.state.chat = None
    if config.get("QDRANT_URL") and config.get("GROQ_API_KEY") and app.state.metadata:
        from .chat import ChatService
        app.state.chat = ChatService(config, app.state.metadata)
    try:
        yield
    finally:
        if app.state.chat:
            app.state.chat.close()


def create_app() -> FastAPI:
    app = FastAPI(title="OmniSeek API", lifespan=lifespan)
    origins = [origin.strip() for origin in (load_config().get("CORS_ALLOWED_ORIGINS") or "").split(",") if origin.strip()]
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

    def get_queue(request: Request):
        return request.app.state.queue

    def get_chat(request: Request):
        return request.app.state.chat

    @app.get("/api/health")
    def health(store=Depends(get_store)):
        return {"status": "ok", "storageConfigured": store is not None}

    @app.get("/api/files")
    def list_files(store=Depends(get_store), metadata=Depends(get_metadata)):
        if store is None:
            raise HTTPException(503, "Storage is not configured on the server.")
        try:
            files = store.list_files()
        except Exception:
            logger.exception("Failed to list S3 objects")
            raise HTTPException(502, "Could not load files from storage. Check the server configuration and permissions.") from None
        if metadata is not None:
            try:
                details = metadata.file_details()
                files = [{**file, **details.get(file["key"], {})} for file in files]
            except Exception:
                logger.warning("Could not load file metadata for listing")
        return {"files": files}

    @app.post("/api/chat")
    def chat(payload: ChatRequest, service=Depends(get_chat)):
        if service is None:
            raise HTTPException(503, "Chat is not configured on the server.")
        if not payload.message.strip():
            raise HTTPException(400, "Enter a question to search your files.")
        try:
            return service.ask(payload.message.strip(), [item.model_dump() for item in payload.history])
        except Exception:
            # Provider errors can contain user content or credentials; don't expose them.
            logger.error("Chat retrieval or answer generation failed")
            raise HTTPException(502, "Could not search your files or generate an answer. Please try again.") from None

    @app.get("/api/files/{file_id}/preview")
    def preview_image(file_id: str, store=Depends(get_store), metadata=Depends(get_metadata)):
        if store is None or metadata is None:
            raise HTTPException(503, "File storage is not configured.")
        try:
            record = metadata.get_file(file_id)
            if record is None:
                raise HTTPException(404, "Image not found.")
            key, content_type, status = record
            content_type = content_type.split(";", 1)[0].strip().lower()
            if status != "INDEXED" or content_type not in {"image/jpeg", "image/png", "image/webp", "image/gif", "image/bmp"}:
                raise HTTPException(404, "Image not found.")
            body = store.open_object(key)
        except HTTPException:
            raise
        except Exception:
            logger.error("Could not load image preview")
            raise HTTPException(502, "Could not load image preview.") from None

        def chunks():
            try:
                while data := body.read(65536):
                    yield data
            finally:
                body.close()

        return StreamingResponse(chunks(), media_type=content_type, headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "private, no-store"})

    @app.post("/api/uploads", status_code=201)
    async def upload(request: Request, filename: str = "", store=Depends(get_store), metadata=Depends(get_metadata), queue=Depends(get_queue)):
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
                await run_in_threadpool(metadata.queue_file, file_id, key, content_type)
            except Exception:
                logger.error("Failed to update file metadata after upload")
                raise HTTPException(502, "File reached storage, but metadata could not be updated.") from None
            if queue is not None:
                try:
                    await run_in_threadpool(publish_pending, metadata, queue)
                except Exception:
                    # The durable outbox remains pending; the worker will retry publishing.
                    logger.warning("Could not publish a job; it remains queued for retry")
        return {"key": key, "file_id": file_id, "status": "queued"}

    return app


def safe_name(name: str) -> str:
    name = PurePosixPath(name.replace("\\", "/")).name
    cleaned = "".join(char if char.isalnum() or char in ".-_" else "_" for char in name).strip(".")
    return cleaned or "file"


app = create_app()
