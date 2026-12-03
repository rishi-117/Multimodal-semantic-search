from pathlib import Path
import subprocess

from docx import Document
import pymupdf
from PIL import Image

from app.processing import detect_format, extract_passages, process_file


class FakeModels:
    def chunks(self, passage):
        yield passage.text.strip()

    def text_vectors(self, chunks):
        return [[0.1] * 384 for _ in chunks]

    def image_vector(self, path):
        assert Path(path).exists()
        return [0.2] * 512

    def transcribe(self, path):
        return [{'text': 'spoken words', 'start': 0.2, 'end': 0.8}]


def test_text_pdf_docx_extract_and_page_locations(tmp_path):
    text = tmp_path / 'text'
    text.write_text('Hello from a plain document', encoding='utf-8')
    assert list(process_file(text, 'text/plain; charset=utf-8', FakeModels()))[0][2]['text'] == 'Hello from a plain document'

    pdf = tmp_path / 'pdf'
    with pymupdf.open() as doc:
        doc.new_page().insert_text((72, 72), 'First page')
        doc.new_page().insert_text((72, 72), 'Second page')
        doc.save(pdf)
    records = list(process_file(pdf, 'application/pdf', FakeModels()))
    assert [record[2]['page'] for record in records] == [1, 2]
    assert 'Second page' in records[1][2]['text']

    docx = tmp_path / 'docx'
    doc = Document()
    doc.add_paragraph('A DOCX paragraph')
    doc.add_table(rows=1, cols=1).cell(0, 0).text = 'Table data'
    doc.save(docx)
    assert detect_format(docx, 'application/octet-stream') == 'docx'
    extracted = extract_passages(docx, 'docx')[0].text
    assert 'A DOCX paragraph' in extracted and 'Table data' in extracted


def test_image_embeds_visual_and_ocr_text(tmp_path, monkeypatch):
    import pytesseract
    image = tmp_path / 'image'
    Image.new('RGB', (32, 32), 'white').save(image, format='PNG')
    monkeypatch.setattr(pytesseract, 'image_to_string', lambda image: 'Visible words')
    records = list(process_file(image, 'image/png', FakeModels()))
    assert [record[0] for record in records] == ['image', 'text']
    assert records[1][2]['source'] == 'ocr'
    assert records[1][2]['text'] == 'Visible words'


def test_video_frame_and_transcript_keep_timestamps(tmp_path):
    video = tmp_path / 'video.mp4'
    subprocess.run([
        'ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'color=blue:s=32x32:d=1:r=1',
        '-f', 'lavfi', '-i', 'sine=frequency=440:duration=1', '-shortest', '-y', str(video)
    ], check=True, capture_output=True)
    records = list(process_file(video, 'video/mp4', FakeModels()))
    assert records[0][0] == 'image' and records[0][2]['timestamp_seconds'] == 0
    assert records[1][2]['source'] == 'transcript'
    assert records[1][2]['start_seconds'] == 0.2
