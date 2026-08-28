import { useCallback, useEffect, useState } from 'react';

import { supabase } from './supabase.js';

const STAGES = ['new', 'contacted', 'qualified', 'follow_up', 'booked', 'visited', 'lost'];
const TABS = ['Leads', 'Staff Alerts', 'Appointments'];

const when = (ts) => (ts ? new Date(ts).toLocaleString() : '—');

/** One query, three states. Saves repeating loading/error handling in every view. */
function useRows(query, deps = []) {
  const [state, setState] = useState({ rows: null, error: null });
  const run = useCallback(() => {
    query().then(({ data, error }) => setState({ rows: data ?? [], error }));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, deps);
  useEffect(run, [run]);
  return [state.rows, state.error, run];
}

function Panel({ rows, error, children }) {
  if (error) return <p className="p-4 text-red-700">{error.message}</p>;
  if (rows === null) return <p className="p-4 text-gray-500">Loading…</p>;
  if (rows.length === 0) return <p className="p-4 text-gray-500">Nothing here.</p>;
  return children;
}

const TH = ({ children }) => (
  <th className="px-3 py-2 text-left font-medium text-gray-600">{children}</th>
);

function Leads() {
  const [stage, setStage] = useState('');
  const [openId, setOpenId] = useState(null);

  // Conversations come back with the lead: the expanded row needs them anyway, and
  // the newest one is the "last activity" column. One round trip instead of N+1.
  const [rows, error] = useRows(
    () =>
      supabase
        .from('leads')
        .select('id,name,phone_number,stage,source,created_at,conversations(id,direction,message_text,created_at)')
        .order('created_at', { ascending: false })
        .order('created_at', { referencedTable: 'conversations', ascending: true }),
    [],
  );

  const shown = (rows ?? []).filter((l) => !stage || l.stage === stage);

  return (
    <div>
      <label className="mb-3 flex items-center gap-2 text-sm">
        Stage:
        <select
          className="rounded border border-gray-300 px-2 py-1"
          value={stage}
          onChange={(e) => setStage(e.target.value)}
        >
          <option value="">all</option>
          {STAGES.map((s) => (
            <option key={s}>{s}</option>
          ))}
        </select>
        <span className="text-gray-500">
          {shown.length} of {rows?.length ?? 0}
        </span>
      </label>

      <Panel rows={rows} error={error}>
        <table className="w-full border-collapse bg-white text-sm">
          <thead className="border-b border-gray-300 bg-gray-50">
            <tr>
              <TH>Name</TH>
              <TH>Phone</TH>
              <TH>Stage</TH>
              <TH>Source</TH>
              <TH>Last activity</TH>
            </tr>
          </thead>
          <tbody>
            {shown.map((lead) => {
              const msgs = lead.conversations ?? [];
              const last = msgs.at(-1)?.created_at ?? lead.created_at;
              return (
                <tr key={lead.id} className="border-b border-gray-200 align-top">
                  <td colSpan={5} className="p-0">
                    <button
                      className="flex w-full cursor-pointer text-left hover:bg-gray-50"
                      onClick={() => setOpenId(openId === lead.id ? null : lead.id)}
                    >
                      <span className="w-1/5 px-3 py-2">{lead.name || '—'}</span>
                      <span className="w-1/5 px-3 py-2">{lead.phone_number}</span>
                      <span className="w-1/5 px-3 py-2">{lead.stage}</span>
                      <span className="w-1/5 px-3 py-2">{lead.source}</span>
                      <span className="w-1/5 px-3 py-2">{when(last)}</span>
                    </button>
                    {openId === lead.id && (
                      <div className="space-y-2 border-t border-gray-200 bg-gray-50 px-4 py-3">
                        {msgs.length === 0 && <p className="text-gray-500">No messages yet.</p>}
                        {msgs.map((m) => (
                          <div
                            key={m.id}
                            className={
                              m.direction === 'inbound'
                                ? 'mr-auto max-w-lg rounded border border-gray-300 bg-white px-3 py-2'
                                : 'ml-auto max-w-lg rounded border border-blue-200 bg-blue-50 px-3 py-2'
                            }
                          >
                            <div className="text-xs text-gray-500">
                              {m.direction === 'inbound' ? 'Patient' : 'Clinic'} · {when(m.created_at)}
                            </div>
                            <div className="whitespace-pre-wrap">{m.message_text}</div>
                          </div>
                        ))}
                      </div>
                    )}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </Panel>
    </div>
  );
}

function StaffAlerts() {
  const [rows, error, reload] = useRows(
    () =>
      supabase
        .from('staff_alerts')
        .select('id,reason,created_at,leads(name,phone_number)')
        .eq('resolved', false)
        .order('created_at', { ascending: false }),
    [],
  );

  async function resolve(id) {
    const { error: err } = await supabase.from('staff_alerts').update({ resolved: true }).eq('id', id);
    // Refetch rather than splicing local state: if RLS or a constraint blocked the
    // update, the row must stay visible instead of silently vanishing from the list.
    if (err) alert(`Could not resolve: ${err.message}`);
    reload();
  }

  return (
    <Panel rows={rows} error={error}>
      <ul className="space-y-2">
        {(rows ?? []).map((a) => (
          <li
            key={a.id}
            className="flex items-center justify-between gap-4 rounded border border-gray-300 bg-white px-4 py-3"
          >
            <div>
              <div className="font-medium">
                {a.leads?.name || 'Unnamed'} · {a.leads?.phone_number}
              </div>
              <div className="text-sm">{a.reason}</div>
              <div className="text-xs text-gray-500">{when(a.created_at)}</div>
            </div>
            <button
              className="shrink-0 cursor-pointer rounded bg-gray-800 px-3 py-1.5 text-sm text-white hover:bg-gray-700"
              onClick={() => resolve(a.id)}
            >
              Mark Resolved
            </button>
          </li>
        ))}
      </ul>
    </Panel>
  );
}

function Appointments() {
  const [rows, error] = useRows(
    () =>
      supabase
        .from('appointments')
        .select('id,doctor_name,slot_time,status,leads(name,phone_number)')
        .in('status', ['pending', 'confirmed'])
        .order('slot_time', { ascending: true }),
    [],
  );

  return (
    <Panel rows={rows} error={error}>
      <table className="w-full border-collapse bg-white text-sm">
        <thead className="border-b border-gray-300 bg-gray-50">
          <tr>
            <TH>When</TH>
            <TH>Doctor</TH>
            <TH>Patient</TH>
            <TH>Phone</TH>
            <TH>Status</TH>
          </tr>
        </thead>
        <tbody>
          {(rows ?? []).map((a) => (
            <tr key={a.id} className="border-b border-gray-200">
              <td className="px-3 py-2">{when(a.slot_time)}</td>
              <td className="px-3 py-2">{a.doctor_name}</td>
              <td className="px-3 py-2">{a.leads?.name || '—'}</td>
              <td className="px-3 py-2">{a.leads?.phone_number}</td>
              <td className="px-3 py-2">{a.status}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </Panel>
  );
}

export default function App() {
  const [tab, setTab] = useState(TABS[0]);

  return (
    <div className="min-h-screen bg-gray-100 text-gray-900">
      <header className="border-b border-gray-300 bg-white px-6 py-3">
        <h1 className="text-lg font-semibold">Belaku Admin</h1>
      </header>

      <nav className="flex gap-1 border-b border-gray-300 bg-white px-6">
        {TABS.map((t) => (
          <button
            key={t}
            className={`cursor-pointer border-b-2 px-4 py-2 text-sm ${
              tab === t ? 'border-gray-800 font-medium' : 'border-transparent text-gray-500'
            }`}
            onClick={() => setTab(t)}
          >
            {t}
          </button>
        ))}
      </nav>

      <main className="p-6">
        {/* Remount on tab change so each view refetches when you come back to it. */}
        {tab === 'Leads' && <Leads key="leads" />}
        {tab === 'Staff Alerts' && <StaffAlerts key="alerts" />}
        {tab === 'Appointments' && <Appointments key="appts" />}
      </main>
    </div>
  );
}
