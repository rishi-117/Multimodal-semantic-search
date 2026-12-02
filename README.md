# OmniSeek

A file upload service for a multimodal semantic search platform, built with React, FastAPI, and Amazon S3. Upload documents, images, audio, and video, and see your stored files grouped by type.

![OmniSeek file upload interface](docs/omniseek-upload.jpg)

## Features

- Drag and drop or browse to upload multiple files, with per-file progress and error messages.
- Store files in S3 and view existing bucket objects grouped by type.
- FastAPI backend with interactive API documentation.
- A 50 MiB limit per file and server-side AWS credentials.

Semantic indexing and search are planned; the current application handles file upload and listing.

## Tech stack

- **Frontend:** React and Vite
- **Backend:** Python and FastAPI
- **Storage:** Amazon S3 via boto3

## Run locally

Requirements: Python 3.13, Node.js 20.19+ or 22.12+, and an AWS account with an S3 bucket and configured credentials.

In one terminal, configure and start the API:

```sh
cd Backend
python3.13 -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt

export AWS_PROFILE=your-profile # or use another AWS credential source
export AWS_REGION=your-bucket-region
export S3_BUCKET=your-private-bucket
python -m app
```

In a second terminal, start the frontend:

```sh
cd Frontend
npm install
npm run dev
```

Open [http://localhost:5173](http://localhost:5173). The frontend proxies API requests to port 8080; API documentation is available at [http://127.0.0.1:8080/docs](http://127.0.0.1:8080/docs). Leave both `AWS_REGION` and `S3_BUCKET` unset to preview the interface without storage. Environment variables are read from the process environment; `.env` files are not automatically loaded.

## Project structure

```text
Backend/
  app/
    __init__.py  # Marks app as a Python package.
    __main__.py  # Starts the server when you run python -m app.
    main.py      # FastAPI routes and upload handling.
    storage.py   # S3 file listing and uploads.
  tests/         # Backend API tests.
Frontend/        # React interface.
```

## Configuration

See [Backend/.env.example](Backend/.env.example) and [Frontend/.env.example](Frontend/.env.example). The backend uses the standard AWS credential chain and requires `s3:ListBucket` on the bucket and `s3:PutObject` for the `uploads/` prefix, plus any permissions required by the bucket's encryption configuration. It uses a temporary file before uploading to S3; upload progress shows the transfer to the API followed by saving to storage.

For a separately hosted frontend, set `VITE_API_BASE_URL` at frontend build time and configure the API's `CORS_ALLOWED_ORIGINS` with the exact frontend origin. Keep the bucket private and use HTTPS in production.

The upload API currently has no user authentication or rate limiting. It binds to localhost by default; add authentication and abuse controls before exposing it publicly. S3 storage and requests can incur AWS charges.

## Checks

```sh
# Backend, with the virtual environment active
cd Backend
python -m pytest

# Frontend, in a separate terminal
cd Frontend
npm run lint
npm run build
```

## Deployment

The frontend can be uploaded to an existing S3 bucket and served through CloudFront. Deploy the FastAPI service separately and configure its HTTPS origin when building the frontend:

```sh
export VITE_API_BASE_URL=https://api.example.com
export S3_FRONTEND_BUCKET=your-frontend-bucket
# Optional: invalidate CloudFront after upload.
export CLOUDFRONT_DISTRIBUTION_ID=your-distribution-id
./scripts/deploy-frontend.sh
```

The script needs the AWS CLI and appropriate permissions. It builds and uploads the site but does not create infrastructure or delete old objects. Never put secrets in `VITE_` variables, which are embedded in the browser bundle.
