/**
 * Drives a real browser through the full Path AI session and screenshots
 * each step, so the UI is verified visually rather than by DOM grep.
 *
 *   node walkthrough.mjs
 */
import { chromium } from "playwright";
import { mkdirSync } from "node:fs";

const OUT = process.env.SHOT_DIR || "/tmp/pathai-shots";
mkdirSync(OUT, { recursive: true });

const log = (...a) => console.log("  ", ...a);

const browser = await chromium.launch();
const page = await browser.newPage({ viewport: { width: 1600, height: 950 } });

const consoleErrors = [];
page.on("console", (m) => {
  if (m.type() === "error") consoleErrors.push(m.text());
});
page.on("pageerror", (e) => consoleErrors.push(`pageerror: ${e.message}`));

async function shot(name) {
  await page.screenshot({ path: `${OUT}/${name}.png`, fullPage: false });
  log(`📸 ${name}.png`);
}

try {
  // --- 1. Landing -----------------------------------------------------------
  console.log("\n[1] Landing page");
  await page.goto("http://localhost:3000/", { waitUntil: "networkidle" });
  log("title:", await page.title());
  log("ingest button:", await page.locator("button:has-text('Ingest repository')").isVisible());
  const ingested = await page.locator("text=Already ingested").isVisible().catch(() => false);
  log("shows previously ingested repos:", ingested);
  await shot("01-landing");

  // --- 2. Workspace ---------------------------------------------------------
  console.log("\n[2] Workspace + graph");
  await page.goto("http://localhost:3000/repo/26", { waitUntil: "networkidle" });
  await page.waitForSelector(".react-flow__node", { timeout: 25000 });
  const nodeCount = await page.locator(".react-flow__node").count();
  const edgeCount = await page.locator(".react-flow__edge").count();
  log(`graph rendered: ${nodeCount} nodes, ${edgeCount} edges`);
  await shot("02-workspace-calls");

  // --- 3. Graph mode toggle -------------------------------------------------
  console.log("\n[3] Toggle calls -> imports");
  const graphPane = page.locator("section").last();
  await graphPane.locator("button", { hasText: /^imports$/ }).click();
  await page.waitForTimeout(2500);
  log("nodes after toggle:", await page.locator(".react-flow__node").count());
  await shot("03-imports-mode");
  await graphPane.locator("button", { hasText: /^calls$/ }).click();
  await page.waitForTimeout(2000);

  // --- 4. Click a graph node -> seeds a question ----------------------------
  console.log("\n[4] Click a graph node");
  await page.locator(".react-flow__node").nth(3).click();
  await page.waitForTimeout(600);
  const seeded = await page.locator("textarea").inputValue();
  log("composer seeded with:", seeded.slice(0, 90) + (seeded.length > 90 ? "…" : ""));
  await shot("04-node-click-seeds-question");

  // --- 5. Ask a semantic question ------------------------------------------
  console.log("\n[5] Ask a question");
  await page.waitForFunction(
    () => !document.querySelector("textarea")?.disabled,
    null,
    { timeout: 300000 }
  );
  await page.locator("textarea").fill("How does authentication work?");
  await page.locator("button:has-text('Ask')").click();
  await page.waitForSelector(".citation-chip", { timeout: 240000 });
  await page.waitForTimeout(1500);
  const chips = await page.locator(".citation-chip").count();
  const lowChips = await page.locator(".citation-chip-low").count();
  log(`answer rendered: ${chips} citation chips (${lowChips} low-confidence)`);
  const highlighted = await page.locator("text=/from last answer/").isVisible().catch(() => false);
  log("graph highlight badge visible:", highlighted);
  await shot("05-answer-with-citations");

  // --- 6. "how I got this" --------------------------------------------------
  console.log("\n[6] Retrieval trace");
  await page.locator("button:has-text('how I got this')").first().click();
  await page.waitForTimeout(400);
  await shot("06-retrieval-trace");

  // --- 7. Click a citation -> source drawer ---------------------------------
  console.log("\n[7] Citation drill-down");
  await page.locator(".citation-chip").first().click();
  await page.waitForSelector("aside", { timeout: 20000 });
  await page.waitForTimeout(1200);
  const drawerLines = await page.locator("aside pre > div").count();
  log(`source drawer open: ${drawerLines} lines rendered`);
  await shot("07-source-drawer");
  await page.keyboard.press("Escape");
  await page.waitForTimeout(400);

  // --- 8. Follow-up question ------------------------------------------------
  console.log("\n[8] Follow-up with history");
  // The composer is disabled while a request is in flight — wait it out rather
  // than racing it, which is exactly what a user would experience.
  await page.waitForFunction(
    () => !document.querySelector("textarea")?.disabled,
    null,
    { timeout: 300000 }
  );
  await page.locator("textarea").fill("What calls requireOwnedItem?");
  await page.locator("button:has-text('Ask')").click();
  await page.waitForTimeout(2000);
  await page.waitForFunction(
    () => !document.querySelector("textarea")?.disabled,
    null,
    { timeout: 300000 }
  );
  await page.waitForTimeout(1200);
  const allChips = await page.locator(".citation-chip").count();
  log(`total citation chips after follow-up: ${allChips}`);
  await shot("08-followup");

  console.log("\n=== console errors ===");
  console.log(consoleErrors.length ? consoleErrors.slice(0, 8).join("\n") : "  (none)");
} catch (err) {
  console.error("\nWALKTHROUGH FAILED:", err.message);
  await shot("99-failure");
  process.exitCode = 1;
} finally {
  await browser.close();
}
