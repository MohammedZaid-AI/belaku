import { Loader2 } from 'lucide-react';
import { useCallback, useEffect, useState } from 'react';

import { supabase } from './supabase.js';

/**
 * A token that expired or was revoked server-side surfaces as a PostgREST 401, not as
 * a client auth event — so sign out explicitly and let the login screen take over,
 * rather than showing the operator a wall of permission errors.
 */
export function signOutIfUnauthorized(error) {
  if (error && (error.status === 401 || error.code === 'PGRST301')) supabase.auth.signOut();
  return error;
}

/** One query, three states. Saves repeating loading/empty handling in every page. */
export function useRows(query, deps = []) {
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

export const when = (ts) => (ts ? new Date(ts).toLocaleString() : '—');

/* ---------------------------------------------------------------- primitives */

export function PageHeader({ title, subtitle, children }) {
  return (
    <header className="mb-8 flex flex-wrap items-end justify-between gap-4">
      <div>
        <h1 className="text-2xl font-semibold tracking-tight text-gray-900">{title}</h1>
        {subtitle && <p className="mt-1.5 text-sm text-gray-500">{subtitle}</p>}
      </div>
      {children}
    </header>
  );
}

/** A distinct surface: white on the gray page ground, hairline border, soft lift. */
export function Card({ children, className = '', ...rest }) {
  return (
    <div
      className={`rounded-xl border border-gray-200 bg-white shadow-[0_1px_2px_rgba(16,24,40,0.04),0_1px_3px_rgba(16,24,40,0.06)] ${className}`}
      {...rest}
    >
      {children}
    </div>
  );
}

export function CardHeader({ title, hint }) {
  return (
    <div className="flex items-baseline justify-between gap-3 border-b border-gray-200 px-6 py-4">
      <h2 className="text-sm font-semibold tracking-tight text-gray-900">{title}</h2>
      {hint && <span className="text-xs text-gray-400">{hint}</span>}
    </div>
  );
}

export function Button({ variant = 'primary', className = '', children, ...rest }) {
  const styles = {
    primary:
      'bg-accent-600 text-white hover:bg-accent-700 disabled:bg-accent-600/50 shadow-[0_1px_2px_rgba(16,24,40,0.08)]',
    secondary: 'border border-gray-300 bg-white text-gray-700 hover:bg-gray-50 hover:text-gray-900',
    ghost: 'text-gray-500 hover:bg-gray-100 hover:text-gray-900',
  }[variant];
  return (
    <button
      className={`inline-flex cursor-pointer items-center gap-1.5 rounded-lg px-3 py-2 text-sm font-medium transition-colors disabled:cursor-not-allowed ${styles} ${className}`}
      {...rest}
    >
      {children}
    </button>
  );
}

export function Field({ label, hint, className = '', ...rest }) {
  return (
    <label className={`flex flex-col gap-1.5 ${className}`}>
      <span className="text-xs font-medium text-gray-700">{label}</span>
      <input
        className="rounded-lg border border-gray-300 bg-white px-3 py-2 text-sm text-gray-900 placeholder:text-gray-400 focus:border-accent-500 focus:ring-2 focus:ring-accent-100 focus:outline-none"
        {...rest}
      />
      {hint && <span className="text-xs text-gray-400">{hint}</span>}
    </label>
  );
}

/* -------------------------------------------------------------------- badges */

// One tint per stage. A dot plus a soft background reads as a status at a glance in a
// way coloured text alone never does, and stays legible when rows are scanned quickly.
const STAGE_TONES = {
  new: ['bg-slate-50 text-slate-700 ring-slate-200', 'bg-slate-400'],
  contacted: ['bg-sky-50 text-sky-700 ring-sky-200', 'bg-sky-500'],
  qualified: ['bg-amber-50 text-amber-800 ring-amber-200', 'bg-amber-500'],
  follow_up: ['bg-violet-50 text-violet-700 ring-violet-200', 'bg-violet-500'],
  booked: ['bg-emerald-50 text-emerald-700 ring-emerald-200', 'bg-emerald-500'],
  visited: ['bg-teal-50 text-teal-700 ring-teal-200', 'bg-teal-500'],
  lost: ['bg-red-50 text-red-700 ring-red-200', 'bg-red-500'],
  closed: ['bg-gray-100 text-gray-600 ring-gray-200', 'bg-gray-400'],
  // appointment statuses reuse the same vocabulary
  pending: ['bg-amber-50 text-amber-800 ring-amber-200', 'bg-amber-500'],
  confirmed: ['bg-emerald-50 text-emerald-700 ring-emerald-200', 'bg-emerald-500'],
  active: ['bg-emerald-50 text-emerald-700 ring-emerald-200', 'bg-emerald-500'],
  inactive: ['bg-gray-100 text-gray-600 ring-gray-200', 'bg-gray-400'],
};

export function Badge({ value, children }) {
  const [tint, dot] = STAGE_TONES[value] ?? STAGE_TONES.closed;
  return (
    <span
      className={`inline-flex items-center gap-1.5 rounded-full px-2.5 py-1 text-xs font-medium ring-1 ring-inset whitespace-nowrap ${tint}`}
    >
      <span className={`h-1.5 w-1.5 rounded-full ${dot}`} />
      {children ?? String(value).replace('_', ' ')}
    </span>
  );
}

/* -------------------------------------------------- loading / empty / error */

export function EmptyState({ icon: Icon, title, hint }) {
  return (
    <div className="flex flex-col items-center px-6 py-16 text-center">
      <div className="mb-4 flex h-11 w-11 items-center justify-center rounded-full bg-gray-100">
        <Icon className="h-5 w-5 text-gray-400" strokeWidth={1.75} />
      </div>
      <p className="text-sm font-medium text-gray-900">{title}</p>
      {hint && <p className="mt-1 max-w-xs text-sm text-gray-500">{hint}</p>}
    </div>
  );
}

export function LoadingState({ label = 'Loading…' }) {
  return (
    <div className="flex flex-col items-center px-6 py-16 text-center">
      <Loader2 className="mb-3 h-5 w-5 animate-spin text-accent-600" />
      <p className="text-sm text-gray-500">{label}</p>
    </div>
  );
}

/** Loading / error / empty. Children render only when there is something to show. */
export function Panel({ rows, error, empty, children }) {
  if (error) {
    return (
      <div className="px-6 py-12 text-center">
        <p className="text-sm font-medium text-red-700">Couldn’t load this</p>
        <p className="mt-1 text-sm text-gray-500">{error.message}</p>
      </div>
    );
  }
  if (rows === null) return <LoadingState />;
  if (rows.length === 0) return empty;
  return children;
}

/* -------------------------------------------------------------------- table */

export function TH({ children, className = '' }) {
  return (
    <th
      className={`px-6 py-3 text-left text-xs font-semibold tracking-wide text-gray-500 uppercase ${className}`}
    >
      {children}
    </th>
  );
}

export function Table({ head, children }) {
  return (
    <div className="overflow-x-auto">
      <table className="w-full border-collapse text-sm">
        <thead className="border-b border-gray-200 bg-gray-50/70">
          <tr>{head}</tr>
        </thead>
        <tbody className="divide-y divide-gray-100">{children}</tbody>
      </table>
    </div>
  );
}
