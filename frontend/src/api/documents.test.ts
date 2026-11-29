import { describe, expect, it, vi } from 'vitest';
import {
  createDocumentApi,
  MAX_DOCUMENT_BYTES,
  normalizeDocumentMediaType,
  validateDocumentDisplayName,
} from './documents';
import { ApiTransportError, ERROR_MESSAGES, type ApiTransport } from './transport';

const DOC_ID = '11111111-1111-4111-8a11-11111111111f';
const DIGEST = 'a'.repeat(64);
const TIMESTAMP = '2026-11-26T16:00:00.000Z';

function makeMetadata(overrides: Record<string, unknown> = {}) {
  return {
    id: DOC_ID,
    display_name: 'linear-algebra-notes.md',
    media_type: 'text/markdown',
    byte_size: 4,
    sha256_digest: DIGEST,
    created_at: TIMESTAMP,
    updated_at: TIMESTAMP,
    ...overrides,
  };
}

function makeApi(raw?: unknown) {
  const request = vi.fn<ApiTransport['request']>().mockResolvedValue(raw);
  return { request, api: createDocumentApi({ request }) };
}

describe('documents adapter', () => {
  it('validates display names and media types matching backend rules', () => {
    expect(validateDocumentDisplayName('notes.md')).toBe('notes.md');
    expect(validateDocumentDisplayName('Lecture 01 (final).pdf')).toBe('Lecture 01 (final).pdf');

    for (const badName of [
      '',
      ' leading.txt',
      'trailing.txt ',
      '.hidden.txt',
      'dot.',
      'dir/notes.txt',
      'dir\\notes.txt',
      'bad:name.txt',
      'CON.txt',
      'com1.pdf',
      'a'.repeat(256),
      'x\u0000y.txt',
    ]) {
      expect(() => validateDocumentDisplayName(badName)).toThrow(ApiTransportError);
    }

    expect(normalizeDocumentMediaType('application/pdf')).toBe('application/pdf');
    expect(normalizeDocumentMediaType('text/plain; charset=utf-8')).toBe('text/plain');
    expect(normalizeDocumentMediaType('text/markdown; charset="utf-8"')).toBe('text/markdown');
    for (const badType of ['', 'application/json', 'image/png', 'text/html']) {
      expect(() => normalizeDocumentMediaType(badType)).toThrow(ApiTransportError);
    }
  });

  it('uploads raw bytes with encoded display_name, contentType, auth required, and signal', async () => {
    const metadata = makeMetadata();
    const { request, api } = makeApi(metadata);
    const controller = new AbortController();
    const bytes = new Uint8Array([35, 32, 72, 105]);

    const result = await api.uploadDocument(
      {
        displayName: 'linear-algebra-notes.md',
        mediaType: 'text/markdown',
        bytes,
      },
      controller.signal,
    );
    bytes[0] = 0;

    expect(result).toEqual(metadata);
    expect(request).toHaveBeenCalledTimes(1);
    const [path, opts] = request.mock.calls[0];
    expect(path).toBe('/api/v1/documents?display_name=linear-algebra-notes.md');
    expect(opts?.method).toBe('POST');
    expect(opts?.auth).toBe('required');
    expect(opts?.contentType).toBe('text/markdown');
    expect(opts?.signal).toBe(controller.signal);
    expect(Array.from(opts?.body as Uint8Array)).toEqual([35, 32, 72, 105]);
  });

  it('encodes spaces in display_name safely without introducing whitespace into path', async () => {
    const metadata = makeMetadata({
      display_name: 'Study Notes.txt',
      media_type: 'text/plain',
      byte_size: 1,
    });
    const { request, api } = makeApi(metadata);

    const result = await api.uploadDocument({
      displayName: 'Study Notes.txt',
      mediaType: 'text/plain',
      bytes: new Uint8Array([65]),
    });

    expect(result).toEqual(metadata);
    expect(request.mock.calls[0][0]).toBe('/api/v1/documents?display_name=Study%20Notes.txt');
  });

  it('rejects empty, oversized, or invalid upload inputs with configuration error before transport', async () => {
    const { request, api } = makeApi();

    await expect(
      api.uploadDocument({
        displayName: 'empty.txt',
        mediaType: 'text/plain',
        bytes: new Uint8Array(0),
      }),
    ).rejects.toMatchObject({ code: 'configuration', message: ERROR_MESSAGES.configuration });

    await expect(
      api.uploadDocument({
        displayName: 'huge.pdf',
        mediaType: 'application/pdf',
        bytes: new Uint8Array(MAX_DOCUMENT_BYTES + 1),
      }),
    ).rejects.toMatchObject({ code: 'configuration', message: ERROR_MESSAGES.configuration });

    await expect(
      api.uploadDocument({
        displayName: 'CON.txt',
        mediaType: 'text/plain',
        bytes: new Uint8Array([1]),
      }),
    ).rejects.toMatchObject({ code: 'configuration', message: ERROR_MESSAGES.configuration });

    expect(request).not.toHaveBeenCalled();
  });

  it('rejects malformed upload responses with protocol error', async () => {
    const { api } = makeApi({ id: 'not-a-uuid' });
    await expect(
      api.uploadDocument({
        displayName: 'notes.txt',
        mediaType: 'text/plain',
        bytes: new Uint8Array([1]),
      }),
    ).rejects.toMatchObject({ code: 'protocol', message: ERROR_MESSAGES.protocol });
  });

  it('reads supported document content through the authenticated transport with cancellation', async () => {
    const raw = {
      content_type: 'text/markdown',
      bytes: new Uint8Array([35, 32, 72, 105]),
    };
    const { request, api } = makeApi(raw);
    const controller = new AbortController();

    const content = await api.readDocumentContent(DOC_ID, controller.signal);

    expect(Array.from(content.bytes)).toEqual([35, 32, 72, 105]);
    expect(content.contentType).toBe('text/markdown');
    expect(request).toHaveBeenCalledWith(
      `/api/v1/documents/${DOC_ID}/content`,
      { method: 'GET', auth: 'required', signal: controller.signal },
    );
  });

});
