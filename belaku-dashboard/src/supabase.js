import { createClient } from '@supabase/supabase-js';

// The anon key ships to the browser — it is public by definition. It is not a
// credential: on its own it now reaches nothing, because every policy is granted to
// `authenticated`, so the real boundary is the signed-in user's JWT. The login screen
// in App.jsx only decides what gets *rendered*; Postgres decides what gets *returned*.
// See the RLS block in README.md.
//
// No options object on purpose: supabase-js defaults to persistSession: true and
// autoRefreshToken: true, which is what keeps a refresh from logging the operator out.
// Do not pass `auth: {...}` here without preserving both.
const url = import.meta.env.VITE_SUPABASE_URL;
const anonKey = import.meta.env.VITE_SUPABASE_ANON_KEY;

if (!url || !anonKey) {
  throw new Error('Set VITE_SUPABASE_URL and VITE_SUPABASE_ANON_KEY in .env — see .env.example');
}

export const supabase = createClient(url, anonKey);
