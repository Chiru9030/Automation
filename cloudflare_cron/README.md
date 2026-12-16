# Cloudflare Worker Cron Trigger (`story_pipeline.yml`)

GitHub Actions `on: schedule` is best-effort and frequently delays or drops runs on free runners.
This lightweight Worker triggers `story_pipeline.yml` via GitHub's `workflow_dispatch` API on exact cron cadence (zero queue drops).

## Deploy (1-Time, Free Tier)

1. Create a GitHub **Fine-Grained Personal Access Token** scoped only to `Chiru9030/Automation` with **Actions: Read and write** permission.
2. Upload the secret & deploy from `cloudflare_cron/`:
   ```bash
   cd cloudflare_cron
   npx wrangler secret put GH_PAT
   npx wrangler deploy
   ```
3. *(Optional)* Switch between **4/day** (`"17 2,8,14,20 * * *"`) and **3/day** (`"17 2,10,18 * * *"`) in `wrangler.toml` under `[triggers].crons` and run `npx wrangler deploy`.
4. *(Optional)* Local scheduled smoke test:
   ```bash
   npx wrangler dev --test-scheduled
   curl "http://localhost:8787/__scheduled?cron=17+2+*+*+*"
   ```
