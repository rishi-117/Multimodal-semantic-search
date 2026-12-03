# OmniSeek

OmniSeek is a multimodal search project that lets you upload files, index their contents, and ask questions about them. It combines a React interface with a FastAPI API, S3 for files, Turso for metadata, a background worker, and Qdrant for vector search. Groq generates written answers from retrieved text.

![OmniSeek upload interface](docs/omniseek-upload.jpg)

## How it works

```text
React  ->  FastAPI  ->  S3 (files) + Turso (metadata and jobs)
                                  |
                         SQS or local job polling
                                  |
                       Python processing worker
                                  |
                   local embeddings  ->  Qdrant
                                  |
            question  ->  vector search  ->  Groq answer + sources
```

1. FastAPI saves a file in S3 and its metadata and processing job in Turso.
2. A separate worker reads the job, extracts content, creates embeddings locally, and stores them in Qdrant.
3. The interface marks the file **Ready to search** when indexing succeeds.
4. A chat question searches indexed content. Groq answers using retrieved text; image and video-frame matches are shown separately.

For local development the worker can poll Turso directly. Set `SQS_QUEUE_URL` to use Amazon SQS instead. Uploading works before a worker starts; files remain queued until processed.

## Supported content

| File | Processing | Search output |
| --- | --- | --- |
| TXT, DOCX, text-based PDF | Text extraction and MiniLM embeddings | Text passages and source references; PDF page numbers where available |
| Images | CLIP image embeddings and Tesseract OCR | Similar images with previews; OCR text can support answers |
| Videos | FFmpeg frame sampling, CLIP, and Whisper audio transcription | Matching video names and timestamps; transcript passages when available |

The maximum upload size is **50 MiB per file**. Scanned PDFs do not yet use OCR, standalone audio processing is not implemented, and video matches currently show timestamps rather than playable previews. Video sampling uses at most 120 frames. Search uses approximate relevance heuristics, so matches can be missed or unrelated.

## Requirements

- Python 3.13 and Node.js 20.19+ or 22.12+
- FFmpeg and ffprobe, plus Tesseract OCR
- A private S3 bucket and AWS credentials with appropriate access
- A Turso libSQL database and a Qdrant server or Cloud cluster
- A Groq API key for written chat answers
- Optional: an SQS standard queue and permissions for `SendMessage`, `ReceiveMessage`, `DeleteMessage`, and `ChangeMessageVisibility`

The first processing or search request downloads local model weights. They require disk space, memory, and internet access for the initial download. MiniLM, CLIP, and Whisper inference then runs locally. Groq is a separate hosted service: questions, recent chat history, and retrieved text excerpts are sent to it, and provider charges or limits may apply.

## Configure

Copy `Backend/.env.example` to `Backend/.env`, then replace the example values:

```sh
cp Backend/.env.example Backend/.env
```

| Setting | Purpose |
| --- | --- |
| `AWS_PROFILE` | Optional named AWS CLI profile; otherwise boto3 uses the default credential chain |
| `AWS_REGION`, `S3_BUCKET` | Region and name of the private upload bucket |
| `TURSO_DATABASE_URL`, `TURSO_AUTH_TOKEN` | Turso libSQL connection |
| `QDRANT_URL`, `QDRANT_API_KEY` | Qdrant server and optional authentication key |
| `GROQ_API_KEY`, `GROQ_MODEL` | Groq key and answer model; model defaults to `openai/gpt-oss-20b` |
| `SQS_QUEUE_URL` | Optional SQS queue URL; omit for local Turso polling |
| `CORS_ALLOWED_ORIGINS` | Optional comma-separated frontend origins when hosted separately |

`.env.example` is a **tracked template** with placeholders, so other developers know what to configure. `.env` is **ignored by Git** because it holds real credentials. Process environment variables take precedence over `.env`. Do not commit API keys, tokens, or private files.

## Run locally

In the first terminal, install dependencies and start the API:

```sh
cd Backend
python3.13 -m venv .venv
source .venv/bin/activate
pip install -r requirements-worker.txt
fastapi dev
```

In a second terminal, start the worker:

```sh
cd Backend
source .venv/bin/activate
python -m app.worker
```

In a third terminal, start the frontend:

```sh
cd Frontend
npm install
npm run dev
```

Open [http://localhost:5173](http://localhost:5173). FastAPI documentation is at [http://127.0.0.1:8000/docs](http://127.0.0.1:8000/docs). The frontend development server proxies `/api` to port 8000. Leave the worker running for new uploads to become searchable. Restart it after changing SQS settings.

## Demo corpus

[`datasets/omniseek-demo`](datasets/omniseek-demo/) contains 40 short text documents, 13 two-page PDFs, and four small image samples. Its [media catalog](datasets/omniseek-demo/media-manifest.json) documents the full 50 images and six short videos, including source links, authors, licenses, and hashes. The media files are downloaded separately to avoid bloating the repository; videos come from a third-party dataset whose maintainer notes that original uploader identities and releases were not independently audited.

To download the catalogued media and upload all 109 demo files to an already-running OmniSeek API:

```sh
Backend/.venv/bin/python scripts/import_demo.py --download
```

The importer uses the prefix `omniseek_demo__` and skips demo filenames already present. Run it only against a bucket and database where you want these samples. Wait for the worker to mark the uploaded files ready; indexing takes time and uses storage, compute, and service requests. See the [demo guide](datasets/omniseek-demo/README.md) for test questions, attribution, and regeneration instructions.

## API and project structure

- `POST /api/uploads?filename=...` uploads raw file bytes and returns a file ID.
- `GET /api/files` lists S3 objects and known processing statuses.
- `GET /api/files/{file_id}/preview` serves supported indexed images.
- `POST /api/chat` returns an answer, source references, and visual matches.
- `GET /api/health` reports API availability and whether S3 is configured.

```text
Backend/app/
  main.py        FastAPI endpoints and upload orchestration
  database.py    Turso metadata, job outbox, and worker leases
  storage.py     S3 operations
  queue.py       SQS and local outbox polling
  worker.py      Independent processing loop
  processing.py  Extraction and local embedding models
  vectors.py     Qdrant collections
  chat.py        Retrieval and Groq answers
Frontend/src/    React interface
datasets/        Reproducible demo documents and media catalog
```

## Checks

```sh
cd Backend
pip install -r requirements-dev.txt
python -m pytest -q
```

```sh
cd Frontend
npm install
npm run lint
npm run build
```

## Operational notes

S3 and Turso cannot commit atomically. If S3 succeeds but the database update fails, a file can remain in `uploading` without a queued job; check S3 and the metadata before retrying. SQS can deliver messages more than once, so the worker uses leases and deterministic vector IDs. Configure a dead-letter queue for repeatedly failing SQS jobs. Existing S3 objects without metadata are listed but are not automatically indexed.

The API currently has no authentication or rate limiting and is intended for local development. Add appropriate access controls before exposing it publicly. AWS and Qdrant storage and requests can incur charges.

For an independently hosted frontend, set `VITE_API_BASE_URL` at build time and configure the API's allowed origins. An existing S3 bucket and CloudFront distribution can serve the frontend using `scripts/deploy-frontend.sh`; deploy the API and worker separately. That script does not create infrastructure. Never put secrets in `VITE_` variables.
