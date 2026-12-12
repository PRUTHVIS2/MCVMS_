import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import App from '../App';
import { api } from '../services/api';
import { wsService } from '../services/websocket';
import type { User } from '../types';

vi.mock('../services/api', () => ({
  api: {
    getToken: vi.fn(),
    setToken: vi.fn(),
    clearToken: vi.fn(),
    login: vi.fn(),
    logout: vi.fn(),
    getMe: vi.fn(),
    listCameras: vi.fn(),
    listAlerts: vi.fn(),
  },
}));

vi.mock('../services/websocket', () => ({
  wsService: {
    connect: vi.fn(),
    disconnect: vi.fn(),
    subscribeCameras: vi.fn(),
    onCameraStatus: vi.fn(() => () => {}),
    onAlert: vi.fn(() => () => {}),
    onTracks: vi.fn(() => () => {}),
    onConnectionChange: vi.fn(() => () => {}),
    getState: vi.fn(() => 'disconnected'),
  },
}));

describe('AuthProvider + App Login Integration', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(api.getToken).mockReturnValue(null);
    vi.mocked(api.listCameras).mockResolvedValue([]);
    vi.mocked(api.listAlerts).mockResolvedValue([]);
  });

  it('keeps LoginPage mounted and shows error alert after a wrong password, then allows retry', async () => {
    let rejectLogin!: (reason?: unknown) => void;
    vi.mocked(api.login).mockImplementationOnce(
      () =>
        new Promise((_, reject) => {
          rejectLogin = reject;
        })
    );

    render(<App />);

    // Initial mount finishes auth check and renders LoginPage
    const usernameInput = await screen.findByPlaceholderText('admin');
    const passwordInput = screen.getByPlaceholderText('••••••••');

    fireEvent.change(usernameInput, { target: { value: 'admin' } });
    fireEvent.change(passwordInput, { target: { value: 'wrongpass' } });
    fireEvent.click(screen.getByRole('button', { name: /Sign In/i }));

    // While login is in flight, AuthContext must NOT swap LoginPage for the global loading screen
    expect(screen.queryByText(/Initializing MCVMS/i)).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: /Signing In/i })).toBeDisabled();

    // Reject login with wrong password error
    rejectLogin(new Error('Incorrect username or password'));

    await waitFor(() => {
      expect(screen.getByTestId('login-error-alert')).toBeInTheDocument();
      expect(screen.getByText('Incorrect username or password')).toBeInTheDocument();
    });

    // Form stays mounted with entered username preserved so user can fix password
    expect(screen.getByPlaceholderText('admin')).toHaveValue('admin');
    expect(screen.queryByText(/Initializing MCVMS/i)).not.toBeInTheDocument();

    // Retry with correct password transitions to AppShell
    const mockUser: User = {
      id: 'usr_01',
      username: 'admin',
      role: 'owner',
      active: true,
      created_at: 1793673891000,
      cameras: [],
    };
    vi.mocked(api.login).mockResolvedValueOnce({ access_token: 'jwt_123', token_type: 'bearer' });
    vi.mocked(api.getMe).mockResolvedValueOnce(mockUser);

    fireEvent.change(screen.getByPlaceholderText('••••••••'), { target: { value: 'adminpass' } });
    fireEvent.click(screen.getByRole('button', { name: /Sign In/i }));

    await waitFor(() => {
      expect(screen.getByText('Live Wall')).toBeInTheDocument();
    });
    expect(wsService.connect).toHaveBeenCalledTimes(1);
  });

  it('clears token and keeps error visible if getMe fails after login', async () => {
    vi.mocked(api.login).mockResolvedValueOnce({ access_token: 'bad_jwt', token_type: 'bearer' });
    vi.mocked(api.getMe).mockRejectedValueOnce(new Error('Invalid token'));

    render(<App />);

    const usernameInput = await screen.findByPlaceholderText('admin');
    fireEvent.change(usernameInput, { target: { value: 'admin' } });
    fireEvent.change(screen.getByPlaceholderText('••••••••'), { target: { value: 'adminpass' } });
    fireEvent.click(screen.getByRole('button', { name: /Sign In/i }));

    await waitFor(() => {
      expect(screen.getByTestId('login-error-alert')).toBeInTheDocument();
      expect(screen.getByText('Invalid token')).toBeInTheDocument();
    });

    expect(api.clearToken).toHaveBeenCalled();
    expect(wsService.connect).not.toHaveBeenCalled();
  });
});
