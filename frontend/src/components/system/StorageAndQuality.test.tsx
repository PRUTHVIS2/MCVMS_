import { render, screen } from '@testing-library/react';
import type { SystemHealth } from '../../types';
import { StorageAndQuality, formatPlateRate } from './StorageAndQuality';

const base: SystemHealth = {
  status: 'ok', timestamp: 1, cameras: [], decode_errors: {},
  disk: { total_gb: 1, used_gb: 1, free_gb: 0, percent_used: 92, status: 'warning' },
  gpu: { available: false, device: 'cpu', name: 'CPU', memory_used_mb: 0, memory_total_mb: 0 },
};
const storage = {
  level: 'clean' as const, automatic_deletion: true, clips: 12, clips_gb: 1.5, pinned: 2, kept_without_expiry: 3,
  waiting_for_acknowledge: 4, damaged: 0, last_deletion: null,
};

describe('StorageAndQuality', () => {
  it('shows the plate read rate, and no number when there is nothing to judge', () => {
    expect(formatPlateRate({ events: 50, read: 36, flagged: 10, unreadable: 4, read_rate: 0.72 })).toBe('72% (36 of 50)');
    expect(formatPlateRate({ events: 0, read: 0, flagged: 0, unreadable: 0, read_rate: null })).toBe('no events yet');
  });

  it('explains videos that wait for an acknowledgement and warns about damaged ones', () => {
    const { rerender } = render(<StorageAndQuality health={{ ...base, storage }} />);
    expect(screen.getByTestId('storage-card')).toHaveTextContent('4 videos are past their time');
    expect(screen.getByTestId('storage-card')).not.toHaveTextContent('changed after recording');
    rerender(<StorageAndQuality health={{ ...base, storage: { ...storage, damaged: 1 } }} />);
    expect(screen.getByTestId('storage-card')).toHaveTextContent('1 videos are missing or were changed');
  });

  it('renders nothing for a backend without these numbers', () => {
    render(<StorageAndQuality health={base} />);
    expect(screen.queryByTestId('storage-card')).not.toBeInTheDocument();
    expect(screen.queryByTestId('plate-rate-card')).not.toBeInTheDocument();
  });
});
