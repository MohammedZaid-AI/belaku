import { createClient } from '@supabase/supabase-js';

// The anon key ships to the browser — it is public by definition. Everything this
// dashboard is allowed to see or change is therefore decided by Postgres, not by
// this file.
//
// BEFORE PRODUCTION: enable Row Level Security on leads, conversations,
// staff_alerts and appointments, and write policies for the anon role — read on
// all four, and UPDATE on staff_alerts.resolved only. Without RLS, anyone who
// opens devtools gets full read/write on the whole patient database.
const url = import.meta.env.VITE_SUPABASE_URL;
const anonKey = import.meta.env.VITE_SUPABASE_ANON_KEY;

if (!url || !anonKey) {
  throw new Error('Set VITE_SUPABASE_URL and VITE_SUPABASE_ANON_KEY in .env — see .env.example');
}

export const supabase = createClient(url, anonKey);
