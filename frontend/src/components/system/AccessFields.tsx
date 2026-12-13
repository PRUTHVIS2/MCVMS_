import React from 'react';
import type { Camera, Resource } from '../../types';
import { RESOURCES } from '../../utils/access';

export interface AccessValue {
  cameras: string[];
  access: Resource[];
}

interface AccessFieldsProps {
  cameras: Camera[];
  value: AccessValue;
  onChange: (value: AccessValue) => void;
}

const toggle = <T,>(list: T[], item: T): T[] =>
  list.includes(item) ? list.filter((x) => x !== item) : [...list, item];

/** Cameras and resources of an In-charge user, used when creating and when editing. */
export const AccessFields: React.FC<AccessFieldsProps> = ({ cameras, value, onChange }) => {
  const allSelected = cameras.length > 0 && cameras.every((c) => value.cameras.includes(c.id));

  return (
    <>
      <fieldset>
        <legend className="text-slate-400 font-semibold mb-1">Cameras</legend>
        <div className="max-h-40 overflow-y-auto p-2.5 bg-slate-950 border border-slate-700 rounded-lg space-y-1.5">
          {cameras.length === 0 && <p className="text-slate-500">No cameras have been added yet.</p>}
          {cameras.length > 1 && (
            <button
              type="button"
              onClick={() => onChange({ ...value, cameras: allSelected ? [] : cameras.map((c) => c.id) })}
              className="text-amber-400 hover:text-amber-300 font-medium"
            >
              {allSelected ? 'Clear all' : 'Select all'}
            </button>
          )}
          {cameras.map((c) => (
            <label key={c.id} className="flex items-center space-x-2 text-slate-200 cursor-pointer">
              <input
                type="checkbox"
                checked={value.cameras.includes(c.id)}
                onChange={() => onChange({ ...value, cameras: toggle(value.cameras, c.id) })}
                className="accent-amber-500"
              />
              <span>{c.name}</span>
            </label>
          ))}
        </div>
        {value.cameras.length === 0 && (
          <p role="status" className="mt-1.5 text-amber-300">
            No camera selected: this user will see no live video, events or alerts.
          </p>
        )}
      </fieldset>

      <fieldset>
        <legend className="text-slate-400 font-semibold mb-1">Can open</legend>
        <div className="p-2.5 bg-slate-950 border border-slate-700 rounded-lg space-y-1.5">
          {RESOURCES.map((r) => (
            <label key={r.id} className="flex items-start space-x-2 cursor-pointer">
              <input
                type="checkbox"
                aria-label={r.label}
                checked={value.access.includes(r.id)}
                onChange={() => onChange({ ...value, access: toggle(value.access, r.id) })}
                className="accent-amber-500 mt-0.5"
              />
              <span>
                <span className="text-slate-200">{r.label}</span>
                <span className="block text-[10px] text-slate-500">{r.hint}</span>
              </span>
            </label>
          ))}
        </div>
      </fieldset>
    </>
  );
};
