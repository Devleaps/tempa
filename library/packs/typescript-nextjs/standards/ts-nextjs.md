---
description: Next.js with the App Router, server components and a backend-for-frontend
---

# Next.js App Router

## Structure

- App Router (`app/`), server components by default. Add `"use client"` only to the leaf components that need
  state, effects or browser APIs, and pass them serialisable props.
- Route handlers (`app/api/.../route.ts`) and server actions are the only server entry points. Each one
  validates its input (Zod), authenticates the user and authorizes the action, even when the UI already
  hides the button.
- `loading.tsx`, `error.tsx` and `not-found.tsx` per segment where the user would otherwise see nothing.
- Keep business logic out of `app/`: modules that import nothing from Next, called by routes and server
  actions, so they can be tested and reused.

## Data

- **The browser never talks to a backend or a third party directly.** It calls same-origin route handlers
  that add the user's token on the server; the browser never sees the backend's address or a token.
- Fetch on the server where possible; be explicit about caching (`cache`, `revalidate`, `dynamic`) instead
  of relying on defaults that change between versions.
- Client-side server state goes through one data library (for example TanStack Query): invalidate after a
  mutation, roll back optimistic updates on error.
- One typed API client that parses every response with its schema; a mismatch is a bug, not something to
  cast away.

## Security

- Secrets only in server code and server environment variables, never in `NEXT_PUBLIC_*` or a client
  component.
- Session cookies are `HttpOnly`, `Secure`, `SameSite=Lax` (or stricter) and signed; the app refuses to start
  in production without its session secret.
- Set security headers (Content-Security-Policy, `frame-ancestors`, `Referrer-Policy`) in `next.config` or
  middleware; middleware is not the only authorization check.
- Escape anything from outside; `dangerouslySetInnerHTML` only with sanitised input and a comment why.

## Build and run

- Self-host fonts (`next/font/local`) so builds do not depend on a download.
- `output: "standalone"` for container images; run as a non-root user.
- `next build` passes without type or lint errors being ignored (`ignoreBuildErrors` stays off).
