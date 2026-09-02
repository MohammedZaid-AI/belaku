import { useState } from 'react';

import { supabase } from './supabase.js';
import { Button, Card, Field } from './ui.jsx';

export function Login() {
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
    <div className="flex min-h-screen items-center justify-center bg-gray-50 px-4">
      <div className="w-full max-w-sm">
        <div className="mb-8 flex flex-col items-center gap-3">
          <span className="flex h-11 w-11 items-center justify-center rounded-xl bg-accent-600 text-lg font-semibold text-white">
            B
          </span>
          <div className="text-center">
            <h1 className="text-xl font-semibold tracking-tight text-gray-900">Belaku</h1>
            <p className="mt-1 text-sm text-gray-500">Sign in to the clinic dashboard</p>
          </div>
        </div>

        <Card className="p-6">
          <form onSubmit={submit} className="flex flex-col gap-4">
            <Field
              label="Email"
              type="email"
              autoComplete="username"
              placeholder="you@clinic.com"
              value={form.email}
              onChange={(e) => setForm({ ...form, email: e.target.value })}
              required
              autoFocus
            />
            <Field
              label="Password"
              type="password"
              autoComplete="current-password"
              placeholder="••••••••"
              value={form.password}
              onChange={(e) => setForm({ ...form, password: e.target.value })}
              required
            />

            {error && (
              <p className="rounded-lg bg-red-50 px-3 py-2 text-sm text-red-700 ring-1 ring-red-100 ring-inset">
                {error}
              </p>
            )}

            <Button className="mt-1 justify-center" disabled={busy}>
              {busy ? 'Signing in…' : 'Sign in'}
            </Button>
          </form>
        </Card>

        <p className="mt-6 text-center text-xs text-gray-400">
          Staff access only. Accounts are created by an administrator.
        </p>
      </div>
    </div>
  );
}
