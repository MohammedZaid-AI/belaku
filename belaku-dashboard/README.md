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
Everything is behind a staff login — see [Sign-in](#sign-in).

- **Doctors** — add a doctor (name + optional specialty) and toggle active/inactive.
  The agent only offers active doctors, and only asks the patient to choose when
  more than one is active.

## Environment

Copy `.env.example` to `.env` and fill in both values from your Supabase project
(Settings → API):

| Variable | What it is |
| --- | --- |
| `VITE_SUPABASE_URL` | Project URL, e.g. `https://abcd.supabase.co` |
| `VITE_SUPABASE_ANON_KEY` | Public anon key |

Use the **anon** key. Never put the service role key here — Vite inlines every
`VITE_`-prefixed variable into the browser bundle, so anything in this file is
readable by anyone who opens the page. That is fine for the anon key: with the RLS
policies below it reaches nothing on its own, and the real credential is the
signed-in user's token.

## Sign-in

The whole dashboard is behind a Supabase Auth email/password login. No signup, no
password reset, no roles — a session either exists or it does not. Log out from the
bottom of the sidebar.

Sessions persist across refreshes and tabs (supabase-js stores them in `localStorage`
and refreshes tokens on its own). If a token expires or is revoked, the next query
comes back 401 and the app signs out and shows the login screen rather than a wall of
permission errors.

### Creating the admin user

There is no signup flow, so create the one account by hand — **no credentials belong
in this repo**. In the Supabase dashboard:

> **Authentication → Users → Add user → Create new user**
> Enter the email and password, tick **Auto Confirm User** (there is no email
> confirmation flow here), then **Create user**.

That is the whole setup. Repeat it if you ever need a second staff login; everyone who
can sign in sees everything.

## Row Level Security

**This supersedes the earlier `to anon` policy block.** Those policies granted the
public anon key full read access to every patient record, which the login screen alone
would not have fixed — a login screen decides what gets *rendered*, RLS decides what
gets *returned*. Run this in the Supabase SQL editor:

```sql
alter table leads          enable row level security;
alter table conversations  enable row level security;
alter table staff_alerts   enable row level security;
alter table appointments   enable row level security;
alter table doctors        enable row level security;

-- supersede the old anon policies
drop policy if exists dash_read          on leads;
drop policy if exists dash_read          on conversations;
drop policy if exists dash_read          on staff_alerts;
drop policy if exists dash_read          on appointments;
drop policy if exists dash_read          on doctors;
drop policy if exists dash_resolve       on staff_alerts;
drop policy if exists dash_add_doctor    on doctors;
drop policy if exists dash_toggle_doctor on doctors;

-- the dashboard reads these five
create policy dash_read on leads         for select to authenticated using (true);
create policy dash_read on conversations for select to authenticated using (true);
create policy dash_read on staff_alerts  for select to authenticated using (true);
create policy dash_read on appointments  for select to authenticated using (true);
create policy dash_read on doctors       for select to authenticated using (true);

-- ...and writes exactly three things
create policy dash_resolve on staff_alerts for update to authenticated
  using (not resolved) with check (resolved);

-- Doctors: the tab adds them and flips `active`. Postgres has no per-column UPDATE in
-- RLS, so this also lets a signed-in user rename a doctor. Acceptable while everyone
-- with a login is clinic staff.
create policy dash_add_doctor    on doctors for insert to authenticated with check (true);
create policy dash_toggle_doctor on doctors for update to authenticated using (true) with check (true);
```

Doctors are never deleted — deactivating keeps their past appointments intact and just
stops the agent offering them — so there is deliberately no delete policy. `stage_audit`
is deliberately left with RLS on and no policy at all: no dashboard access whatsoever,
which is what an audit log wants.

### What the anon key can reach after this: nothing

Verified against the live database by running each statement as each role. Logged out,
the browser holds only the anon key, and:

| Operation | anon (logged out) | authenticated |
| --- | --- | --- |
| read leads / conversations / alerts / appointments / doctors | **0 rows** | full |
| insert a doctor or a lead | **error** — violates RLS policy | doctor yes, lead no |
| update a doctor, resolve an alert | **0 rows changed** | works |
| delete anything | **0 rows changed** | 0 rows changed |

Two shapes of refusal, both safe, worth knowing apart when reading logs: `INSERT` raises
`new row violates row-level security policy`, while `SELECT`/`UPDATE`/`DELETE` are
*filtered* — they return HTTP 200 having matched zero rows, because RLS removes the rows
before the statement sees them. So a logged-out write does not error, but it also cannot
read, change, or delete a single row.

The backend is unaffected: it connects as `postgres`, which has `BYPASSRLS`.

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
