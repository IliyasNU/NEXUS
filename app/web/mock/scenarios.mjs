/**
 * Pre-seeded Contract v3 scenarios for Step 1 testing and visual verification.
 * Covers: normal work, mid-work steering, CannotSteer, queue of 3, inline permission,
 * limit reached + "нет данных" limits, untrusted project, unknown event, and 5,000-message chat.
 */

export function createInitialStore() {
  const now = Date.now();
  const iso = (offsetSec) => new Date(now + offsetSec * 1000).toISOString();
  let seq = 0;

  const projects = [
    {
      id: "proj-demo",
      name: "тест 1",
      path: "C:\\Мои проекты\\тест 1",
      trusted: true,
    },
    {
      id: "proj-untrusted",
      name: "чужой-проект",
      path: "C:\\Мои проекты\\чужой проект",
      trusted: false,
    },
  ];

  const agents = [
    {
      id: "codex",
      title: "Codex",
      installed: true,
      version: "0.180.0",
      signed_in: true,
      missing: [],
      steer: "native",
      limits: [
        {
          group_id: "default",
          group: "Codex",
          window: "five_hour",
          used: 0.34,
          resets_at: iso(3 * 3600 + 20 * 60),
        },
        {
          group_id: "default",
          group: "Codex",
          window: "seven_day",
          used: 0.18,
          resets_at: iso(4 * 86400),
        },
      ],
    },
    {
      id: "claude",
      title: "Claude Code",
      installed: true,
      version: "2.1.14",
      signed_in: true,
      missing: [],
      steer: "after_turn",
      limits: [
        {
          group_id: "sonnet",
          group: "Sonnet",
          window: "five_hour",
          used: 0.62,
          resets_at: iso(2 * 3600 + 15 * 60),
        },
        {
          group_id: "opus",
          group: "Opus",
          window: "five_hour",
          used: 1.0,
          resets_at: iso(2 * 3600 + 15 * 60),
        },
        {
          group_id: "default",
          group: "Все модели",
          window: "seven_day",
          used: null,
          resets_at: null,
        },
      ],
    },
    {
      id: "antigravity",
      enabled: false,
      title: "Antigravity",
      installed: false,
      version: null,
      signed_in: false,
      missing: ["not_enabled"],
      steer: "none",
      limits: null,
    },
  ];

  const chats = [
    {
      id: "chat-normal",
      project_id: "proj-demo",
      title: "Тёмная тема и проверка",
      agent: "codex",
      state: "idle",
      waits_for: null,
      archived: false,
      deleted_at: null,
      purge_at: null,
      updated_at: iso(-60),
      auto_continue: { on: false, share: 0.5 },
    },
    {
      id: "chat-permission",
      project_id: "proj-demo",
      title: "Запрос разрешения",
      agent: "codex",
      state: "working",
      waits_for: null,
      archived: false,
      deleted_at: null,
      purge_at: null,
      updated_at: iso(-120),
      auto_continue: { on: false, share: 0.5 },
    },
    {
      id: "chat-queue",
      project_id: "proj-demo",
      title: "Очередь из трёх",
      agent: "codex",
      state: "working",
      waits_for: null,
      archived: false,
      deleted_at: null,
      purge_at: null,
      updated_at: iso(-180),
      auto_continue: { on: false, share: 0.5 },
    },
    {
      id: "chat-limit",
      project_id: "proj-demo",
      title: "Достигнут лимит",
      agent: "claude",
      state: "limit",
      waits_for: null,
      archived: false,
      deleted_at: null,
      purge_at: null,
      updated_at: iso(-240),
      auto_continue: { on: false, share: 0.5 },
    },
    {
      id: "chat-unknown",
      project_id: "proj-demo",
      title: "Неизвестное событие",
      agent: "claude",
      state: "working",
      waits_for: null,
      archived: false,
      deleted_at: null,
      purge_at: null,
      updated_at: iso(-300),
      auto_continue: { on: false, share: 0.5 },
    },
    {
      id: "chat-5000",
      project_id: "proj-demo",
      title: "Длинный чат (5000 сообщений)",
      agent: "codex",
      state: "idle",
      waits_for: null,
      archived: false,
      deleted_at: null,
      purge_at: null,
      updated_at: iso(-360),
      auto_continue: { on: false, share: 0.5 },
    },
    {
      id: "chat-untrusted",
      project_id: "proj-untrusted",
      title: "Проверка чужого репозитория",
      agent: "codex",
      state: "idle",
      waits_for: null,
      archived: false,
      deleted_at: null,
      purge_at: null,
      updated_at: iso(-420),
      auto_continue: { on: false, share: 0.5 },
    },
  ];

  /** @type {Map<string, Array<any>>} */
  const eventsByChat = new Map(chats.map((c) => [c.id, []]));
  /** @type {Array<any>} */
  const globalJournal = [];

  function pushEvent(chatId, turnId, type, data, atOffsetSec = -60) {
    seq += 1;
    const ev = {
      seq,
      chat_id: chatId,
      turn_id: turnId,
      at: iso(atOffsetSec),
      type,
      data,
    };
    globalJournal.push(ev);
    if (chatId && eventsByChat.has(chatId)) {
      eventsByChat.get(chatId).push(ev);
    }
    return ev;
  }

  // ---- 1. Normal work + mid-work steering + safe HTML test + W6 notice ----
  pushEvent(
    "chat-normal",
    null,
    "notice",
    {
      level: "warning",
      code: "unpushed",
      text: "В ветке есть 2 коммита, не отправленные на GitHub. NEXUS ничего не отправляет сам.",
    },
    -300,
  );
  pushEvent(
    "chat-normal",
    null,
    "message.added",
    {
      message_id: "m-norm-1",
      client_id: "cid-norm-1",
      text: "Добавь переключение тёмной и светлой темы и проверь сборку.",
      mode: "now",
    },
    -295,
  );
  pushEvent("chat-normal", null, "message.state", { message_id: "m-norm-1", state: "delivered" }, -294);
  pushEvent("chat-normal", "t-norm-1", "turn.started", { agent: "codex", model: "gpt-5.3-codex" }, -293);
  pushEvent(
    "chat-normal",
    "t-norm-1",
    "tool.started",
    {
      tool_id: "tool-1",
      kind: "read",
      title: "Чтение src/styles/tokens.css",
      paths: ["src/styles/tokens.css"],
    },
    -290,
  );
  pushEvent("chat-normal", "t-norm-1", "tool.finished", { tool_id: "tool-1", ok: true }, -289);
  pushEvent(
    "chat-normal",
    null,
    "message.added",
    {
      message_id: "m-norm-2",
      client_id: "cid-norm-2",
      text: "Кнопки не трогай, меняй только фон и цвета текста.",
      mode: "now",
    },
    -285,
  );
  pushEvent(
    "chat-normal",
    null,
    "message.state",
    { message_id: "m-norm-2", state: "delivered", how: "steered" },
    -284,
  );
  pushEvent(
    "chat-normal",
    "t-norm-1",
    "tool.started",
    {
      tool_id: "tool-2",
      kind: "edit",
      title: "Обновление палитры в src/styles/tokens.css",
      paths: ["src/styles/tokens.css"],
    },
    -280,
  );
  pushEvent("chat-normal", "t-norm-1", "tool.finished", { tool_id: "tool-2", ok: true }, -279);
  pushEvent(
    "chat-normal",
    "t-norm-1",
    "file.changed",
    { path: "src/styles/tokens.css", added: 38, deleted: 6 },
    -278,
  );
  pushEvent(
    "chat-normal",
    "t-norm-1",
    "file.changed",
    { path: "src/App.tsx", added: 11, deleted: 2 },
    -277,
  );
  pushEvent(
    "chat-normal",
    "t-norm-1",
    "tool.started",
    {
      tool_id: "tool-3",
      kind: "command",
      title: "Проверка типов и сборка",
      command: "npm run build",
      cwd: "C:\\Мои проекты\\тест 1",
    },
    -275,
  );
  pushEvent(
    "chat-normal",
    "t-norm-1",
    "tool.finished",
    { tool_id: "tool-3", ok: true, exit_code: 0, output: "dist/index.html  0.42 kB\nBuilt in 412ms" },
    -270,
  );
  pushEvent(
    "chat-normal",
    "t-norm-1",
    "text.done",
    {
      block_id: "b-norm-1",
      text: [
        "Светлая и тёмная темы добавлены, кнопки не трогал.",
        "",
        "```css",
        ":root[data-theme=\"light\"] { --bg-app: #f7f8fa; --text: #161a20; }",
        "```",
        "",
        "Безопасность вывода (текст, не HTML): `<img src=x onerror=alert(1)>` и <script>window.__xss=1</script>.",
      ].join("\n"),
    },
    -265,
  );
  pushEvent(
    "chat-normal",
    "t-norm-1",
    "turn.finished",
    {
      outcome: "completed",
      summary: "Добавлена светлая тема без изменения кнопок; сборка прошла без ошибок.",
      files: ["src/styles/tokens.css", "src/App.tsx"],
      checks: [{ command: "npm run build", exit_code: 0 }],
      unverified: ["Контрастность на HDR-мониторе не проверялась"],
      tokens: { agent: 14200, nexus: 310 },
    },
    -264,
  );

  // ---- 2. Inline Permission Request ----
  pushEvent(
    "chat-permission",
    null,
    "message.added",
    {
      message_id: "m-perm-1",
      client_id: "cid-perm-1",
      text: "Удали старую резервную копию за пределами папки проекта и обнови конфиг.",
      mode: "now",
    },
    -140,
  );
  pushEvent("chat-permission", null, "message.state", { message_id: "m-perm-1", state: "delivered" }, -139);
  pushEvent("chat-permission", "t-perm-1", "turn.started", { agent: "codex", model: "gpt-5.3-codex" }, -138);
  pushEvent(
    "chat-permission",
    "t-perm-1",
    "tool.started",
    { tool_id: "tp-1", kind: "search", title: "Поиск каталога old-backup" },
    -135,
  );
  pushEvent("chat-permission", "t-perm-1", "tool.finished", { tool_id: "tp-1", ok: true }, -134);
  pushEvent(
    "chat-permission",
    "t-perm-1",
    "text.done",
    {
      block_id: "b-perm-1",
      text: "Нашёл каталог `C:\\Мои проекты\\old-backup`. Он находится вне папки проекта и требует удаления — нужно ваше подтверждение.",
    },
    -130,
  );
  pushEvent(
    "chat-permission",
    "t-perm-1",
    "permission.asked",
    {
      permission_id: "perm-1",
      agent: "codex",
      action: "Рекурсивное удаление папки вне проекта",
      command: "Remove-Item -Recurse -Force \"C:\\Мои проекты\\old-backup\"",
      cwd: "C:\\Мои проекты\\тест 1",
      paths: ["C:\\Мои проекты\\old-backup"],
      reason: "Очистить старую резервную копию перед обновлением конфига",
      risk: "delete",
    },
    -128,
  );
  pushEvent(
    "chat-permission",
    "t-perm-1",
    "turn.status",
    { status: "permission", text: "Ждёт вашего решения по удалению папки" },
    -127,
  );

  // ---- 3. Queue of Three Messages ----
  pushEvent(
    "chat-queue",
    null,
    "message.added",
    {
      message_id: "m-q-0",
      client_id: "cid-q-0",
      text: "Прогони полный аудит доступности форм и обнови фокус-контуры.",
      mode: "now",
    },
    -195,
  );
  pushEvent("chat-queue", null, "message.state", { message_id: "m-q-0", state: "delivered" }, -194);
  pushEvent("chat-queue", "t-q-0", "turn.started", { agent: "codex", model: "gpt-5.3-codex" }, -193);
  pushEvent(
    "chat-queue",
    "t-q-0",
    "tool.started",
    {
      tool_id: "tq-1",
      kind: "command",
      title: "Проверка компонентов форм",
      command: "npm run typecheck",
    },
    -190,
  );
  pushEvent(
    "chat-queue",
    "t-q-0",
    "turn.status",
    { status: "command", text: "Проверяет доступность компонентов форм…" },
    -188,
  );

  const initialQueued = [
    { id: "m-q-1", cid: "cid-q-1", text: "1. После этого добавь горячую клавишу Alt+T для темы." },
    { id: "m-q-2", cid: "cid-q-2", text: "2. Проверь контрастность бейджей в светлой теме." },
    { id: "m-q-3", cid: "cid-q-3", text: "3. Запиши краткий итог изменений в CHANGELOG.md." },
  ];
  for (let i = 0; i < initialQueued.length; i++) {
    const q = initialQueued[i];
    pushEvent(
      "chat-queue",
      null,
      "message.added",
      { message_id: q.id, client_id: q.cid, text: q.text, mode: "queue" },
      -185 + i * 2,
    );
    pushEvent(
      "chat-queue",
      null,
      "message.state",
      { message_id: q.id, state: "queued" },
      -184 + i * 2,
    );
  }

  // ---- 4. Limit Reached ----
  pushEvent(
    "chat-limit",
    null,
    "message.added",
    {
      message_id: "m-lim-1",
      client_id: "cid-lim-1",
      text: "Перепиши модуль импорта и напиши интеграционные тесты.",
      mode: "now",
    },
    -260,
  );
  pushEvent("chat-limit", null, "message.state", { message_id: "m-lim-1", state: "delivered" }, -259);
  pushEvent("chat-limit", "t-lim-1", "turn.started", { agent: "claude", model: "claude-opus-4-6" }, -258);
  pushEvent(
    "chat-limit",
    "t-lim-1",
    "tool.started",
    { tool_id: "tl-1", kind: "edit", title: "Правка src/importer.ts", paths: ["src/importer.ts"] },
    -255,
  );
  pushEvent("chat-limit", "t-lim-1", "tool.finished", { tool_id: "tl-1", ok: true }, -254);
  pushEvent(
    "chat-limit",
    "t-lim-1",
    "file.changed",
    { path: "src/importer.ts", added: 64, deleted: 19 },
    -253,
  );
  pushEvent(
    "chat-limit",
    "t-lim-1",
    "text.done",
    {
      block_id: "b-lim-1",
      text: "Успел переписать основной парсер в `src/importer.ts`. Перед запуском тестов упёрся в 5-часовой лимит подписки Opus.",
    },
    -248,
  );
  pushEvent(
    "chat-limit",
    "t-lim-1",
    "limit.reached",
    { agent: "claude", resets_at: iso(2 * 3600 + 15 * 60) },
    -246,
  );
  pushEvent(
    "chat-limit",
    "t-lim-1",
    "turn.finished",
    {
      outcome: "limit",
      summary: "Остановлено на середине из-за лимита Claude Code (Opus).",
      files: ["src/importer.ts"],
      checks: [],
      unverified: ["Интеграционные тесты ещё не запускались"],
      tokens: { agent: 29400, nexus: 620 },
    },
    -245,
  );

  // ---- 5. Unknown Event + CannotSteer (Claude working with steer: "after_turn") ----
  pushEvent(
    "chat-unknown",
    null,
    "message.added",
    {
      message_id: "m-unk-1",
      client_id: "cid-unk-1",
      text: "Собери отчёт по зависимостям и проверь лицензии.",
      mode: "now",
    },
    -310,
  );
  pushEvent("chat-unknown", null, "message.state", { message_id: "m-unk-1", state: "delivered" }, -309);
  pushEvent("chat-unknown", "t-unk-1", "turn.started", { agent: "claude", model: "claude-sonnet-4-6" }, -308);
  pushEvent(
    "chat-unknown",
    "t-unk-1",
    "experimental.vendor_trace",
    {
      schema: "v99-draft",
      note: "Незнакомое событие от будущей версии CLI",
      extra_metrics: { cache_hit: true, latency_ms: 412 },
    },
    -305,
  );
  pushEvent(
    "chat-unknown",
    "t-unk-1",
    "text.done",
    {
      block_id: "b-unk-1",
      text: "Читаю `package.json` и проверяю список зависимостей…",
    },
    -303,
  );
  pushEvent(
    "chat-unknown",
    "t-unk-1",
    "turn.status",
    { status: "thinking", text: "Анализирует зависимости (не принимает сообщения на ходу)…" },
    -302,
  );

  // ---- 6. 5,000-Message Chat for W3 Performance Test (2500 user + 2500 turns = 5000 items) ----
  const perfEvents = eventsByChat.get("chat-5000");
  // Keep global seq continuous while generating 5,000 messages quickly!
  for (let i = 1; i <= 2500; i++) {
    const mid = `m-perf-${i}`;
    const tid = `t-perf-${i}`;
    const offset = -10000 + i * 2;
    const ev1 = {
      seq: ++seq,
      chat_id: "chat-5000",
      turn_id: null,
      at: iso(offset),
      type: "message.added",
      data: {
        message_id: mid,
        client_id: `cid-perf-${i}`,
        text: `Сообщение #${i}: проверь модуль #${i % 40} и зафиксируй результат.`,
        mode: "now",
      },
    };
    const ev2 = {
      seq: ++seq,
      chat_id: "chat-5000",
      turn_id: tid,
      at: iso(offset + 1),
      type: "turn.started",
      data: { agent: "codex", model: "gpt-5.3-codex" },
    };
    const ev3 = {
      seq: ++seq,
      chat_id: "chat-5000",
      turn_id: tid,
      at: iso(offset + 1),
      type: "text.done",
      data: {
        block_id: `b-perf-${i}`,
        text: `Ответ #${i}: проверил \`module_${i % 40}.ts\`, замечаний нет.`,
      },
    };
    const ev4 = {
      seq: ++seq,
      chat_id: "chat-5000",
      turn_id: tid,
      at: iso(offset + 1),
      type: "turn.finished",
      data: {
        outcome: "completed",
        summary: `Шаг #${i} выполнен.`,
        files: [],
        checks: i === 2500 ? [{ command: "npm run typecheck", exit_code: 0 }] : [],
        unverified: [],
      },
    };
    perfEvents.push(ev1, ev2, ev3, ev4);
    // Keep only recent tail in globalJournal so startup SSE replay is tiny (historical events are served by /events)
    if (i > 2495) {
      globalJournal.push(ev1, ev2, ev3, ev4);
    }
  }

  // ---- Sample Diffs for Changes Panel ----
  const changesByChat = new Map([
    [
      "chat-normal",
      {
        turn_id: "t-norm-1",
        files: [
          {
            path: "src/styles/tokens.css",
            status: "modified",
            added: 38,
            deleted: 6,
            binary: false,
            cut: false,
            diff: [
              "@@ -1,6 +1,14 @@",
              " :root {",
              "-  --bg-app: #000000;",
              "+  --bg-app: #0f1115;",
              "+  --text: #e7ebf0;",
              " }",
              "+:root[data-theme=\"light\"] {",
              "+  --bg-app: #f7f8fa;",
              "+  --text: #161a20;",
              "+}",
            ].join("\n"),
          },
          {
            path: "src/App.tsx",
            status: "modified",
            added: 11,
            deleted: 2,
            binary: false,
            cut: false,
            diff: [
              "@@ -42,4 +42,8 @@",
              "-  document.documentElement.className = theme;",
              "+  document.documentElement.dataset.theme = theme;",
              "+  void api.patchSettings({ theme });",
            ].join("\n"),
          },
        ],
      },
    ],
    [
      "chat-limit",
      {
        turn_id: "t-lim-1",
        files: [
          {
            path: "src/importer.ts",
            status: "modified",
            added: 64,
            deleted: 19,
            binary: false,
            cut: true,
            diff: [
              "@@ -10,5 +10,9 @@",
              "-export function parse(raw: string) {",
              "+export function parse(raw: string, strict = true) {",
              "+  if (!raw.trim()) return [];",
            ].join("\n"),
          },
        ],
      },
    ],
  ]);

  // Queued message IDs per chat
  const queuesByChat = new Map([
    ["chat-queue", initialQueued.map((q) => ({ message_id: q.id, text: q.text }))],
  ]);

  // Active turn IDs per chat
  const activeTurns = new Map([
    ["chat-permission", "t-perm-1"],
    ["chat-queue", "t-q-0"],
    ["chat-unknown", "t-unk-1"],
  ]);

  // Pending permission -> chat/turn lookup
  const pendingPermissions = new Map([
    ["perm-1", { chatId: "chat-permission", turnId: "t-perm-1", agent: "codex" }],
  ]);

  return {
    getSeq: () => seq,
    nextSeq: () => ++seq,
    projects,
    agents,
    chats,
    settings: { check_updates: true, theme: "dark" },
    eventsByChat,
    globalJournal,
    changesByChat,
    queuesByChat,
    activeTurns,
    pendingPermissions,
    clientMessageIds: new Map(), // `${chatId}:${clientId}` -> { message_id, state }
    streamingBlocks: new Map(), // chatId -> Map<blockId, { turnId, text }>
    timersByChat: new Map(),
  };
}
