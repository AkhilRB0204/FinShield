# FinShield frontend

Vite + React, plain CSS. Read [DESIGN.md](DESIGN.md) before building anything.

```bash
npm install
cp .env.example .env.local   # points the proxy at a local API on :8000
npm run dev
```

The page calls the API through `/api` on its own origin. On Vercel that is the proxy function in
`api/proxy.js`; locally the dev server runs the same handler. It reads `FINSHIELD_API_URL` and
`FINSHIELD_API_KEY` on the server only, so no key is ever in the page (see the root README).
