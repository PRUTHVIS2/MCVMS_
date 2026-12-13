import React from 'react';
import type { PlateRate, SystemHealth } from '../../types';
import { formatLocalDateTime } from '../../utils/date';

const Row: React.FC<{ label: string; children: React.ReactNode; testId?: string }> = ({ label, children, testId }) => (
  <div className="flex justify-between gap-4 py-1 border-b border-slate-800/60 last:border-0">
    <span className="text-slate-400">{label}</span>
    <span className="font-mono text-slate-200 text-right" data-testid={testId}>{children}</span>
  </div>
);

/** "72% (36 of 50)", or a text that says there is nothing to judge yet. */
export function formatPlateRate(rate?: PlateRate): string {
  if (!rate || rate.read_rate === null) return 'no events yet';
  return `${Math.round(rate.read_rate * 100)}% (${rate.read} of ${rate.events})`;
}

const milliseconds = (value: number | null) => (value === null ? '—' : `${Math.round(value)} ms`);

/** Numbers about stored clips, plate reading and alert speed. Renders nothing for an older backend. */
export const StorageAndQuality: React.FC<{ health: SystemHealth }> = ({ health }) => {
  const { storage, plate_read_rate: plates, alert_latency_ms: latency } = health;
  return (
    <div className="grid grid-cols-1 md:grid-cols-2 gap-4 text-xs">
      {storage?.clips !== undefined && (
        <div data-testid="storage-card" className="bg-slate-900 border border-slate-800 rounded-xl p-5 shadow-md">
          <h3 className="font-semibold uppercase tracking-wider text-slate-400 mb-3">Stored videos</h3>
          <Row label="Videos">{storage.clips} ({storage.clips_gb} GB)</Row>
          <Row label="Kept for good">{storage.pinned}</Row>
          <Row label="Without a deletion date">{storage.kept_without_expiry}</Row>
          <Row label="Automatic deletion">{storage.automatic_deletion ? 'on' : 'OFF'}</Row>
          <Row label="Last deletion">
            {storage.last_deletion
              ? `${storage.last_deletion.count} files, ${storage.last_deletion.reason}, ${formatLocalDateTime(storage.last_deletion.ts)}`
              : 'none yet'}
          </Row>
          {storage.waiting_for_acknowledge > 0 && (
            <p className="mt-2 text-amber-300">
              {storage.waiting_for_acknowledge} videos are past their time but stay until their event is acknowledged.
            </p>
          )}
          {storage.damaged > 0 && (
            <p className="mt-2 text-red-300">{storage.damaged} videos are missing or were changed after recording.</p>
          )}
        </div>
      )}
      {plates && (
        <div data-testid="plate-rate-card" className="bg-slate-900 border border-slate-800 rounded-xl p-5 shadow-md">
          <h3 className="font-semibold uppercase tracking-wider text-slate-400 mb-3">
            Plates and alerts, last {plates.days} days
          </h3>
          <Row label="Plates read, cars and trucks" testId="plate-rate">{formatPlateRate(plates.cars_and_trucks)}</Row>
          <Row label="Plates read, two-wheelers">{formatPlateRate(plates.two_wheelers)}</Row>
          {latency && (
            <Row label="Rule to alert, typical / slowest 5%">
              {latency.count ? `${milliseconds(latency.p50)} / ${milliseconds(latency.p95)}` : 'no alerts since start'}
            </Row>
          )}
          <p className="mt-2 text-slate-500">
            This is how often a complete plate was read, not how often it was right. Flagged plates count as not read.
          </p>
        </div>
      )}
    </div>
  );
};
