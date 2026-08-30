import { useCallback, useEffect, useState } from 'react';

import { supabase } from './supabase.js';

const STAGES = ['new', 'contacted', 'qualified', 'follow_up', 'booked', 'visited', 'lost', 'closed'];
const PAGES = ['Leads', 'Staff Alerts', 'Appointments', 'Doctors'];

const when = (ts) => (ts ? new Date(ts).toLocaleString() : '—');

/**
 * A token that expired or was revoked server-side surfaces as a PostgREST 401, not as
 * a client auth event — so sign out explicitly and let the login screen take over,
 * rather than showing the operator a wall of permission errors.
 */
function signOutIfUnauthorized(error) {
  if (error && (error.status === 401 || error.code === 'PGRST301')) supabase.auth.signOut();
  return error;
}

/** One query, three states. Saves repeating loading/empty handling in every page. */
function useRows(query, deps = []) {
  const [state, setState] = useState({ rows: null, error: null });
  const run = useCallback(() => {
    query().then(({ data, error }) =>
      setState({ rows: data ?? [], error: signOutIfUnauthorized(error) }),
    );
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, deps);
  useEffect(run, [run]);
  return [state.rows, state.error, run];
}

function Login() {
  const [form, setForm] = useState({ email: '', password: '' });
  const [error, setError] = useState(null);
  const [busy, setBusy] = useState(false);

  async function submit(e) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    // onAuthStateChange in useSession picks the session up; nothing to do on success
    const { error: err } = await supabase.auth.signInWithPassword(form);
    setBusy(false);
    if (err) setError(err.message);
  }

  return (
    <div className="flex min-h-screen items-center justify-center bg-gray-100 text-gray-900">
      <form onSubmit={submit} className="w-80 rounded border border-gray-300 bg-white p-6">
        <h1 className="mb-1 text-lg font-semibold">Belaku</h1>
        <p className="mb-4 text-sm text-gray-500">Staff sign-in</p>

        <label className="mb-3 block text-sm">
          Email
          <input
            type="email"
            autoComplete="username"
            className="mt-1 w-full rounded border border-gray-300 px-2 py-1"
            value={form.email}
            onChange={(e) => setForm({ ...form, email: e.target.value })}
            required
            autoFocus
          />
        </label>
        <label className="mb-4 block text-sm">
          Password
          <input
            type="password"
            autoComplete="current-password"
            className="mt-1 w-full rounded border border-gray-300 px-2 py-1"
            value={form.password}
            onChange={(e) => setForm({ ...form, password: e.target.value })}
            required
          />
        </label>

        {error && <p className="mb-3 text-sm text-red-700">{error}</p>}

        <button
          className="w-full cursor-pointer rounded bg-gray-800 px-3 py-2 text-sm text-white hover:bg-gray-700 disabled:opacity-50"
          disabled={busy}
        >
          {busy ? 'Signing in…' : 'Sign in'}
        </button>
      </form>
    </div>
  );
}

/** undefined while the stored session is being read, then a session or null. */
function useSession() {
  const [session, setSession] = useState(undefined);

  useEffect(() => {
    // supabase-js persists to localStorage and refreshes tokens by default, so a page
    // refresh restores this without a round trip. See the client in supabase.js.
    supabase.auth.getSession().then(({ data }) => setSession(data.session));
    const { data } = supabase.auth.onAuthStateChange((_event, next) => setSession(next));
    return () => data.subscription.unsubscribe();
  }, []);

  return session;
}

/** Loading / error / empty. Children render only when there is something to show. */
function Panel({ rows, error, empty, children }) {
  if (error) return <p className="p-4 text-red-700">{error.message}</p>;
  if (rows === null) return <p className="p-4 text-gray-500">Loading…</p>;
  if (rows.length === 0) return <p className="p-4 text-gray-500">{empty}</p>;
  return children;
}

const TH = ({ children }) => (
  <th className="px-3 py-2 text-left font-medium text-gray-600">{children}</th>
);

function ConversationPanel({ lead, onClose }) {
  useEffect(() => {
    const esc = (e) => e.key === 'Escape' && onClose();
    window.addEventListener('keydown', esc);
    return () => window.removeEventListener('keydown', esc);
  }, [onClose]);

  const msgs = lead.conversations ?? [];

  return (
    <aside className="fixed inset-y-0 right-0 flex w-full max-w-md flex-col border-l border-gray-300 bg-white shadow-lg">
      <header className="flex items-start justify-between border-b border-gray-300 px-4 py-3">
        <div>
          <h2 className="font-semibold">{lead.name || 'Unnamed lead'}</h2>
          <p className="text-sm text-gray-500">
            {lead.phone_number} · {lead.stage}
          </p>
        </div>
        <button
          className="cursor-pointer px-2 text-xl leading-none text-gray-500 hover:text-gray-900"
          onClick={onClose}
          aria-label="Close conversation"
        >
          ×
        </button>
      </header>

      <div className="flex-1 space-y-2 overflow-y-auto bg-gray-50 p-4">
        {msgs.length === 0 && <p className="text-gray-500">No messages yet.</p>}
        {msgs.map((m) => (
          <div
            key={m.id}
            className={
              m.direction === 'inbound'
                ? 'mr-auto max-w-[85%] rounded border border-gray-300 bg-white px-3 py-2'
                : 'ml-auto max-w-[85%] rounded border border-blue-200 bg-blue-50 px-3 py-2'
            }
          >
            <div className="text-xs text-gray-500">
              {m.direction === 'inbound' ? 'Patient' : 'Clinic'} · {when(m.created_at)}
            </div>
            <div className="whitespace-pre-wrap">{m.message_text}</div>
          </div>
        ))}
      </div>
    </aside>
  );
}

function Leads() {
  const [stage, setStage] = useState('');
  const [openId, setOpenId] = useState(null);

  // Conversations come back with the lead: the side panel needs them anyway, and the
  // newest one is the "last activity" column. One round trip instead of N+1.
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
  const open = shown.find((l) => l.id === openId);

  return (
    <>
      <label className="mb-3 flex items-center gap-2 text-sm">
        Stage:
        <select
          className="rounded border border-gray-300 bg-white px-2 py-1"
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

      <Panel rows={rows} error={error} empty="No leads yet.">
        {shown.length === 0 ? (
          <p className="p-4 text-gray-500">No leads in stage “{stage}”.</p>
        ) : (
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
              {shown.map((lead) => (
                <tr
                  key={lead.id}
                  onClick={() => setOpenId(lead.id)}
                  className={`cursor-pointer border-b border-gray-200 hover:bg-gray-50 ${
                    lead.id === openId ? 'bg-gray-100' : ''
                  }`}
                >
                  <td className="px-3 py-2">{lead.name || '—'}</td>
                  <td className="px-3 py-2">{lead.phone_number}</td>
                  <td className="px-3 py-2">{lead.stage}</td>
                  <td className="px-3 py-2">{lead.source}</td>
                  <td className="px-3 py-2">
                    {when(lead.conversations?.at(-1)?.created_at ?? lead.created_at)}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </Panel>

      {open && <ConversationPanel lead={open} onClose={() => setOpenId(null)} />}
    </>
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
    // Refetch rather than splicing local state: if an RLS policy blocked the update,
    // the row must stay visible instead of silently vanishing from the list.
    if (err) alert(`Could not resolve: ${signOutIfUnauthorized(err).message}`);
    reload();
  }

  return (
    <Panel rows={rows} error={error} empty="No unresolved alerts.">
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
    <Panel rows={rows} error={error} empty="No upcoming appointments.">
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

function Doctors() {
  const [rows, error, reload] = useRows(
    () => supabase.from('doctors').select('id,name,specialty,active').order('id'),
    [],
  );
  const [form, setForm] = useState({ name: '', specialty: '' });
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
    setSaving(true);
    const { error: err } = await supabase
      .from('doctors')
      .insert({ name, specialty: form.specialty.trim() || null });
    setSaving(false);
    if (err) return alert(`Could not add ${name}: ${signOutIfUnauthorized(err).message}`);
    setForm({ name: '', specialty: '' });
    reload();
  }

  return (
    <>
      <form onSubmit={add} className="mb-4 flex flex-wrap items-end gap-2">
        <label className="flex flex-col text-sm">
          Name
          <input
            className="w-56 rounded border border-gray-300 bg-white px-2 py-1"
            value={form.name}
            onChange={(e) => setForm({ ...form, name: e.target.value })}
            placeholder="Dr. Menon"
            required
          />
        </label>
        <label className="flex flex-col text-sm">
          Specialty
          <input
            className="w-56 rounded border border-gray-300 bg-white px-2 py-1"
            value={form.specialty}
            onChange={(e) => setForm({ ...form, specialty: e.target.value })}
            placeholder="Orthodontics (optional)"
          />
        </label>
        <button
          className="cursor-pointer rounded bg-gray-800 px-3 py-1.5 text-sm text-white hover:bg-gray-700 disabled:opacity-50"
          disabled={saving}
        >
          {saving ? 'Adding…' : 'Add doctor'}
        </button>
      </form>

      <Panel rows={rows} error={error} empty="No doctors yet — add one above.">
        <table className="w-full border-collapse bg-white text-sm">
          <thead className="border-b border-gray-300 bg-gray-50">
            <tr>
              <TH>Name</TH>
              <TH>Specialty</TH>
              <TH>Status</TH>
              <TH>{''}</TH>
            </tr>
          </thead>
          <tbody>
            {(rows ?? []).map((d) => (
              <tr key={d.id} className="border-b border-gray-200">
                <td className="px-3 py-2">{d.name}</td>
                <td className="px-3 py-2">{d.specialty || '—'}</td>
                <td className="px-3 py-2">
                  <span className={d.active ? 'text-green-700' : 'text-gray-500'}>
                    {d.active ? 'active' : 'inactive'}
                  </span>
                </td>
                <td className="px-3 py-2 text-right">
                  <button
                    className="cursor-pointer rounded border border-gray-300 px-2 py-1 text-xs hover:bg-gray-50"
                    onClick={() => toggle(d)}
                  >
                    {d.active ? 'Deactivate' : 'Reactivate'}
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </Panel>

      {/* Inactive doctors keep their past appointments; the agent just stops offering them. */}
      <p className="mt-3 text-xs text-gray-500">
        Patients are asked to choose only when more than one doctor is active.
      </p>
    </>
  );
}

export default function App() {
  const session = useSession();
  const [page, setPage] = useState(PAGES[0]);

  if (session === undefined) {
    return <p className="p-6 text-gray-500">Loading…</p>;
  }
  // Nothing below this line renders without a session, and RLS refuses the data anyway.
  if (session === null) {
    return <Login />;
  }

  return (
    <div className="flex min-h-screen bg-gray-100 text-gray-900">
      <nav className="flex w-48 shrink-0 flex-col border-r border-gray-300 bg-white p-3">
        <h1 className="mb-4 px-2 text-lg font-semibold">Belaku</h1>
        {PAGES.map((p) => (
          <button
            key={p}
            className={`block w-full cursor-pointer rounded px-2 py-1.5 text-left text-sm ${
              page === p ? 'bg-gray-800 text-white' : 'hover:bg-gray-100'
            }`}
            onClick={() => setPage(p)}
          >
            {p}
          </button>
        ))}

        <div className="mt-auto border-t border-gray-200 pt-3">
          <p className="mb-1 truncate px-2 text-xs text-gray-500" title={session.user.email}>
            {session.user.email}
          </p>
          <button
            className="w-full cursor-pointer rounded px-2 py-1.5 text-left text-sm hover:bg-gray-100"
            onClick={() => supabase.auth.signOut()}
          >
            Log out
          </button>
        </div>
      </nav>

      <main className="flex-1 p-6">
        {/* Remount on page change so each one refetches when you come back to it. */}
        {page === 'Leads' && <Leads key="leads" />}
        {page === 'Staff Alerts' && <StaffAlerts key="alerts" />}
        {page === 'Appointments' && <Appointments key="appts" />}
        {page === 'Doctors' && <Doctors key="doctors" />}
      </main>
    </div>
  );
}
