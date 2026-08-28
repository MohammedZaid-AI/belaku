# Belaku Dashboard

Internal admin UI for clinic staff. React + Vite + Tailwind, reading Supabase
Postgres directly with `@supabase/supabase-js` — it does **not** go through
`belaku-backend`.

Three tabs:

- **Leads** — every lead with name, phone, stage, source and last activity.
  Filter by stage; click a row to expand its full conversation history
  (patient messages left/white, clinic messages right/blue).
- **Staff Alerts** — unresolved alerts only, with a *Mark Resolved* button that
  writes `resolved = true` straight to the row. Resolving a lead's open alert is
  also what releases the agent's escalation latch, so the bot resumes handling
  that patient.
- **Appointments** — pending and confirmed appointments, soonest first.

## Environment

Copy `.env.example` to `.env` and fill in both values from your Supabase project
(Settings → API):

| Variable | What it is |
| --- | --- |
| `VITE_SUPABASE_URL` | Project URL, e.g. `https://abcd.supabase.co` |
| `VITE_SUPABASE_ANON_KEY` | Public anon key |

Vite inlines every `VITE_`-prefixed variable into the browser bundle, so the anon
key is public by design. **Enable Row Level Security before this goes near
production:** policies for the `anon` role should allow SELECT on `leads`,
`conversations`, `staff_alerts` and `appointments`, and UPDATE on
`staff_alerts.resolved` only. Without RLS, anyone who opens the page has full
read/write access to the entire patient database.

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
