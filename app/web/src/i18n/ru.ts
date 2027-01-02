import type {
  ChatState,
  MessageDeliveryHow,
  MessageDeliveryState,
  PermissionAnswer,
  PermissionRisk,
  ToolKind,
  TurnOutcome,
  TurnStatusKind,
} from "../api/types";

export const ru = {
  appName: "NEXUS",
  loading: "Подключение к службе NEXUS…",
  retry: "Повторить",
  close: "Закрыть",
  cancel: "Отмена",
  copy: "Копировать",
  copied: "Скопировано",

  theme: {
    dark: "Тёмная тема",
    light: "Светлая тема",
    switchToLight: "Включить светлую тему",
    switchToDark: "Включить тёмную тему",
  },

  connection: {
    connecting: "Подключаюсь к службе…",
    disconnected: (attempt: number) =>
      attempt > 1
        ? `Связь со службой прервалась. Повторная попытка (${attempt})…`
        : "Связь со службой прервалась. Переподключаюсь…",
    reconnectedHint: "События и черновик сохраняются.",
  },

  sidebar: {
    title: "Проекты и чаты",
    newChat: "Новый чат",
    addProject: "Открыть папку",
    addProjectPlaceholder: "Путь к папке, например C:\\Мои проекты\\тест 1",
    addProjectSubmit: "Открыть",
    noProjects: "Добавьте папку проекта, чтобы начать разговор.",
    noChats: "В этой папке пока нет чатов.",
    untrustedBadge: "Не проверен",
    trash: (count: number) => (count > 0 ? `Корзина (${count})` : "Корзина"),
    openMenu: "Показать список чатов",
    closeMenu: "Скрыть список чатов",
    mockTrigger: "Сценарии макета",
  },

  billing: {
    banner: (names: string[]) =>
      `В Windows задан платный ключ: ${names.join(", ")}. Агенты его не получают и работают по подписке.`,
  },

  trust: {
    banner:
      "Папка ещё не проверена: настройки проекта, хуки и команды не выполняются, пока вы не подтвердите доверие.",
    action: "Доверять папке",
  },

  chat: {
    untitled: "Новый чат",
    stepFailed: "есть ошибка",
    emptyTitle: "Новый разговор",
    emptyHint: "Опишите задачу обычными словами — агент начнёт сразу, без лишних согласований.",
    selectOrCreate: "Выберите чат слева или создайте новый.",
    changesButton: (count: number) => (count > 0 ? `Изменения (${count})` : "Изменения"),
    loadOlder: "Загрузить более ранние сообщения",
    loadingOlder: "Загрузка истории…",
    waitsFor: (title: string) =>
      `Чат ждёт завершения работы в «${title}» (та же папка проекта).`,
    goToChat: "Перейти",
    continueQueue: (count: number) => `Продолжить очередь (${count})`,
    you: "Вы",
    stepsSummary: (count: number, running: boolean) => {
      const mod10 = count % 10;
      const mod100 = count % 100;
      const word =
        mod10 === 1 && mod100 !== 11
          ? "шаг"
          : mod10 >= 2 && mod10 <= 4 && (mod100 < 12 || mod100 > 14)
            ? "шага"
            : "шагов";
      return running ? `Выполнено ${count} ${word}…` : `Показать шаги (${count})`;
    },
    filesEdited: (count: number) => `Изменено файлов: ${count}`,
    planSummary: (done: number, total: number) => `Заметки агента (${done}/${total})`,
    unknownEvent: (type: string) => `Неизвестное событие: ${type}`,
    unknownEventHint: "Чат продолжил работу без сбоя.",
    switchAgentHint:
      "Смена агента в начатом чате выполняется через карточку передачи (будет подключена на Шаге 2).",
    switchedByAuto: "автоматически при лимите",
    switchedByUser: "по вашему запросу",
    switchedText: (from: string, to: string, by: "user" | "auto") =>
      `Переход с ${from} на ${to} (${by === "auto" ? "автоматически при лимите" : "по вашему запросу"})`,
    undoDone: (count: number, skipped: number) =>
      skipped > 0
        ? `Откачено файлов: ${count}, пропущено с вашими правками: ${skipped}`
        : `Откачено файлов: ${count}`,
  },

  chatState: {
    idle: "Готов",
    working: "Работает",
    asking: "Ждёт вас",
    waiting: "Ждёт папку",
    limit: "Лимит",
  } satisfies Record<ChatState, string>,

  turnStatus: {
    thinking: "Думает",
    command: "Выполняет команду",
    network: "Ждёт сеть",
    permission: "Ждёт вашего решения",
    limit: "Достигнут лимит",
  } satisfies Record<TurnStatusKind, string>,

  toolKind: {
    read: "Чтение",
    edit: "Правка",
    command: "Команда",
    search: "Поиск",
    other: "Шаг",
  } satisfies Record<ToolKind, string>,

  outcome: {
    completed: "Завершено",
    stopped: "Остановлено",
    failed: "Ошибка",
    limit: "Остановлено из-за лимита",
    interrupted: "Прервано",
  } satisfies Record<TurnOutcome, string>,

  proof: {
    files: "Файлы",
    checks: "Проверки",
    noChecks: "Проверки не запускались",
    unverified: "Не проверено",
    openDiff: "Показать правки",
    tokens: (agent: number, nexus: number) => {
      const total = agent + nexus;
      const pct = total > 0 ? ((nexus / total) * 100).toFixed(1) : "0.0";
      return `Токены: агент ${agent.toLocaleString("ru-RU")}, NEXUS ${nexus.toLocaleString("ru-RU")} (${pct} %)`;
    },
  },

  messageState: {
    sending: "отправка…",
    queued: "в очереди",
    delivered: "доставлено",
    failed: "не доставлено",
    removed: "удалено из очереди",
  } satisfies Record<MessageDeliveryState, string>,

  messageHow: {
    steered: "учтено на ходу",
    next_turn: "следующим ходом",
    after_stop: "после остановки",
  } satisfies Record<MessageDeliveryHow, string>,

  composer: {
    placeholder: "Напишите задачу или правку… (Enter — сказать сейчас, Ctrl+Enter — в очередь)",
    label: "Сообщение агенту",
    agentLabel: "Агент",
    sayNow: "Сказать сейчас",
    queue: "В очередь",
    stop: "Стоп",
    removeFromQueue: "Убрать из очереди",
    queuedBanner: (count: number) => `В очереди сообщений: ${count}`,
    cannotSteerTitle: (agentTitle: string) =>
      `${agentTitle} не принимает сообщения посреди работы. Что сделать с этим текстом?`,
    cannotSteerQueue: "В очередь",
    cannotSteerStopAndSay: "Остановить и сказать",
  },

  permission: {
    title: "Запрос разрешения",
    who: "Кто просит",
    action: "Действие",
    command: "Команда",
    paths: "Пути",
    url: "Адрес",
    actionName: (action: string) =>
      ({
        command: "Выполнить команду",
        edit: "Изменить файлы",
        read: "Прочитать файл",
        search: "Открыть страницу",
        web: "Выйти в сеть",
      })[action] ?? "Использовать инструмент",
    reason: "Зачем",
    notePlaceholder: "Комментарий агенту (необязательно)",
    allowOnce: "Разрешить",
    allowProject: "Всегда для этого проекта",
    deny: "Нет",
    risk: {
      delete: "Удаление",
      outside: "Вне проекта",
      network: "Сеть",
      install: "Установка",
      money: "Расходы",
      unknown: "Нужна проверка",
    } satisfies Record<PermissionRisk, string>,
    answered: {
      once: "Разрешено один раз",
      project: "Разрешено для проекта",
      no: "Отклонено",
    } satisfies Record<PermissionAnswer, string>,
    withdrawn: "Больше не нужно",
  },

  limits: {
    title: "Лимиты подписок",
    noData: "нет данных",
    windowName: (win: string) => {
      if (win === "five_hour") return "5 ч";
      if (win === "seven_day") return "нед";
      return win;
    },
    resetsAt: (iso: string | null) => {
      if (!iso) return "";
      const date = new Date(iso);
      if (Number.isNaN(date.getTime())) return "";
      const diffMs = date.getTime() - Date.now();
      if (diffMs <= 0) return "скоро";
      const mins = Math.round(diffMs / 60_000);
      if (mins < 60) return `${mins}м`;
      const hours = Math.floor(mins / 60);
      const remMins = mins % 60;
      if (hours < 24) return remMins > 0 ? `${hours}ч ${remMins}м` : `${hours}ч`;
      const days = Math.floor(hours / 24);
      return `${days}д`;
    },
    reachedTitle: (agentTitle: string) => `У ${agentTitle} закончился лимит`,
    reachedHint: "Работа не пропала — можно продолжить у другого агента или подождать сброса.",
    continueWith: (otherTitle: string) => `Продолжить в ${otherTitle}`,
    waitReset: "Подождать сброса",
    autoContinueLabel: "Продолжать самому при лимите",
    autoContinueShare: (share: number) => `Доля второй подписки: ${Math.round(share * 100)} %`,
    autoShort: "Продолжать самому",
    autoHint: (other: string, share: number) =>
      `Когда лимит кончится, NEXUS сам перейдёт в ${other} и потратит не больше ${Math.round(share * 100)} % его лимита.`,
    autoContinueNoData:
      "Автопродолжение не сработает, если второй агент не сообщает лимиты.",
  },

  missing: {
    title: "Чего не хватает",
    allGood: "Всё на месте",
    button: (count: number) => `Чего не хватает (${count})`,
    checkAgain: "Проверить ещё раз",
    checking: "Проверяю…",
    items: {
      git: {
        title: "Git",
        why: "Запоминает файлы перед работой агента. Без него изменения нельзя отменить.",
        source: "Издатель: The Git Development Community. Источник: каталог winget, файл с github.com. Windows может спросить разрешение.",
        action: "Установить",
        busy: "Устанавливаю…",
      },
      claude: {
        title: "Claude Code",
        why: "Официальная программа, через которую работает Claude.",
        source: "Издатель: Anthropic. Источник: каталог winget, файл с downloads.claude.ai.",
        action: "Установить",
        busy: "Устанавливаю…",
      },
      claude_login: {
        title: "Вход в Claude Code",
        why: "Нужен вход с подпиской Claude. Ключ API для этого не подходит: он платный.",
        source: "Откроется окно самой программы Claude Code. NEXUS не видит пароль и не хранит вход.",
        action: "Войти",
        busy: "Жду окончания входа…",
      },
      codex: {
        title: "Codex",
        why: "Официальная программа, через которую работает ChatGPT.",
        source: "Издатель: OpenAI. Источник: каталог winget, файл с github.com/openai.",
        action: "Установить",
        busy: "Устанавливаю…",
      },
      codex_login: {
        title: "Вход в Codex",
        why: "Нужен вход с подпиской ChatGPT. Ключ API для этого не подходит: он платный.",
        source: "Откроется окно самой программы Codex. NEXUS не видит пароль и не хранит вход.",
        action: "Войти",
        busy: "Жду окончания входа…",
      },
    },
  },

  notify: {
    asking: "Агент ждёт вашего ответа",
    done: "Агент закончил",
    limit: "Закончился лимит",
  },

  handoff: {
    title: (to: string) => `Продолжить в ${to}`,
    hint: (from: string, to: string) =>
      `${to} не видит разговор с ${from}. Он получит эту карточку и сразу продолжит в тех же файлах.`,
    loading: "Собираю карточку…",
    goal: "Цель",
    instructions: "Ваши указания, по одному в строке",
    nextStep: "Следующий шаг",
    nextStepEmpty: "Агент не оставил плана. Можно написать самому",
    files: "Изменённые файлы",
    checks: "Последние проверки",
    failed: "Что уже не получилось",
    plan: "План агента, не проверено",
    notes: "Слова агента, не проверено",
    planState: { done: "✓", active: "→", pending: "·" },
    lost: "Не перенесётся:",
    size: (tokens: number) => `Размер: до ${tokens} токенов из 8000`,
  },

  trash: {
    title: "Корзина",
    back: "К чатам",
    empty: "В корзине пусто.",
    restore: "Вернуть",
    remove: "Удалить чат",
    until: (iso: string | null) =>
      iso ? `удалится ${new Date(iso).toLocaleDateString("ru-RU", { day: "numeric", month: "long" })}` : "",
  },

  changes: {
    undo: "Отменить эти изменения",
    undoing: "Возвращаю файлы…",
    undone: "Эти изменения отменены.",
    hint: "Не возвращаются node_modules, .venv, результаты сборки и файлы больше 50 МБ.",
    conflictTitle: "Эти файлы менялись после агента:",
    conflictSkip: "Отменить остальное, эти не трогать",
    title: "Изменения",
    empty: "В этом чате пока нет изменённых файлов.",
    binary: "Двоичный файл — текстовый diff недоступен.",
    cut: "Показана часть изменений — файл слишком большой.",
    status: {
      added: "Новый",
      modified: "Изменён",
      deleted: "Удалён",
      renamed: "Переименован",
    },
  },
};

export function formatTime(iso: string): string {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "";
  return d.toLocaleTimeString("ru-RU", { hour: "2-digit", minute: "2-digit" });
}
