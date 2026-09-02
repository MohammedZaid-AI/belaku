import { Plus, Stethoscope } from 'lucide-react';
import { useState } from 'react';

import { supabase } from './supabase.js';
import {
  Badge,
  Button,
  Card,
  CardHeader,
  EmptyState,
  Field,
  PageHeader,
  Panel,
  TH,
  Table,
  signOutIfUnauthorized,
  useRows,
} from './ui.jsx';

// Mon..Sun, matching the doctors table's works_* columns and Python's weekday().
const DAYS = [
  ['works_mon', 'Mon'], ['works_tue', 'Tue'], ['works_wed', 'Wed'], ['works_thu', 'Thu'],
  ['works_fri', 'Fri'], ['works_sat', 'Sat'], ['works_sun', 'Sun'],
];
const DEFAULT_HOURS = {
  open_hour: 10, close_hour: 19,
  works_mon: true, works_tue: true, works_wed: true, works_thu: true,
  works_fri: true, works_sat: true, works_sun: false,
};

const hourLabel = (h) => `${((h + 11) % 12) + 1}${h < 12 ? 'am' : 'pm'}`;

/** The one place that decides whether a schedule is sane, so the DB CHECK never fires. */
function hoursProblem(v) {
  const { open_hour: o, close_hour: c } = v;
  if (o == null || c == null) return 'Set both an opening and a closing hour.';
  if (!Number.isInteger(o) || !Number.isInteger(c) || o < 0 || c > 24) return 'Hours must be 0-24.';
  if (o >= c) return 'Closing hour must be after opening hour.';
  if (!DAYS.some(([col]) => v[col])) return 'Pick at least one working day.';
  return null;
}

function HourSelect({ label, value, onChange, max = 24 }) {
  return (
    <label className="flex flex-col gap-1.5">
      <span className="text-xs font-medium text-gray-700">{label}</span>
      <select
        className="tnum cursor-pointer rounded-lg border border-gray-300 bg-white px-3 py-2 text-sm text-gray-900 focus:border-accent-500 focus:ring-2 focus:ring-accent-100 focus:outline-none"
        value={value ?? ''}
        onChange={(e) => onChange(e.target.value === '' ? null : Number(e.target.value))}
      >
        {Array.from({ length: max + 1 }, (_, h) => (
          <option key={h} value={h}>
            {h === 24 ? 'midnight' : hourLabel(h)}
          </option>
        ))}
      </select>
    </label>
  );
}

/** Open/close hours plus a Mon-Sun toggle row, grouped as one settings block. */
function HoursFields({ value, onChange }) {
  const set = (patch) => onChange({ ...value, ...patch });

  return (
    <div className="rounded-lg border border-gray-200 bg-gray-50/60 p-4">
      <p className="mb-3 text-xs font-semibold tracking-wide text-gray-500 uppercase">
        Working hours
      </p>
      <div className="flex flex-wrap items-end gap-6">
        <div className="flex items-end gap-2">
          <HourSelect label="Opens" value={value.open_hour} onChange={(v) => set({ open_hour: v })} />
          <span className="pb-2.5 text-gray-400">–</span>
          <HourSelect label="Closes" value={value.close_hour} onChange={(v) => set({ close_hour: v })} />
        </div>

        <div className="flex flex-col gap-1.5">
          <span className="text-xs font-medium text-gray-700">Working days</span>
          <div
            className="inline-flex overflow-hidden rounded-lg border border-gray-300 bg-white"
            role="group"
            aria-label="Working days"
          >
            {DAYS.map(([col, label], i) => (
              <button
                key={col}
                type="button"
                aria-pressed={!!value[col]}
                onClick={() => set({ [col]: !value[col] })}
                className={`cursor-pointer px-3 py-2 text-xs font-medium transition-colors ${
                  i > 0 ? 'border-l border-gray-300' : ''
                } ${
                  value[col]
                    ? 'bg-accent-600 text-white'
                    : 'bg-white text-gray-400 hover:bg-gray-50 hover:text-gray-600'
                }`}
              >
                {label}
              </button>
            ))}
          </div>
        </div>
      </div>
    </div>
  );
}

/** One doctor's schedule, edited in place. Same fields as the add form, saved on
 *  demand rather than per keystroke so a half-typed hour never reaches the DB. */
function DoctorSchedule({ doctor, onSaved }) {
  const current = () => ({
    open_hour: doctor.open_hour,
    close_hour: doctor.close_hour,
    ...Object.fromEntries(DAYS.map(([col]) => [col, doctor[col]])),
  });
  const [draft, setDraft] = useState(current);
  const [open, setOpen] = useState(false);
  const [saving, setSaving] = useState(false);

  // a doctor row that predates the hours migration has nulls; show what the agent
  // will actually use rather than blanks
  const effective = { ...DEFAULT_HOURS, ...Object.fromEntries(
    Object.entries(draft).filter(([, v]) => v !== null && v !== undefined)) };
  const dirty = DAYS.some(([c]) => draft[c] !== doctor[c])
    || draft.open_hour !== doctor.open_hour
    || draft.close_hour !== doctor.close_hour;

  async function save() {
    const problem = hoursProblem(effective);
    if (problem) return alert(`${doctor.name}: ${problem}`);
    setSaving(true);
    const { error: err } = await supabase.from('doctors').update(effective).eq('id', doctor.id);
    setSaving(false);
    if (err) alert(`Could not update ${doctor.name}: ${signOutIfUnauthorized(err).message}`);
    onSaved();
  }

  const days = DAYS.filter(([c]) => effective[c]).map(([, l]) => l);

  return (
    <div className="flex flex-col items-start gap-2">
      <button
        onClick={() => setOpen(!open)}
        className="cursor-pointer text-left transition-colors hover:text-accent-700"
      >
        <div className="tnum text-sm font-medium text-gray-900">
          {hourLabel(effective.open_hour)} – {hourLabel(effective.close_hour)}
        </div>
        <div className="mt-0.5 text-xs text-gray-500">
          {days.length === 7 ? 'Every day' : days.join(' · ') || 'No working days'}
        </div>
      </button>

      {open && (
        <div className="flex flex-col items-start gap-3 pt-1">
          <HoursFields value={effective} onChange={setDraft} />
          <div className="flex items-center gap-2">
            <Button onClick={save} disabled={!dirty || saving}>
              {saving ? 'Saving…' : 'Save changes'}
            </Button>
            <Button variant="ghost" onClick={() => { setDraft(current()); setOpen(false); }}>
              Cancel
            </Button>
          </div>
        </div>
      )}
    </div>
  );
}

export function Doctors() {
  const [rows, error, reload] = useRows(
    () =>
      supabase
        .from('doctors')
        .select(`id,name,specialty,active,open_hour,close_hour,${DAYS.map(([c]) => c).join(',')}`)
        .order('id'),
    [],
  );
  const [form, setForm] = useState({ name: '', specialty: '', ...DEFAULT_HOURS });
  const [saving, setSaving] = useState(false);

  // Refetch after every write, same as Staff Alerts: an RLS policy that blocks the
  // change must leave the row showing its real state, not an optimistic guess.
  async function toggle(doc) {
    const { error: err } = await supabase
      .from('doctors')
      .update({ active: !doc.active })
      .eq('id', doc.id);
    if (err) alert(`Could not update ${doc.name}: ${signOutIfUnauthorized(err).message}`);
    reload();
  }

  async function add(e) {
    e.preventDefault();
    const name = form.name.trim();
    if (!name) return;
    const problem = hoursProblem(form);
    if (problem) return alert(problem);  // caught here so the DB CHECK never has to

    setSaving(true);
    const { name: _n, specialty: _s, ...hours } = form;
    const { error: err } = await supabase
      .from('doctors')
      .insert({ name, specialty: form.specialty.trim() || null, ...hours });
    setSaving(false);
    if (err) return alert(`Could not add ${name}: ${signOutIfUnauthorized(err).message}`);
    setForm({ name: '', specialty: '', ...DEFAULT_HOURS });
    reload();
  }

  const activeCount = (rows ?? []).filter((d) => d.active).length;

  return (
    <>
      <PageHeader
        title="Doctors"
        subtitle={
          rows === null
            ? 'Loading doctors…'
            : `${activeCount} active · patients are asked to choose only when more than one is active`
        }
      />

      <Card className="mb-6">
        <CardHeader title="Add a doctor" hint="Hours can be changed later" />
        <form onSubmit={add} className="flex flex-col gap-5 p-6">
          <div className="flex flex-wrap gap-4">
            <Field
              label="Name"
              className="w-64"
              value={form.name}
              onChange={(e) => setForm({ ...form, name: e.target.value })}
              placeholder="Dr. Menon"
              required
            />
            <Field
              label="Specialty"
              className="w-64"
              value={form.specialty}
              onChange={(e) => setForm({ ...form, specialty: e.target.value })}
              placeholder="Orthodontics (optional)"
            />
          </div>

          <HoursFields value={form} onChange={setForm} />

          <div>
            <Button disabled={saving}>
              <Plus className="h-4 w-4" />
              {saving ? 'Adding…' : 'Add doctor'}
            </Button>
          </div>
        </form>
      </Card>

      <Card className="overflow-hidden">
        <Panel
          rows={rows}
          error={error}
          empty={
            <EmptyState
              icon={Stethoscope}
              title="No doctors yet"
              hint="Add one above — the agent can’t offer appointments until at least one doctor is active."
            />
          }
        >
          <Table
            head={
              <>
                <TH>Doctor</TH>
                <TH>Schedule</TH>
                <TH>Status</TH>
                <TH className="text-right">{''}</TH>
              </>
            }
          >
            {(rows ?? []).map((d) => (
              <tr key={d.id} className="align-top transition-colors hover:bg-gray-50">
                <td className="px-6 py-4">
                  <div className="font-medium text-gray-900">{d.name}</div>
                  <div className="mt-0.5 text-xs text-gray-500">{d.specialty || 'General'}</div>
                </td>
                <td className="px-6 py-4">
                  <DoctorSchedule doctor={d} onSaved={reload} />
                </td>
                <td className="px-6 py-4">
                  <Badge value={d.active ? 'active' : 'inactive'} />
                </td>
                <td className="px-6 py-4 text-right">
                  <Button variant="secondary" onClick={() => toggle(d)}>
                    {d.active ? 'Deactivate' : 'Reactivate'}
                  </Button>
                </td>
              </tr>
            ))}
          </Table>
        </Panel>
      </Card>

      <p className="mt-4 text-xs text-gray-400">
        Deactivating keeps a doctor’s past appointments — the agent simply stops offering
        them. Doctors are never deleted.
      </p>
    </>
  );
}
