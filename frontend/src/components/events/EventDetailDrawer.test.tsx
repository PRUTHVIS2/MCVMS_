import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import type { EventItem } from '../../types';
import { api } from '../../services/api';
import * as auth from '../../context/AuthContext';
import { EventDetailDrawer } from './EventDetailDrawer';

const event: EventItem = {
  id: 'e1', camera_id: 'c1', severity: 'medium', kind: 'presence', status: 'acknowledged', started_at: 1, clip_id: 'k1',
  clip_status: 'ready', clip_expires_at: 1800000000000,
};
const show = (changes: Partial<EventItem>, onEventUpdated = vi.fn()) =>
  render(<EventDetailDrawer event={{ ...event, ...changes }} onClose={() => {}} onEventUpdated={onEventUpdated} />);

describe('EventDetailDrawer video', () => {
  afterEach(() => vi.restoreAllMocks());

  it.each([
    ['pending', 'being prepared'],
    ['expired', 'storage time is over'],
    ['failed', 'recording is missing'],
  ] as const)('explains a %s video instead of showing an empty player', (clip_status, text) => {
    show({ clip_status });
    expect(screen.getByText(new RegExp(text))).toBeInTheDocument();
    expect(screen.queryByTestId('event-clip-player')).not.toBeInTheDocument();
  });

  it('takes the trigger point from the video when a rule has its own pre-roll', () => {
    show({ started_at: 1_000_000, ended_at: 1_006_000, clip_start_ts: 998_000, clip_end_ts: 1_009_000 });
    expect(screen.getByText(/Trigger Point: 2s \(2s pre-roll \+ 3s hold\)/)).toBeInTheDocument();
  });

  it('warns about a changed file', () => {
    show({ clip_integrity: 'corrupt' });
    expect(screen.getByRole('alert')).toHaveTextContent('Do not use it as evidence');
  });

  it('lets owner and admin keep a video, but not an In-charge user', async () => {
    const role = vi.spyOn(auth, 'useHasRole').mockReturnValue(false);
    const { unmount } = show({});
    expect(screen.getByTestId('clip-retention')).toHaveTextContent('Deleted after');
    expect(screen.queryByText('Keep video')).not.toBeInTheDocument();
    unmount();

    role.mockReturnValue(true);
    const pinned = { ...event, clip_pinned: 1 };
    const pin = vi.spyOn(api, 'pinEvent').mockResolvedValue(pinned);
    const updated = vi.fn();
    show({}, updated);
    fireEvent.click(screen.getByText('Keep video'));
    await waitFor(() => expect(updated).toHaveBeenCalledWith(pinned));
    expect(pin).toHaveBeenCalledWith('e1', true);
  });

  it('offers false alarm only to owner and admin, and shows a refusal inside the dialog', async () => {
    const role = vi.spyOn(auth, 'useHasRole').mockReturnValue(false);
    const { unmount } = show({ status: 'open' });
    expect(screen.getByText('Acknowledge')).toBeInTheDocument();
    expect(screen.queryByText('Mark False Alarm')).not.toBeInTheDocument();
    unmount();

    role.mockReturnValue(true);
    vi.spyOn(api, 'markFalseAlarm').mockRejectedValue(new Error('Not enough permissions'));
    show({ status: 'open' });
    fireEvent.click(screen.getByText('Mark False Alarm'));
    expect(screen.getByText(/Write a reason/)).toBeInTheDocument();
    fireEvent.change(screen.getByPlaceholderText(/reflection/), { target: { value: 'shadow' } });
    fireEvent.click(screen.getByText('Confirm False Alarm'));
    const error = await screen.findByRole('alert');
    expect(error).toHaveTextContent('Not enough permissions');
    expect(error.parentElement).toContainElement(screen.getByText('Confirm False Alarm'));
  });

  it('leaves technical values out of the subject', () => {
    show({ subject: { cls: 'two_wheeler', track_id: 4711, xyxy: [1.25, 2, 3, 4], foot_point: [5, 6], conf: 0.812 } });
    expect(screen.getByText('seen as:').nextSibling).toHaveTextContent('two wheeler');
    expect(screen.getByTestId('event-detail-drawer')).not.toHaveTextContent(/4711|1\.25|0\.812/);
  });

  it('shows vehicle type and heavy as plain words', () => {
    show({ subject: { attributes: { category: { value: 'truck', state: 'known' }, heavy: { value: true, state: 'known' } } } });
    expect(screen.getByText('vehicle type:').nextSibling).toHaveTextContent('truck');
    expect(screen.getByText('heavy vehicle:').nextSibling).toHaveTextContent('yes');
  });
});
