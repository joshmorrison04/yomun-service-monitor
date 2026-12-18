# YOmun service monitor

Independent public-service health checks and owner-approved outage email notifications.

This repository contains monitor source only. Financial data, recipient addresses, state, and credentials are never committed here. Delivery state and approval records live in private Supabase tables; sender and state credentials are GitHub Actions secrets. The YOmun application repository stays private.

The monitor allows a cold start, confirms sustained failure before notifying the owner, and requires a separate owner decision before notifying eligible users. Users can turn off service emails in YOmun Account settings. Public standard GitHub-hosted runners are used; no paid runner or deployment provider is required.

## Owner review

Open the owner email’s **Review user notification** link. Select **Run workflow** on `main`, choose `review`, and paste the incident ID. Read the completed run summary, then run again with `approve` or `decline` and the incident/review IDs shown. Reviews expire after fifteen minutes. Only the configured repository owner can decide. Recovery cancels pending notices. Approval records a decision; the scheduled monitor delivers eligible notices afterward.

The five-minute schedule is best effort. Resend delivery, Supabase state, and GitHub availability remain dependencies. If a provider prevents email delivery, the monitor retains the pending work with bounded, idempotent retries.

Both workflows are disabled unless the repository activation variable is enabled. Do not enable user sending until settings and review controls are verified. No pull-request workflows receive secrets.
