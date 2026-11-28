import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { EventsPage } from './EventsPage';
import type { EventItem } from '../../types';
import * as apiModule from '../../services/api';
import * as CamerasContext from '../../context/CamerasContext';

describe('EventsPage Component', () => {
  const mockEvents: EventItem[] = [
    {
      id: 'event_01',
      camera_id: 'cam_01',
      camera_name: 'Main Gate Entrance',
      zone_name: 'Loading Zone',
      severity: 'critical',
      kind: 'heavy_vehicle',
      status: 'open',
      started_at: 1793768400000, // 10:30:00 IST
      clip_id: 'clip_01',
      confidence: 0.94,
      subject: { category: 'truck', colour: 'white', plate: 'KA05AB1234' },
    },
    {
      id: 'event_02',
      camera_id: 'cam_02',
      camera_name: 'South Exit',
      zone_name: 'Exit Line',
      severity: 'medium',
      kind: 'line_crossing',
      status: 'acknowledged',
      started_at: 1793769400000,
      clip_id: 'clip_02',
      confidence: 0.88,
      subject: { category: 'car' },
    },
  ];

  beforeEach(() => {
    vi.spyOn(CamerasContext, 'useCameras').mockReturnValue({
      cameras: [
        {
          id: 'cam_01',
          name: 'Main Gate Entrance',
          enabled: true,
          features: { vehicles: true, id_check: false },
          width: 1920,
          height: 1080,
          fps: 25,
          status: 'online',
        },
      ],
      loading: false,
      refreshCameras: vi.fn(),
      getCameraById: vi.fn(),
    });

    vi.spyOn(apiModule.api, 'listEvents').mockResolvedValue(mockEvents);
    vi.spyOn(apiModule.api, 'getEventClipUrl').mockReturnValue('/api/v1/events/event_01/clip');
    vi.spyOn(apiModule.api, 'getEventKeyframeUrl').mockImplementation(
      (id, label) => `/api/v1/events/${id}/keyframes/${label}`
    );
  });

  it('renders events list with IST timestamps, severity, and camera names', async () => {
    render(<EventsPage />);

    await waitFor(() => {
      expect(screen.getByText(/heavy vehicle/i)).toBeInTheDocument();
      expect(screen.getByText(/line crossing/i)).toBeInTheDocument();
      expect(screen.getAllByText('Main Gate Entrance').length).toBeGreaterThan(0);
      expect(screen.getByText('critical')).toBeInTheDocument();
    });
  });

  it('opens detail drawer with clip player and trigger point indicator on event click', async () => {
    render(<EventsPage />);

    await waitFor(() => {
      expect(screen.getByText(/heavy vehicle/i)).toBeInTheDocument();
    });

    fireEvent.click(screen.getByTestId('event-row-event_01'));

    await waitFor(() => {
      expect(screen.getByTestId('event-detail-drawer')).toBeInTheDocument();
      expect(screen.getByTestId('event-clip-player')).toBeInTheDocument();
      expect(screen.getByText(/Trigger Point: 15s/i)).toBeInTheDocument();
      expect(screen.getByText('KA05AB1234')).toBeInTheDocument();
    });
  });

  it('allows acknowledging an event from detail drawer', async () => {
    const ackSpy = vi.spyOn(apiModule.api, 'ackEvent').mockResolvedValue({
      ...mockEvents[0],
      status: 'acknowledged',
    });

    render(<EventsPage />);

    await waitFor(() => {
      expect(screen.getByTestId('event-row-event_01')).toBeInTheDocument();
    });

    fireEvent.click(screen.getByTestId('event-row-event_01'));

    await waitFor(() => {
      expect(screen.getByRole('button', { name: 'Acknowledge' })).toBeInTheDocument();
    });

    fireEvent.click(screen.getByRole('button', { name: 'Acknowledge' }));

    await waitFor(() => {
      expect(ackSpy).toHaveBeenCalledWith('event_01');
    });
  });

  it('allows marking an event as a false alarm with required reason', async () => {
    const falseAlarmSpy = vi.spyOn(apiModule.api, 'markFalseAlarm').mockResolvedValue({
      ...mockEvents[0],
      status: 'false_alarm',
    });

    render(<EventsPage />);

    await waitFor(() => {
      expect(screen.getByTestId('event-row-event_01')).toBeInTheDocument();
    });

    fireEvent.click(screen.getByTestId('event-row-event_01'));

    await waitFor(() => {
      expect(screen.getByRole('button', { name: 'Mark False Alarm' })).toBeInTheDocument();
    });

    fireEvent.click(screen.getByRole('button', { name: 'Mark False Alarm' }));

    // Modal dialog opens
    await waitFor(() => {
      expect(screen.getByPlaceholderText(/camera reflection/i)).toBeInTheDocument();
    });

    fireEvent.change(screen.getByPlaceholderText(/camera reflection/i), {
      target: { value: 'Shadow of tree triggered false positive' },
    });

    fireEvent.click(screen.getByRole('button', { name: 'Confirm False Alarm' }));

    await waitFor(() => {
      expect(falseAlarmSpy).toHaveBeenCalledWith('event_01', 'Shadow of tree triggered false positive');
    });
  });

  it('filters events by class dropdown box', async () => {
    render(<EventsPage />);

    await waitFor(() => {
      expect(screen.getByTestId('event-row-event_01')).toBeInTheDocument();
      expect(screen.getByTestId('event-row-event_02')).toBeInTheDocument();
    });

    const classSelect = screen.getByTestId('filter-class');

    // Filter by 'car' -> only event_02 should remain
    fireEvent.change(classSelect, { target: { value: 'car' } });
    expect(screen.queryByTestId('event-row-event_01')).not.toBeInTheDocument();
    expect(screen.getByTestId('event-row-event_02')).toBeInTheDocument();

    // Filter by 'truck' -> only event_01 should remain
    fireEvent.change(classSelect, { target: { value: 'truck' } });
    expect(screen.getByTestId('event-row-event_01')).toBeInTheDocument();
    expect(screen.queryByTestId('event-row-event_02')).not.toBeInTheDocument();

    // Reset to All Classes -> both appear
    fireEvent.change(classSelect, { target: { value: '' } });
    expect(screen.getByTestId('event-row-event_01')).toBeInTheDocument();
    expect(screen.getByTestId('event-row-event_02')).toBeInTheDocument();
  });

  it('filters events based on date in the form of from : to in textbox', async () => {
    render(<EventsPage />);

    await waitFor(() => {
      expect(screen.getByTestId('event-row-event_01')).toBeInTheDocument();
    });

    const dateFromInput = screen.getByTestId('filter-date-from');
    const dateToInput = screen.getByTestId('filter-date-to');

    // Filter to a matching date range (2026-11-04 is the date of mockEvents)
    fireEvent.change(dateFromInput, { target: { value: '2026-11-01' } });
    fireEvent.change(dateToInput, { target: { value: '2026-11-05' } });

    expect(screen.getByTestId('event-row-event_01')).toBeInTheDocument();
    expect(screen.getByTestId('event-row-event_02')).toBeInTheDocument();

    // Filter to an out-of-range date
    fireEvent.change(dateFromInput, { target: { value: '2026-12-01' } });
    fireEvent.change(dateToInput, { target: { value: '2026-12-31' } });

    expect(screen.queryByTestId('event-row-event_01')).not.toBeInTheDocument();
    expect(screen.queryByTestId('event-row-event_02')).not.toBeInTheDocument();
    expect(screen.getByText(/No events match the selected filters/i)).toBeInTheDocument();

    // Clear filters using Reset button
    const resetBtn = screen.getByTestId('btn-reset-filters');
    fireEvent.click(resetBtn);

    expect(screen.getByTestId('event-row-event_01')).toBeInTheDocument();
    expect(screen.getByTestId('event-row-event_02')).toBeInTheDocument();
  });

  it('filters events based on time in the form of from : to in textbox', async () => {
    render(<EventsPage />);

    await waitFor(() => {
      expect(screen.getByTestId('event-row-event_01')).toBeInTheDocument();
    });

    const timeFromInput = screen.getByTestId('filter-time-from');
    const timeToInput = screen.getByTestId('filter-time-to');

    // event_01 started at 10:30 IST, event_02 started at 10:46 IST
    // Filter to 10:00 to 10:40 -> only event_01 should match
    fireEvent.change(timeFromInput, { target: { value: '10:00' } });
    fireEvent.change(timeToInput, { target: { value: '10:40' } });

    expect(screen.getByTestId('event-row-event_01')).toBeInTheDocument();
    expect(screen.queryByTestId('event-row-event_02')).not.toBeInTheDocument();

    // Filter to 10:40 to 11:00 -> only event_02 should match
    fireEvent.change(timeFromInput, { target: { value: '10:40' } });
    fireEvent.change(timeToInput, { target: { value: '11:00' } });

    expect(screen.queryByTestId('event-row-event_01')).not.toBeInTheDocument();
    expect(screen.getByTestId('event-row-event_02')).toBeInTheDocument();
  });

  it('auto-splits "from : to" entered directly into single textbox', async () => {
    render(<EventsPage />);

    await waitFor(() => {
      expect(screen.getByTestId('event-row-event_01')).toBeInTheDocument();
    });

    const dateFromInput = screen.getByTestId('filter-date-from') as HTMLInputElement;
    const dateToInput = screen.getByTestId('filter-date-to') as HTMLInputElement;

    fireEvent.change(dateFromInput, { target: { value: '2026-11-01 : 2026-11-10' } });
    expect(dateFromInput.value).toBe('2026-11-01');
    expect(dateToInput.value).toBe('2026-11-10');

    const timeFromInput = screen.getByTestId('filter-time-from') as HTMLInputElement;
    const timeToInput = screen.getByTestId('filter-time-to') as HTMLInputElement;

    fireEvent.change(timeFromInput, { target: { value: '09:00 : 17:00' } });
    expect(timeFromInput.value).toBe('09:00');
    expect(timeToInput.value).toBe('17:00');
  });
});
