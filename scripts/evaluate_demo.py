#!/usr/bin/env python3
"""Check labeled demo searches using local models and Qdrant, without calling Groq."""
import json
from pathlib import Path
import sys
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'Backend'))

from app.chat import ChatService  # noqa: E402
from app.config import load_config  # noqa: E402
from app.database import MetadataStore  # noqa: E402


class NoGroq:
    def __init__(self):
        self.chat = SimpleNamespace(completions=self)

    def create(self, **kwargs):
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content='Evaluation only'))])

    def close(self):
        pass


def contains_any(names, patterns):
    return any(pattern.lower() in name.lower() for pattern in patterns for name in names)


def main():
    config = load_config()
    required = ('TURSO_DATABASE_URL', 'TURSO_AUTH_TOKEN', 'QDRANT_URL')
    missing = [name for name in required if not config.get(name)]
    if missing:
        print('Missing configuration:', ', '.join(missing), file=sys.stderr)
        return 1
    metadata = MetadataStore(config['TURSO_DATABASE_URL'], config['TURSO_AUTH_TOKEN'])
    service = ChatService(config, metadata, groq=NoGroq())
    cases = json.loads((ROOT / 'datasets/omniseek-demo/evaluation.json').read_text())
    passed = 0
    try:
        for case in cases:
            result = service.ask(case['query'], [])
            sources = [x['filename'] for x in result['sources']]
            visuals = [x['filename'] for x in result['visual_matches']]
            ok = (not case.get('source_any') or contains_any(sources, case['source_any']))
            ok = ok and (not case.get('visual_any') or contains_any(visuals, case['visual_any']))
            ok = ok and not contains_any(visuals, case.get('visual_none', []))
            passed += bool(ok)
            print(f"{'PASS' if ok else 'FAIL'} {case['description']}: {case['query']}", flush=True)
            if not ok:
                print('  Text:', sources, 'Visual:', visuals, flush=True)
    finally:
        service.close()
    print(f'{passed}/{len(cases)} labeled checks passed. This small set is a smoke test, not a quality guarantee.')
    return 0 if passed == len(cases) else 1


if __name__ == '__main__':
    sys.exit(main())
