import { MessageSquare, SearchX, Users, X } from 'lucide-react';
import { useEffect, useState } from 'react';

import { supabase } from './supabase.js';
import { Badge, Card, EmptyState, PageHeader, Panel, TH, Table, useRows, when } from './ui.jsx';

const STAGES = ['new', 'contacted', 'qualified', 'follow_up', 'booked', 'visited', 'lost', 'closed'];

function ConversationPanel({ lead, onClose }) {
  useEffect(() => {
    const esc = (e) => e.key === 'Escape' && onClose();
    window.addEventListener('keydown', esc);
    return () => window.removeEventListener('keydown', esc);
  }, [onClose]);

  const msgs = lead.conversations ?? [];

  return (
    <aside className="fixed inset-y-0 right-0 z-20 flex w-full max-w-md flex-col border-l border-gray-200 bg-white shadow-2xl">
      <header className="flex items-start justify-between gap-4 border-b border-gray-200 px-6 py-5">
        <div className="min-w-0">
          <h2 className="truncate text-base font-semibold tracking-tight text-gray-900">
            {lead.name || 'Unnamed lead'}
          </h2>
          <p className="tnum mt-1 truncate text-sm text-gray-500">{lead.phone_number}</p>
        </div>
        <div className="flex shrink-0 items-center gap-2">
          <Badge value={lead.stage} />
          <button
            onClick={onClose}
            aria-label="Close conversation"
            className="cursor-pointer rounded-lg p-1.5 text-gray-400 transition-colors hover:bg-gray-100 hover:text-gray-900"
          >
            <X className="h-4 w-4" />
          </button>
        </div>
      </header>

      <div className="flex-1 space-y-4 overflow-y-auto bg-gray-50 px-6 py-6">
        {msgs.length === 0 && (
          <EmptyState
            icon={MessageSquare}
            title="No messages yet"
            hint="This lead hasn’t exchanged any WhatsApp messages."
          />
        )}
        {msgs.map((m) => {
          const inbound = m.direction === 'inbound';
          return (
            <div key={m.id} className={`flex flex-col ${inbound ? 'items-start' : 'items-end'}`}>
              <div
                className={`max-w-[88%] rounded-2xl px-4 py-2.5 text-sm leading-relaxed whitespace-pre-wrap ${
                  inbound
                    ? 'rounded-tl-sm border border-gray-200 bg-white text-gray-900'
                    : 'rounded-tr-sm bg-accent-600 text-white'
                }`}
              >
                {m.message_text}
              </div>
              <span className="tnum mt-1.5 px-1 text-xs text-gray-400">
                {inbound ? 'Patient' : 'Clinic'} · {when(m.created_at)}
              </span>
            </div>
          );
        })}
      </div>
    </aside>
  );
}

export function Leads() {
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
      <PageHeader
        title="Leads"
        subtitle={
          rows === null
            ? 'Loading patients…'
            : `${shown.length} of ${rows.length} ${rows.length === 1 ? 'patient' : 'patients'}`
        }
      >
        <div className="flex items-center gap-2">
          <label htmlFor="stage" className="text-xs font-medium text-gray-500">
            Stage
          </label>
          <select
            id="stage"
            className="cursor-pointer rounded-lg border border-gray-300 bg-white px-3 py-2 text-sm font-medium text-gray-700 focus:border-accent-500 focus:ring-2 focus:ring-accent-100 focus:outline-none"
            value={stage}
            onChange={(e) => setStage(e.target.value)}
          >
            <option value="">All stages</option>
            {STAGES.map((s) => (
              <option key={s} value={s}>
                {s.replace('_', ' ')}
              </option>
            ))}
          </select>
        </div>
      </PageHeader>

      <Card className="overflow-hidden">
        <Panel
          rows={rows}
          error={error}
          empty={
            <EmptyState
              icon={Users}
              title="No leads yet"
              hint="Patients appear here as soon as they message the clinic on WhatsApp."
            />
          }
        >
          {shown.length === 0 ? (
            <EmptyState
              icon={SearchX}
              title={`Nothing in “${stage.replace('_', ' ')}”`}
              hint="Try a different stage, or clear the filter to see every lead."
            />
          ) : (
            <Table
              head={
                <>
                  <TH>Patient</TH>
                  <TH>Stage</TH>
                  <TH>Source</TH>
                  <TH>Last activity</TH>
                </>
              }
            >
              {shown.map((lead) => {
                const msgs = lead.conversations ?? [];
                const selected = lead.id === openId;
                return (
                  <tr
                    key={lead.id}
                    onClick={() => setOpenId(selected ? null : lead.id)}
                    className={`cursor-pointer transition-colors ${
                      selected ? 'bg-accent-50/60' : 'hover:bg-gray-50'
                    }`}
                  >
                    <td className="px-6 py-4">
                      <div className="font-medium text-gray-900">{lead.name || 'Unnamed'}</div>
                      <div className="tnum mt-0.5 text-xs text-gray-500">{lead.phone_number}</div>
                    </td>
                    <td className="px-6 py-4">
                      <Badge value={lead.stage} />
                    </td>
                    <td className="px-6 py-4 text-sm text-gray-500">
                      {lead.source.replace(/_/g, ' ')}
                    </td>
                    <td className="tnum px-6 py-4 text-sm text-gray-500">
                      {when(msgs.at(-1)?.created_at ?? lead.created_at)}
                      <div className="mt-0.5 text-xs text-gray-400">
                        {msgs.length} {msgs.length === 1 ? 'message' : 'messages'}
                      </div>
                    </td>
                  </tr>
                );
              })}
            </Table>
          )}
        </Panel>
      </Card>

      {open && <ConversationPanel lead={open} onClose={() => setOpenId(null)} />}
    </>
  );
}
