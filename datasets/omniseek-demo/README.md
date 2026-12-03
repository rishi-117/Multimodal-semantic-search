# OmniSeek demo corpus

This small, labeled corpus helps demonstrate and check multimodal search. It is
evaluation data, not training data. It contains 40 short original text files,
13 original two-page PDFs, 50 photographs or illustrations, and six short
wildlife videos. Topics include animals, transport, nature, solar energy, and
software systems.

The text and PDFs are included in this repository, along with four small example
images. The other media stay outside Git: the import script downloads them from
their original hosts and uploads them through the running application into the
configured S3 bucket. `media-manifest.json` records source URLs, licensing,
file sizes, and SHA-256 hashes. See [ATTRIBUTION.md](ATTRIBUTION.md) for creator
and license details. The video sample's distributor reports CC BY 4.0 for its
source dataset, but notes that the original uploader identities and releases
have not been independently audited; verify provenance before reuse beyond a
demo. External sources may become unavailable or rate-limit downloads.

With the API and worker running, from the repository root:

```bash
Backend/.venv/bin/python scripts/import_demo.py --download
```

The script skips matching demo filenames already visible in the application.
It reports failed uploads; check the file list and server logs before retrying,
because a failed response can still leave a file in storage. Uploading and
indexing are separate: wait for each file to show **Ready to search**. Video
processing and the first model downloads can take longer.

To run the small labeled retrieval smoke test after indexing:

```bash
Backend/.venv/bin/python scripts/evaluate_demo.py
```

It uses the configured Qdrant and Turso databases and local embedding models,
but does not call Groq. Results can vary with other indexed files and model
versions; the examples in `evaluation.json` do not establish overall accuracy.
For manual exploration, try “solar panel inverter”, “a bicycle”, and “a panda
eating bamboo”. Similarity scores are estimates, so a result is not proof that
every detail of a query is present.

The document fixtures can be regenerated with `generate_documents.py` and
ReportLab. Only use the demo corpus in a bucket and database you intend to
populate; it is uploaded alongside existing files.
