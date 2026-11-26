import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import App from './App';

const origin = 'https://learning.example.test';
const session = {
  access_token: 'fake-access-token-012345678901234567890123456789012345',
  expires_at: '2099-01-01T00:00:00Z',
  token_type: 'bearer',
  user: { user_id: '11111111-2222-3333-4444-555555555555', username: 'learner' },
};
const documentMetadata = {
  id: '22222222-3333-4444-5555-666666666666',
  display_name: 'notes.md',
  media_type: 'text/markdown',
  byte_size: 4,
  sha256_digest: '38c64a17e33e98b7abb8edace0888dffe5918eea28fe4812281fa1ecc0664af4',
  created_at: '2026-11-26T16:00:00.000Z',
  updated_at: '2026-11-26T16:00:00.000Z',
};

async function signIn() {
  fireEvent.click(screen.getByText('Backend settings', { selector: 'summary' }));
  fireEvent.change(screen.getByLabelText('Backend origin'), { target: { value: origin } });
  await act(async () => fireEvent.click(screen.getByRole('button', { name: 'Check connection' })));
  await act(async () => fireEvent.click(screen.getByRole('button', { name: 'Use this backend' })));
  fireEvent.change(screen.getByLabelText('Username'), { target: { value: 'learner' } });
  fireEvent.change(screen.getByLabelText('Password'), { target: { value: 'password' } });
  await act(async () => fireEvent.click(screen.getByRole('button', { name: 'Sign in' })));
}

afterEach(() => vi.unstubAllGlobals());

describe('App startup target and upload flow', () => {
  it('keeps startup controls truthful while signed out', () => {
    render(<App />);
    expect(screen.getByLabelText('Lesson Plan Request')).toHaveAttribute('readonly');
    expect(screen.getByLabelText('Upload Supporting Documents')).toBeDisabled();
    expect(screen.getByRole('status', { name: 'Document upload status' })).toHaveTextContent(
      'Sign in to upload',
    );
  });

  it('submits a target and uploads a document only after authentication', async () => {
    const fetcher = vi.fn<typeof fetch>(async (url) => {
      if (url === `${origin}/health`) return Response.json({ status: 'ok' });
      if (url === `${origin}/api/v1/auth/login`) return Response.json(session);
      if (url === `${origin}/api/v1/planning-jobs`) {
        return Response.json({ status: 'queued' }, { status: 201 });
      }
      if (typeof url === 'string' && url.startsWith(`${origin}/api/v1/documents?display_name=`)) {
        return Response.json(documentMetadata, { status: 201 });
      }
      throw new Error(`Unexpected request: ${url}`);
    });
    vi.stubGlobal('fetch', fetcher);
    render(<App />);
    await signIn();

    const target = screen.getByLabelText('Lesson Plan Request');
    fireEvent.change(target, { target: { value: 'Linear algebra' } });
    await act(async () => fireEvent.click(screen.getByRole('button', { name: 'Submit learning request' })));
    expect(fetcher).toHaveBeenCalledWith(
      `${origin}/api/v1/planning-jobs`,
      expect.objectContaining({ method: 'POST' }),
    );
    expect(screen.getByRole('status', { name: 'Learning request status' })).toHaveTextContent(
      'Planning job queued',
    );
    expect(screen.queryByText('Lesson plan selected')).not.toBeInTheDocument();

    const file = new File(['# Hi'], 'notes.md', { type: 'text/markdown' });
    Object.defineProperty(file, 'arrayBuffer', {
      configurable: true,
      value: async () => new TextEncoder().encode('# Hi').buffer,
    });
    const uploadInput = screen.getByLabelText('Upload Supporting Documents');
    Object.defineProperty(uploadInput, 'files', { configurable: true, value: [file] });
    await act(async () => fireEvent.change(uploadInput));
    await waitFor(() => {
      expect(fetcher).toHaveBeenCalledWith(
        `${origin}/api/v1/documents?display_name=notes.md`,
        expect.objectContaining({ method: 'POST' }),
      );
    });
    expect(screen.getByRole('status', { name: 'Document upload status' })).toHaveTextContent(
      'Uploaded notes.md',
    );
  });
});
