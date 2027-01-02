import crypto from "node:crypto";
import fs from "node:fs";
import http from "node:http";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { createInitialStore } from "./scenarios.mjs";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const DIST_DIR = path.resolve(__dirname, "..", "dist-mock");

const STRICT_CSP = [
  "default-src 'self'",
  "script-src 'self'",
  "style-src 'self'",
  "img-src 'self' data:",
  "font-src 'self'",
  "connect-src 'self'",
  "frame-ancestors 'none'",
  "base-uri 'none'",
  "form-action 'self'",
  "object-src 'none'",
].join("; ");

const MIME_TYPES = {
  ".html": "text/html; charset=utf-8",
  ".js": "text/javascript; charset=utf-8",
  ".css": "text/css; charset=utf-8",
  ".svg": "image/svg+xml",
  ".png": "image/png",
  ".json": "application/json; charset=utf-8",
  ".ico": "image/x-icon",
};

export function createMockServer({ port = 8790, distDir = DIST_DIR } = {}) {
  const store = createInitialStore();
  // Keys stay strictly in process memory — never logged, never saved to disk.
  const apiKey = crypto.randomBytes(24).toString("hex");
  const userKey = crypto.randomBytes(24).toString("hex");

  /** @type {Set<http.ServerResponse>} */
  const sseClients = new Set();
  let disconnectedUntil = 0;
  let boundPort = port;
  let idCounter = 100;
  const nextId = (prefix) => `${prefix}-${++idCounter}`;

  function allowedHosts() {
    return new Set([`127.0.0.1:${boundPort}`, `localhost:${boundPort}`, "127.0.0.1:5173", "localhost:5173"]);
  }

  function allowedOrigins() {
    return new Set([
      `http://127.0.0.1:${boundPort}`,
      `http://localhost:${boundPort}`,
      "http://127.0.0.1:5173",
      "http://localhost:5173",
    ]);
  }

  function sendJson(res, status, body) {
    const payload = JSON.stringify(body);
    res.writeHead(status, {
      "Content-Type": "application/json; charset=utf-8",
      "Cache-Control": "no-store",
      "X-Content-Type-Options": "nosniff",
    });
    res.end(payload);
  }

  function sendError(res, status, code, message, details) {
    const err = details ? { code, message, details } : { code, message };
    sendJson(res, status, { error: err });
  }

  function readBody(req) {
    return new Promise((resolve, reject) => {
      const chunks = [];
      let total = 0;
      req.on("data", (chunk) => {
        total += chunk.length;
        if (total > 1_000_000) {
          reject(new Error("Payload too large"));
          return;
        }
        chunks.push(chunk);
      });
      req.on("end", () => {
        const raw = Buffer.concat(chunks).toString("utf-8").trim();
        if (!raw) return resolve({});
        try {
          resolve(JSON.parse(raw));
        } catch {
          reject(new Error("Invalid JSON"));
        }
      });
      req.on("error", reject);
    });
  }

  function broadcastSse(event, withId = true) {
    const lines = [];
    if (withId && typeof event.seq === "number") {
      lines.push(`id: ${event.seq}`);
    }
    lines.push(`data: ${JSON.stringify(event)}`);
    const frame = `${lines.join("\n")}\n\n`;
    for (const client of sseClients) {
      try {
        client.write(frame);
      } catch {
        sseClients.delete(client);
      }
    }
  }

  function emitJournal(chatId, turnId, type, data) {
    const ev = {
      seq: store.nextSeq(),
      chat_id: chatId,
      turn_id: turnId,
      at: new Date().toISOString(),
      type,
      data,
    };
    store.globalJournal.push(ev);
    if (store.globalJournal.length > 1000) {
      store.globalJournal.splice(0, store.globalJournal.length - 800);
    }
    if (chatId) {
      let arr = store.eventsByChat.get(chatId);
      if (!arr) {
        arr = [];
        store.eventsByChat.set(chatId, arr);
      }
      arr.push(ev);
    }
    broadcastSse(ev, true);
    return ev;
  }

  function emitEphemeral(chatId, turnId, type, data) {
    const ev = {
      seq: null,
      chat_id: chatId,
      turn_id: turnId,
      at: new Date().toISOString(),
      type,
      data,
    };
    if (type === "text.delta" || type === "text.snapshot") {
      let chatStreams = store.streamingBlocks.get(chatId);
      if (!chatStreams) {
        chatStreams = new Map();
        store.streamingBlocks.set(chatId, chatStreams);
      }
      const prev = chatStreams.get(data.block_id)?.text ?? "";
      const nextText = type === "text.snapshot" ? data.text : prev + data.text;
      chatStreams.set(data.block_id, { turnId, text: nextText });
    }
    broadcastSse(ev, false);
  }

  function clearChatTimers(chatId) {
    const list = store.timersByChat.get(chatId);
    if (list) {
      for (const t of list) clearTimeout(t);
      list.length = 0;
    }
  }

  function scheduleForChat(chatId, ms, fn) {
    let list = store.timersByChat.get(chatId);
    if (!list) {
      list = [];
      store.timersByChat.set(chatId, list);
    }
    const timer = setTimeout(() => {
      const idx = list.indexOf(timer);
      if (idx !== -1) list.splice(idx, 1);
      fn();
    }, ms);
    list.push(timer);
    return timer;
  }

  function updateChatState(chat, nextState) {
    chat.state = nextState;
    chat.updated_at = new Date().toISOString();
    emitJournal(chat.id, null, "chat.changed", { ...chat });
  }

  function runNextQueuedIfAny(chatId, how = "next_turn") {
    const queue = store.queuesByChat.get(chatId);
    const chat = store.chats.find((c) => c.id === chatId);
    if (!chat || !queue || queue.length === 0) return false;
    const next = queue.shift();
    emitJournal(chatId, null, "message.state", {
      message_id: next.message_id,
      state: "delivered",
      how,
    });
    startSimulatedTurn(chat, next.text);
    return true;
  }

  function startSimulatedTurn(chat, promptText) {
    clearChatTimers(chat.id);
    const turnId = nextId("turn");
    store.activeTurns.set(chat.id, turnId);
    updateChatState(chat, "working");

    const model = chat.agent === "claude" ? "claude-sonnet-4-6" : "gpt-5.3-codex";
    emitJournal(chat.id, turnId, "turn.started", { agent: chat.agent, model });
    emitJournal(chat.id, turnId, "turn.status", {
      status: "thinking",
      text: "Разбираю задачу и читаю файлы проекта…",
    });

    const toolId = nextId("tool");
    const blockId = nextId("blk");
    const trimmedPrompt = promptText.slice(0, 120);

    scheduleForChat(chat.id, 300, () => {
      if (store.activeTurns.get(chat.id) !== turnId) return;
      emitJournal(chat.id, turnId, "tool.started", {
        tool_id: toolId,
        kind: "read",
        title: "Чтение файлов проекта",
        paths: ["src/App.tsx"],
      });
      emitJournal(chat.id, turnId, "turn.status", {
        status: "command",
        text: "Проверяет код и готовит ответ…",
      });
    });

    const chunks = [
      `Принял задачу: «${trimmedPrompt}».\n\n`,
      "Проверил связанные файлы и подготовил аккуратное изменение без лишних шагов.\n",
      "Если нужно скорректировать направление — напишите прямо сейчас.",
    ];

    scheduleForChat(chat.id, 650, () => {
      if (store.activeTurns.get(chat.id) !== turnId) return;
      emitJournal(chat.id, turnId, "tool.finished", { tool_id: toolId, ok: true });
      emitEphemeral(chat.id, turnId, "text.delta", { block_id: blockId, text: chunks[0] });
    });

    scheduleForChat(chat.id, 1050, () => {
      if (store.activeTurns.get(chat.id) !== turnId) return;
      emitEphemeral(chat.id, turnId, "text.delta", { block_id: blockId, text: chunks[1] });
    });

    scheduleForChat(chat.id, 1450, () => {
      if (store.activeTurns.get(chat.id) !== turnId) return;
      emitEphemeral(chat.id, turnId, "text.delta", { block_id: blockId, text: chunks[2] });
      const fullText = chunks.join("");
      store.streamingBlocks.get(chat.id)?.delete(blockId);
      emitJournal(chat.id, turnId, "text.done", { block_id: blockId, text: fullText });
      emitJournal(chat.id, turnId, "turn.finished", {
        outcome: "completed",
        summary: "Ответ готов, проект не сломан.",
        files: [],
        checks: [{ command: "npm run typecheck", exit_code: 0 }],
        unverified: [],
        tokens: { agent: 3200, nexus: 95 },
      });
      store.activeTurns.delete(chat.id);
      updateChatState(chat, "idle");
      // Automatically run next queued item if any!
      scheduleForChat(chat.id, 250, () => {
        runNextQueuedIfAny(chat.id, "next_turn");
      });
    });
  }

  function serveStatic(req, res, pathname) {
    let target = pathname === "/" ? "index.html" : pathname.replace(/^\/+/, "");
    target = path.normalize(target);
    if (target.startsWith("..") || path.isAbsolute(target)) {
      res.writeHead(400);
      res.end("Bad path");
      return;
    }
    let filePath = path.join(distDir, target);
    if (!fs.existsSync(filePath) || fs.statSync(filePath).isDirectory()) {
      filePath = path.join(distDir, "index.html");
    }
    if (!fs.existsSync(filePath)) {
      res.writeHead(503, { "Content-Type": "text/plain; charset=utf-8" });
      res.end("app/web/dist-mock not built yet. Run npm run build:mock.");
      return;
    }
    const ext = path.extname(filePath).toLowerCase();
    const mime = MIME_TYPES[ext] ?? "application/octet-stream";
    res.writeHead(200, {
      "Content-Type": mime,
      "Content-Security-Policy": STRICT_CSP,
      "X-Content-Type-Options": "nosniff",
      "Referrer-Policy": "no-referrer",
      "Cache-Control": ext === ".html" ? "no-store" : "public, max-age=3600",
    });
    fs.createReadStream(filePath).pipe(res);
  }

  const server = http.createServer(async (req, res) => {
    try {
      const host = req.headers.host ?? "";
      if (!allowedHosts().has(host)) {
        sendError(res, 403, "foreign_host", "Запрос с чужого адреса отклонён");
        return;
      }

      const origin = req.headers.origin;
      if (origin && !allowedOrigins().has(origin)) {
        sendError(res, 403, "foreign_origin", "Запрос с чужого источника отклонён");
        return;
      }

      const url = new URL(req.url ?? "/", `http://${host}`);
      const pathname = url.pathname;
      const method = req.method ?? "GET";

      // Dev-only mock handshake & scenario controls
      if (pathname === "/__mock__/handshake" && method === "POST") {
        sendJson(res, 200, {
          key: apiKey,
          user_key: userKey,
          version: "2.0.0-mock",
          mock: true,
        });
        return;
      }

      if (pathname.startsWith("/__mock__/")) {
        const auth = req.headers.authorization;
        if (auth !== `Bearer ${apiKey}`) {
          sendError(res, 401, "unauthorized", "Требуется ключ доступа");
          return;
        }
        const body = await readBody(req);
        const action = pathname.slice("/__mock__/".length);

        if (action === "disconnect" && method === "POST") {
          const secs = Number(body.seconds ?? 4);
          disconnectedUntil = Date.now() + Math.max(0.5, secs) * 1000;
          // Drop all active SSE connections to simulate service disconnect
          for (const client of sseClients) {
            try {
              client.destroy();
            } catch {
              // ignore
            }
          }
          sseClients.clear();

          // While disconnected, simulate streaming progress so reconnect tests text.snapshot!
          const cid = typeof body.chat_id === "string" ? body.chat_id : "chat-normal";
          const chat = store.chats.find((c) => c.id === cid);
          if (chat) {
            const tid = store.activeTurns.get(cid) ?? nextId("turn-snap");
            if (!store.activeTurns.has(cid)) {
              store.activeTurns.set(cid, tid);
              emitJournal(cid, tid, "turn.started", { agent: chat.agent, model: "gpt-5.3-codex" });
              emitJournal(cid, tid, "turn.status", {
                status: "network",
                text: "Восстановление потока после обрыва связи…",
              });
            }
            const blk = "snap-block";
            let map = store.streamingBlocks.get(cid);
            if (!map) {
              map = new Map();
              store.streamingBlocks.set(cid, map);
            }
            map.set(blk, {
              turnId: tid,
              text: "Этот фрагмент был дописан во время обрыва и восстановлен через `text.snapshot` без потерь.",
            });
          }
          sendJson(res, 200, { ok: true, until: disconnectedUntil });
          return;
        }

        if (action === "reconnect" && method === "POST") {
          disconnectedUntil = 0;
          sendJson(res, 200, { ok: true });
          return;
        }

        if (action === "unknown_event" && method === "POST") {
          const cid = typeof body.chat_id === "string" ? body.chat_id : "chat-normal";
          emitJournal(cid, store.activeTurns.get(cid) ?? null, "future.unknown_payload", {
            hint: "Событие будущего протокола",
            raw_code: 42,
          });
          sendJson(res, 200, { ok: true });
          return;
        }

        if (action === "notice" && method === "POST") {
          const cid = typeof body.chat_id === "string" ? body.chat_id : "chat-normal";
          const code = typeof body.code === "string" ? body.code : "unpushed";
          const text =
            code === "api_key"
              ? "В системе найден ANTHROPIC_API_KEY — он скрыт от агента, платный API выключен."
              : "В репозитории есть неотправленные коммиты на GitHub. NEXUS ничего не отправляет сам.";
          emitJournal(cid, null, "notice", { level: "warning", code, text });
          sendJson(res, 200, { ok: true });
          return;
        }

        sendError(res, 404, "not_found", "Неизвестное действие макета");
        return;
      }

      // Static pages (no key required, strict CSP)
      if (!pathname.startsWith("/api/")) {
        serveStatic(req, res, pathname);
        return;
      }

      // Every /api/* request requires Authorization: Bearer <key>
      if (req.headers.authorization !== `Bearer ${apiKey}`) {
        sendError(res, 401, "unauthorized", "Отсутствует или неверен ключ доступа");
        return;
      }

      const requireUserKey = () => {
        if (req.headers["x-user-key"] !== userKey) {
          sendError(res, 403, "user_key_required", "Действие разрешено только пользователю");
          return false;
        }
        return true;
      };

      // ---- GET /api/state ----
      if (pathname === "/api/state" && method === "GET") {
        sendJson(res, 200, {
          projects: store.projects,
          chats: store.chats,
          agents: store.agents,
          settings: store.settings,
          service: { version: "2.0.0-mock", seq: store.getSeq() },
        });
        return;
      }

      // ---- GET /api/stream?after= ----
      if (pathname === "/api/stream" && method === "GET") {
        if (Date.now() < disconnectedUntil) {
          sendError(res, 503, "service_unavailable", "Имитация обрыва связи");
          return;
        }
        const after = Number(url.searchParams.get("after") ?? "0");
        res.writeHead(200, {
          "Content-Type": "text/event-stream; charset=utf-8",
          "Cache-Control": "no-cache, no-transform",
          Connection: "keep-alive",
          "X-Accel-Buffering": "no",
        });
        res.write(": connected\n\n");
        sseClients.add(res);

        // Replay missed journal events with seq > after
        if (Number.isFinite(after) && after > 0) {
          for (const ev of store.globalJournal) {
            if (ev.seq > after) {
              res.write(`id: ${ev.seq}\ndata: ${JSON.stringify(ev)}\n\n`);
            }
          }
        }

        // Send text.snapshot for any active streaming block (Contract v3 reconnect semantics)
        for (const [chatId, blockMap] of store.streamingBlocks.entries()) {
          for (const [blockId, entry] of blockMap.entries()) {
            const snap = {
              seq: null,
              chat_id: chatId,
              turn_id: entry.turnId,
              at: new Date().toISOString(),
              type: "text.snapshot",
              data: { block_id: blockId, text: entry.text },
            };
            res.write(`data: ${JSON.stringify(snap)}\n\n`);
          }
        }

        const heartbeat = setInterval(() => {
          try {
            res.write(": keepalive\n\n");
          } catch {
            clearInterval(heartbeat);
            sseClients.delete(res);
          }
        }, 15_000);

        req.on("close", () => {
          clearInterval(heartbeat);
          sseClients.delete(res);
        });
        return;
      }

      // ---- POST /api/projects ----
      if (pathname === "/api/projects" && method === "POST") {
        const body = await readBody(req);
        const folderPath = typeof body.path === "string" ? body.path.trim() : "";
        if (!folderPath) {
          sendError(res, 400, "invalid_path", "Укажите путь к папке проекта");
          return;
        }
        const parts = folderPath.replace(/[\\/]+$/, "").split(/[\\/]/);
        const name = parts[parts.length - 1] || folderPath;
        const proj = { id: nextId("proj"), name, path: folderPath, trusted: false };
        store.projects.push(proj);
        emitJournal(null, null, "project.changed", { ...proj });
        sendJson(res, 201, proj);
        return;
      }

      // ---- POST /api/projects/{id}/trust * ----
      const trustMatch = /^\/api\/projects\/([^/]+)\/trust$/.exec(pathname);
      if (trustMatch && method === "POST") {
        if (!requireUserKey()) return;
        const pid = decodeURIComponent(trustMatch[1]);
        const proj = store.projects.find((p) => p.id === pid);
        if (!proj) {
          sendError(res, 404, "not_found", "Проект не найден");
          return;
        }
        proj.trusted = true;
        emitJournal(null, null, "project.changed", { ...proj });
        sendJson(res, 200, proj);
        return;
      }

      // ---- POST /api/chats ----
      if (pathname === "/api/chats" && method === "POST") {
        const body = await readBody(req);
        const project = store.projects.find((p) => p.id === body.project_id);
        if (!project) {
          sendError(res, 404, "project_not_found", "Проект не найден");
          return;
        }
        const agentId = typeof body.agent === "string" ? body.agent : "codex";
        const chat = {
          id: nextId("chat"),
          project_id: project.id,
          title: "Новый разговор",
          agent: agentId,
          state: "idle",
          waits_for: null,
          archived: false,
          deleted_at: null,
          purge_at: null,
          updated_at: new Date().toISOString(),
          auto_continue: { on: false, share: 0.5 },
        };
        store.chats.unshift(chat);
        store.eventsByChat.set(chat.id, []);
        emitJournal(chat.id, null, "chat.changed", { ...chat });
        sendJson(res, 201, chat);
        return;
      }

      // ---- PATCH / DELETE /api/chats/{id} ----
      const chatMatch = /^\/api\/chats\/([^/]+)$/.exec(pathname);
      if (chatMatch) {
        const cid = decodeURIComponent(chatMatch[1]);
        const chat = store.chats.find((c) => c.id === cid);
        if (!chat) {
          sendError(res, 404, "chat_not_found", "Чат не найден");
          return;
        }
        if (method === "PATCH") {
          const body = await readBody(req);
          if (typeof body.agent === "string" && body.agent !== chat.agent) {
            const hasMsg = (store.eventsByChat.get(cid) ?? []).some(
              (e) => e.type === "message.added",
            );
            if (hasMsg) {
              sendError(
                res,
                409,
                "use_switch",
                "В начатом чате смена агента выполняется через карточку передачи",
              );
              return;
            }
            chat.agent = body.agent;
          }
          if (typeof body.title === "string" && body.title.trim()) {
            chat.title = body.title.trim();
          }
          if (typeof body.archived === "boolean") {
            chat.archived = body.archived;
          }
          chat.updated_at = new Date().toISOString();
          emitJournal(chat.id, null, "chat.changed", { ...chat });
          sendJson(res, 200, chat);
          return;
        }
        if (method === "DELETE") {
          chat.deleted_at = new Date().toISOString();
          chat.purge_at = new Date(Date.now() + 30 * 86400 * 1000).toISOString();
          emitJournal(chat.id, null, "chat.changed", { ...chat });
          sendJson(res, 200, chat);
          return;
        }
      }

      // ---- POST /api/chats/{id}/restore ----
      const restoreMatch = /^\/api\/chats\/([^/]+)\/restore$/.exec(pathname);
      if (restoreMatch && method === "POST") {
        const cid = decodeURIComponent(restoreMatch[1]);
        const chat = store.chats.find((c) => c.id === cid);
        if (!chat) {
          sendError(res, 404, "chat_not_found", "Чат не найден");
          return;
        }
        chat.deleted_at = null;
        chat.purge_at = null;
        emitJournal(chat.id, null, "chat.changed", { ...chat });
        sendJson(res, 200, chat);
        return;
      }

      // ---- PUT /api/chats/{id}/auto-continue * ----
      const autoMatch = /^\/api\/chats\/([^/]+)\/auto-continue$/.exec(pathname);
      if (autoMatch && method === "PUT") {
        if (!requireUserKey()) return;
        const cid = decodeURIComponent(autoMatch[1]);
        const chat = store.chats.find((c) => c.id === cid);
        if (!chat) {
          sendError(res, 404, "chat_not_found", "Чат не найден");
          return;
        }
        const body = await readBody(req);
        chat.auto_continue = {
          on: Boolean(body.on),
          share:
            typeof body.share === "number" && body.share > 0 && body.share <= 1
              ? body.share
              : 0.5,
        };
        emitJournal(chat.id, null, "chat.changed", { ...chat });
        sendJson(res, 200, chat);
        return;
      }

      // ---- GET /api/chats/{id}/events?before=&limit= ----
      const eventsMatch = /^\/api\/chats\/([^/]+)\/events$/.exec(pathname);
      if (eventsMatch && method === "GET") {
        const cid = decodeURIComponent(eventsMatch[1]);
        const all = store.eventsByChat.get(cid);
        if (!all) {
          sendError(res, 404, "chat_not_found", "Чат не найден");
          return;
        }
        const limitRaw = Number(url.searchParams.get("limit") ?? "100");
        const limit = Number.isFinite(limitRaw) && limitRaw > 0 ? Math.min(limitRaw, 500) : 100;
        const beforeParam = url.searchParams.get("before");
        const filtered =
          beforeParam !== null && beforeParam !== ""
            ? all.filter((e) => e.seq < Number(beforeParam))
            : all;
        const start = Math.max(0, filtered.length - limit);
        const slice = filtered.slice(start);
        sendJson(res, 200, {
          events: slice,
          has_more: start > 0,
        });
        return;
      }

      // ---- POST /api/chats/{id}/messages ----
      const msgMatch = /^\/api\/chats\/([^/]+)\/messages$/.exec(pathname);
      if (msgMatch && method === "POST") {
        const cid = decodeURIComponent(msgMatch[1]);
        const chat = store.chats.find((c) => c.id === cid);
        if (!chat) {
          sendError(res, 404, "chat_not_found", "Чат не найден");
          return;
        }
        const body = await readBody(req);
        const clientId = typeof body.client_id === "string" ? body.client_id : nextId("cid");
        const text = typeof body.text === "string" ? body.text : "";
        const mode = body.mode === "queue" ? "queue" : "now";
        if (!text.trim()) {
          sendError(res, 400, "empty_message", "Сообщение не может быть пустым");
          return;
        }

        // Idempotent on client_id
        const dedupKey = `${cid}:${clientId}`;
        if (store.clientMessageIds.has(dedupKey)) {
          sendJson(res, 200, store.clientMessageIds.get(dedupKey));
          return;
        }

        const isWorking = chat.state === "working" || store.activeTurns.has(cid);
        const agent = store.agents.find((a) => a.id === chat.agent);

        // CannotSteer: never silently fall back when agent cannot take mid-work messages!
        if (mode === "now" && isWorking && agent && agent.steer !== "native") {
          sendError(
            res,
            409,
            "cannot_steer",
            `${agent.title} не принимает сообщения посреди работы`,
          );
          return;
        }

        const messageId = nextId("msg");
        if (chat.title === "Новый разговор") {
          chat.title = text.trim().slice(0, 48);
          emitJournal(cid, null, "chat.changed", { ...chat });
        }

        emitJournal(cid, null, "message.added", {
          message_id: messageId,
          client_id: clientId,
          text,
          mode,
        });

        if (mode === "queue" || (chat.state === "limit" && mode === "queue")) {
          let queue = store.queuesByChat.get(cid);
          if (!queue) {
            queue = [];
            store.queuesByChat.set(cid, queue);
          }
          queue.push({ message_id: messageId, text });
          emitJournal(cid, null, "message.state", { message_id: messageId, state: "queued" });
          const result = { message_id: messageId, state: "queued" };
          store.clientMessageIds.set(dedupKey, result);
          sendJson(res, 200, result);
          return;
        }

        if (isWorking) {
          // Agent supports native steering mid-work!
          const activeTurnId = store.activeTurns.get(cid);
          emitJournal(cid, null, "message.state", {
            message_id: messageId,
            state: "delivered",
            how: "steered",
          });
          if (activeTurnId) {
            emitJournal(cid, activeTurnId, "turn.status", {
              status: "thinking",
              text: "Учёл ваше уточнение на ходу…",
            });
            emitJournal(cid, activeTurnId, "text.done", {
              block_id: nextId("blk"),
              text: `Учёл поправку на ходу: «${text.trim()}». Продолжаю работу с учётом этого.`,
            });
          }
          const result = { message_id: messageId, state: "delivered" };
          store.clientMessageIds.set(dedupKey, result);
          sendJson(res, 200, result);
          return;
        }

        // Idle or after limit: deliver immediately and start turn
        emitJournal(cid, null, "message.state", { message_id: messageId, state: "delivered" });
        const result = { message_id: messageId, state: "delivered" };
        store.clientMessageIds.set(dedupKey, result);
        sendJson(res, 200, result);
        startSimulatedTurn(chat, text);
        return;
      }

      // ---- DELETE /api/chats/{id}/messages/{message_id} ----
      const delMsgMatch = /^\/api\/chats\/([^/]+)\/messages\/([^/]+)$/.exec(pathname);
      if (delMsgMatch && method === "DELETE") {
        const cid = decodeURIComponent(delMsgMatch[1]);
        const mid = decodeURIComponent(delMsgMatch[2]);
        const queue = store.queuesByChat.get(cid);
        if (!queue) {
          sendError(res, 409, "not_queued", "Сообщение уже не в очереди");
          return;
        }
        const idx = queue.findIndex((q) => q.message_id === mid);
        if (idx === -1) {
          sendError(res, 409, "not_queued", "Сообщение уже доставлено или удалено");
          return;
        }
        queue.splice(idx, 1);
        emitJournal(cid, null, "message.state", { message_id: mid, state: "removed" });
        res.writeHead(204);
        res.end();
        return;
      }

      // ---- POST /api/chats/{id}/stop ----
      const stopMatch = /^\/api\/chats\/([^/]+)\/stop$/.exec(pathname);
      if (stopMatch && method === "POST") {
        const cid = decodeURIComponent(stopMatch[1]);
        const chat = store.chats.find((c) => c.id === cid);
        if (!chat) {
          sendError(res, 404, "chat_not_found", "Чат не найден");
          return;
        }
        clearChatTimers(cid);
        const turnId = store.activeTurns.get(cid);
        if (turnId) {
          store.activeTurns.delete(cid);
          store.streamingBlocks.delete(cid);
          emitJournal(cid, turnId, "turn.finished", {
            outcome: "stopped",
            summary: "Остановлено пользователем. Очередь сообщений сохранена.",
            files: [],
            checks: [],
            unverified: [],
          });
        }
        updateChatState(chat, "idle");
        res.writeHead(204);
        res.end();
        return;
      }

      // ---- POST /api/chats/{id}/continue ----
      const contMatch = /^\/api\/chats\/([^/]+)\/continue$/.exec(pathname);
      if (contMatch && method === "POST") {
        const cid = decodeURIComponent(contMatch[1]);
        const chat = store.chats.find((c) => c.id === cid);
        if (!chat) {
          sendError(res, 404, "chat_not_found", "Чат не найден");
          return;
        }
        if (!store.activeTurns.has(cid)) {
          runNextQueuedIfAny(cid, "after_stop");
        }
        res.writeHead(204);
        res.end();
        return;
      }

      // ---- POST /api/permissions/{id} * ----
      const permMatch = /^\/api\/permissions\/([^/]+)$/.exec(pathname);
      if (permMatch && method === "POST") {
        if (!requireUserKey()) return;
        const pid = decodeURIComponent(permMatch[1]);
        const info = store.pendingPermissions.get(pid);
        if (!info) {
          sendError(res, 404, "permission_not_found", "Запрос разрешения не найден");
          return;
        }
        const body = await readBody(req);
        const answer =
          body.answer === "once" || body.answer === "project" ? body.answer : "no";
        const note = typeof body.note === "string" ? body.note.trim() : "";
        store.pendingPermissions.delete(pid);

        emitJournal(info.chatId, info.turnId, "permission.answered", {
          permission_id: pid,
          answer,
          by: "user",
        });

        const chat = store.chats.find((c) => c.id === info.chatId);
        // Requirement Б3: even after "no", the agent continues the conversation instead of dying!
        scheduleForChat(info.chatId, 250, () => {
          const reply =
            answer === "no"
              ? `Понял, папку не трогаю${note ? ` (учёл комментарий: «${note}»)` : ""}. Обновил только конфиг внутри проекта.`
              : `Разрешение получено (${answer === "project" ? "для проекта" : "на один раз"}). Старая копия очищена, конфиг обновлён.`;
          emitJournal(info.chatId, info.turnId, "text.done", {
            block_id: nextId("blk"),
            text: reply,
          });
          emitJournal(info.chatId, info.turnId, "turn.finished", {
            outcome: "completed",
            summary:
              answer === "no"
                ? "Удаление пропущено по решению пользователя, конфиг обновлён."
                : "Очистка и обновление конфига выполнены.",
            files: ["config.json"],
            checks: [{ command: "npm run typecheck", exit_code: 0 }],
            unverified: [],
            tokens: { agent: 4800, nexus: 120 },
          });
          store.activeTurns.delete(info.chatId);
          if (chat) updateChatState(chat, "idle");
        });

        res.writeHead(204);
        res.end();
        return;
      }

      // ---- GET /api/chats/{id}/changes?turn= ----
      const changesMatch = /^\/api\/chats\/([^/]+)\/changes$/.exec(pathname);
      if (changesMatch && method === "GET") {
        const cid = decodeURIComponent(changesMatch[1]);
        const changes = store.changesByChat.get(cid) ?? { turn_id: null, files: [] };
        sendJson(res, 200, changes);
        return;
      }

      // ---- GET / PATCH /api/settings ----
      if (pathname === "/api/settings") {
        if (method === "GET") {
          sendJson(res, 200, store.settings);
          return;
        }
        if (method === "PATCH") {
          if (!requireUserKey()) return;
          const body = await readBody(req);
          if (body.theme === "dark" || body.theme === "light") {
            store.settings.theme = body.theme;
          }
          if (typeof body.check_updates === "boolean") {
            store.settings.check_updates = body.check_updates;
          }
          sendJson(res, 200, store.settings);
          return;
        }
      }

      // ---- POST /api/agents/check ----
      if (pathname === "/api/agents/check" && method === "POST") {
        sendJson(res, 200, { agents: store.agents });
        return;
      }

      sendError(res, 404, "not_found", "Маршрут не найден");
    } catch (err) {
      sendError(res, 500, "internal_error", err instanceof Error ? err.message : "Внутренняя ошибка");
    }
  });

  return {
    server,
    start() {
      return new Promise((resolve, reject) => {
        server.once("error", reject);
        server.listen(port, "127.0.0.1", () => {
          const addr = server.address();
          boundPort = typeof addr === "object" && addr ? addr.port : port;
          resolve({ port: boundPort, url: `http://127.0.0.1:${boundPort}` });
        });
      });
    },
    stop() {
      for (const client of sseClients) {
        try {
          client.destroy();
        } catch {
          // ignore
        }
      }
      sseClients.clear();
      for (const cid of store.timersByChat.keys()) clearChatTimers(cid);
      return new Promise((resolve) => server.close(() => resolve()));
    },
    getUserKeyForAuditOnly: () => userKey,
  };
}

// Direct CLI launch: `node mock/server.mjs`
const isMain = process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url);
if (isMain) {
  const port = Number(process.env.MOCK_PORT ?? "8790");
  const mock = createMockServer({ port });
  mock.start().then(({ url }) => {
    console.log(`NEXUS 2 mock server listening on ${url}`);
  });
}
