# Saraswati Backend

## Document PDF Extraction Boundary

Initial PDF document extraction is a pure boundary complementing `text/plain` and `text/markdown` extraction:

- Accepts only canonical `application/pdf` declarations and valid PDF byte streams up to 1 MiB (1,048,576 bytes).
- Partitions text into deterministic chunks with exact 1-based page numbers, intra-page character offsets, and citation IDs formatted as `doc:<document-id>:page:<page>:<chunk-index>`.
- Supports standard text streams; image-only or scanned PDFs without extractable text streams are rejected as empty documents.
- Encrypted or password-protected PDFs, malformed/truncated byte streams, oversized inputs, and non-ASCII document identities are rejected with a sanitized constant error.
- Untrusted document contents (including prompt injections or instructions) are treated strictly as inert data; embedded actions, JavaScript, launch commands, and external references are never executed or resolved.
