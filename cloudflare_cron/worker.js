/**
 * Cloudflare Worker Cron Trigger -> GitHub Actions workflow_dispatch
 * Eliminates GitHub Actions schedule drops/delays for story_pipeline.yml.
 */

async function dispatchStoryPipeline(env, triggerSource) {
  const token = (env.GH_PAT || "").trim();
  if (!token) {
    throw new Error("Missing GH_PAT Worker secret (set via `wrangler secret put GH_PAT`).");
  }

  const owner = env.GITHUB_OWNER || "Chiru9030";
  const repo = env.GITHUB_REPO || "Automation";
  const workflow = env.GITHUB_WORKFLOW || "story_pipeline.yml";
  const ref = env.GITHUB_REF || "main";
  const url = `https://api.github.com/repos/${owner}/${repo}/actions/workflows/${workflow}/dispatches`;

  const response = await fetch(url, {
    method: "POST",
    headers: {
      Accept: "application/vnd.github+json",
      Authorization: `Bearer ${token}`,
      "X-GitHub-Api-Version": "2022-11-28",
      "User-Agent": "Automation-Cloudflare-Cron/1.0",
      "Content-Type": "application/json",
    },
    body: JSON.stringify({
      ref,
      inputs: {
        video_mode: "i2v",
        privacy_status: "public",
      },
    }),
  });

  if (!response.ok) {
    const errText = await response.text();
    throw new Error(`GitHub dispatch failed (${response.status}): ${errText.slice(0, 300)}`);
  }

  console.log(`Dispatched ${owner}/${repo}/${workflow}@${ref} (cron=${triggerSource}, status=${response.status})`);
}

export default {
  async scheduled(controller, env, ctx) {
    ctx.waitUntil(dispatchStoryPipeline(env, controller.cron || "manual"));
  },

  async fetch(request, env) {
    const url = new URL(request.url);
    if (url.pathname === "/health" || url.pathname === "/") {
      return Response.json({
        ok: true,
        worker: "automation-story-cron",
        workflow: `${env.GITHUB_OWNER || "Chiru9030"}/${env.GITHUB_REPO || "Automation"}/${env.GITHUB_WORKFLOW || "story_pipeline.yml"}`,
        configured: Boolean((env.GH_PAT || "").trim()),
      });
    }
    return new Response("Not Found", { status: 404 });
  },
};
