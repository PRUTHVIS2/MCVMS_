import { render, screen, waitFor, fireEvent, within } from '@testing-library/react';
import { UsersAuditPage } from './UsersAuditPage';
import { AppShell } from '../layout/AppShell';
import { api } from '../../services/api';
import * as AuthContext from '../../context/AuthContext';
import * as CamerasContext from '../../context/CamerasContext';
import * as AlertsContext from '../../context/AlertsContext';
import type { Camera, Resource, User } from '../../types';

const camera = (id: string, name: string): Camera => ({
  id, name, enabled: true, features: { vehicles: true, id_check: false }, width: 1, height: 1, fps: 25, status: 'online',
});
const user = (username: string, role: User['role'], cameras: string[] = [], access: Resource[] = []): User => ({
  id: `id_${username}`, username, role, active: true, created_at: 1793769000000, cameras, access,
});
const signIn = (u: User) =>
  vi.spyOn(AuthContext, 'useAuth').mockReturnValue({
    user: u, token: 't', isLoading: false, login: vi.fn(), logout: vi.fn(), hasRole: (roles) => roles.includes(u.role),
  });

describe('access of In-charge users', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    vi.spyOn(api, 'listCameras').mockResolvedValue([camera('c1', 'North Gate'), camera('c2', 'South Gate')]);
    vi.spyOn(api, 'listAuditLogs').mockResolvedValue([]);
    vi.spyOn(api, 'listUsers').mockResolvedValue([
      user('boss', 'owner'),
      user('guard', 'incharge', ['c1'], ['live', 'alerts']),
      user('newbie', 'incharge'),
    ]);
  });

  describe('users page', () => {
    beforeEach(() => {
      signIn(user('boss', 'owner'));
    });

    it('shows camera names and access, and edits only In-charge users', async () => {
      render(<UsersAuditPage />);
      expect(await screen.findByText('North Gate')).toBeInTheDocument();
      expect(screen.getByText('Live video, Alerts')).toBeInTheDocument();
      expect(screen.getByText('No cameras')).toBeInTheDocument();
      expect(screen.getByText('All cameras (unrestricted)')).toBeInTheDocument();
      expect(screen.getAllByText('Edit access')).toHaveLength(2);
    });

    it('creates an In-charge user with cameras and resources', async () => {
      const create = vi.spyOn(api, 'createUser').mockResolvedValue(user('gate', 'incharge'));
      render(<UsersAuditPage />);
      await screen.findByText('North Gate');
      fireEvent.click(screen.getByText('Add New User'));
      fireEvent.change(screen.getByPlaceholderText(/guard_gate1/), { target: { value: 'gate' } });
      fireEvent.change(screen.getByPlaceholderText('••••••••'), { target: { value: 'pw' } });

      expect(screen.getByRole('status')).toHaveTextContent(/no live video, events or alerts/i);
      expect(screen.getByLabelText('Audit log')).not.toBeChecked();
      fireEvent.click(screen.getByLabelText('South Gate'));
      expect(screen.queryByRole('status')).not.toBeInTheDocument();
      fireEvent.click(screen.getByLabelText('Audit log'));
      fireEvent.click(screen.getByLabelText('System health'));
      fireEvent.click(screen.getByText('Create User'));

      await waitFor(() =>
        expect(create).toHaveBeenCalledWith({
          username: 'gate', password: 'pw', role: 'incharge',
          cameras: ['c2'], access: ['live', 'events', 'alerts', 'audit'],
        })
      );
    });

    it('asks for no access when creating an admin', async () => {
      render(<UsersAuditPage />);
      fireEvent.click(await screen.findByText('Add New User'));
      fireEvent.change(screen.getByDisplayValue(/In-charge/), { target: { value: 'admin' } });
      expect(screen.queryByLabelText('Audit log')).not.toBeInTheDocument();
    });

    it('edits the access and shows the result', async () => {
      const update = vi
        .spyOn(api, 'updateUserAccess')
        .mockResolvedValue(user('guard', 'incharge', ['c1', 'c2'], ['live', 'alerts', 'events']));
      render(<UsersAuditPage />);
      fireEvent.click(await screen.findByRole('button', { name: 'Edit access of guard' }));
      const dialog = within(screen.getByRole('dialog'));
      expect(dialog.getByLabelText('North Gate')).toBeChecked();
      expect(dialog.getByLabelText('South Gate')).not.toBeChecked();
      expect(dialog.getByLabelText('Events & clips')).not.toBeChecked();

      fireEvent.click(dialog.getByText('Select all'));
      fireEvent.click(dialog.getByLabelText('Events & clips'));
      fireEvent.click(dialog.getByText('Save access'));
      await waitFor(() =>
        expect(update).toHaveBeenCalledWith('id_guard', { cameras: ['c1', 'c2'], access: ['live', 'alerts', 'events'] })
      );
      expect(await screen.findByText('North Gate, South Gate')).toBeInTheDocument();
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    });

    it('keeps the dialog open and shows the error when saving fails', async () => {
      vi.spyOn(api, 'updateUserAccess').mockRejectedValue(new Error('Unknown camera: c9'));
      render(<UsersAuditPage />);
      fireEvent.click(await screen.findByRole('button', { name: 'Edit access of guard' }));
      fireEvent.click(screen.getByText('Save access'));
      expect(await screen.findByText('Unknown camera: c9')).toBeInTheDocument();
      expect(screen.getByRole('dialog')).toBeInTheDocument();
    });
  });

  describe('navigation', () => {
    const open = (u: User) => {
      signIn(u);
      vi.spyOn(CamerasContext, 'useCameras').mockReturnValue({
        cameras: [], loading: false, refreshCameras: vi.fn(), getCameraById: vi.fn(),
      });
      vi.spyOn(AlertsContext, 'useAlerts').mockReturnValue({
        alerts: [], unackCount: 0, highestSeverity: null, soundEnabled: false,
        toggleSound: vi.fn(), ackAlert: vi.fn(), refreshAlerts: vi.fn(),
      });
      render(<AppShell />);
      return within(screen.getByRole('complementary')).queryAllByRole('button').map((b) => b.textContent);
    };

    it('shows only granted pages and opens the first one', async () => {
      expect(open(user('guard', 'incharge', ['c1'], ['audit']))).toEqual(['Audit Log']);
      expect(await screen.findByText('Audit Log Feed')).toBeInTheDocument();
      expect(screen.queryByText('User Management')).not.toBeInTheDocument();
      expect(screen.queryByRole('button', { name: 'Alerts' })).not.toBeInTheDocument();
    });

    it('explains an account without any access', () => {
      expect(open(user('newbie', 'incharge'))).toEqual([]);
      expect(screen.getByText(/no access yet/i)).toBeInTheDocument();
    });

    it('shows everything to the owner', () => {
      expect(open(user('boss', 'owner'))).toEqual([
        'Live Wall', 'Events & Clips', 'Alerts', 'Setup & Rules', 'System Health', 'Users & Audit',
      ]);
    });
  });
});
