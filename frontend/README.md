# frontend/

React 18 + Vite + TypeScript. Scaffolded in Wave 3b (Login, Ask; Inspector/Admin views land
in Task 9), built out through Wave 6a (D3 arrives with the graph views). No UI framework —
plain CSS modules, dark-tolerant via `color-scheme: light dark`. No markdown dependency —
`AnswerView` hand-rolls the small subset the composer emits (headings, paragraphs, lists,
code fences, bold, inline code, `[n]` citation anchors).

## Run

```bash
npm install
npm run dev        # dev server on :5173; proxies API routes to http://127.0.0.1:8080 (KM_API_PORT)
npm test           # vitest (jsdom; all network mocked — no backend needed)
npm run build      # tsc --noEmit + vite build -> dist/
```

For live use, start the backend first — the `km-api` service (`sudo systemctl start
km-api.service`, binds `0.0.0.0:8080`) or a manual `uvicorn km.api.app:app --port 8080`.
The Vite dev proxy forwards the API prefixes (`API_PREFIXES` in `vite.config.ts`) to `127.0.0.1:$KM_API_PORT` — **default 8080, matching
`km-api.service`** (OI-119). To point dev at a backend on a different port, export
`KM_API_PORT` before `npm run dev`. Browser page navigations (Accept: text/html) bypass the
proxy so SPA routes like `/admin` still render the app.

> The Playwright e2e harness (`playwright.config.ts`) deliberately runs its OWN uvicorn on
> **8000** against a disposable per-run clone and forces `KM_API_PORT=8000` for its Vite
> webServer, so it never proxies to the live `km-api` on 8080. Do not "fix" a dead dev UI by
> moving `km-api` to 8000 — that collides with the harness (`reuseExistingServer:false`).

**Known dev-proxy limitation (recorded deviation, T5-F4):** the text/html bypass applies
to every proxied prefix, so typing an API URL directly into the address bar in dev (e.g.
`/derived/pages/{sha}/{page}.png` or `/traces/{id}`) serves `index.html` instead of the
resource — a browser navigation sends `Accept: text/html`. In-app requests are unaffected
(fetch/XHR send `application/json`, SSE sends `text/event-stream`, `<img>` sends image
Accepts), and production serving is not Vite. Task 10's live-wiring step must verify
through the dev proxy: SPA navigation to `/admin`, a proxied SSE `POST /ask`, and a
`/derived` page-image load via `<img>`.

**Live wiring verified (Task 10, 2026-07-10)** against uvicorn + `npm run dev`, all
through the dev proxy: SPA navigation to `/admin` with `Accept: text/html` served the
app (200); `POST /auth/login` set the `km_session` cookie and `/auth/me` resolved it;
a live SSE `POST /ask` streamed the pinned `meta` -> `final` sequence (empty dev corpus
-> the M29 corpus-does-not-contain answer, status `confirmed`); a `/derived/pages/...`
request with an image Accept reached the backend (JSON 404 for a missing image, not
`index.html` — proving the bypass only diverts text/html navigations). NOTE: Vite 6
binds the dev server to `localhost`/`::1` — use `http://localhost:5173`, not
`127.0.0.1`, or pass `--host`.

## Layout

```
src/api/       types.ts (pinned Wave 3b API contract mirrors), client.ts (fetch wrapper,
               credentials: include, 401 -> /login redirect), sse.ts (POST /ask SSE parser)
src/views/     one file per page (Login, Ask, Saved, Browse, Inspector, MyDocuments, Review, Tensions, Admin), the
               reducers beside them (askReducer.ts, convReducer.ts, reviewReducer.ts: pure state machines)
src/components AnswerView (markdown + citation chips), CitationRail (/chunks/{id}/view) and the shared parts
```

All network goes through `src/api/*` so views are testable with mocked modules.
`POST /ask` streams SSE (`meta` → `token`* → `final`); on `final` with status
`replaced`/`flagged` the Ask view swaps in the post-checked answer and shows a notice.
