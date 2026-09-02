import { Check, ShieldCheck, TriangleAlert } from 'lucide-react';

import { supabase } from './supabase.js';
import {
  Button,
  Card,
  EmptyState,
  PageHeader,
  Panel,
  signOutIfUnauthorized,
  useRows,
  when,
} from './ui.jsx';

export function StaffAlerts() {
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

  const count = rows?.length ?? 0;

  return (
    <>
      <PageHeader
        title="Staff alerts"
        subtitle={
          rows === null
            ? 'Loading alerts…'
            : count === 0
              ? 'Nothing needs a human right now'
              : `${count} conversation${count === 1 ? '' : 's'} waiting on a human`
        }
      />

      <Panel
        rows={rows}
        error={error}
        empty={
          <Card>
            <EmptyState
              icon={ShieldCheck}
              title="All clear"
              hint="Alerts appear here when the agent hands a conversation to staff — a medical question, or a message it can’t safely answer."
            />
          </Card>
        }
      >
        <div className="flex flex-col gap-3">
          {(rows ?? []).map((a) => (
            <Card key={a.id} className="flex items-start justify-between gap-6 p-5">
              <div className="flex min-w-0 gap-4">
                <span className="mt-0.5 flex h-9 w-9 shrink-0 items-center justify-center rounded-full bg-amber-50 ring-1 ring-amber-200 ring-inset">
                  <TriangleAlert className="h-4 w-4 text-amber-600" strokeWidth={2} />
                </span>
                <div className="min-w-0">
                  <p className="font-medium text-gray-900">{a.leads?.name || 'Unnamed lead'}</p>
                  <p className="mt-1 text-sm text-gray-700">{a.reason}</p>
                  <p className="tnum mt-2 text-xs text-gray-400">
                    {a.leads?.phone_number} · {when(a.created_at)}
                  </p>
                </div>
              </div>
              <Button variant="secondary" className="shrink-0" onClick={() => resolve(a.id)}>
                <Check className="h-4 w-4" />
                Mark resolved
              </Button>
            </Card>
          ))}
        </div>
      </Panel>

      {count > 0 && (
        <p className="mt-4 text-xs text-gray-400">
          Resolving an alert releases the agent’s escalation hold, so the bot resumes
          handling that patient.
        </p>
      )}
    </>
  );
}
