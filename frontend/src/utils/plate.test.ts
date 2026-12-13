import { getPlateInfo, getSubjectEntries } from './plate';

describe('plate utils', () => {
  it('returns null when no plate reading took place', () => {
    expect(getPlateInfo(undefined)).toBeNull();
    expect(getPlateInfo({ cls: 'person' })).toBeNull();
  });

  it('separates read, flagged and unreadable plates', () => {
    expect(
      getPlateInfo({ plate: 'KA05AB1234', plate_status: 'ok', plate_confidence: 0.93, plate_crop: 'c_plate.jpg' })
    ).toEqual({ text: 'KA05AB1234', status: 'ok', confidence: 0.93, hasCrop: true });
    expect(getPlateInfo({ plate: 'KA05AB12', plate_status: 'flagged' })?.status).toBe('flagged');
    expect(getPlateInfo({ plate: null, plate_status: 'unreadable' })).toMatchObject({ text: null, status: 'unreadable' });
  });

  it('leaves plate fields out of the subject entries', () => {
    const entries = getSubjectEntries({
      cls: 'car',
      plate: 'KA05AB1234',
      plate_status: 'ok',
      plate_confidence: 0.9,
      plate_crop: null,
      attributes: { plate: { value: 'KA05AB1234' }, colour: { value: 'white' } },
    });
    expect(entries).toEqual([
      ['cls', 'car'],
      ['attributes', { colour: { value: 'white' } }],
    ]);
    expect(getSubjectEntries({ attributes: { plate: { value: 'KA05AB1234' } } })).toEqual([]);
  });
});
