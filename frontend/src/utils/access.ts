import type { Resource, User } from '../types';

export const RESOURCES: { id: Resource; label: string; hint: string }[] = [
  { id: 'live', label: 'Live video', hint: 'Live wall of the selected cameras' },
  { id: 'events', label: 'Events & clips', hint: 'Events, clips and plate search of the selected cameras' },
  { id: 'alerts', label: 'Alerts', hint: 'See and acknowledge alerts of the selected cameras' },
  { id: 'system', label: 'System health', hint: 'Read only; also shows disk alerts' },
  { id: 'audit', label: 'Audit log', hint: 'Actions of all users, not only of the selected cameras' },
];

/** Access of a new In-charge user: the same as the default of the server. */
export const DEFAULT_ACCESS: Resource[] = ['live', 'events', 'alerts', 'system'];

/** Only hides what the server would refuse anyway. Owner and admin may open everything. */
export function canAccess(user: User | null | undefined, resource: Resource): boolean {
  if (!user) return false;
  return user.role !== 'incharge' || (user.access ?? []).includes(resource);
}
