// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

/**
 * LexiconPage smoke + behaviour tests.
 *
 * Pins the page across the TanStack Query migration: it loads popular
 * packages on mount, imports a package via the mutation, and degrades to a
 * single "service unavailable" panel on a 503 from the registry. Mocks at the
 * apiClient layer so the real lexicon service + query hooks run unchanged.
 * The device-auth flow (useLexiconAuth) is intentionally left imperative and
 * is exercised only insofar as it hits the auth-status endpoint on mount.
 */

import { describe, it, expect, vi, beforeEach } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { Routes, Route } from 'react-router';
import { installApiClientMock } from '../../test/mocks/apiClient';
import { makeWrapper } from '../../test/renderWithProviders';
import LexiconPage from '../LexiconPage';
import { lexiconApi } from '../../services/api/lexicon';
import { apiClient } from '../../services/api/client';

vi.mock('../../services/api/client', () => installApiClientMock());

const mockedApiClient = apiClient as unknown as ReturnType<
  typeof installApiClientMock
>['apiClient'];

const POPULAR_PACKAGE = {
  id: 'pkg-1',
  name: 'graph-essentials',
  description: 'Starter templates for graph building',
  owner_username: 'acme',
  owner_name: 'Acme Corp',
  owner_id: 'owner-1',
  is_public: true,
  package_type: 'TEMPLATES',
  star_count: 12,
  version_count: 3,
  download_count: 4500,
  created_at: 1716000000000,
  updated_at: 1716500000000,
};

function mockPopular(packages = [POPULAR_PACKAGE]) {
  // Popular packages + search both hit GET /lexicon/search*. Auth status is a
  // separate GET. Route by URL prefix.
  mockedApiClient.get.mockImplementation((url: string) => {
    if (url.startsWith('/lexicon/search')) {
      return Promise.resolve({
        data: { packages, total: packages.length, page: 1, limit: 10 },
      });
    }
    if (url === '/lexicon/auth/status') {
      return Promise.resolve({
        data: { authenticated: false, username: null, lexicon_url: null, token_present: false },
      });
    }
    return Promise.resolve({ data: {} });
  });
}

function renderPage() {
  return render(
    <Routes>
      <Route path="/lexicon" element={<LexiconPage />} />
    </Routes>,
    { wrapper: makeWrapper({ initialEntries: ['/lexicon'] }) },
  );
}

describe('LexiconPage', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.restoreAllMocks();
  });

  it('renders without throwing', async () => {
    const { container } = renderPage();
    await waitFor(() => expect(container).toBeTruthy());
  });

  it('loads and renders popular packages on mount', async () => {
    mockPopular();
    renderPage();

    expect(await screen.findByText('Popular Packages')).toBeInTheDocument();
    expect(screen.getByText('graph-essentials')).toBeInTheDocument();
    // The wildcard popular query is sent with the downloads sort.
    expect(mockedApiClient.get).toHaveBeenCalledWith(
      expect.stringContaining('/lexicon/search?query=*'),
    );
  });

  it('imports a package via the import mutation and shows a success snackbar', async () => {
    mockPopular();
    mockedApiClient.post.mockImplementation((url: string) => {
      if (url === '/lexicon/import') {
        return Promise.resolve({ data: { message: 'Import of acme/graph-essentials queued.' } });
      }
      return Promise.resolve({ data: {} });
    });
    renderPage();

    await screen.findByText('graph-essentials');
    // Only one package → one Import button.
    screen.getByRole('button', { name: /^import$/i }).click();

    await waitFor(() =>
      expect(mockedApiClient.post).toHaveBeenCalledWith(
        '/lexicon/import',
        expect.objectContaining({ owner_username: 'acme', repo_name: 'graph-essentials' }),
      ),
    );
    expect(await screen.findByText(/import of acme\/graph-essentials queued/i)).toBeInTheDocument();
  });

  it('asks for a new sign-in when the hub refused the stored one', async () => {
    let refused = false;
    mockedApiClient.get.mockImplementation((url: string) => {
      if (url === '/lexicon/auth/status') {
        return Promise.resolve({
          data: { authenticated: !refused, username: 'jane', lexicon_url: null, token_present: true },
        });
      }
      if (url.startsWith('/lexicon/search')) {
        refused = true;
        return Promise.reject(
          Object.assign(new Error('Your sign-in to the hub expired or was refused. Sign in again.'), {
            isApiError: true,
            status: 409,
            code: 'LEXICON_SIGN_IN_NEEDED',
          }),
        );
      }
      return Promise.resolve({ data: {} });
    });
    renderPage();

    expect(await screen.findByRole('button', { name: /sign in again/i })).toBeInTheDocument();
    expect(screen.getByText(/expired or was refused/i)).toBeInTheDocument();
  });

  it('says why a stored sign-in is not sent', async () => {
    mockedApiClient.get.mockImplementation((url: string) =>
      Promise.resolve({
        data:
          url === '/lexicon/auth/status'
            ? { authenticated: true, username: 'jane', token_present: true, note: 'Not sent.' }
            : { packages: [], total: 0 },
      }),
    );
    renderPage();
    expect(await screen.findByText('Not sent.')).toBeInTheDocument();
  });

  describe('signing in', () => {
    const DEVICE = {
      device_code: 'd',
      user_code: 'ABCD',
      verification_uri: 'https://hub.example/device',
      verification_uri_complete: null,
      expires_in: 900,
      interval: 0.01,
    };
    const refusal = (status: number, message: string) =>
      Object.assign(new Error(message), { isApiError: true, status, code: 'UNKNOWN' });

    async function signIn(device: unknown, poll: () => Promise<unknown>) {
      mockPopular();
      const polled = vi.fn(poll);
      mockedApiClient.post.mockImplementation((url: string) => {
        if (url === '/lexicon/auth/poll') return polled();
        return device instanceof Error ? Promise.reject(device) : Promise.resolve({ data: device });
      });
      renderPage();
      fireEvent.click(await screen.findByRole('button', { name: /login to lexicon/i }));
      return polled;
    }

    it('says why the hub cannot be signed in to', async () => {
      await signIn(refusal(400, 'Use its https:// address.'), () => Promise.resolve({}));
      expect(await screen.findByText('Use its https:// address.')).toBeInTheDocument();
    });

    it.each([
      [403, 1],
      [503, 3],
    ])('stops asking after a refusal (%i)', async (status, times) => {
      const polled = await signIn(DEVICE, () => Promise.reject(refusal(status, 'No.')));
      expect(await screen.findByText('No.')).toBeInTheDocument();
      await new Promise((resolve) => setTimeout(resolve, 60));
      expect(polled).toHaveBeenCalledTimes(times);
      expect(screen.queryByText('ABCD')).not.toBeInTheDocument();
    });

    it('says when another token stays in use', async () => {
      await signIn(DEVICE, () =>
        Promise.resolve({ data: { success: true, message: 'ok', note: 'Another one stays.' } }),
      );
      expect(await screen.findByText('Another one stays.')).toBeInTheDocument();
    });

    it.each(['javascript:alert(1)', 'file:///etc/passwd', 'data:text/html,x'])(
      'does not open %s',
      async (address) => {
        const open = vi.spyOn(window, 'open').mockReturnValue(null);
        await signIn(
          { ...DEVICE, interval: 100, verification_uri_complete: address },
          () => Promise.resolve({}),
        );
        fireEvent.click(await screen.findByRole('button', { name: 'Open in Browser' }));
        expect(open).toHaveBeenCalledWith(DEVICE.verification_uri, '_blank', 'noopener,noreferrer');
        expect(screen.getByRole('link')).toHaveAttribute('href', DEVICE.verification_uri);
      },
    );

    it('opens nothing without a web address', async () => {
      const open = vi.spyOn(window, 'open').mockReturnValue(null);
      await signIn(
        { ...DEVICE, interval: 100, verification_uri: 'javascript:alert(1)' },
        () => Promise.resolve({}),
      );
      expect(await screen.findByText('javascript:alert(1)')).toBeInTheDocument();
      expect(screen.queryByRole('link')).not.toBeInTheDocument();
      expect(screen.getByRole('button', { name: 'Open in Browser' })).toBeDisabled();
      expect(open).not.toHaveBeenCalled();
    });
  });

  it('renders the "service unavailable" panel when the lexicon endpoint returns 503', async () => {
    // The 2026-05-22 graceful-degradation fix wraps lexicon ConnectError
    // as ExternalServiceError → HTTP 503. The page detects this on the
    // popular-packages-on-mount call and replaces the entire body with
    // a single "Lexicon service unavailable" panel — no broken search
    // box, no broken Login button.
    const apiError = Object.assign(new Error('Lexicon service unavailable'), {
      isApiError: true,
      status: 503,
      code: 'SERVER_ERROR',
    });
    vi.spyOn(lexiconApi, 'searchPackages').mockRejectedValueOnce(apiError);

    renderPage();

    await waitFor(() => {
      expect(screen.getByTestId('lexicon-unavailable')).toBeInTheDocument();
    });
    expect(screen.getByText(/Lexicon service unavailable/i)).toBeInTheDocument();
    // The Retry button is the only interactive affordance on the
    // unavailable panel.
    expect(screen.getByRole('button', { name: /retry/i })).toBeInTheDocument();
    // Affordances that depend on the registry are NOT rendered.
    expect(screen.queryByRole('button', { name: /login to lexicon/i })).not.toBeInTheDocument();
    expect(screen.queryByPlaceholderText(/Search packages/i)).not.toBeInTheDocument();
  });
});
