import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { createMockServer } from "../mock/server.mjs";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const DEFAULT_EDGE_PATHS = [
  "C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe",
  "C:\\Program Files\\Microsoft\\Edge\\Application\\msedge.exe",
];

function findEdge() {
  for (const p of DEFAULT_EDGE_PATHS) {
    if (fs.existsSync(p)) return p;
  }
  throw new Error("Microsoft Edge executable not found");
}

function parseArgs() {
  const args = process.argv.slice(2);
  let screenshotsDir = null;
  for (let i = 0; i < args.length; i++) {
    if (args[i] === "--screenshots-dir" && args[i + 1]) {
      screenshotsDir = path.resolve(args[i + 1]);
      i++;
    }
  }
  return { screenshotsDir };
}

class CdpClient {
  constructor(wsUrl) {
    this.ws = new WebSocket(wsUrl);
    this.nextId = 1;
    this.pending = new Map();
    this.listeners = new Map();
    this.ready = new Promise((resolve, reject) => {
      this.ws.addEventListener("open", () => resolve());
      this.ws.addEventListener("error", (err) => reject(err));
    });
    this.ws.addEventListener("message", (ev) => {
      const msg = JSON.parse(String(ev.data));
      if (msg.id) {
        const entry = this.pending.get(msg.id);
        if (entry) {
          this.pending.delete(msg.id);
          if (msg.error) entry.reject(new Error(msg.error.message || JSON.stringify(msg.error)));
          else entry.resolve(msg.result);
        }
      } else if (msg.method) {
        const set = this.listeners.get(msg.method);
        if (set) {
          for (const fn of set) fn(msg.params);
        }
      }
    });
  }

  on(method, fn) {
    let set = this.listeners.get(method);
    if (!set) {
      set = new Set();
      this.listeners.set(method, set);
    }
    set.add(fn);
  }

  async send(method, params = {}) {
    await this.ready;
    const id = this.nextId++;
    const p = new Promise((resolve, reject) => {
      this.pending.set(id, { resolve, reject });
    });
    this.ws.send(JSON.stringify({ id, method, params }));
    return p;
  }

  async eval(expression) {
    const res = await this.send("Runtime.evaluate", {
      expression,
      awaitPromise: true,
      returnByValue: true,
    });
    if (res.exceptionDetails) {
      throw new Error(
        res.exceptionDetails.exception?.description || res.exceptionDetails.text || "JS evaluation failed",
      );
    }
    return res.result?.value;
  }

  async waitFor(predicateExpr, timeoutMs = 8000, label = predicateExpr) {
    const deadline = Date.now() + timeoutMs;
    while (Date.now() < deadline) {
      const ok = await this.eval(`Boolean(${predicateExpr})`);
      if (ok) return;
      await sleep(50);
    }
    throw new Error(`Timed out waiting for: ${label}`);
  }

  async screenshot(filePath) {
    if (!filePath) return;
    const { data } = await this.send("Page.captureScreenshot", { format: "png" });
    fs.mkdirSync(path.dirname(filePath), { recursive: true });
    fs.writeFileSync(filePath, Buffer.from(data, "base64"));
  }

  close() {
    try {
      this.ws.close();
    } catch {
      // ignore
    }
  }
}

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function launchEdge() {
  const edgePath = findEdge();
  const userDataDir = fs.mkdtempSync(path.join(os.tmpdir(), "nexus2-edge-"));
  const proc = spawn(
    edgePath,
    [
      "--headless=new",
      "--disable-gpu",
      "--no-first-run",
      "--no-default-browser-check",
      "--disable-extensions",
      "--remote-debugging-port=0",
      `--user-data-dir=${userDataDir}`,
      "about:blank",
    ],
    { stdio: ["ignore", "pipe", "pipe"] },
  );

  let stderr = "";
  const wsBrowserUrl = await new Promise((resolve, reject) => {
    const timer = setTimeout(() => reject(new Error(`Edge did not start:\n${stderr}`)), 15_000);
    proc.stderr.on("data", (chunk) => {
      stderr += chunk.toString("utf-8");
      const m = /DevTools listening on (ws:\/\/[^\s]+)/.exec(stderr);
      if (m) {
        clearTimeout(timer);
        resolve(m[1]);
      }
    });
    proc.once("exit", (code) => {
      clearTimeout(timer);
      reject(new Error(`Edge exited early (${code}):\n${stderr}`));
    });
  });

  const debugPort = new URL(wsBrowserUrl).port;
  const targets = await (await fetch(`http://127.0.0.1:${debugPort}/json/list`)).json();
  const pageTarget = targets.find((t) => t.type === "page") ?? targets[0];
  assert(pageTarget?.webSocketDebuggerUrl, "No page target found in Edge");

  return {
    wsUrl: pageTarget.webSocketDebuggerUrl,
    cleanup: () => {
      try {
        proc.kill();
      } catch {
        // ignore
      }
      try {
        fs.rmSync(userDataDir, { recursive: true, force: true });
      } catch {
        // ignore
      }
    },
  };
}

async function runApiSecurityChecks(baseUrl, port) {
  // 1. Missing Bearer token -> 401
  const r401 = await fetch(`${baseUrl}/api/state`);
  assert.equal(r401.status, 401, "Unauthenticated /api/state must return 401");

  // 2. Foreign Origin -> 403
  const rOrigin = await fetch(`${baseUrl}/api/state`, {
    headers: { Origin: "https://evil.example" },
  });
  assert.equal(rOrigin.status, 403, "Foreign Origin must return 403");

  // 3. Handshake + missing X-User-Key on user-only endpoint -> 403
  const hs = await (await fetch(`${baseUrl}/__mock__/handshake`, { method: "POST" })).json();
  const rNoUserKey = await fetch(`${baseUrl}/api/permissions/perm-1`, {
    method: "POST",
    headers: {
      Authorization: `Bearer ${hs.key}`,
      "Content-Type": "application/json",
    },
    body: JSON.stringify({ answer: "once" }),
  });
  assert.equal(rNoUserKey.status, 403, "Missing X-User-Key on permission endpoint must return 403");

  // 4. Static page has strict CSP without requiring auth
  const rPage = await fetch(`${baseUrl}/`);
  assert.equal(rPage.status, 200, "Root page must return 200 without auth");
  const csp = rPage.headers.get("content-security-policy") || "";
  assert(csp.includes("script-src 'self'"), `Expected strict CSP, got: ${csp}`);
  assert(port > 0);
}

async function main() {
  const { screenshotsDir } = parseArgs();
  const mock = createMockServer({ port: 0 });
  const { port, url } = await mock.start();
  const auditUserKey = mock.getUserKeyForAuditOnly();
  const results = [];

  let edge = null;
  let cdp = null;

  try {
    await runApiSecurityChecks(url, port);
    results.push("API security checks (401/403/Origin/X-User-Key/CSP): PASS");

    edge = await launchEdge();
    cdp = new CdpClient(edge.wsUrl);
    await cdp.send("Page.enable");
    await cdp.send("Runtime.enable");
    await cdp.send("Emulation.setDeviceMetricsOverride", {
      width: 1280,
      height: 800,
      deviceScaleFactor: 1,
      mobile: false,
    });

    const pageErrors = [];
    const consoleLogs = [];
    cdp.on("Runtime.exceptionThrown", (p) => {
      pageErrors.push(p.exceptionDetails?.exception?.description || p.exceptionDetails?.text || "exception");
    });
    cdp.on("Runtime.consoleAPICalled", (p) => {
      consoleLogs.push(p.args.map((a) => String(a.value ?? a.description ?? "")).join(" "));
    });

    // Hook CSP violation counter before navigation
    await cdp.send("Page.addScriptToEvaluateOnNewDocument", {
      source: `
        window.__cspViolations = [];
        document.addEventListener("securitypolicyviolation", (e) => {
          window.__cspViolations.push(e.violatedDirective + ": " + e.blockedURI);
        });
      `,
    });

    await cdp.send("Page.navigate", { url });
    await cdp.waitFor(`document.querySelector(".composer-textarea") && document.querySelector(".turn-card")`, 10_000, "initial chat render");

    // 1. Dark theme (default) + XSS check + right drawer hidden by default
    const darkCheck = await cdp.eval(`(() => ({
      theme: document.documentElement.dataset.theme,
      xssVar: typeof window.__xss,
      imgsInMd: document.querySelectorAll(".md img, .md script").length,
      changesVisible: Boolean(document.querySelector(".changes-drawer")),
      textareaDisabled: document.querySelector(".composer-textarea").disabled,
      hasNoData: document.querySelector(".limits-strip")?.textContent?.includes("нет данных"),
      hasW6: document.body.textContent.includes("не отправленные на GitHub"),
      hasSteered: document.body.textContent.includes("учтено на ходу"),
    }))()`);
    assert.equal(darkCheck.theme, "dark");
    assert.equal(darkCheck.xssVar, "undefined", "Agent output executed as script!");
    assert.equal(darkCheck.imgsInMd, 0, "Agent output injected HTML elements!");
    assert.equal(darkCheck.changesVisible, false, "Changes panel must be hidden by default");
    assert.equal(darkCheck.textareaDisabled, false, "Composer textarea must never be disabled");
    assert.equal(darkCheck.hasNoData, true, "Limits must show 'нет данных' instead of 0");
    assert.equal(darkCheck.hasW6, true, "W6 GitHub notice should render");
    assert.equal(darkCheck.hasSteered, true, "Mid-work steered status should render");
    await cdp.eval(`document.querySelector(".messages-scroll").scrollTop = 0`);
    await sleep(150);
    await cdp.screenshot(screenshotsDir && path.join(screenshotsDir, "01-dark-normal.png"));
    results.push("Dark theme, normal chat, XSS-safe Markdown, R6 proof, W6 notice, hidden changes drawer: PASS");

    // 2. Light theme (via Alt+T keyboard shortcut!) + Changes drawer toggle (Alt+D)
    await cdp.eval(`window.dispatchEvent(new KeyboardEvent("keydown", { key: "t", altKey: true, bubbles: true }))`);
    await cdp.waitFor(`document.documentElement.dataset.theme === "light"`, 3000, "light theme");
    // Open steps details to show expandable steps + open Changes drawer with Alt+D
    await cdp.eval(`document.querySelector(".steps-box")?.setAttribute("open", "")`);
    await cdp.eval(`window.dispatchEvent(new KeyboardEvent("keydown", { key: "d", altKey: true, bubbles: true }))`);
    await cdp.waitFor(`document.querySelector(".changes-drawer .diff-card")`, 4000, "changes drawer diff");
    await sleep(150);
    await cdp.screenshot(screenshotsDir && path.join(screenshotsDir, "02-light-theme.png"));
    // Close changes drawer with Escape
    await cdp.eval(`window.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true }))`);
    await cdp.waitFor(`!document.querySelector(".changes-drawer")`, 3000, "changes drawer closed on Escape");
    results.push("Light theme + keyboard shortcuts (Alt+T, Alt+D, Escape) + Changes drawer: PASS");

    // 3. Narrow window (460x820) — check no horizontal overflow!
    await cdp.eval(`window.dispatchEvent(new KeyboardEvent("keydown", { key: "t", altKey: true, bubbles: true }))`);
    await cdp.waitFor(`document.documentElement.dataset.theme === "dark"`, 3000, "back to dark theme");
    await cdp.send("Emulation.setDeviceMetricsOverride", {
      width: 460,
      height: 820,
      deviceScaleFactor: 1,
      mobile: false,
    });
    await sleep(200);
    const narrowCheck = await cdp.eval(`(() => ({
      scrollWidth: document.documentElement.scrollWidth,
      innerWidth: window.innerWidth,
      menuBtnVisible: getComputedStyle(document.querySelector(".mobile-menu-btn")).display !== "none",
      composerInView: document.querySelector(".composer-textarea").getBoundingClientRect().right <= window.innerWidth + 1,
    }))()`);
    assert(narrowCheck.scrollWidth <= narrowCheck.innerWidth + 1, `Narrow overflow: ${JSON.stringify(narrowCheck)}`);
    assert.equal(narrowCheck.menuBtnVisible, true, "Mobile menu button should show at narrow width");
    assert.equal(narrowCheck.composerInView, true, "Composer should fit inside narrow viewport");
    await cdp.screenshot(screenshotsDir && path.join(screenshotsDir, "03-narrow-window.png"));
    results.push("Narrow window (460x820, zero horizontal overflow): PASS");

    // Restore 1280x800 desktop viewport
    await cdp.send("Emulation.setDeviceMetricsOverride", {
      width: 1280,
      height: 800,
      deviceScaleFactor: 1,
      mobile: false,
    });
    await sleep(150);

    // Helper to click a chat by title in sidebar
    const selectChatByTitle = async (titlePart) => {
      await cdp.eval(`(() => {
        const btn = Array.from(document.querySelectorAll(".chat-nav-item")).find(b => b.textContent.includes(${JSON.stringify(titlePart)}));
        if (!btn) throw new Error("Chat not found: " + ${JSON.stringify(titlePart)});
        btn.click();
      })()`);
    };

    // 4. Inline Permission Request scenario
    await selectChatByTitle("Запрос разрешения");
    await cdp.waitFor(`document.querySelector('.perm-card[data-state="pending"]')`, 5000, "pending permission card");
    await sleep(150);
    await cdp.screenshot(screenshotsDir && path.join(screenshotsDir, "04-permission.png"));

    // Deny with comment -> verify agent continues instead of dying (Б3)
    await cdp.eval(`(() => {
      const inp = document.querySelector(".perm-card input");
      const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value").set;
      setter.call(inp, "Оставь резервную копию на месте");
      inp.dispatchEvent(new Event("input", { bubbles: true }));
      const denyBtn = Array.from(document.querySelectorAll(".perm-card button")).find(b => b.textContent.trim() === "Нет");
      denyBtn.click();
    })()`);
    await cdp.waitFor(`document.querySelector('.perm-card[data-state="answered"]') && document.body.textContent.includes("Оставь резервную копию на месте")`, 5000, "permission denied + agent continued");
    results.push("Inline permission request + deny with note + agent continues (Б3): PASS");

    // 5. Queue of 3 messages scenario
    await selectChatByTitle("Очередь из трёх");
    await cdp.waitFor(`document.querySelectorAll('.user-msg-row[data-state="queued"]').length === 3`, 5000, "3 queued messages");
    const composerUnlockedWhileWorking = await cdp.eval(`!document.querySelector(".composer-textarea").disabled`);
    assert.equal(composerUnlockedWhileWorking, true, "Composer must stay unlocked during active work");
    await sleep(150);
    await cdp.screenshot(screenshotsDir && path.join(screenshotsDir, "05-queue.png"));

    // Remove 1 queued message, stop turn (queued items must remain!), then click "Продолжить очередь"
    await cdp.eval(`document.querySelector('.user-msg-row[data-state="queued"] button').click()`);
    await cdp.waitFor(`document.querySelectorAll('.user-msg-row[data-state="queued"]').length === 2`, 4000, "queued item removed");
    await cdp.eval(`Array.from(document.querySelectorAll(".composer-right button")).find(b => b.textContent.includes("Стоп")).click()`);
    await cdp.waitFor(`document.querySelector(".queue-bar button")`, 4000, "continue queue button after stop");
    const stillTwoQueued = await cdp.eval(`document.querySelectorAll('.user-msg-row[data-state="queued"]').length`);
    assert.equal(stillTwoQueued, 2, "Stop must keep remaining queued messages waiting");
    await cdp.eval(`document.querySelector(".queue-bar button").click()`);
    await cdp.waitFor(`document.querySelectorAll('.user-msg-row[data-state="queued"]').length === 1`, 4000, "queue advanced one by one");
    results.push("Queue of 3, remove queued item, Stop preserves queue, Continue runs one by one (Р2/Р3): PASS");

    // 6. Limit reached scenario + "нет данных" limits
    await selectChatByTitle("Достигнут лимит");
    await cdp.waitFor(`document.querySelector(".limit-card")`, 5000, "limit card");
    await sleep(150);
    await cdp.screenshot(screenshotsDir && path.join(screenshotsDir, "06-limit.png"));
    // Toggle auto-continue (uses X-User-Key)
    await cdp.eval(`document.querySelector('.limit-auto-box input[type="checkbox"]').click()`);
    await cdp.waitFor(`document.querySelector('.limit-auto-box input[type="range"]')`, 4000, "auto-continue share slider");
    results.push("Limit reached card + auto-continue toggle + 'нет данных' limits (А6/Л1): PASS");

    // 7. Unknown event + CannotSteer two-button prompt + Disconnect/Reconnect with text.snapshot
    await selectChatByTitle("Неизвестное событие");
    await cdp.waitFor(`document.querySelector(".unknown-card")`, 5000, "unknown event card");

    // Test CannotSteer: type text and press "Сказать сейчас" while Claude (steer: after_turn) is working
    await cdp.eval(`(() => {
      const ta = document.querySelector(".composer-textarea");
      const setter = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, "value").set;
      setter.call(ta, "Добавь ещё проверку лицензий dev-зависимостей");
      ta.dispatchEvent(new Event("input", { bubbles: true }));
    })()`);
    await cdp.eval(`Array.from(document.querySelectorAll(".composer-right button")).find(b => b.textContent.includes("Сказать сейчас")).click()`);
    await cdp.waitFor(`document.querySelector(".cannot-steer-bar")`, 4000, "CannotSteer two-button bar");
    const steerButtons = await cdp.eval(`Array.from(document.querySelectorAll(".cannot-steer-actions button")).map(b => b.textContent.trim())`);
    assert(steerButtons.includes("В очередь"), `Missing 'В очередь': ${steerButtons}`);
    assert(steerButtons.includes("Остановить и сказать"), `Missing 'Остановить и сказать': ${steerButtons}`);
    await sleep(150);
    await cdp.screenshot(screenshotsDir && path.join(screenshotsDir, "08-cannot-steer-unknown.png"));

    // Resolve CannotSteer via "В очередь"
    await cdp.eval(`Array.from(document.querySelectorAll(".cannot-steer-actions button")).find(b => b.textContent.trim() === "В очередь").click()`);
    await cdp.waitFor(`!document.querySelector(".cannot-steer-bar") && document.querySelector('.user-msg-row[data-state="queued"]')`, 4000, "queued from CannotSteer");
    results.push("Unknown event rendered safely + CannotSteer explicit two-button choice: PASS");

    // Trigger Disconnect scenario + verify banner + composer stays unlocked + reconnect restores text.snapshot!
    await cdp.eval(`(() => {
      const btn = Array.from(document.querySelectorAll(".sidebar-footer button")).find(b => b.textContent.includes("Сценарии макета"));
      btn.click();
    })()`);
    await cdp.waitFor(`document.querySelector(".mock-menu")`, 3000, "mock menu");
    await cdp.eval(`Array.from(document.querySelectorAll(".mock-menu button")).find(b => b.textContent.includes("Обрыв")).click()`);
    await cdp.waitFor(`document.querySelector('[data-banner="disconnected"]')`, 4000, "disconnect banner");
    const unlockedDuringDisconnect = await cdp.eval(`!document.querySelector(".composer-textarea").disabled`);
    assert.equal(unlockedDuringDisconnect, true, "Composer must stay unlocked during disconnect");
    await sleep(150);
    await cdp.screenshot(screenshotsDir && path.join(screenshotsDir, "07-disconnect.png"));

    // Wait for automatic reconnect and verify text.snapshot restored seamlessly
    await cdp.waitFor(`!document.querySelector('[data-banner="disconnected"]') && document.body.textContent.includes("text.snapshot")`, 10_000, "SSE reconnect + text.snapshot");
    results.push("Disconnect banner + non-blocking composer + SSE reconnect with text.snapshot: PASS");

    // 8. 5,000-message chat performance check (W3: open < 2s, zero input lag)
    const openStart = performance.now();
    await selectChatByTitle("Длинный чат (5000 сообщений)");
    await cdp.waitFor(`document.body.textContent.includes("Ответ #2500")`, 5000, "5000-msg chat open");
    const openMs = Math.round(performance.now() - openStart);
    assert(openMs < 2000, `Opening 5000-message chat took ${openMs}ms (>= 2000ms)`);

    // Measure typing latency into composer textarea
    const maxKeyMs = await cdp.eval(`(async () => {
      const ta = document.querySelector(".composer-textarea");
      const setter = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, "value").set;
      let max = 0;
      let cur = "";
      for (const ch of "Проверка скорости ввода!") {
        const t0 = performance.now();
        cur += ch;
        setter.call(ta, cur);
        ta.dispatchEvent(new Event("input", { bubbles: true }));
        await new Promise(r => requestAnimationFrame(r));
        const dt = performance.now() - t0;
        if (dt > max) max = dt;
      }
      return Math.round(max);
    })()`);
    const hasLoadOlder = await cdp.eval(`Boolean(document.querySelector(".load-older-wrap button"))`);
    assert.equal(hasLoadOlder, true, "5000-message chat must paginate older history");
    assert(maxKeyMs < 100, `Input latency too high: ${maxKeyMs}ms`);
    results.push(`5000-message chat open: ${openMs} ms (< 2000 ms), max input frame: ${maxKeyMs} ms: PASS`);

    // 8b. Live normal work + mid-work steering ("Сказать сейчас")
    await selectChatByTitle("Тёмная тема и проверка");
    await cdp.waitFor(`document.querySelector(".turn-card")`, 4000, "back to normal chat");
    await cdp.eval(`(() => {
      const ta = document.querySelector(".composer-textarea");
      const setter = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, "value").set;
      setter.call(ta, "Обнови шапку окна");
      ta.dispatchEvent(new Event("input", { bubbles: true }));
      Array.from(document.querySelectorAll(".composer-right button")).find(b => b.textContent.includes("Сказать сейчас")).click();
    })()`);
    await cdp.waitFor(`document.querySelector(".turn-status-line")`, 4000, "live turn started");
    await cdp.eval(`(() => {
      const ta = document.querySelector(".composer-textarea");
      const setter = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, "value").set;
      setter.call(ta, "Шрифт не увеличивай");
      ta.dispatchEvent(new Event("input", { bubbles: true }));
      Array.from(document.querySelectorAll(".composer-right button")).find(b => b.textContent.includes("Сказать сейчас")).click();
    })()`);
    await cdp.waitFor(`document.body.textContent.includes("Учёл поправку на ходу")`, 5000, "live mid-work steer");
    results.push("Live normal streaming turn + mid-work 'Сказать сейчас' steering: PASS");

    // 9. Strict user_key leak audit & CSP/error audit
    const audit = await cdp.eval(`((needle) => ({
      inUrl: location.href.includes(needle),
      inDom: document.documentElement.innerHTML.includes(needle),
      inLocalStorage: JSON.stringify(localStorage).includes(needle),
      inSessionStorage: JSON.stringify(sessionStorage).includes(needle),
      cspViolations: window.__cspViolations || [],
    }))(${JSON.stringify(auditUserKey)})`);
    assert.equal(audit.inUrl, false, "user_key leaked into URL!");
    assert.equal(audit.inDom, false, "user_key leaked into DOM!");
    assert.equal(audit.inLocalStorage, false, "user_key leaked into localStorage!");
    assert.equal(audit.inSessionStorage, false, "user_key leaked into sessionStorage!");
    assert.equal(consoleLogs.some((l) => l.includes(auditUserKey)), false, "user_key leaked into console!");
    assert.equal(audit.cspViolations.length, 0, `CSP violations: ${audit.cspViolations.join("; ")}`);
    assert.equal(pageErrors.length, 0, `Uncaught page errors: ${pageErrors.join("; ")}`);
    results.push("Zero CSP violations, zero page errors, zero user_key leaks: PASS");

    console.log("\n=== NEXUS 2 Step 1 Verification ===");
    for (const line of results) console.log(`  [OK] ${line}`);
    if (screenshotsDir) {
      console.log(`  Screenshots saved to: ${screenshotsDir}`);
    }
  } finally {
    cdp?.close();
    edge?.cleanup();
    await mock.stop();
  }
}

main().catch((err) => {
  console.error("VERIFICATION FAILED:", err);
  process.exit(1);
});
