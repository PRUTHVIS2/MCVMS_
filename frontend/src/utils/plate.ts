export interface PlateInfo {
  text: string | null;
  /** 'ok' or 'flagged' when there is a text, otherwise 'unreadable'. */
  status: 'ok' | 'flagged' | 'unreadable';
  confidence: number | null;
  hasCrop: boolean;
}

const PLATE_FIELDS = new Set(['plate', 'plate_confidence', 'plate_status', 'plate_crop']);

/** Plate of an event subject, or null when no plate reading took place (person events, plate not read yet). */
export function getPlateInfo(subject?: Record<string, any> | null): PlateInfo | null {
  if (!subject || (!subject.plate && !subject.plate_status)) return null;
  const text = subject.plate ? String(subject.plate) : null;
  return {
    text,
    status: !text ? 'unreadable' : subject.plate_status === 'flagged' ? 'flagged' : 'ok',
    confidence: typeof subject.plate_confidence === 'number' ? subject.plate_confidence : null,
    hasCrop: Boolean(subject.plate_crop),
  };
}

/** Subject fields without the plate, which has its own column and its own card. */
export function getSubjectEntries(subject?: Record<string, any> | null): [string, unknown][] {
  return Object.entries(subject ?? {}).flatMap(([key, value]): [string, unknown][] => {
    if (PLATE_FIELDS.has(key)) return [];
    if (key !== 'attributes' || !value || typeof value !== 'object') return [[key, value]];
    const { plate: _plate, category, heavy, ...others } = value as Record<string, any>;
    const entries: [string, unknown][] = [];
    if (category?.state === 'known') entries.push(['vehicle type', category.value]);
    if (heavy?.state === 'known') entries.push(['heavy vehicle', heavy.value ? 'yes' : 'no']);
    if (Object.keys(others).length > 0) entries.push([key, others]);
    return entries;
  });
}

/** Fields for programmers: positions in the picture, ids and raw scores. */
const TECHNICAL_FIELDS = new Set(['track_id', 'xyxy', 'foot_point', 'conf', 'tracks', 'synthetic']);

/** Subject fields for people: plain names, without technical values. */
export function getSubjectDetails(subject?: Record<string, any> | null): [string, string][] {
  return getSubjectEntries(subject).flatMap(([key, value]): [string, string][] => {
    if (TECHNICAL_FIELDS.has(key) || value === null || value === undefined) return [];
    if (key === 'cls') return [['seen as', String(value).replace(/_/g, ' ')]];
    if (key === 'attributes') {
      return Object.entries(value as Record<string, any>)
        .filter(([, attr]) => attr?.state === 'known')
        .map(([name, attr]) => [name.replace(/_/g, ' '), String(attr.value)]);
    }
    return typeof value === 'object' ? [] : [[key.replace(/_/g, ' '), String(value)]];
  });
}
