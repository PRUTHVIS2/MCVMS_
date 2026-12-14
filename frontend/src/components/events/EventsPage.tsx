import React, { useEffect, useRef, useState } from 'react';
import type { EventItem, EventSeverity, EventStatus } from '../../types';
import { api } from '../../services/api';
import { wsService } from '../../services/websocket';
import { useCameras } from '../../context/CamerasContext';
import {
  formatLocalDateTime,
  getLocalDateString,
  getLocalTimeString,
  localDayStartMs,
  normalizeDateInput,
  normalizeTimeInput,
} from '../../utils/date';
import { getPlateInfo, getSubjectDetails } from '../../utils/plate';
import { EventDetailDrawer } from './EventDetailDrawer';

const PLATE_SEARCH_DEBOUNCE_MS = 300;
const DAY_MS = 24 * 60 * 60 * 1000;

const CLASSES = [
  { value: 'person', label: 'Person' },
  { value: 'car', label: 'Car' },
  { value: 'truck', label: 'Truck' },
  { value: 'bus', label: 'Bus' },
  { value: 'two_wheeler', label: 'Two Wheeler' },
  { value: 'auto_rickshaw', label: 'Auto Rickshaw' },
];

export const EventsPage: React.FC = () => {
  const { cameras } = useCameras();
  const [events, setEvents] = useState<EventItem[]>([]);
  const [loading, setLoading] = useState<boolean>(true);
  const [error, setError] = useState<string | null>(null);

  // Filters
  const [selectedCameraId, setSelectedCameraId] = useState<string>('');
  const [selectedSeverity, setSelectedSeverity] = useState<string>('');
  const [selectedStatus, setSelectedStatus] = useState<string>('');
  const [selectedClass, setSelectedClass] = useState<string>('');
  const [fromDate, setFromDate] = useState<string>('');
  const [toDate, setToDate] = useState<string>('');
  const [fromTime, setFromTime] = useState<string>('');
  const [toTime, setToTime] = useState<string>('');

  // Plate search: the text box, and the text that is searched for once typing pauses
  const [plateInput, setPlateInput] = useState<string>('');
  const [plateQuery, setPlateQuery] = useState<string>('');

  // Selected event for detail drawer
  const [activeEvent, setActiveEvent] = useState<EventItem | null>(null);

  const normFromDate = normalizeDateInput(fromDate);
  const normToDate = normalizeDateInput(toDate);
  const fromTs = localDayStartMs(normFromDate);
  const toDayStart = localDayStartMs(normToDate);
  const toTs = toDayStart === undefined ? undefined : toDayStart + DAY_MS - 1;

  const latestRequest = useRef(0);

  const fetchEvents = async () => {
    const request = ++latestRequest.current;
    setLoading(true);
    setError(null);
    try {
      const data = await api.listEvents({
        camera_id: selectedCameraId || undefined,
        severity: selectedSeverity || undefined,
        status: selectedStatus || undefined,
        from_ts: fromTs,
        to_ts: toTs,
        plate: plateQuery || undefined,
        limit: 100,
      });
      // A slow answer to an older search must not replace a newer one
      if (request === latestRequest.current) setEvents(data);
    } catch (err) {
      if (request === latestRequest.current) {
        setError(err instanceof Error ? err.message : 'Failed to load events');
      }
    } finally {
      if (request === latestRequest.current) setLoading(false);
    }
  };

  useEffect(() => {
    const timer = setTimeout(() => setPlateQuery(plateInput.trim()), PLATE_SEARCH_DEBOUNCE_MS);
    return () => clearTimeout(timer);
  }, [plateInput]);

  useEffect(() => {
    fetchEvents();
  }, [selectedCameraId, selectedSeverity, selectedStatus, fromTs, toTs, plateQuery]);

  // Listen for real-time WebSocket events
  useEffect(() => {
    const unsubEventCreated = wsService.onEventCreated((newEvent) => {
      // During a plate search only the server decides what matches
      if (plateQuery) fetchEvents();
      else setEvents((prev) => [newEvent, ...prev]);
    });

    const unsubEventUpdated = wsService.onEventUpdated((updatedEvent) => {
      if (plateQuery) fetchEvents();
      setEvents((prev) =>
        prev.map((e) => (e.id === updatedEvent.id ? { ...e, ...updatedEvent } : e))
      );
      if (activeEvent && activeEvent.id === updatedEvent.id) {
        setActiveEvent((prev) => (prev ? { ...prev, ...updatedEvent } : null));
      }
    });

    return () => {
      unsubEventCreated();
      unsubEventUpdated();
    };
  }, [activeEvent, plateQuery, selectedCameraId, selectedSeverity, selectedStatus, fromTs, toTs]);

  const handleDateFromChange = (val: string) => {
    if (val.includes(':')) {
      const parts = val.split(':');
      setFromDate(parts[0].trim());
      if (parts.length > 1 && parts[1].trim()) {
        setToDate(parts[1].trim());
      }
    } else {
      setFromDate(val);
    }
  };

  const handleTimeFromChange = (val: string) => {
    if (val.includes(' : ') || val.includes(' - ')) {
      const delimiter = val.includes(' : ') ? ' : ' : ' - ';
      const parts = val.split(delimiter);
      setFromTime(parts[0].trim());
      if (parts.length > 1 && parts[1].trim()) {
        setToTime(parts[1].trim());
      }
    } else if ((val.match(/:/g) || []).length >= 3) {
      const parts = val.split(':');
      if (parts.length >= 4) {
        setFromTime(`${parts[0]}:${parts[1]}`);
        setToTime(`${parts[2]}:${parts[3]}`);
      } else {
        setFromTime(val);
      }
    } else {
      setFromTime(val);
    }
  };

  const matchesClass = (ev: EventItem, targetClass: string): boolean => {
    if (!targetClass) return true;
    const target = targetClass.toLowerCase();
    const subj = ev.subject || {};
    const c = String(subj.category || subj.cls || subj.class || subj.kind || '').toLowerCase();
    if (c === target) return true;
    if (target === 'truck' && (c === 'truck' || subj.heavy === true || ev.kind.toLowerCase().includes('truck') || ev.kind.toLowerCase().includes('heavy'))) return true;
    if (target === 'bus' && (c === 'bus' || ev.kind.toLowerCase().includes('bus'))) return true;
    if (target === 'car' && (c === 'car' || ev.kind.toLowerCase().includes('car'))) return true;
    if (target === 'person' && (c === 'person' || ev.kind.toLowerCase().includes('person'))) return true;
    if (target === 'two_wheeler' && (c === 'two_wheeler' || c === 'motorcycle' || ev.kind.toLowerCase().includes('two_wheeler'))) return true;
    if (target === 'auto_rickshaw' && (c === 'auto_rickshaw' || ev.kind.toLowerCase().includes('auto_rickshaw') || ev.kind.toLowerCase().includes('rickshaw'))) return true;
    return false;
  };

  const matchesDate = (ev: EventItem): boolean => {
    if (!normFromDate && !normToDate) return true;
    const evDate = getLocalDateString(ev.started_at);
    if (normFromDate && evDate < normFromDate) return false;
    if (normToDate && evDate > normToDate) return false;
    return true;
  };

  const normFromTime = normalizeTimeInput(fromTime);
  const normToTime = normalizeTimeInput(toTime);

  const matchesTime = (ev: EventItem): boolean => {
    if (!normFromTime && !normToTime) return true;
    const evTime = getLocalTimeString(ev.started_at);
    if (normFromTime && normToTime) {
      if (normFromTime <= normToTime) {
        return evTime >= normFromTime && evTime <= normToTime;
      } else {
        return evTime >= normFromTime || evTime <= normToTime;
      }
    }
    if (normFromTime) return evTime >= normFromTime;
    if (normToTime) return evTime <= normToTime;
    return true;
  };

  const filteredEvents = events.filter((ev) => {
    if (selectedClass && !matchesClass(ev, selectedClass)) return false;
    if (!matchesDate(ev)) return false;
    if (!matchesTime(ev)) return false;
    return true;
  });

  const hasActiveFilters = Boolean(
    selectedCameraId ||
    selectedSeverity ||
    selectedStatus ||
    selectedClass ||
    plateInput ||
    fromDate ||
    toDate ||
    fromTime ||
    toTime
  );

  const clearPlateSearch = () => {
    setPlateInput('');
    setPlateQuery('');
  };

  const handleResetFilters = () => {
    clearPlateSearch();
    setSelectedCameraId('');
    setSelectedSeverity('');
    setSelectedStatus('');
    setSelectedClass('');
    setFromDate('');
    setToDate('');
    setFromTime('');
    setToTime('');
  };

  const getSeverityBadgeClass = (severity: EventSeverity) => {
    switch (severity) {
      case 'critical':
        return 'bg-red-500/20 text-red-400 border-red-500/40';
      case 'medium':
        return 'bg-amber-500/20 text-amber-400 border-amber-500/40';
      case 'low':
      default:
        return 'bg-blue-500/20 text-blue-400 border-blue-500/40';
    }
  };

  const getStatusBadgeClass = (status: EventStatus) => {
    switch (status) {
      case 'acknowledged':
        return 'bg-emerald-500/10 text-emerald-400 border-emerald-500/30';
      case 'false_alarm':
        return 'bg-slate-800 text-slate-400 border-slate-700 line-through';
      case 'resolved':
        return 'bg-indigo-500/10 text-indigo-400 border-indigo-500/30';
      case 'open':
      default:
        return 'bg-amber-500/20 text-amber-300 border-amber-500/40 font-bold';
    }
  };

  const handleEventUpdated = (updated: EventItem) => {
    setEvents((prev) => prev.map((e) => (e.id === updated.id ? updated : e)));
    setActiveEvent(updated);
  };

  return (
    <div className="flex flex-col h-full space-y-4">
      {/* Top Filter Bar */}
      <div className="flex flex-wrap items-center justify-between gap-3 bg-slate-900 border border-slate-800 p-4 rounded-xl shadow-md">
        <div className="flex flex-wrap items-center gap-3">
          {/* Plate Search */}
          <div>
            <label
              htmlFor="plate-search"
              className="block text-[10px] font-semibold uppercase tracking-wider text-slate-400 mb-1"
            >
              Number plate
            </label>
            <div className="relative">
              <input
                id="plate-search"
                type="text"
                placeholder="Any part, e.g. 05AB"
                value={plateInput}
                maxLength={32}
                autoComplete="off"
                onChange={(e) => setPlateInput(e.target.value)}
                data-testid="plate-search"
                className="w-40 bg-slate-950 border border-slate-700 rounded-lg pl-3 pr-7 py-1.5 text-xs text-white font-mono placeholder-slate-500 placeholder:font-sans focus:outline-none focus:ring-1 focus:ring-amber-500"
              />
              {plateInput && (
                <button
                  type="button"
                  onClick={clearPlateSearch}
                  aria-label="Clear plate search"
                  data-testid="plate-search-clear"
                  className="absolute inset-y-0 right-0 px-2 text-slate-400 hover:text-white"
                >
                  ×
                </button>
              )}
            </div>
          </div>

          {/* Camera Filter */}
          <div>
            <label className="block text-[10px] font-semibold uppercase tracking-wider text-slate-400 mb-1">
              Camera
            </label>
            <select
              value={selectedCameraId}
              onChange={(e) => setSelectedCameraId(e.target.value)}
              className="bg-slate-950 border border-slate-700 rounded-lg px-3 py-1.5 text-xs text-white focus:outline-none focus:ring-1 focus:ring-amber-500"
            >
              <option value="">All Cameras</option>
              {cameras.map((c) => (
                <option key={c.id} value={c.id}>
                  {c.name}
                </option>
              ))}
            </select>
          </div>

          {/* Severity Filter */}
          <div>
            <label className="block text-[10px] font-semibold uppercase tracking-wider text-slate-400 mb-1">
              Severity
            </label>
            <select
              value={selectedSeverity}
              onChange={(e) => setSelectedSeverity(e.target.value)}
              className="bg-slate-950 border border-slate-700 rounded-lg px-3 py-1.5 text-xs text-white focus:outline-none focus:ring-1 focus:ring-amber-500"
            >
              <option value="">All Severities</option>
              <option value="low">Low (Blue)</option>
              <option value="medium">Medium (Amber)</option>
              <option value="critical">Critical (Red)</option>
            </select>
          </div>

          {/* Status Filter */}
          <div>
            <label className="block text-[10px] font-semibold uppercase tracking-wider text-slate-400 mb-1">
              Status
            </label>
            <select
              value={selectedStatus}
              onChange={(e) => setSelectedStatus(e.target.value)}
              className="bg-slate-950 border border-slate-700 rounded-lg px-3 py-1.5 text-xs text-white focus:outline-none focus:ring-1 focus:ring-amber-500"
            >
              <option value="">All Statuses</option>
              <option value="open">Open</option>
              <option value="acknowledged">Acknowledged</option>
              <option value="false_alarm">False Alarm</option>
              <option value="resolved">Resolved</option>
            </select>
          </div>

          {/* Class Filter */}
          <div>
            <label className="block text-[10px] font-semibold uppercase tracking-wider text-slate-400 mb-1">
              Class
            </label>
            <select
              value={selectedClass}
              onChange={(e) => setSelectedClass(e.target.value)}
              data-testid="filter-class"
              className="bg-slate-950 border border-slate-700 rounded-lg px-3 py-1.5 text-xs text-white focus:outline-none focus:ring-1 focus:ring-amber-500"
            >
              <option value="">All Classes</option>
              {CLASSES.map((cls) => (
                <option key={cls.value} value={cls.value}>
                  {cls.label}
                </option>
              ))}
            </select>
          </div>

          {/* Date Filter (from : to) */}
          <div>
            <label className="block text-[10px] font-semibold uppercase tracking-wider text-slate-400 mb-1">
              Date (from : to)
            </label>
            <div className="flex items-center space-x-1">
              <input
                type="text"
                placeholder="From date"
                value={fromDate}
                onChange={(e) => handleDateFromChange(e.target.value)}
                data-testid="filter-date-from"
                aria-label="From date"
                className="w-24 bg-slate-950 border border-slate-700 rounded-lg px-2 py-1.5 text-xs text-white placeholder-slate-500 focus:outline-none focus:ring-1 focus:ring-amber-500"
              />
              <span className="text-slate-500 text-xs font-bold px-0.5">:</span>
              <input
                type="text"
                placeholder="To date"
                value={toDate}
                onChange={(e) => setToDate(e.target.value)}
                data-testid="filter-date-to"
                aria-label="To date"
                className="w-24 bg-slate-950 border border-slate-700 rounded-lg px-2 py-1.5 text-xs text-white placeholder-slate-500 focus:outline-none focus:ring-1 focus:ring-amber-500"
              />
            </div>
          </div>

          {/* Time Filter (from : to) */}
          <div>
            <label className="block text-[10px] font-semibold uppercase tracking-wider text-slate-400 mb-1">
              Time (from : to)
            </label>
            <div className="flex items-center space-x-1">
              <input
                type="text"
                placeholder="From time"
                value={fromTime}
                onChange={(e) => handleTimeFromChange(e.target.value)}
                data-testid="filter-time-from"
                aria-label="From time"
                className="w-20 bg-slate-950 border border-slate-700 rounded-lg px-2 py-1.5 text-xs text-white placeholder-slate-500 focus:outline-none focus:ring-1 focus:ring-amber-500"
              />
              <span className="text-slate-500 text-xs font-bold px-0.5">:</span>
              <input
                type="text"
                placeholder="To time"
                value={toTime}
                onChange={(e) => setToTime(e.target.value)}
                data-testid="filter-time-to"
                aria-label="To time"
                className="w-20 bg-slate-950 border border-slate-700 rounded-lg px-2 py-1.5 text-xs text-white placeholder-slate-500 focus:outline-none focus:ring-1 focus:ring-amber-500"
              />
            </div>
          </div>
        </div>

        <div className="flex items-center space-x-2">
          {hasActiveFilters && (
            <button
              type="button"
              onClick={handleResetFilters}
              data-testid="btn-reset-filters"
              className="px-2.5 py-1 text-xs text-amber-400 hover:text-amber-300 bg-slate-800 hover:bg-slate-750 border border-slate-700 rounded-lg transition-colors font-medium mr-1"
            >
              Clear filters
            </button>
          )}
          <span className="text-xs text-slate-400 font-mono">
            {filteredEvents.length} of {events.length} {events.length === 1 ? 'event' : 'events'}
          </span>
          <button
            type="button"
            onClick={fetchEvents}
            className="p-2 rounded-lg bg-slate-800 hover:bg-slate-700 text-slate-300 hover:text-white transition-colors"
            title="Refresh events list"
          >
            <svg className="w-4 h-4" fill="none" viewBox="0 0 24 24" stroke="currentColor">
              <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M4 4v5h.582m15.356 2A8.001 8.001 0 004.582 9m0 0H9m11 11v-5h-.581m0 0a8.003 8.003 0 01-15.357-2m15.357 2H15" />
            </svg>
          </button>
        </div>
      </div>

      {/* Events Table Container */}
      <div className="flex-1 bg-slate-900 border border-slate-800 rounded-xl overflow-hidden shadow-lg flex flex-col">
        {loading && events.length === 0 ? (
          <div className="flex-1 flex items-center justify-center text-slate-400 text-xs">
            <span className="animate-spin inline-block w-5 h-5 border-2 border-amber-500 border-t-transparent rounded-full mr-2"></span>
            Loading recorded events...
          </div>
        ) : error ? (
          <div className="p-6 text-center text-red-400 text-xs">
            {error}
          </div>
        ) : events.length === 0 ? (
          <div className="flex-1 flex flex-col items-center justify-center p-8 text-slate-500 text-center">
            <svg className="w-12 h-12 mb-3 text-slate-600" fill="none" viewBox="0 0 24 24" stroke="currentColor">
              <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={1.5} d="M15 10l4.553-2.276A1 1 0 0121 8.618v6.764a1 1 0 01-1.447.894L15 14M5 18h8a2 2 0 002-2V8a2 2 0 00-2-2H5a2 2 0 00-2 2v8a2 2 0 002 2z" />
            </svg>
            <p className="text-sm font-medium text-slate-300">
              {plateQuery ? 'No clips with that plate' : 'No events found'}
            </p>
            <p className="text-xs text-slate-500 mt-1">
              {plateQuery
                ? 'Only vehicles that triggered an event can be found. Try a shorter part of the plate or other filters.'
                : 'Events triggered by rule conditions will appear here in real-time.'}
            </p>
          </div>
        ) : filteredEvents.length === 0 ? (
          <div className="flex-1 flex flex-col items-center justify-center p-8 text-slate-500 text-center">
            <svg className="w-12 h-12 mb-3 text-slate-600" fill="none" viewBox="0 0 24 24" stroke="currentColor">
              <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={1.5} d="M3 4a1 1 0 011-1h16a1 1 0 011 1v2.586a1 1 0 01-.293.707l-6.414 6.414a1 1 0 00-.293.707V17l-4 4v-6.586a1 1 0 00-.293-.707L3.293 7.293A1 1 0 013 6.586V4z" />
            </svg>
            <p className="text-sm font-medium text-slate-300">No events match the selected filters</p>
            <p className="text-xs text-slate-500 mt-1">
              Try adjusting or clearing your class, date, or time filters.
            </p>
            <button
              type="button"
              onClick={handleResetFilters}
              className="mt-3 px-3 py-1.5 bg-slate-800 hover:bg-slate-700 text-amber-400 rounded-lg text-xs font-medium border border-slate-700 transition-colors"
            >
              Clear all filters
            </button>
          </div>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs text-slate-300 divide-y divide-slate-800">
              <thead className="bg-slate-950/80 text-slate-400 uppercase font-semibold text-[10px] tracking-wider sticky top-0 z-10 select-none">
                <tr>
                  <th scope="col" className="px-4 py-3">Timestamp (IST)</th>
                  <th scope="col" className="px-4 py-3">Severity</th>
                  <th scope="col" className="px-4 py-3">Rule / Kind</th>
                  <th scope="col" className="px-4 py-3">Camera & Zone</th>
                  <th scope="col" className="px-4 py-3">Plate</th>
                  <th scope="col" className="px-4 py-3">Subject</th>
                  <th scope="col" className="px-4 py-3">Status</th>
                  <th scope="col" className="px-4 py-3 text-right">Action</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-800/60">
                {filteredEvents.map((ev) => {
                  const subjectSummary =
                    getSubjectDetails(ev.subject)
                      .map(([k, v]) => `${k}: ${v}`)
                      .join(', ') || '—';
                  const plate = getPlateInfo(ev.subject);

                  return (
                    <tr
                      key={ev.id}
                      data-testid={`event-row-${ev.id}`}
                      onClick={() => setActiveEvent(ev)}
                      className={`hover:bg-slate-800/50 cursor-pointer transition-colors ${
                        activeEvent?.id === ev.id ? 'bg-slate-800/80 ring-1 ring-amber-500/40' : ''
                      }`}
                    >
                      <td className="px-4 py-3.5 whitespace-nowrap font-mono text-[11px] text-slate-200">
                        {formatLocalDateTime(ev.started_at)}
                      </td>
                      <td className="px-4 py-3.5 whitespace-nowrap">
                        <span
                          className={`text-[10px] px-2 py-0.5 rounded uppercase font-bold tracking-wider border ${getSeverityBadgeClass(
                            ev.severity
                          )}`}
                        >
                          {ev.severity}
                        </span>
                      </td>
                      <td className="px-4 py-3.5 whitespace-nowrap font-medium text-white">
                        {ev.kind.replace(/_/g, ' ')}
                      </td>
                      <td className="px-4 py-3.5 whitespace-nowrap text-slate-300">
                        <span className="font-semibold text-slate-200">{ev.camera_name || ev.camera_id}</span>
                        {ev.zone_name ? ` · ${ev.zone_name}` : ''}
                      </td>
                      <td data-testid={`event-plate-${ev.id}`} className="px-4 py-3.5 whitespace-nowrap">
                        {!plate ? (
                          <span className="text-slate-500">—</span>
                        ) : !plate.text ? (
                          <span className="text-slate-400">Unreadable</span>
                        ) : (
                          <>
                            <span className="font-mono font-semibold text-slate-100">{plate.text}</span>
                            {plate.status === 'flagged' && (
                              <span className="ml-2 text-[10px] px-1.5 py-0.5 rounded border bg-amber-500/10 text-amber-300 border-amber-500/30">
                                not readable
                              </span>
                            )}
                          </>
                        )}
                      </td>
                      <td className="px-4 py-3.5 max-w-xs truncate text-amber-400 font-mono text-[11px]">
                        {subjectSummary}
                      </td>
                      <td className="px-4 py-3.5 whitespace-nowrap">
                        <span
                          className={`text-[10px] px-2 py-0.5 rounded uppercase font-medium border ${getStatusBadgeClass(
                            ev.status
                          )}`}
                        >
                          {ev.status}
                        </span>
                      </td>
                      <td className="px-4 py-3.5 text-right whitespace-nowrap">
                        <button
                          type="button"
                          onClick={(e) => {
                            e.stopPropagation();
                            setActiveEvent(ev);
                          }}
                          className="px-2.5 py-1 bg-slate-800 hover:bg-slate-700 text-amber-400 rounded border border-slate-700 text-[11px] font-medium transition-colors"
                        >
                          View Clip & Details
                        </button>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </div>

      {/* Detail Drawer Component */}
      <EventDetailDrawer
        event={activeEvent}
        onClose={() => setActiveEvent(null)}
        onEventUpdated={handleEventUpdated}
      />
    </div>
  );
};

