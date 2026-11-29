import { describe, expect, it, vi } from 'vitest';
import { createArtifactApi, mapArtifactMetadataToReference } from './artifacts';
import type { ApiTransport } from './transport';

const ROW_ID = 'a1111111-2222-3333-4444-555555555555';
const ARTIFACT_ID = 'b1111111-2222-3333-4444-555555555555';
const PLAN_ID = 'c1111111-2222-3333-4444-555555555555';

const item = (overrides: Record<string, unknown> = {}) => ({
  artifact_id: ARTIFACT_ID,
  byte_size: 12,
  concept_id: null,
  created_at: '2026-11-29T00:00:00Z',
  id: ROW_ID,
  kind: 'document',
  lesson_plan_id: PLAN_ID,
  media_type: 'text/markdown',
  session_id: null,
  source_type: 'uploaded',
  updated_at: '2026-11-29T00:00:00Z',
  version: 1,
  ...overrides,
});

describe('artifact metadata adapter', () => {
  it('uses authenticated list requests and strictly maps the safe page', async () => {
    const request = vi.fn<ApiTransport['request']>().mockResolvedValue({
      items: [item()],
      next_cursor: null,
    });
    const api = createArtifactApi({ request });
    const controller = new AbortController();

    const page = await api.listArtifacts(
      { limit: 24, lessonPlanId: PLAN_ID },
      controller.signal,
    );

    expect(page.items).toHaveLength(1);
    expect(request).toHaveBeenCalledWith(
      `/api/v1/artifacts?limit=24&lesson_plan_id=${PLAN_ID}`,
      { method: 'GET', auth: 'required', signal: controller.signal },
    );
  });

  it('maps only safe kinds and never carries IDs or private metadata', () => {
    const generation = Symbol('generation');
    const document = mapArtifactMetadataToReference(item(), generation, 0);
    expect(document).toEqual({
      id: 'safe-reference-1',
      kind: 'document',
      title: 'Document reference',
      generation,
      documentMediaType: 'text/markdown',
    });

    expect(mapArtifactMetadataToReference(
      item({ kind: 'plot', media_type: 'application/json' }),
      generation,
      1,
    )).toEqual({
      id: 'safe-reference-2',
      kind: 'plot',
      title: 'Plot reference',
      generation,
    });
    expect(mapArtifactMetadataToReference(
      item({ kind: 'unknown', media_type: 'application/octet-stream' }),
      generation,
      2,
    )).toBeNull();
  });

  it('marks supported unsupported kinds as typed unavailable references', () => {
    const generation = Symbol('generation');
    for (const kind of ['diagram', 'widget', 'video']) {
      expect(mapArtifactMetadataToReference(item({ kind }), generation, 0)).toMatchObject({
        kind,
        generation,
      });
    }
  });
});
