import { CalendarDays, LogOut, Stethoscope, TriangleAlert, Users } from 'lucide-react';

import { supabase } from './supabase.js';

export const PAGES = [
  { name: 'Leads', icon: Users },
  { name: 'Staff Alerts', icon: TriangleAlert },
  { name: 'Appointments', icon: CalendarDays },
  { name: 'Doctors', icon: Stethoscope },
];

export function Sidebar({ page, setPage, email }) {
  return (
    <nav className="flex w-64 shrink-0 flex-col border-r border-gray-200 bg-white">
      <div className="flex items-center gap-2.5 px-6 py-6">
        <span className="flex h-8 w-8 items-center justify-center rounded-lg bg-accent-600 text-sm font-semibold text-white">
          B
        </span>
        <div className="leading-tight">
          <p className="text-sm font-semibold tracking-tight text-gray-900">Belaku</p>
          <p className="text-xs text-gray-500">Clinic admin</p>
        </div>
      </div>

      <div className="flex flex-col gap-1 px-3">
        {PAGES.map(({ name, icon: Icon }) => {
          const active = page === name;
          return (
            <button
              key={name}
              onClick={() => setPage(name)}
              aria-current={active ? 'page' : undefined}
              className={`flex cursor-pointer items-center gap-3 rounded-lg px-3 py-2.5 text-sm font-medium transition-colors ${
                active
                  ? 'bg-accent-50 text-accent-700'
                  : 'text-gray-600 hover:bg-gray-50 hover:text-gray-900'
              }`}
            >
              <Icon
                className={`h-4 w-4 ${active ? 'text-accent-600' : 'text-gray-400'}`}
                strokeWidth={2}
              />
              {name}
            </button>
          );
        })}
      </div>

      <div className="mt-auto border-t border-gray-200 p-3">
        <p className="truncate px-3 pt-1 pb-2 text-xs text-gray-500" title={email}>
          {email}
        </p>
        <button
          onClick={() => supabase.auth.signOut()}
          className="flex w-full cursor-pointer items-center gap-3 rounded-lg px-3 py-2.5 text-sm font-medium text-gray-600 transition-colors hover:bg-gray-50 hover:text-gray-900"
        >
          <LogOut className="h-4 w-4 text-gray-400" strokeWidth={2} />
          Log out
        </button>
      </div>
    </nav>
  );
}
