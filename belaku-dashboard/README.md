# Belaku Dashboard

Internal admin UI for clinic staff. React + Vite + Tailwind, reading Supabase
Postgres directly with `@supabase/supabase-js` — it does **not** go through
`belaku-backend`.

Sidebar nav, three pages, each with its own loading and empty state:

- **Leads** — every lead with name, phone, stage, source and last activity.
  Filter by stage; click a row to open a side panel with that lead's full
  conversation history, oldest first (patient messages left/white, clinic
  messages right/blue). Esc or × closes it.
- **Staff Alerts** — unresolved alerts only, newest first, with a *Mark Resolved*
  button that writes `resolved = true` straight to the row. Resolving a lead's
  open alert is also what releases the agent's escalation latch, so the bot
  resumes handling that patient.
- **Appointments** — pending and confirmed appointments, soonest first.

## Environment

Copy `.env.example` to `.env` and fill in both values from your Supabase project
(Settings → API):

| Variable | What it is |
| --- | --- |
| `VITE_SUPABASE_URL` | Project URL, e.g. `https://abcd.supabase.co` |
| `VITE_SUPABASE_ANON_KEY` | Public anon key |

Use the **anon** key. Never put the service role key here — Vite inlines every
`VITE_`-prefixed variable into the browser bundle, so anything in this file is
readable by anyone who opens the page.

## ⚠ RLS is not configured yet

There are no `ALTER TABLE … ENABLE ROW LEVEL SECURITY` or `CREATE POLICY`
statements anywhere in `belaku-backend/migrations/`. Until that changes, the anon
key grants **public read and write access to the entire patient database** —
names, phone numbers, and every WhatsApp message — to anyone who finds the URL.

Run this in the Supabase SQL editor before deploying anywhere reachable:

```sql
alter table leads          enable row level security;
alter table conversations  enable row level security;
alter table staff_alerts   enable row level security;
alter table appointments   enable row level security;

-- the dashboard reads these four
create policy dash_read on leads         for select to anon using (true);
create policy dash_read on conversations for select to anon using (true);
create policy dash_read on staff_alerts  for select to anon using (true);
create policy dash_read on appointments  for select to anon using (true);

-- ...and writes exactly one thing
create policy dash_resolve on staff_alerts for update to anon
  using (not resolved) with check (resolved);
```

`stage_audit` is deliberately left without a policy: RLS on with no policy means
no anon access at all, which is what an audit log wants.

That still leaves reads open to anyone with the URL. Real access control means
Supabase Auth and swapping `to anon` for `to authenticated` — worth doing before
this is exposed outside the clinic's own network.

## Run it

Locally:

```bash
npm install
npm run dev          # http://localhost:5173
```

With the rest of the stack:

```bash
docker compose up --build dashboard
```

Same port either way. The container runs the Vite dev server with the source
bind-mounted, so edits hot-reload; `.env` is loaded via `env_file`, and changing
it needs a container restart because Vite reads it at startup.
