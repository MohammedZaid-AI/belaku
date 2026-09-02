import { useEffect, useState } from 'react';

import { Appointments } from './Appointments.jsx';
import { Doctors } from './Doctors.jsx';
import { Leads } from './Leads.jsx';
import { Login } from './Login.jsx';
import { PAGES, Sidebar } from './Sidebar.jsx';
import { StaffAlerts } from './StaffAlerts.jsx';
import { supabase } from './supabase.js';
import { LoadingState } from './ui.jsx';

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

const VIEWS = {
  Leads,
  'Staff Alerts': StaffAlerts,
  Appointments,
  Doctors,
};

export default function App() {
  const session = useSession();
  const [page, setPage] = useState(PAGES[0].name);

  if (session === undefined) {
    return (
      <div className="flex min-h-screen items-center justify-center bg-gray-50">
        <LoadingState label="Checking your session…" />
      </div>
    );
  }
  // Nothing below this line renders without a session, and RLS refuses the data anyway.
  if (session === null) return <Login />;

  const View = VIEWS[page];

  return (
    <div className="flex min-h-screen bg-gray-50 text-gray-900">
      <Sidebar page={page} setPage={setPage} email={session.user.email} />
      <main className="min-w-0 flex-1 px-10 py-9">
        {/* Remount on page change so each view refetches when you come back to it. */}
        <div className="mx-auto max-w-6xl">
          <View key={page} />
        </div>
      </main>
    </div>
  );
}
