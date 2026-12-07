# Outreach dashboard

```bash
# repo root: build the dev database from fake leads
sqlite3 local.db < db/schema.sql && sqlite3 local.db < db/seed.sql
cd web && npm i && npm run dev     # http://localhost:3000
npm test                           # logic and DB transitions
```

Env (all optional locally):

| var | default | |
|---|---|---|
| `DATABASE_URL` | `file:../local.db` | Turso: `libsql://…` |
| `DATABASE_AUTH_TOKEN` | — | Turso token |
| `DASHBOARD_PASSWORD` | — | Basic auth (any username). Required on Vercel |
| `REFERRAL_URL` | `https://console.nace.ai` | where `/r/<token>` redirects |
| `PUBLIC_BASE_URL` | `http://localhost:3000` | link shown in template preview |
