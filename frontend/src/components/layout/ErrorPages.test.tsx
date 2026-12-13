import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import App from '../../App';
import { api } from '../../services/api';
import { ApiError, UNAUTHORIZED_EVENT } from '../../services/errors';
import { ErrorBoundary } from './ErrorBoundary';

describe('error pages', () => {
  afterEach(() => {
    vi.restoreAllMocks();
    localStorage.clear();
  });

  it('shows a page with a retry when a part of the screen crashes', () => {
    vi.spyOn(console, 'error').mockImplementation(() => {});
    let broken = true;
    const Page = () => {
      if (broken) throw new Error('boom');
      return <p>Page works</p>;
    };
    render(<ErrorBoundary><Page /></ErrorBoundary>);
    expect(screen.getByRole('alert')).toHaveTextContent('This page stopped working');
    broken = false;
    fireEvent.click(screen.getByText('Try again'));
    expect(screen.getByText('Page works')).toBeInTheDocument();
  });

  it('keeps the login and says so when the server is off at the start', async () => {
    api.setToken('token');
    vi.spyOn(globalThis, 'fetch').mockRejectedValue(new TypeError('Failed to fetch'));
    render(<App />);
    expect(await screen.findByText('MCVMS is not reachable')).toBeInTheDocument();
    expect(api.getToken()).toBe('token');
  });

  it('returns to the sign-in page only when the login itself is refused', async () => {
    api.setToken('token');
    let loginValid = true;
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (url) =>
      String(url).endsWith('/auth/me') && loginValid
        ? new Response(JSON.stringify({ id: 'u', username: 'anna', role: 'admin', active: true, cameras: [], access: [] }))
        : new Response('{"detail":"Invalid token"}', { status: 401 }));
    render(<App />);
    expect(await screen.findByText('anna')).toBeInTheDocument();
    await expect(api.getSystemHealth()).rejects.toThrow();
    expect(screen.getByText('anna')).toBeInTheDocument();
    loginValid = false;
    await expect(api.getSystemHealth()).rejects.toThrow();
    expect(await screen.findByPlaceholderText('admin')).toBeInTheDocument();
    expect(api.getToken()).toBeNull();
  });

  it('turns a missing server and a 502 of the development server into one clear message', async () => {
    const fetch = vi.spyOn(globalThis, 'fetch').mockRejectedValue(new TypeError('Failed to fetch'));
    await expect(api.getSystemHealth()).rejects.toMatchObject({ status: 0, message: expect.stringContaining('backend is running') });
    fetch.mockResolvedValue(new Response('', { status: 502, statusText: 'Bad Gateway' }));
    await expect(api.getSystemHealth()).rejects.toMatchObject({ status: 502, message: expect.stringContaining('backend is running') });
    fetch.mockResolvedValue(new Response(JSON.stringify({ detail: 'Camera not found' }), { status: 404 }));
    await expect(api.getSystemHealth()).rejects.toEqual(new ApiError('Camera not found', 404));
  });

  it('reports an expired login once the server refuses it, but not for a wrong password', async () => {
    const signedOut = vi.fn();
    window.addEventListener(UNAUTHORIZED_EVENT, signedOut);
    vi.spyOn(globalThis, 'fetch').mockImplementation(async () => new Response('{"detail":"Invalid token"}', { status: 401 }));
    api.setToken('old');
    await expect(api.login('a', 'b')).rejects.toThrow();
    expect(signedOut).not.toHaveBeenCalled();
    api.setToken('old');
    await expect(api.getSystemHealth()).rejects.toThrow('Invalid token');
    await waitFor(() => expect(signedOut).toHaveBeenCalledTimes(1));
    window.removeEventListener(UNAUTHORIZED_EVENT, signedOut);
  });
});
