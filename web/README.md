# socials web client

Vite + Preact + TypeScript (signals). Plain-CSS neumorphism design system.
Not part of the uv workspace; its own `package.json`.

## dev flow

```bash
# terminal 1: the API server
uv run socials serve            # http://127.0.0.1:8000

# terminal 2: the vite dev server (proxies /api -> :8000)
cd web && pnpm install && pnpm run dev   # http://localhost:5173
```

Point the proxy elsewhere with `SOCIALS_API_URL` at dev-server start.
Set `SOCIALS_API_KEY` in the browser console via `setApiKey(...)` when the
server runs with a bearer token (dev convenience).

## production flow

```bash
cd web && pnpm run build        # outputs web/dist
uv run socials serve            # mounts web/dist at / automatically
```

## tests

```bash
cd web && pnpm test             # vitest unit tests (API client)
```