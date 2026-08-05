/**
 * Drives the 3D graph through orbit / zoom / hover / click / isolate / path
 * against two repos, recording video so the interaction can be judged rather
 * than inferred from stills.
 *
 *   node walkthrough3d.mjs
 *
 * WebGL runs on SwiftShader (software), so frame rate here is a floor, not a
 * representative number — a real GPU is substantially smoother.
 */
import { chromium } from "playwright";
import { mkdirSync } from "node:fs";

const SHOTS = "/tmp/pathai-3d";
const VIDEOS = "/tmp/pathai-3d/video";
mkdirSync(SHOTS, { recursive: true });
mkdirSync(VIDEOS, { recursive: true });

const REPOS = [
  { id: Number(process.env.RT_ID || 28), name: "ReturnTrack", scale: "81 symbols" },
  { id: Number(process.env.KY_ID || 30), name: "ky", scale: "378 symbols" },
];

const log = (...a) => console.log("   ", ...a);

const browser = await chromium.launch({
  args: [
    "--use-gl=angle",
    "--use-angle=swiftshader",
    "--enable-unsafe-swiftshader",
    "--ignore-gpu-blocklist",
  ],
});

for (const repo of REPOS) {
  console.log(`\n${"=".repeat(70)}\n${repo.name} (${repo.scale}) — repo ${repo.id}\n${"=".repeat(70)}`);

  const context = await browser.newContext({
    viewport: { width: 1440, height: 860 },
    recordVideo: { dir: VIDEOS, size: { width: 1440, height: 860 } },
  });
  const page = await context.newPage();
  const errors = [];
  page.on("pageerror", (e) => errors.push(e.message));
  page.on("console", (m) => m.type() === "error" && errors.push(m.text()));

  const shot = async (n) => {
    await page.screenshot({ path: `${SHOTS}/${repo.name}-${n}.png` });
    log(`📸 ${repo.name}-${n}.png`);
  };

  try {
    await page.goto(`http://localhost:3000/repo/${repo.id}`, { waitUntil: "networkidle" });
    await page.waitForSelector("canvas", { timeout: 40000 });
    // Let the force simulation settle before judging anything.
    await page.waitForTimeout(9000);

    const stats = await page.locator("text=/\\d+ nodes · \\d+ edges/").first().textContent();
    log("rendered:", stats?.trim());

    // --- elevation actually varies? ------------------------------------
    const spread = await page.evaluate(async (id) => {
      const r = await fetch(`http://localhost:8000/graph/${id}?kind=calls&include_external=false&include_call_sites=false`);
      const d = await r.json();
      const cs = d.nodes.filter((n) => n.in_degree + n.out_degree > 0).map((n) => n.centrality);
      cs.sort((a, b) => a - b);
      return { n: cs.length, min: cs[0], p50: cs[Math.floor(cs.length / 2)], max: cs[cs.length - 1] };
    }, repo.id);
    log(`centrality spread: n=${spread.n} min=${spread.min} p50=${spread.p50} max=${spread.max}`);
    await shot("01-initial");

    const box = await page.locator("canvas").first().boundingBox();
    const cx = box.x + box.width / 2;
    const cy = box.y + box.height / 2;

    // --- orbit ----------------------------------------------------------
    console.log("\n[orbit] click-drag to rotate");
    await page.mouse.move(cx, cy);
    await page.mouse.down();
    for (let i = 0; i < 40; i++) {
      await page.mouse.move(cx + Math.sin(i / 6) * 320, cy - i * 3.2, { steps: 2 });
      await page.waitForTimeout(28);
    }
    await page.mouse.up();
    await page.waitForTimeout(1400);
    await shot("02-rotated");

    // --- zoom -----------------------------------------------------------
    console.log("[zoom] scroll in, then out");
    for (let i = 0; i < 14; i++) {
      await page.mouse.wheel(0, -130);
      await page.waitForTimeout(65);
    }
    await page.waitForTimeout(1000);
    await shot("03-zoomed-in");
    for (let i = 0; i < 9; i++) {
      await page.mouse.wheel(0, 150);
      await page.waitForTimeout(65);
    }
    await page.waitForTimeout(900);

    // --- reset (space) ---------------------------------------------------
    console.log("[keyboard] space to reset camera");
    await page.keyboard.press("Space");
    await page.waitForTimeout(1600);
    await shot("04-reset");

    // --- search ----------------------------------------------------------
    console.log("[search] '/' then jump to a symbol");
    await page.keyboard.press("/");
    await page.waitForTimeout(250);
    const term = repo.name === "ky" ? "delay" : "computeDeadlines";
    await page.keyboard.type(term, { delay: 55 });
    await page.waitForTimeout(600);
    const results = await page.locator("button:has-text('centrality')").count();
    log(`search "${term}" → ${results} matches`);
    await shot("05-search");
    if (results > 0) {
      await page.locator("button:has-text('centrality')").first().click();
      await page.waitForTimeout(2200);
      const panel = await page.locator("text=Explain this").isVisible().catch(() => false);
      log("node detail panel open:", panel);
      await shot("06-node-selected");
    }

    // --- isolate ---------------------------------------------------------
    console.log("[isolate] i");
    await page.keyboard.press("i");
    await page.waitForTimeout(2500);
    const iso = await page.locator("text=/isolated · /").textContent().catch(() => null);
    log("isolate:", iso?.trim() ?? "(not active)");
    await shot("07-isolated");
    await page.keyboard.press("i");
    await page.waitForTimeout(1800);

    // --- shortest path ---------------------------------------------------
    // Start node is already selected from the search step; pick the target by
    // searching too, since clicking a specific node in 3D is fiddly.
    console.log("[path] select start, then search for target");
    await page.locator("button:has-text('path')").last().click();
    await page.waitForTimeout(400);
    await page.keyboard.press("/");
    const target = repo.name === "ky" ? "Ky.create" : "buildResult";
    await page.keyboard.type(target, { delay: 45 });
    await page.waitForTimeout(700);
    if (await page.locator("button:has-text('centrality')").count()) {
      await page.locator("button:has-text('centrality')").first().click();
      await page.waitForTimeout(2400);
    }
    const pathFound = await page
      .locator("text=/path · \\d+ nodes/")
      .textContent()
      .catch(() => null);
    log("shortest path:", pathFound?.trim() ?? "(no path found)");
    await shot("08-path");

    // --- legend ----------------------------------------------------------
    const legend = await page.locator("text=height = centrality").isVisible().catch(() => false);
    log("legend visible:", legend);

    // --- chat drawer + answer-driven camera ------------------------------
    console.log("[chat] open drawer, ask, watch camera fly to cited nodes");
    await page.keyboard.press("Escape");
    await page.waitForTimeout(500);
    await page.locator("button:has-text('Ask a question')").click();
    await page.waitForTimeout(700);
    await shot("09-chat-open");

    const question =
      repo.name === "ky" ? "How does the retry logic work?" : "How are return deadlines computed?";
    await page.locator("textarea").fill(question);
    await page.locator("button:has-text('Ask')").click();
    await page.waitForSelector(".citation-chip", { timeout: 300000 });
    await page.waitForTimeout(1200);
    log("answer citations:", await page.locator(".citation-chip").count());
    await shot("10-answer");

    // Collapse chat so the camera move is visible against the graph.
    await page.locator("button:has-text('collapse')").click();
    await page.waitForTimeout(3200);
    const badge = await page.locator("text=/from last answer/").textContent().catch(() => null);
    log("highlight badge:", badge?.trim() ?? "(none)");
    await shot("11-camera-framed-answer");

    console.log("\n  console errors:", errors.length ? errors.slice(0, 5).join(" | ") : "(none)");
  } catch (err) {
    console.error(`  FAILED (${repo.name}):`, err.message);
    await shot("99-failure");
  } finally {
    await page.close();
    await context.close(); // flushes the video
    log("🎥 video written to", VIDEOS);
  }
}

await browser.close();
