"""Extract passages and locally generate text and image embeddings."""
from dataclasses import dataclass
import json
import math
from pathlib import Path
import subprocess
import tempfile
import zipfile


@dataclass
class Passage:
    text: str
    page: int | None = None
    start_seconds: float | None = None
    end_seconds: float | None = None
    source: str = "text"


class LocalModels:
    """Load each model only when its modality is first needed."""
    def __init__(self):
        self._text = None
        self._clip = None
        self._processor = None
        self._whisper = None

    @property
    def text_model(self):
        if self._text is None:
            from sentence_transformers import SentenceTransformer
            self._text = SentenceTransformer("sentence-transformers/all-MiniLM-L6-v2")
        return self._text

    def chunks(self, passage):
        tokenizer = self.text_model.tokenizer
        tokens = tokenizer.encode(passage.text, add_special_tokens=False)
        # MiniLM truncates long inputs; overlap preserves context across chunks.
        for start in range(0, len(tokens), 190):
            chunk = tokens[start:start + 220]
            if chunk:
                yield tokenizer.decode(chunk, skip_special_tokens=True).strip()
            if start + 220 >= len(tokens):
                break

    def text_vectors(self, texts):
        return self.text_model.encode(texts, normalize_embeddings=True).tolist()

    def _load_clip(self):
        from transformers import CLIPModel, CLIPProcessor
        if self._clip is None:
            self._processor = CLIPProcessor.from_pretrained("openai/clip-vit-base-patch32")
            self._clip = CLIPModel.from_pretrained("openai/clip-vit-base-patch32")
            self._clip.eval()

    def image_vector(self, path):
        import torch
        from PIL import Image
        self._load_clip()
        with Image.open(path) as image:
            inputs = self._processor(images=image.convert("RGB"), return_tensors="pt")
        with torch.no_grad():
            vector = self._clip.get_image_features(**inputs)
            # Some Transformers versions return a model output rather than a tensor.
            if hasattr(vector, "image_embeds"):
                vector = vector.image_embeds
            vector = vector / vector.norm(dim=-1, keepdim=True)
        return vector[0].tolist()

    def clip_text_vector(self, text):
        import torch
        self._load_clip()
        inputs = self._processor(text=[text], return_tensors="pt", padding=True, truncation=True)
        with torch.no_grad():
            vector = self._clip.get_text_features(**inputs)
            if hasattr(vector, "text_embeds"):
                vector = vector.text_embeds
            vector = vector / vector.norm(dim=-1, keepdim=True)
        return vector[0].tolist()

    def transcribe(self, path):
        import whisper
        if self._whisper is None:
            self._whisper = whisper.load_model("base")
        return self._whisper.transcribe(str(path), fp16=False)["segments"]


def detect_format(path, mime_type):
    """Check file signatures; don't trust a filename or MIME type alone."""
    with Path(path).open("rb") as source:
        header = source.read(16)
    if header.startswith(b"%PDF-"):
        return "pdf"
    if zipfile.is_zipfile(path):
        with zipfile.ZipFile(path) as archive:
            if "word/document.xml" in archive.namelist():
                return "docx"
        raise ValueError("Unsupported ZIP file")
    from PIL import Image, UnidentifiedImageError
    try:
        with Image.open(path) as image:
            image.verify()
        return "image"
    except (UnidentifiedImageError, OSError):
        pass
    mime_type = mime_type.split(";", 1)[0].strip().lower()
    if mime_type.startswith("video/"):
        return "video"  # ffprobe validates the content before processing.
    if mime_type in {"text/plain", "application/octet-stream"}:
        content = Path(path).read_bytes()
        if b"\x00" not in content:
            try:
                content.decode("utf-8-sig")
                return "text"
            except UnicodeDecodeError:
                pass
    if mime_type == "application/octet-stream":
        try:
            inspect_video(path)
            return "video"
        except (ValueError, subprocess.SubprocessError, OSError, json.JSONDecodeError):
            pass
    raise ValueError("Unsupported file format")


def extract_passages(path, kind):
    if kind == "text":
        return [Passage(Path(path).read_text(encoding="utf-8-sig"))]
    if kind == "pdf":
        import pymupdf
        with pymupdf.open(path) as document:
            return [Passage(page.get_text(), page=index + 1) for index, page in enumerate(document)]
    if kind == "docx":
        from docx import Document
        document = Document(path)
        # Paragraph and table text are both searchable; DOCX has no stable page numbers.
        texts = [paragraph.text for paragraph in document.paragraphs]
        texts.extend(" | ".join(cell.text for cell in row.cells) for table in document.tables for row in table.rows)
        return [Passage("\n".join(texts))]
    if kind == "image":
        import pytesseract
        from PIL import Image
        with Image.open(path) as image:
            return [Passage(pytesseract.image_to_string(image), source="ocr")]
    raise ValueError("Unsupported text extraction format")


def inspect_video(path):
    result = subprocess.run(
        ["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(path)],
        check=True, capture_output=True, text=True, timeout=60,
    )
    info = json.loads(result.stdout)
    streams = info.get("streams", [])
    if not any(stream.get("codec_type") == "video" for stream in streams):
        raise ValueError("File does not contain a video stream")
    duration = float(info.get("format", {}).get("duration", 0))
    if not math.isfinite(duration) or duration <= 0:
        raise ValueError("Video duration is unavailable")
    return duration, any(stream.get("codec_type") == "audio" for stream in streams)


def process_file(path, mime_type, models):
    """Yield (space, vector, location) records for a single uploaded file."""
    kind = detect_format(path, mime_type)
    passages = []
    if kind == "video":
        duration, has_audio = inspect_video(path)
        # At most 120 frames, at least five seconds apart.
        interval = max(5.0, duration / 120)
        with tempfile.TemporaryDirectory() as directory:
            for index in range(min(120, math.ceil(duration / interval))):
                timestamp = round(index * interval, 3)
                frame = Path(directory) / f"{index}.jpg"
                subprocess.run(
                    ["ffmpeg", "-v", "error", "-ss", str(timestamp), "-i", str(path),
                     "-frames:v", "1", "-y", str(frame)],
                    check=True, capture_output=True, timeout=120,
                )
                if frame.exists():
                    yield "image", models.image_vector(frame), {"source": "video_frame", "timestamp_seconds": timestamp}
        if has_audio:
            passages = [Passage(segment["text"], start_seconds=segment["start"], end_seconds=segment["end"], source="transcript") for segment in models.transcribe(path)]
    else:
        if kind == "image":
            yield "image", models.image_vector(path), {"source": "image"}
        passages = extract_passages(path, kind)

    for passage in passages:
        chunks = [chunk for chunk in models.chunks(passage) if chunk]
        if not chunks:
            continue
        vectors = models.text_vectors(chunks)
        for text, vector in zip(chunks, vectors, strict=True):
            yield "text", vector, {
                "source": passage.source, "text": text, "page": passage.page,
                "start_seconds": passage.start_seconds, "end_seconds": passage.end_seconds,
            }
