#!/usr/bin/env python3
"""Download and upload the documented demo corpus to an already-running OmniSeek API."""
import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import hashlib
import json
import mimetypes
from pathlib import Path
import ssl
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen

import certifi

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / 'datasets' / 'omniseek-demo'
HEADERS = {'User-Agent': 'OmniSeekDemoCorpus/1.0 (educational search evaluation; see source attribution)'}
TLS = ssl.create_default_context(cafile=certifi.where())


def valid_hash(path, expected):
    return path.is_file() and hashlib.sha256(path.read_bytes()).hexdigest() == expected


def obtain_media(asset, cache, download):
    dest = cache / ('images' if asset['kind'] == 'image' else 'videos') / asset['filename']
    dest.parent.mkdir(parents=True, exist_ok=True)
    if valid_hash(dest, asset['sha256']):
        return dest
    included = DATA / 'sample-images' / asset['filename']
    if valid_hash(included, asset['sha256']):
        dest.write_bytes(included.read_bytes())
        return dest
    if not download:
        raise RuntimeError(f"Missing {asset['filename']}; rerun with --download")
    request = Request(asset['download_url'], headers=HEADERS)
    for attempt in range(4):
        try:
            with urlopen(request, timeout=120, context=TLS) as response:
                content = response.read(20 * 1024 * 1024 + 1)
            if len(content) > 20 * 1024 * 1024 or hashlib.sha256(content).hexdigest() != asset['sha256']:
                raise RuntimeError(f"Integrity check failed for {asset['filename']}")
            dest.write_bytes(content)
            return dest
        except (HTTPError, URLError, TimeoutError):
            if attempt == 3:
                raise
            time.sleep(2 ** attempt)


def api_files(api):
    with urlopen(f'{api}/api/files', timeout=60) as response:
        return json.load(response)['files']


def upload(api, path, name):
    content_type = mimetypes.guess_type(path.name)[0] or 'application/octet-stream'
    request = Request(f'{api}/api/uploads?filename={quote(name, safe="")}', data=path.read_bytes(),
                      headers={'Content-Type': content_type}, method='POST')
    with urlopen(request, timeout=180) as response:
        return json.load(response)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--api-url', default='http://127.0.0.1:8000', help='Running OmniSeek API')
    parser.add_argument('--media-dir', type=Path, default=Path.home() / '.cache' / 'omniseek-demo', help='Local media cache')
    parser.add_argument('--download', action='store_true', help='Download missing media from the catalog')
    parser.add_argument('--workers', type=int, default=1, choices=range(1, 5), help='Concurrent uploads (1-4; default 1)')
    args = parser.parse_args()
    api = args.api_url.rstrip('/')
    assets = json.loads((DATA / 'media-manifest.json').read_text(encoding='utf-8'))['assets']
    media = [obtain_media(asset, args.media_dir, args.download) for asset in assets]
    files = sorted((DATA / 'text').glob('*.txt')) + sorted((DATA / 'pdf').glob('*.pdf')) + media
    if len(files) != 109:
        raise RuntimeError(f'Expected 109 demo files, found {len(files)}')
    existing = {item.get('filename') for item in api_files(api)}
    pending = [(path, f'omniseek_demo__{path.name}') for path in files if f'omniseek_demo__{path.name}' not in existing]
    print(f'Demo corpus: {len(files)} files; {len(files) - len(pending)} already present; {len(pending)} to upload.', flush=True)
    failures = []
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futures = {pool.submit(upload, api, path, name): name for path, name in pending}
        for index, future in enumerate(as_completed(futures), 1):
            name = futures[future]
            try:
                future.result()
            except (HTTPError, URLError, TimeoutError, OSError, ValueError) as exc:
                error = f'HTTP {exc.code}' if isinstance(exc, HTTPError) else type(exc).__name__
                failures.append((name, error))
            if index % 10 == 0 or index == len(pending):
                print(f'Processed {index}/{len(pending)} uploads; {len(failures)} failed.', flush=True)
    if failures:
        for name, error in failures:
            print(f'Failed: {name} ({error})', file=sys.stderr)
        print('Check the API and file list before retrying; a failed response can still leave an uploaded object.', file=sys.stderr)
        return 1
    print('Uploads complete. Keep the background worker running until files show Ready to search.')
    return 0


if __name__ == '__main__':
    sys.exit(main())
