import { CalendarCheck } from 'lucide-react';

import { supabase } from './supabase.js';
import { Badge, Card, EmptyState, PageHeader, Panel, TH, Table, useRows } from './ui.jsx';

/** Split so the day reads as a heading and the time as the detail under it. */
function SlotTime({ iso }) {
  const d = new Date(iso);
  return (
    <div className="tnum">
      <div className="font-medium text-gray-900">
        {d.toLocaleDateString(undefined, { weekday: 'short', day: 'numeric', month: 'short' })}
      </div>
      <div className="mt-0.5 text-xs text-gray-500">
        {d.toLocaleTimeString(undefined, { hour: 'numeric', minute: '2-digit' })}
      </div>
    </div>
  );
}

export function Appointments() {
  const [rows, error] = useRows(
    () =>
      supabase
        .from('appointments')
        .select('id,doctor_name,slot_time,status,leads(name,phone_number)')
        .in('status', ['pending', 'confirmed'])
        .order('slot_time', { ascending: true }),
    [],
  );

  const count = rows?.length ?? 0;

  return (
    <>
      <PageHeader
        title="Appointments"
        subtitle={
          rows === null
            ? 'Loading schedule…'
            : `${count} upcoming ${count === 1 ? 'appointment' : 'appointments'}`
        }
      />

      <Card className="overflow-hidden">
        <Panel
          rows={rows}
          error={error}
          empty={
            <EmptyState
              icon={CalendarCheck}
              title="Nothing booked yet"
              hint="Confirmed and pending appointments show up here, soonest first."
            />
          }
        >
          <Table
            head={
              <>
                <TH>When</TH>
                <TH>Patient</TH>
                <TH>Doctor</TH>
                <TH>Status</TH>
              </>
            }
          >
            {(rows ?? []).map((a) => (
              <tr key={a.id} className="transition-colors hover:bg-gray-50">
                <td className="px-6 py-4">
                  <SlotTime iso={a.slot_time} />
                </td>
                <td className="px-6 py-4">
                  <div className="font-medium text-gray-900">{a.leads?.name || 'Unnamed'}</div>
                  <div className="tnum mt-0.5 text-xs text-gray-500">{a.leads?.phone_number}</div>
                </td>
                <td className="px-6 py-4 text-sm text-gray-700">{a.doctor_name}</td>
                <td className="px-6 py-4">
                  <Badge value={a.status} />
                </td>
              </tr>
            ))}
          </Table>
        </Panel>
      </Card>
    </>
  );
}
