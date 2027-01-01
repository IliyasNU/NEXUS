import { execFileSync } from "node:child_process";
import { once } from "node:events";
import { readFileSync, writeFileSync } from "node:fs";
import { createServer } from "node:http";
import type { AddressInfo } from "node:net";
import path from "node:path";
import { type APIRequestContext, expect, type Page, test } from "@playwright/test";

const link = () => process.env.NEXUS_LINK ?? "";
const base = () => link().split("/#")[0] ?? "";
const stage = (...parts: string[]) => path.join(process.env.NEXUS_STAGE ?? "", ...parts);
const git = (repository: string, ...args: string[]) =>
  execFileSync("git", args, { cwd: stage(repository), encoding: "utf-8" }).trim();

const TODO = "Список дел в терминале";
const SHOP = "Каталог товаров с поиском";
const PLAN = "Ограничить частоту запросов";

/** Anything the browser complains about fails the test. */
const complaints: string[] = [];

test.beforeEach(async ({ page }) => {
  complaints.length = 0;
  page.on("pageerror", (error) => complaints.push(error.message));
  page.on("console", (message) => {
    // Refused requests are part of some tests. Broken ones are caught below.
    if (message.type() === "error" && !/status of 4\d\d/.test(message.text())) complaints.push(message.text());
  });
  page.on("response", (response) => {
    if (response.status() >= 500) complaints.push(`${response.status()} ${response.url()}`);
  });
  if (!test.info().title.startsWith("strangers")) {
    await page.goto(link());
    await expect(page.getByRole("heading", { name: "Обзор" })).toBeVisible();
  }
});

test.afterEach(() => expect(complaints).toEqual([]));
/** The page refreshes at any moment, so an intercepted answer may still be on its way when a test ends. */
test.afterEach(({ page }) => page.unrouteAll({ behavior: "wait" }));

async function open(page: Page, objective: string) {
  await page.getByRole("navigation", { name: "Цели в работе" }).getByRole("link", { name: objective }).click();
  await expect(page.getByRole("heading", { level: 1, name: objective })).toBeVisible();
}

const nav = (page: Page, name: string) => page.getByRole("navigation", { name: "Разделы" }).getByRole("link", { name });
const task = (page: Page, title: string) => page.locator(".react-flow").getByRole("button", { name: title });
/** Next.js has an alert of its own for screen readers. */
const refusal = (page: Page) => page.locator("p[role=alert]");
const panel = (page: Page, key: string) => page.locator(`[data-task="${key}"]`);
const signedIn = () => ({ Authorization: `Bearer ${link().split("token=")[1]}` });

/** Something that happens without the page: another tab, the command line, an agent. */
async function call(request: APIRequestContext, method: "GET" | "POST" | "PATCH", address: string, data?: object) {
  const answer = await request.fetch(`${base()}/api${address}`, { method, data, headers: signedIn() });
  expect(answer.ok(), await answer.text()).toBe(true);
  return answer.json();
}

test("strangers have to sign in", async ({ page }) => {
  await page.goto(base());
  await page.getByLabel("Ключ доступа").fill("wrong");
  await page.getByRole("button", { name: "Войти" }).click();
  await expect(refusal(page)).toHaveText("Неверный ключ доступа");
  await page.getByLabel("Ключ доступа").fill(link()); // the whole link is fine as well
  await page.getByRole("button", { name: "Войти" }).click();
  await expect(page.getByRole("heading", { name: "Обзор" })).toBeVisible();
});

test("strangers can use the link in a tab that is already open", async ({ page }) => {
  await page.goto(base());
  await expect(page.getByLabel("Ключ доступа")).toBeVisible();
  await page.evaluate((address) => location.assign(address), link()); // only the part after # is different
  await expect(page.getByRole("heading", { name: "Обзор" })).toBeVisible();
  expect(page.url()).not.toContain("token");
});

test("other programs on this computer do not get the key", async ({ page, context }) => {
  // For example a web application that an agent has written, when the user opens it to have a look.
  const received: string[] = [];
  const other = createServer((request, response) => {
    received.push(JSON.stringify(request.headers));
    response.end("<title>other</title>");
  }).listen(0, "127.0.0.1");
  await once(other, "listening");
  await page.goto(`http://127.0.0.1:${(other.address() as AddressInfo).port}/`);
  await expect(page).toHaveTitle("other");
  expect(await page.evaluate(() => localStorage.length)).toBe(0);
  other.close();
  expect(received.join().toLowerCase()).not.toMatch(/cookie|authorization/);
  expect(await context.cookies()).toEqual([]);
});

test("the overview shows what waits, who works and what is left", async ({ page }) => {
  expect(page.url()).not.toContain("token"); // the key does not stay in the address bar
  await expect(page.locator("[data-approval]")).toHaveCount(2); // the rest would push away who is working
  await expect(page.locator("[data-approval=blocked]")).toContainText("Не проходит: python3 -m py_compile search.py");
  await expect(page.getByRole("link", { name: "Все решения: 3" })).toBeVisible();
  await expect(nav(page, "Согласования")).toContainText("3");
  await expect(page.getByRole("link", { name: /delta.*cart/ })).toBeVisible();
  await expect(page.getByRole("link", { name: new RegExp(`нужна|в работе.*${SHOP}.*2 из 6 задач`) }).last()).toBeVisible();
  await expect(page.locator('[data-pool="pool-alpha"]')).toContainText("исчерпан");
  await expect(page.getByRole("meter", { name: /pool-gamma|gamma, 7 дней/ })).toHaveAttribute("aria-valuenow", "93");
});

test("the graph shows every task, in any window and after any reload", async ({ page }) => {
  await open(page, SHOP);
  const outside = () =>
    page.evaluate(() => {
      const area = document.querySelector(".react-flow")!.getBoundingClientRect();
      const boxes = [...document.querySelectorAll(".react-flow__node")].map((node) => node.getBoundingClientRect());
      const cut = boxes.filter((b) => b.top < area.top || b.bottom > area.bottom || b.left < area.left || b.right > area.right);
      return { tasks: boxes.length, cut: cut.length };
    });
  for (const [width, height] of [[1280, 800], [1920, 1080], [1024, 768]] as const) {
    await page.setViewportSize({ width, height });
    for (let visit = 0; visit < 3; visit++) {
      if (visit) await page.reload();
      await expect(task(page, "Отчёт о продажах за месяц")).toBeVisible();
      await expect.poll(outside).toEqual({ tasks: 6, cut: 0 });
    }
  }
  await task(page, "Корзина и пересчёт суммы").click(); // the panel is below the graph now, so the page goes there
  await expect(panel(page, "cart")).toBeInViewport({ ratio: 0.3 });
});

test("the timeline and the packet show how beta took over from alpha", async ({ page }) => {
  await open(page, TODO);
  const relay = page.locator("[data-relay]");
  await expect(relay.getByRole("link", { name: "работа, todo, alpha: исчерпан лимит" })).toBeVisible();
  await expect(relay.getByRole("link", { name: "проверка, todo, NEXUS: 2 из 5" })).toBeVisible();
  await expect(relay.getByRole("link", { name: "работа, todo, beta: завершено" })).toBeVisible();
  await expect(relay.locator("svg path")).toHaveCount(1);

  await page.getByRole("group", { name: "Ход работы" }).getByRole("button", { name: "Таблица" }).click();
  await expect(page.getByRole("row", { name: /todo.*alpha.*исчерпан лимит/ })).toBeVisible();

  await task(page, "Implement the todo list").click();
  await expect(panel(page, "todo").locator('[data-criterion="passed"]')).toHaveCount(5);
  await panel(page, "todo").getByRole("link", { name: "что получил" }).click();
  await expect(page.locator("pre")).toContainText("[PASSES] **list**");
  await expect(page.locator("pre")).toContainText("[NOT YET] **persist**");

  await page.getByRole("button", { name: "Изменения" }).click();
  await expect(page.getByRole("row", { name: /\+ .*if command == "delete":/ })).toBeVisible();
  await page.getByRole("button", { name: "Исходный вывод" }).click();
  await expect(page.locator("pre")).toContainText("Finished persist.");
  await expect(page.getByText("alpha, исчерпан лимит")).toBeVisible();
  await expect(page.getByText("(имитация)")).toBeVisible();
});

test("a plan goes back to the agent with a comment, and another one comes", async ({ page }) => {
  await open(page, PLAN);
  const request = page.locator("[data-approval=plan]");
  await expect(request).toContainText("2 задачи");
  await task(page, "Понятные ответы при превышении").click();
  await panel(page, "errors").getByRole("button", { name: "Отменить" }).click();
  await page.getByRole("dialog").getByRole("button", { name: "Отменить" }).click();
  await expect(request).toContainText("1 задача");

  await request.getByRole("button", { name: "Вернуть план" }).click();
  await expect(request.getByRole("button", { name: "Вернуть план" })).toBeDisabled();
  await request.getByLabel("Что изменить?").fill("Ответы при превышении всё-таки нужны.");
  await request.getByRole("button", { name: "Вернуть план" }).click();
  await expect(request).toContainText("2 задачи");
  await expect(page.locator("[data-relay]").getByRole("link", { name: /планирование/ })).toHaveCount(2);
  await nav(page, "Согласования").click();
  await expect(page.getByRole("row", { name: /отклонено.*Согласовать план.*всё-таки нужны/ })).toBeVisible();
});

test("a plan can be changed before it is approved, and then runs", async ({ page }) => {
  await open(page, PLAN);
  // No command can tell whether a new criterion holds, so somebody has to look at the work.
  await task(page, "Ограничить число запросов с одного адреса").click();
  await panel(page, "limits").getByRole("button", { name: "Изменить" }).click();
  await expect(page.getByLabel("Всегда проверять рецензентом")).not.toBeChecked();
  await page.getByRole("button", { name: "Ещё критерий" }).click();
  await page.getByLabel("Что должно быть верно").last().fill("Отказ объясняет, когда повторить запрос");
  await page.getByRole("button", { name: "Сохранить задачу" }).click();
  await expect(panel(page, "limits")).toContainText("Отказ объясняет, когда повторить запрос");
  await panel(page, "limits").getByRole("button", { name: "Изменить" }).click();
  await expect(page.getByLabel("Всегда проверять рецензентом")).toBeChecked();
  await page.getByRole("dialog").getByRole("button", { name: "Отмена" }).click();

  await task(page, "Понятные ответы при превышении").click();
  await panel(page, "errors").getByRole("button", { name: "Изменить" }).click();
  const dialog = page.getByRole("dialog");
  await dialog.getByLabel("Название").fill("Ответы с кодом 429");

  // Neither a selection that ends beside the dialog nor a click there throws away what was typed.
  const box = (await dialog.getByLabel("Название").boundingBox()) ?? { x: 0, y: 0, width: 0, height: 0 };
  await page.mouse.move(box.x + 60, box.y + box.height / 2);
  await page.mouse.down();
  await page.mouse.move(4, 4, { steps: 3 });
  await page.mouse.up();
  await page.mouse.click(4, 4);
  await expect(dialog.getByLabel("Название")).toHaveValue("Ответы с кодом 429");
  await dialog.getByLabel("Что должно быть верно").first().fill("Модуль errors.py не пустой");
  await dialog.getByLabel("Команда проверки").first().fill("test -s errors.py && true");
  await dialog.getByRole("button", { name: "Сохранить задачу" }).click();
  await expect(dialog).toBeHidden();
  await expect(panel(page, "errors")).toContainText("Модуль errors.py не пустой");
  await expect(panel(page, "errors")).toContainText("test -s errors.py && true");
  await expect(panel(page, "errors")).toContainText("python3 -m py_compile errors.py"); // the other check is untouched

  await page.getByRole("button", { name: "Согласовать план" }).click();
  await expect(page.locator("[data-approval]")).toHaveCount(0);
  await expect(page.locator("header [data-state=active]")).toBeVisible();
});

test("a result is looked at, sent back only with a reason, and accepted", async ({ page }) => {
  const request = page.locator("[data-approval=accept]");
  await request.getByRole("button", { name: "Посмотреть изменения" }).click();
  await expect(page.getByRole("dialog").getByText("todo/store.py").first()).toBeVisible();
  await page.mouse.click(4, 4); // beside the dialog, which has nothing to lose
  await expect(page.getByRole("dialog")).toBeHidden();
  await expect(request.getByRole("button", { name: "Посмотреть изменения" })).toBeFocused();

  await request.getByRole("button", { name: "Нужны правки" }).click();
  await expect(request.getByRole("button", { name: "Нужны правки" })).toBeDisabled();
  await request.getByRole("button", { name: "Отмена" }).click();

  expect(git("todo-app", "branch", "--list", "nexus/*")).toBe("");
  await request.getByRole("button", { name: "Принять результат" }).click();
  await expect(request).toBeHidden();
  await page.getByRole("main").getByRole("link", { name: TODO }).click();
  await expect(page.getByText("nexus/spisok-del-v-terminale", { exact: true })).toBeVisible();
  expect(git("todo-app", "log", "--format=%an", "-1", "nexus/spisok-del-v-terminale")).not.toContain("nexus");
  expect(git("todo-app", "status", "--porcelain")).toBe("");
  expect(git("todo-app", "ls-files")).not.toContain("todo/store.py");
  execFileSync("bash", ["-c", (await page.getByText("merge nexus/").textContent())!]); // the command it offers
  expect(git("todo-app", "ls-files")).toContain("todo/store.py");
});

test("somebody outside of NEXUS gets the files and brings back a patch", async ({ page }) => {
  await page.getByRole("listitem").filter({ hasText: "Ждёт исполнителя вне NEXUS" }).getByRole("link").click();
  const [download] = await Promise.all([
    page.waitForEvent("download"),
    page.getByRole("button", { name: "Скачать пакет" }).click(),
  ]);
  const zip = stage("bundle.zip");
  await download.saveAs(zip);
  const names = execFileSync("python3", ["-m", "zipfile", "-l", zip], { encoding: "utf-8" });
  expect(names).toContain("catalog.py");

  const patch = stage("export.patch");
  const rows = Array.from({ length: 700 }, (_, i) => `+товар ${i + 1}\n`).join("");
  const wide = Array.from({ length: 700 }, (_, i) => `+строка ${i + 1} ${"-".repeat(100)}\n`).join("");
  writeFileSync(
    patch,
    `--- /dev/null\n+++ b/export.py\n@@ -0,0 +1 @@\n+READY = True\n` +
      `--- /dev/null\n+++ "b/товары \\"новые\\".csv"\n@@ -0,0 +1,700 @@\n${rows}` +
      `--- /dev/null\n+++ b/wide.txt\n@@ -0,0 +1,700 @@\n${wide}` +
      `--- /dev/null\n+++ b/logo.svg\n@@ -0,0 +1 @@\n+<svg xmlns="http://www.w3.org/2000/svg" width="40" height="30"/>\n`,
  );
  await page.getByLabel("Что сделано и что осталось").fill("Выгрузка готова.");
  await page.getByLabel(/Архив с изменёнными файлами/).setInputFiles(patch);
  await page.getByRole("button", { name: "Сдать результат" }).click();
  await expect(page.getByRole("heading", { name: "Эту задачу выполняет кто-то вне NEXUS" })).toBeHidden();
  await open(page, SHOP);
  await expect(task(page, "Выгрузка каталога в CSV")).toContainText("готова");

  await task(page, "Выгрузка каталога в CSV").click();
  await panel(page, "export").getByRole("button", { name: "Показать изменения" }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog.getByRole("row", { name: "+ READY = True" })).toBeVisible();
  const long = dialog.locator("details").filter({ hasText: 'товары "новые".csv' });
  await expect(long.getByRole("row")).toHaveCount(0);
  await long.getByRole("button", { name: "Много изменений: 700 строк. Показать" }).click();
  await expect(long.getByRole("row", { name: "+ товар 700" })).toBeVisible();
  const cut = dialog.locator("details").filter({ hasText: "wide.txt" });
  await cut.getByRole("button", { name: "Показать файл до конца" }).click();
  await expect(cut.getByRole("row", { name: /строка 700 / })).toBeVisible();
  await expect(cut.getByRole("row", { name: /строка 1 / })).toBeVisible();

  const picture = dialog.getByRole("img", { name: "Стало" });
  await expect.poll(() => picture.evaluate((image: HTMLImageElement) => image.naturalWidth)).toBe(40);
  const [saved] = await Promise.all([
    page.waitForEvent("download"),
    dialog.getByRole("button", { name: "Скачать файл: export.py" }).click(),
  ]);
  expect(saved.suggestedFilename()).toBe("export.py");
  expect(readFileSync(await saved.path(), "utf-8")).toBe("READY = True\n");
  await expect(dialog.getByRole("row", { name: "+ READY = True" })).toBeVisible(); // the button does not fold the file
});

test("changes appear without reloading: a running agent loses its limit", async ({ page, context }) => {
  await open(page, SHOP);
  await expect(task(page, "Корзина и пересчёт суммы")).toContainText("выполняется");
  const other = await context.newPage();
  await other.goto(`${base()}/`);
  await other.getByRole("link", { name: /delta.*cart/ }).click();
  await other.getByRole("button", { name: "Оборвать, как при исчерпании лимита" }).click();
  await other.getByRole("dialog").getByRole("button", { name: "Оборвать, как при исчерпании лимита" }).click();
  await expect(other.locator("header [data-state=quota_exhausted]")).toBeVisible();
  await expect(task(page, "Корзина и пересчёт суммы")).toContainText("в очереди");
  await task(page, "Корзина и пересчёт суммы").click();
  await expect(panel(page, "cart")).toContainText("Лимиты исчерпаны до");

  // The user lets somebody else have it.
  await panel(page, "cart").getByLabel("Исполнитель").selectOption("gamma");
  await expect(task(page, "Корзина и пересчёт суммы")).toContainText("готова");
});

test("a blocked task shows what failed", async ({ page }) => {
  await open(page, SHOP);
  const hint = "Подсказка агенту, если она нужна";
  await page.getByLabel(hint).fill("Закройте скобку.");
  await task(page, "Поиск по названию и артикулу").click();
  const details = panel(page, "search");
  await expect(details.getByLabel(hint)).toHaveValue("Закройте скобку."); // the request has moved, the text as well
  await expect(details.locator("[data-approval=blocked]")).toContainText("Три запуска подряд падают одни и те же проверки без прогресса");
  await details.getByText("Вывод проверки").click();
  await expect(details.locator("pre")).toContainText("SyntaxError");
  await details.getByRole("button", { name: "Закрыть задачу" }).click();
  await expect(page.getByLabel(hint)).toHaveValue("Закройте скобку.");
});

test("shared memory can be corrected", async ({ page }) => {
  await nav(page, "Проекты").click();
  await page.getByRole("navigation", { name: "Проекты" }).getByRole("link", { name: /shop-api/ }).click();
  await page.getByLabel("Вид").selectOption("constraint");
  await page.getByRole("textbox", { name: "Запись", exact: true }).fill("Все даты в UTC.");
  await page.getByRole("button", { name: "Записать" }).click();
  const entry = page.getByRole("listitem").filter({ hasText: "Все даты в UTC." });
  await entry.getByRole("button", { name: "Изменить" }).click();
  await page.getByRole("textbox", { name: "Запись" }).first().fill("Все даты и время в UTC.");
  await page.getByRole("button", { name: "Сохранить" }).click();
  const changed = page.getByRole("listitem").filter({ hasText: "Все даты и время в UTC." });
  await changed.getByRole("button", { name: "Убрать" }).click();
  await expect(page.getByText("Убранные: 1")).toBeVisible();
});

test("agents and resources can be set up", async ({ page, request }) => {
  await nav(page, "Агенты и ресурсы").click();
  await expect(page.getByRole("row", { name: /beta 1 .*имитация/ })).toBeVisible(); // what it used this week
  const beta = page.locator('[data-agent="beta"]');
  await beta.getByLabel("Приоритет").fill("7");
  await beta.getByLabel("Приоритет").press("Enter");
  await expect(page.locator("[data-agent]").first()).toHaveAttribute("data-agent", "beta"); // sorted by priority
  await expect(beta).toContainText("Навыки: python");
  await beta.getByLabel("ревью").check();
  await expect(beta.getByLabel("ревью")).toBeChecked();
  await expect(beta).toContainText("Навыки: python"); // a role is not everything an agent can do
  await call(request, "PATCH", "/agents/beta", { priority: 8 });
  await expect(beta.getByLabel("Приоритет")).toHaveValue("8");
  await beta.getByLabel("Приоритет").focus();
  await page.keyboard.press("Tab");
  await expect.poll(async () => (await call(request, "GET", "/state")).agents[0].priority).toBe(8);

  const dialog = page.getByRole("dialog");
  await page.getByRole("button", { name: "Добавить ресурс" }).click();
  await dialog.getByLabel("Название").fill("Claude API");
  await dialog.getByLabel("Имя").fill("claude-api");
  await dialog.getByLabel("Провайдер").fill("anthropic");
  await dialog.getByLabel("Оплата").selectOption("api");
  await dialog.getByRole("button", { name: "Добавить ресурс" }).click();
  const pool = page.locator('[data-pool="claude-api"]');
  await expect(pool).toContainText("Траты не разрешены");
  await pool.getByLabel("Разрешить всего, $").fill("8.72"); // what is left of an amount is seldom round
  await pool.getByRole("button", { name: "Разрешить" }).click();
  await expect(pool).toContainText("Потрачено $0.00 из $8.72");

  // Codex reports no costs, so an amount could not be enforced.
  await page.getByRole("button", { name: "Добавить агента" }).click();
  await dialog.getByLabel("Программа").selectOption("codex");
  await dialog.getByLabel("Имя").fill("codex-api");
  await dialog.getByLabel("Ресурс").selectOption("claude-api");
  await dialog.getByRole("button", { name: "Добавить агента" }).click();
  await expect(refusal(page)).toContainText("не сообщает стоимость");
  await dialog.getByRole("button", { name: "Закрыть" }).click();
});

test("agents, resources and projects can be changed and removed", async ({ page, request }) => {
  await call(request, "POST", "/pools", { id: "spare-plan", provider: "openai", label: "Запасной" });
  await call(request, "POST", "/agents", { id: "spare", adapter: "mock", pool_id: "spare-plan" });
  await nav(page, "Агенты и ресурсы").click();
  const dialog = page.getByRole("dialog");
  const spare = page.locator('[data-agent="spare"]');
  await spare.getByRole("button", { name: "Изменить" }).click();
  await dialog.getByLabel("Модель").fill("big");
  await dialog.getByLabel("Глубина рассуждений").fill("high");
  await dialog.getByLabel("Навыки").fill("react, sql");
  await dialog.getByRole("button", { name: "Сохранить" }).click();
  await expect(dialog).toBeHidden();
  await expect(spare).toContainText("Имитация агента, big, high");
  await expect(spare).toContainText("Навыки: react, sql");
  await expect(spare.getByLabel("разработка")).toBeChecked(); // the roles stay
  await spare.getByLabel("Задач сразу").fill("99");
  await spare.getByLabel("Задач сразу").press("Enter");
  await expect(dialog).toContainText("задач сразу: должно быть не больше 32");
  await dialog.getByRole("button", { name: "Закрыть" }).click();

  const pool = page.locator('[data-pool="spare-plan"]');
  await pool.getByRole("button", { name: "Изменить" }).click();
  await dialog.getByRole("button", { name: "Убрать ресурс" }).click();
  await dialog.last().getByRole("button", { name: "Убрать ресурс" }).click();
  await expect(refusal(page)).toContainText("ещё пользуются агенты: spare");
  await dialog.last().getByRole("button", { name: "Закрыть" }).last().click();
  await dialog.getByRole("button", { name: "Отмена" }).click();
  await spare.getByRole("button", { name: "Изменить" }).click();
  await dialog.getByRole("button", { name: "Убрать агента" }).click();
  await dialog.last().getByRole("button", { name: "Убрать агента" }).click();
  await expect(spare).toHaveCount(0);
  await expect(dialog).toHaveCount(0);

  const repository = stage("extra");
  execFileSync("git", ["init", "-q", "-b", "main", repository]);
  await call(request, "POST", "/projects", { path: repository });
  await nav(page, "Проекты").click();
  const list = page.getByRole("navigation", { name: "Проекты" });
  await list.getByRole("link", { name: /extra/ }).click();
  await page.getByLabel("Имя").fill("Заметки");
  await page.getByRole("button", { name: "Сохранить" }).click();
  await expect(list.getByRole("link", { name: /Заметки/ })).toBeVisible();
  await page.getByRole("button", { name: "Удалить проект" }).click();
  await dialog.getByRole("button", { name: "Удалить проект" }).click();
  await expect(list.getByRole("link", { name: /Заметки/ })).toHaveCount(0);
});

test("an objective with tasks of one's own runs to the end", async ({ page }) => {
  await page.getByRole("link", { name: "Новая цель" }).click();
  await page.getByLabel("Проект").selectOption({ label: "shop-api" });
  await page.getByRole("button", { name: "Составлю сам" }).click();
  await page.getByLabel("Что нужно получить").fill("Две заметки");
  await page.getByLabel("Название").fill("Схема ещё раз");
  await page.getByLabel("Ключ").fill("schema");
  await page.getByLabel("Что должно быть верно").fill("Модуль на месте");
  await page.getByLabel("Команда проверки").fill("test -s schema.py");
  await page.getByLabel("Исполнитель").selectOption("gamma");
  await page.getByRole("button", { name: "Ещё задача" }).click();
  await page.getByLabel("Название").nth(1).fill("Каталог ещё раз");
  await page.getByLabel("Ключ").nth(1).fill("catalog");
  await page.getByLabel("Что должно быть верно").nth(1).fill("Модуль на месте");
  await page.getByLabel("Команда проверки").nth(1).fill("test -s catalog.py");
  await page.getByLabel("Исполнитель").nth(1).selectOption("gamma");
  await page.getByRole("checkbox", { name: "schema" }).check();
  await page.getByLabel("Итоговые проверки").fill("test -s schema.py\ntest -s catalog.py");
  await page.getByRole("button", { name: "Поставить цель" }).click();
  await expect(page.getByRole("heading", { level: 1, name: "Две заметки" })).toBeVisible();
  await expect(page.locator("[data-approval=accept]")).toContainText("nexus/dve-zametki");
  await expect(page.getByText("test -s catalog.py")).toBeVisible();
});

test("a setup that fails can be found and repaired", async ({ page, request }) => {
  const { id } = (await call(request, "GET", "/state")).projects.find((p: { name: string }) => p.name === "shop-api");
  await page.goto(`${base()}/projects/?id=${id}`);
  await page.getByLabel("Подготовка копии").fill("echo there is no package.json; exit 3");
  await page.getByRole("button", { name: "Сохранить" }).click();
  await expect(page.getByRole("button", { name: "Сохранить" })).toBeHidden();
  const tasks = [{ key: "schema", title: "Схема", agent: "gamma", checks: [{ id: "there", run: "test -s schema.py" }] }];
  const spec = { title: "Подготовка", tasks: [{ ...tasks[0], criteria: [{ id: "there", text: "Файл есть", check: "there" }] }] };
  await call(request, "POST", `/projects/${id}/objectives`, { spec });

  await open(page, "Подготовка");
  const blocked = page.locator("[data-approval=blocked]");
  await expect(blocked).toContainText("Не проходит подготовка копии");
  await page.locator("[data-relay]").getByRole("link", { name: /работа/ }).last().click();
  await expect(page.getByRole("button", { name: "Подготовка копии" })).toHaveAttribute("aria-pressed", "true");
  await expect(page.locator("pre")).toHaveText("there is no package.json\n");
  await page.getByRole("complementary").getByRole("link", { name: "Настройки проекта" }).click();
  await page.getByLabel("Подготовка копии").fill("");
  await page.getByRole("button", { name: "Сохранить" }).click();
  await expect(page.getByRole("button", { name: "Сохранить" })).toBeHidden();
  await open(page, "Подготовка");
  await blocked.getByRole("button", { name: "Попробовать снова" }).click();
  await expect(page.locator("[data-approval=accept]")).toBeVisible();
});

test("a hidden tab still counts what waits, and a dead connection is noticed", async ({ page, request }) => {
  const streams: string[] = [];
  page.on("request", (r) => void (r.url().endsWith("/api/stream") && streams.push(r.url())));
  await page.clock.install();
  await page.goto(`${base()}/`);
  await expect.poll(() => streams.length).toBe(1);
  await expect(page).toHaveTitle(/^\(\d+\) Обзор · NEXUS$/);
  await page.clock.fastForward(41_000); // longer than the server is ever silent
  await expect(page.getByText("Нет связи, переподключаемся")).toBeVisible();
  await page.clock.fastForward(2_000);
  await expect(page.getByText("Нет связи, переподключаемся")).toBeHidden();
  expect(streams.length).toBe(2);

  const hide = (hidden: boolean) =>
    page.evaluate((value) => {
      Object.defineProperty(document, "hidden", { value, configurable: true });
      document.dispatchEvent(new Event("visibilitychange"));
    }, hidden);
  const state = await call(request, "GET", "/state");
  const count = state.approvals.length;
  await expect(page).toHaveTitle(`(${count}) Обзор · NEXUS`);
  await hide(true);
  const spec = { title: "Ещё одна", autonomy: "manual", tasks: [{ key: "a", title: "A" }] };
  const { id } = await call(request, "POST", `/projects/${state.projects[0].id}/objectives`, { spec });
  await page.clock.fastForward(31_000);
  await page.clock.fastForward(2_000);
  await expect(page).toHaveTitle(`(${count + 1}) Обзор · NEXUS`);
  expect(streams.length).toBe(2);
  await hide(false);
  await call(request, "POST", `/objectives/${id}/cancel`, {});
  await expect(page).toHaveTitle(`(${count}) Обзор · NEXUS`);
});

test("the browser says when something waits and nobody looks", async ({ page, request }) => {
  await page.addInitScript(() => {
    const shown: { title: string; body?: string; onclick?: () => void }[] = [];
    class Stand {
      static permission = "default";
      static requestPermission = async () => (Stand.permission = "granted");
      onclick?: () => void;
      constructor(
        readonly title: string,
        readonly options: { body: string },
      ) {
        shown.push(this);
      }
      close() {}
    }
    Object.assign(globalThis, { Notification: Stand, shown });
  });
  await page.reload();
  const shown = () =>
    page.evaluate(() => (globalThis as unknown as { shown: { title: string; options: { body: string } }[] }).shown.map((n) => [n.title, n.options.body]));
  await page.getByRole("button", { name: "Уведомления" }).click();
  await expect(page.getByRole("button", { name: "Уведомления" })).toHaveAttribute("aria-pressed", "true");
  const state = await call(request, "GET", "/state");
  const { id } = state.projects.find((p: { name: string }) => p.name === "shop-api");
  const propose = (title: string) =>
    call(request, "POST", `/projects/${id}/objectives`, { spec: { title, autonomy: "manual", tasks: [{ key: "a", title }] } });
  await propose("Пока смотрят");
  await expect(page.getByRole("navigation", { name: "Цели в работе" }).getByRole("link", { name: "Пока смотрят" })).toBeVisible();
  await expect(page).toHaveTitle(`(${state.approvals.length + 1}) Обзор · NEXUS`);
  await page.evaluate(() => (document.hasFocus = () => false));
  await propose("Пока не смотрят");
  await expect.poll(shown).toEqual([["Согласовать план", "Пока не смотрят"]]); // and nothing about what is on the screen
  await page.evaluate(() => (globalThis as unknown as { shown: { onclick: () => void }[] }).shown[0]?.onclick());
  await expect(page.getByRole("heading", { level: 1, name: "Пока не смотрят" })).toBeVisible();
});

test("a disk that is nearly full is announced on every page", async ({ page }) => {
  await page.route("**/api/state", async (route) => {
    const answer = await route.fetch();
    const state = await answer.json();
    await route.fulfill({ response: answer, json: { ...state, system: { ...state.system, disk_free: 3e8 } } });
  });
  await nav(page, "История").click();
  await page.reload();
  await expect(page.getByText(/На диске осталось 300 МБ/)).toBeVisible();
});

test("mistakes in a plan are explained in Russian", async ({ page }) => {
  await page.getByRole("link", { name: "Новая цель" }).click();
  await page.getByRole("button", { name: "Готовый YAML" }).click();
  await page.getByRole("textbox", { name: "План" }).fill("title: A\ntasks:\n  - {key: a, title: A, depends_on: [b]}\n");
  await page.getByRole("button", { name: "Поставить цель" }).click();
  await expect(refusal(page)).toContainText("зависит от неизвестных задач: b");
  await page.getByRole("textbox", { name: "План" }).fill("title: A\ntasks:\n  - {key: a, title: A}\n  - {key: b}\n");
  await page.getByRole("button", { name: "Поставить цель" }).click();
  await expect(refusal(page)).toContainText("задача 2, название: обязательное поле не заполнено");
});

test("a plan can begin with the example", async ({ page, request }) => {
  await page.getByRole("link", { name: "Новая цель" }).click();
  await page.getByRole("button", { name: "Готовый YAML" }).click();
  await page.getByRole("button", { name: "Вставить пример" }).click();
  await page.getByRole("button", { name: "Поставить цель" }).click();
  await expect(page.getByRole("heading", { level: 1, name: "Приветствие в терминале" })).toBeVisible();
  await call(request, "POST", `/objectives/${new URL(page.url()).searchParams.get("id")}/cancel`, {});
});

test("the history can be filtered", async ({ page }) => {
  await nav(page, "История").click();
  await expect(page.getByText("Цель создана: Две заметки")).toBeVisible();
  const rows = page.getByRole("listitem");
  while (!(await page.getByText("Проект todo-app добавлен").isVisible())) {
    const before = await rows.count();
    await page.getByRole("button", { name: "Показать ещё" }).click();
    await expect.poll(() => rows.count()).toBeGreaterThan(before);
  }

  await page.getByLabel("Цель").selectOption({ label: TODO });
  await expect(page.getByText("Цель создана: Две заметки")).toBeHidden();
  await expect(page.getByText(/Передача: alpha → beta/)).toBeVisible();
  await expect(page.getByText(`Цель создана: ${TODO}`)).toBeVisible();
  await expect(page.getByText(/Контрольная точка/)).toHaveCount(0);
  await page.getByRole("button", { name: "Всё", exact: true }).click();
  await expect(page.getByText(/Контрольная точка/).first()).toBeVisible();
});

test("every page fits a narrow window", async ({ page }) => {
  await page.setViewportSize({ width: 400, height: 800 });
  await page.getByRole("main").getByRole("link", { name: new RegExp(SHOP) }).first().click();
  await expect(page.getByRole("heading", { level: 1, name: SHOP })).toBeVisible();
  const pages = [page.url(), ...["/", "/approvals/", "/projects/", "/agents/", "/history/", "/new/", "/chat/"].map((p) => base() + p)];
  for (const address of pages) {
    await page.goto(address);
    await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth - innerWidth);
    expect(overflow, address).toBeLessThanOrEqual(0);
  }
});

test("tabbing through a large graph brings every focused task into view", async ({ page, request }) => {
  const project = (await call(request, "GET", "/state")).projects.find((p: { name: string }) => p.name === "shop-api");
  const tasks = Array.from({ length: 20 }, (_, i) => {
    const n = i + 1;
    const deps = n === 1 ? [] : n <= 6 ? ["t1"] : n <= 12 ? [`t${((n - 7) % 5) + 2}`] : n <= 17 ? [`t${((n - 13) % 6) + 7}`] : n === 18 ? ["t13", "t14"] : n === 19 ? ["t15", "t16", "t17"] : ["t18", "t19"];
    return { key: `t${n}`, title: `Задача номер ${n}: компонент обработки данных`, depends_on: deps };
  });
  const created = await call(request, "POST", `/projects/${project.id}/objectives`, {
    spec: { title: "План из 20 задач (фокус)", autonomy: "manual", tasks },
  });
  try {
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.goto(`${base()}/objective/?id=${created.id}`);
    await expect(page.getByRole("heading", { level: 1, name: "План из 20 задач (фокус)" })).toBeVisible();
    await expect(page.getByText("Здесь только часть плана")).toBeVisible();
    const nodes = page.locator(".react-flow__node button");
    await expect(nodes).toHaveCount(20);
    await expect
      .poll(() =>
        nodes.evaluateAll(
          (els) => els.length === 20 && els.every((el) => getComputedStyle(el).visibility === "visible"),
        ),
      )
      .toBe(true);
    await nodes.first().focus();
    let visited = 0;
    for (let i = 0; i < 20; i++) {
      await expect
        .poll(() =>
          page.evaluate(() => {
            const el = document.activeElement;
            const rfEl = document.querySelector(".react-flow");
            const rf = rfEl?.getBoundingClientRect();
            if (!el || !rf || !rfEl || !el.closest(".react-flow__node")) return { ok: false, why: "not on node" };
            const r = el.getBoundingClientRect();
            const inside =
              r.left >= rf.left - 1 && r.right <= rf.right + 1 && r.top >= rf.top - 1 && r.bottom <= rf.bottom + 1;
            const scrolled = rfEl.scrollLeft !== 0 || rfEl.scrollTop !== 0;
            return {
              ok: inside && !scrolled,
              why: `${(el.textContent ?? "").trim().slice(0, 24)} inside=${inside} scroll=${rfEl.scrollLeft},${rfEl.scrollTop}`,
            };
          }),
        )
        .toMatchObject({ ok: true });
      visited++;
      if (i < 19) await page.keyboard.press("Tab");
    }
    expect(visited).toBe(20);

    // The mouse must hit what it points at, also a task of which only the edge can be seen.
    await page.reload();
    await expect(page.getByText("Здесь только часть плана")).toBeVisible();
    await expect(nodes).toHaveCount(20);
    const edge = () =>
      page.evaluate(() => {
        const area = document.querySelector(".react-flow")!.getBoundingClientRect();
        for (const node of document.querySelectorAll(".react-flow__node button")) {
          const box = node.getBoundingClientRect();
          const [left, right] = [Math.max(box.left, area.left), Math.min(box.right, area.right)];
          const [top, bottom] = [Math.max(box.top, area.top), Math.min(box.bottom, area.bottom)];
          const seen = (right - left) * (bottom - top);
          const [x, y] = [(left + right) / 2, (top + bottom) / 2];
          const cut = seen < box.width * box.height * 0.35;
          if (right - left > 8 && bottom - top > 8 && cut && node.contains(document.elementFromPoint(x, y))) return { x, y };
        }
        return null;
      });
    const pane = await page.evaluate(() => {
      const area = document.querySelector(".react-flow")!.getBoundingClientRect();
      for (let y = area.top + 6; y < Math.min(area.bottom, innerHeight); y += 6)
        for (let x = area.left + 200; x < area.right; x += 6)
          if (document.elementFromPoint(x, y)?.classList.contains("react-flow__pane")) return { x, y };
      throw new Error("no empty place");
    });
    await page.mouse.move(pane.x, pane.y);
    await page.mouse.down();
    for (let moved = 0; moved < 400 && !(await edge()); moved += 15) await page.mouse.move(pane.x - moved, pane.y);
    await page.mouse.up();
    const point = (await edge())!;
    await page.mouse.move(point.x, point.y);
    await page.mouse.down();
    await page.waitForTimeout(100); // as long as a finger needs
    await page.mouse.up();
    await expect(page.locator("aside[data-task]")).toBeVisible();
  } finally {
    await call(request, "POST", `/objectives/${created.id}/cancel`, {});
  }
});

test("long unbroken titles do not overflow approvals or objective pages", async ({ page, request }) => {
  const state = await call(request, "GET", "/state");
  const project = state.projects.find((p: { name: string }) => p.name === "shop-api");
  const title = "Очень длинное название с длинным_непрерывным_идентификатором_который_не_должен_ломать_разметку_на_телефоне_и_планшете_и_десктопе_1234567890";
  const created = await call(request, "POST", `/projects/${project.id}/objectives`, {
    spec: {
      title,
      description: `Описание ${"а".repeat(120)}`,
      autonomy: "manual",
      tasks: [{ key: "very-long-key-01", title: "Длинное_название_".repeat(6) }],
    },
  });
  try {
    for (const [width, height] of [[390, 844], [1024, 768], [1440, 900]] as const) {
      await page.setViewportSize({ width, height });
      for (const route of [`/objective/?id=${created.id}`, "/approvals/"]) {
        await page.goto(`${base()}${route}`);
        await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
        const overflow = await page.evaluate(() => document.documentElement.scrollWidth - innerWidth);
        expect(overflow, `${width} ${route}`).toBeLessThanOrEqual(0);
      }
    }

    await page.setViewportSize({ width: 390, height: 844 });
    const createdObj = await call(request, "GET", `/objectives/${created.id}`);
    const panels = [`/objective/?id=${created.id}&task=${createdObj.tasks[0].id}`];
    const staged = state.objectives.find((o: { title: string }) => o.title.includes("Каталог товаров"));
    if (staged) {
      const stagedObj = await call(request, "GET", `/objectives/${staged.id}`);
      const searchTask = stagedObj.tasks.find((t: { key: string }) => t.key === "search");
      if (searchTask) panels.push(`/objective/?id=${staged.id}&task=${searchTask.id}`);
    }
    for (const route of panels) {
      await page.goto(`${base()}${route}`);
      await expect(page.locator("aside[data-task]")).toBeVisible();
      const metrics = await page.evaluate(() => {
        const aside = document.querySelector("aside[data-task]") as HTMLElement;
        return {
          pageOverflow: document.documentElement.scrollWidth - innerWidth,
          asideOverflow: aside.scrollWidth - aside.clientWidth,
          asideRightOverflow: aside.getBoundingClientRect().right - innerWidth,
        };
      });
      expect(metrics.pageOverflow, `page ${route}`).toBeLessThanOrEqual(0);
      expect(metrics.asideOverflow, `aside scroll ${route}`).toBeLessThanOrEqual(1);
      expect(metrics.asideRightOverflow, `aside right ${route}`).toBeLessThanOrEqual(1);
    }
  } finally {
    await call(request, "POST", `/objectives/${created.id}/cancel`, {});
  }
});


test("a two-task draft stays local and survives a reload", async ({ page }) => {
  const submissions: string[] = [];
  page.on("request", (r) => {
    if (r.method() === "POST" && r.url().endsWith("/objectives")) submissions.push(r.url());
  });
  await page.getByRole("link", { name: "Новая цель" }).click();
  await page.getByRole("button", { name: "Пример из двух задач" }).click();
  await expect(page.getByLabel("Название", { exact: true })).toHaveCount(2);
  await page.getByRole("button", { name: "Сохранить черновик" }).click();
  await expect(page.getByText("Сохранено на этом устройстве")).toBeVisible();
  await page.reload();
  await page.getByText("Черновики проекта", { exact: false }).click();
  await page.getByRole("button", { name: "Приветствие в терминале с автотестами", exact: true }).click();
  await expect(page.getByLabel("Название", { exact: true }).last()).toHaveValue("Проверить оба сценария автотестами");
  expect(submissions).toEqual([]);
});

test("a conversation, a proposal, and the work that comes out of it", async ({ page }) => {
  const own = page.locator("[data-role=user]");
  const answers = page.locator("[data-role=agent]");
  const composer = page.getByRole("textbox", { name: "Сообщение" });
  await nav(page, "Чат").click();
  await page.getByRole("link", { name: /Где хранятся цены/ }).click();
  await expect(page.getByRole("heading", { level: 1, name: "Где хранятся цены?" })).toBeVisible();
  // The answer is formatted, but what looks like HTML stays text.
  await expect(answers.getByRole("cell", { name: "cart.py" })).toBeVisible();
  await expect(answers.locator("strong", { hasText: "копейках" })).toBeVisible();
  await expect(answers.locator("ol > li > ul > li").first()).toHaveText("без скидок");
  await expect(answers.locator("pre")).toContainText("    return sum(prices)");
  await expect(answers).toContainText("<b>это</b>");
  await expect(answers.getByRole("link", { name: "документация" })).toHaveAttribute("rel", "noopener noreferrer");

  await expect(page.getByRole("button", { name: "Отправить" })).toBeDisabled();
  await composer.fill("Нужна справка");
  await composer.press("Shift+Enter");
  await composer.pressSequentially("на одной странице");
  await composer.press("Enter");
  await expect(own.last()).toHaveText(/Нужна справка\nна одной странице/);
  await expect(composer).toHaveValue("");
  await expect(page.getByRole("button", { name: "Остановить" })).toBeVisible();
  const card = page.locator("[data-proposal]");
  await expect(card.getByRole("heading", { name: "Страница помощи" })).toBeVisible();
  await expect(answers.last()).not.toContainText("nexus-objective");
  await card.getByText("Подробно").click();
  await expect(card.getByText("test -s help.py")).toBeVisible();
  await card.getByRole("button", { name: "Начать работу" }).click();
  await expect(card).toHaveAttribute("data-proposal", "started");
  await card.getByRole("link", { name: "Открыть цель" }).click();
  await expect(page.getByRole("heading", { level: 1, name: "Страница помощи" })).toBeVisible();
  await page.getByRole("button", { name: "Отменить цель" }).click();
  await page.getByRole("dialog").getByRole("button", { name: "Отменить цель" }).click();
  await expect(page.getByText("отменена", { exact: true }).first()).toBeVisible();
});

test("a new conversation: the limit ends, another agent goes on, and the user stops, renames and removes", async ({ page }) => {
  const answers = page.locator("[data-role=agent]");
  const composer = page.getByRole("textbox", { name: "Сообщение" });
  await nav(page, "Чат").click();
  await page.getByLabel("Проект").selectOption("todo-app");
  await page.getByLabel("Кто отвечает").selectOption("tired");
  await page.getByRole("button", { name: "Как устроен этот проект?" }).click();
  await composer.press("Enter");
  await expect(answers.first()).toContainText("Исчерпан лимит");
  await expect(answers.first()).toContainText("Дальше отвечает");
  await expect(answers).toHaveCount(2);
  await expect(page.getByRole("button", { name: "Отправить" })).toBeVisible();
  await expect(page.getByLabel("Кто отвечает").locator("option", { hasText: "tired" })).toContainText("лимит");

  await page.getByLabel("Кто отвечает").selectOption("scribe");
  await composer.fill("Ещё вопрос");
  await composer.press("Enter");
  await page.getByRole("button", { name: "Остановить" }).click();
  await expect(answers.last()).toContainText("Отменено");
  await page.getByRole("button", { name: "Спросить ещё раз" }).click();
  await expect(answers.last()).toContainText("Добавим страницу помощи");

  await page.getByRole("button", { name: "Переименовать" }).click();
  await page.getByLabel("Название разговора").fill("Знакомство");
  await page.getByRole("button", { name: "Сохранить" }).click();
  await expect(page.getByRole("heading", { level: 1, name: "Знакомство" })).toBeVisible();
  await page.getByRole("button", { name: "Удалить" }).click();
  await page.getByRole("dialog").getByRole("button", { name: "Удалить" }).click();
  await expect(page.getByRole("link", { name: "Новый разговор" })).toHaveAttribute("aria-current", "page");
  await expect(page.getByRole("link", { name: /Знакомство/ })).toHaveCount(0);
});

const fits = (page: Page) => page.evaluate(() => document.documentElement.scrollWidth - innerWidth);

test("the global pause stops everybody, is seen on every page, and can be lifted", async ({ page, request }) => {
  const paused = async () => (await call(request, "GET", "/state")).system.paused;
  const notice = page.locator("[data-paused]");
  try {
    await expect(notice).toHaveCount(0);
    await page.getByRole("button", { name: "Пауза для всех агентов" }).click();
    await expect(notice).toContainText("Глобальная пауза");
    expect(await paused()).toBe(true);
    await expect(page.locator('[data-agent-status="gamma"]')).toHaveAttribute("data-runtime", "paused");
    await nav(page, "История").click();
    await expect(page.getByText("NEXUS поставлен на глобальную паузу").first()).toBeVisible();
    await page.setViewportSize({ width: 390, height: 844 });
    await page.reload();
    await expect(notice).toBeVisible();
    expect(await fits(page)).toBeLessThanOrEqual(0);
    await notice.getByRole("button", { name: "Продолжить работу всех агентов" }).click();
    await expect(notice).toHaveCount(0);
    expect(await paused()).toBe(false);
    await expect(page.getByRole("button", { name: "Пауза для всех агентов" })).toBeVisible();
  } finally {
    await call(request, "POST", "/system/resume", {});
  }
});

test("the overview says what every agent does, and why the others do not", async ({ page, request }) => {
  const row = (id: string) => page.locator(`[data-agent-status="${id}"]`);
  await expect(row("alpha")).toContainText("ждёт сброса лимита");
  await expect(row("alpha")).toContainText("Лимит исчерпан до");
  await expect(row("alpha")).toContainText("исчерпан лимит"); // how its last run ended
  await expect(row("beta")).toContainText("свободен");
  const { last_run } = (await call(request, "GET", "/state")).agents.find((a: { id: string }) => a.id === "beta");
  await expect(row("beta").getByRole("link", { name: last_run.task_key })).toHaveAttribute("href", new RegExp(last_run.id));

  // Answers take seconds and problems are rare, so the moment is made up here.
  await page.route("**/api/state", async (route) => {
    const answer = await route.fetch();
    const state = await answer.json();
    const chat = {
      id: "msg_x", chat_id: "cht_x", chat_title: "Где цены?", project_id: "p", project_name: "shop-api", agent_id: "scribe",
      state: "running", created_at: new Date().toISOString(), started_at: new Date().toISOString(), last_step: "ls",
    };
    const work = {
      kind: "chat", id: "msg_x", chat_id: "cht_x", chat_title: "Где цены?", objective_id: null, objective_title: null,
      task_id: null, task_key: null, started_at: chat.started_at, activity: "ls",
    };
    const changes: Record<string, object> = {
      scribe: { runtime_state: "working", current_work: work },
      beta: { runtime_state: "unavailable", health: "unavailable", problem: "Не установлен" },
    };
    const agents = state.agents.map((a: { id: string }) => ({ ...a, ...changes[a.id] }));
    await route.fulfill({ response: answer, json: { ...state, agents, active_chats: [chat] } });
  });
  await page.reload();
  await expect(page.getByRole("link", { name: /scribe.*отвечает в чате: Где цены\?/ })).toHaveAttribute("href", /\/chat\/\?id=cht_x/);
  await expect(row("scribe")).toContainText("работает");
  await expect(row("scribe").getByRole("link", { name: "чат" })).toBeVisible();
  await expect(row("beta")).toContainText("недоступен");
  await expect(row("beta")).toContainText("Не установлен");
});

test("the diagnostics tell how the system is, and show what went wrong", async ({ page }) => {
  await page.getByRole("link", { name: "Диагностика" }).click();
  const region = page.locator("#diagnostics");
  await expect(region.locator("[data-database=ok]")).toContainText("целостность в порядке");
  await expect(region).toBeInViewport();
  await expect(region).toContainText("Зависших запусков нет");
  await expect(region).toContainText("данные NEXUS занимают");
  await expect(region).toContainText("Изоляция агентов");
  await expect(page.locator('[data-agent="alpha"] [data-agent-status]')).toContainText("Последний запуск");

  const asked = page.waitForResponse("**/api/diagnostics");
  await region.getByRole("button", { name: "Обновить" }).click();
  expect((await asked).ok()).toBe(true);

  await page.route("**/api/state", async (route) => {
    const answer = await route.fetch();
    const state = await answer.json();
    await route.fulfill({ response: answer, json: { ...state, system: { ...state.system, errors_count: 2 } } });
  });
  await page.route("**/api/diagnostics", async (route) => {
    const answer = await route.fetch();
    const found = await answer.json();
    const ts = new Date().toISOString();
    const names = { objective_id: null, objective_title: null, task_id: null, task_key: null };
    const stalled = { id: "run_x", kind: "work", agent_id: "gamma", ...names, task_key: "cart", age_seconds: 5400, reason: "supervisor_dead" };
    const json = {
      ...found,
      db: { ...found.db, integrity_ok: false, integrity_detail: "row 7 missing" },
      stalled_runs: [stalled],
      recent_errors: [{ id: 1, ts, text: `Сбой: ${"длинный_путь_".repeat(20)}`, ...names }],
      log_tail: [`ERROR ${"x".repeat(400)}`],
    };
    await route.fulfill({ response: answer, json });
  });
  await page.setViewportSize({ width: 390, height: 844 });
  await page.reload();
  await expect(page.getByRole("link", { name: "Диагностика: 2 системные ошибки за сутки" })).toBeVisible();
  await expect(region.locator("[data-database=damaged]")).toContainText("row 7 missing");
  await expect(region.locator("[data-stalled]")).toContainText("Управляющий процесс исчез, длится 1 ч 30 мин");
  await expect(region.locator("[data-errors]")).toContainText("Сбой");
  await region.getByText("Журнал службы").click();
  expect(await fits(page)).toBeLessThanOrEqual(0);
});

test("progress is shown in numbers, and what stands still says why", async ({ page, request }) => {
  const state = await call(request, "GET", "/state");
  const shop = state.objectives.find((o: { title: string }) => o.title === SHOP);
  const tasks: number = Object.values(shop.tasks as Record<string, number>).reduce((a, b) => a + b, 0);
  const share = Math.floor((shop.tasks.done / tasks) * 100);
  await open(page, SHOP);
  const bar = page.getByRole("progressbar", { name: "Выполнение задач" });
  await expect(bar).toHaveAttribute("aria-valuenow", String(share));
  await expect(bar.locator("i")).toHaveCount(tasks);
  await expect(page.locator("[data-part=done]")).toContainText(`готово ${shop.tasks.done}`);
  await expect(page.locator("[data-part=stuck]")).toContainText("нужна помощь 1");

  await task(page, "Поиск по названию и артикулу").click();
  const search = panel(page, "search");
  await expect(search.getByRole("progressbar", { name: "Выполнение критериев" })).toHaveAttribute("value", "1");
  await expect(search).toContainText("1 из 2");
  await expect(search).toContainText(/Неудачных попыток: [1-9]/);
  await expect(search).toContainText("Передач и продолжений:");

  const spec = { title: "Стоит на паузе", autonomy: "manual", tasks: [{ key: "a", title: "Задача А" }] };
  const { id } = await call(request, "POST", `/projects/${shop.project_id}/objectives`, { spec });
  try {
    const { approvals } = await call(request, "GET", `/objectives/${id}`);
    await call(request, "POST", `/objectives/${id}/pause`, {});
    await call(request, "POST", `/approvals/${approvals[0].id}`, { approve: true });
    await page.goto(`${base()}/objective/?id=${id}`);
    await expect(page.locator("[data-waits]")).toContainText("цель на паузе");
    await task(page, "Задача А").click();
    await expect(panel(page, "a").locator("[data-why]")).toContainText("Почему остановилась");
  } finally {
    await call(request, "POST", `/objectives/${id}/cancel`, {});
  }
});

test("a proposal is adjusted, gets an autonomy, and starts only when confirmed", async ({ page, request }) => {
  await nav(page, "Чат").click();
  await expect(page.getByRole("group", { name: "Состояние системы" })).toContainText(/Работает.*готовы \d+ из \d+ агентов.*активных запусков: \d+.*ждут решения: \d+/);
  for (const name of ["Состояние системы и агентов", "Что сейчас в работе и чего ждёт?", "Разбери проект и предложи улучшения"])
    await expect(page.getByRole("button", { name })).toBeVisible();
  const composer = page.getByRole("textbox", { name: "Сообщение" });
  await page.getByLabel("Проект").selectOption({ label: "shop-api" });
  await page.getByLabel("Кто отвечает").selectOption("scribe");
  await page.getByRole("button", { name: "Состояние системы и агентов" }).click();
  await expect(composer).toHaveValue("Состояние системы и агентов");
  await composer.press("Enter");
  await expect(page.locator("[data-role=agent]").last()).toContainText("Каталог читает их как есть");
  await composer.fill("Предложи цель");
  await composer.press("Enter");

  const card = page.locator("[data-proposal]");
  await expect(card).toContainText("План: 1 задача, 2 критерия, 2 проверки");
  await expect(card.getByText("Есть модуль help.py")).toBeVisible(); // what has to hold is read before the decision
  const mode = card.getByRole("group", { name: "Самостоятельность" });
  await expect(mode.getByRole("button", { name: "Под надзором" })).toHaveAttribute("aria-pressed", "true");
  const confirm = card.getByRole("button", { name: "Подтвердить и запустить" });
  await card.getByRole("button", { name: "Изменить название и описание" }).click();
  await card.getByLabel("Название цели").fill("");
  await expect(confirm).toBeDisabled();
  await card.getByLabel("Название цели").fill("Справка для новичков");
  await card.getByLabel("Описание цели").fill("Самое нужное на одной странице.");
  await mode.getByRole("button", { name: "Ручной" }).click();
  await expect(card).toContainText("когда вы его согласуете");
  await page.setViewportSize({ width: 390, height: 844 });
  expect(await fits(page)).toBeLessThanOrEqual(0);
  const titles = async () => (await call(request, "GET", "/state")).objectives.map((o: { title: string }) => o.title);
  expect(await titles()).not.toContain("Справка для новичков"); // looking and choosing start nothing

  await confirm.click();
  await expect(card).toHaveAttribute("data-proposal", "started");
  await expect(card.getByRole("heading", { name: "Справка для новичков" })).toBeVisible();
  await expect(card.getByRole("progressbar", { name: "Выполнение задач" })).toHaveAttribute("aria-valuenow", "0");
  const created = (await call(request, "GET", "/state")).objectives.find((o: { title: string }) => o.title === "Справка для новичков");
  expect(created).toMatchObject({ autonomy: "manual", description: "Самое нужное на одной странице." });
  try {
    await card.getByRole("button", { name: "Согласовать план" }).click();
    await expect(card.locator("[data-approval=plan]")).toHaveCount(0);
    await call(request, "POST", `/objectives/${created.id}/pause`, {});
    await expect(card.locator("[data-waits]")).toContainText("цель на паузе");
    expect(await fits(page)).toBeLessThanOrEqual(0);
  } finally {
    await call(request, "POST", `/objectives/${created.id}/cancel`, {});
  }
});

test("ORBIT gets its access through the page of integrations, and loses it there", async ({ page, context }) => {
  // Stands in for ORBIT, so that the test never reaches a real one on this computer.
  await context.route("http://localhost:8000/**", (route) =>
    route.fulfill({
      contentType: "text/html",
      body: `<title>ORBIT</title><script>
        addEventListener("message", (event) => {
          if (event.data?.type !== "nexus:grant") return;
          document.title = "key " + event.data.key.length;
          opener.postMessage({ type: "orbit:linked" }, event.origin);
        });
        opener.postMessage({ type: "orbit:ready" }, "*");
      </script>`,
    }),
  );
  await nav(page, "Интеграции").click();
  await expect(page.getByRole("heading", { level: 1, name: "Интеграции" })).toBeVisible();
  await page.getByLabel("Проект для ORBIT").selectOption({ label: "shop-api" });
  const [orbit] = await Promise.all([
    page.waitForEvent("popup"),
    page.getByRole("button", { name: "Подключить ORBIT" }).click(),
  ]);
  expect(orbit.url()).toBe("http://localhost:8000/?nexus=connect");
  await expect(page.getByText("Помощник NEXUS подключён в ORBIT.")).toBeVisible();
  await expect(orbit).toHaveTitle(/^key [1-9]\d+$/);
  await expect(page.getByText("Доступ открыт для проекта")).toContainText("shop-api");
  await orbit.close();
  await page.setViewportSize({ width: 390, height: 844 });
  expect(await fits(page)).toBeLessThanOrEqual(0);
  await page.getByRole("button", { name: "Отключить ORBIT" }).click();
  await expect(page.getByText("Доступ ORBIT отозван.")).toBeVisible();
  await expect(page.getByRole("button", { name: "Подключить ORBIT" })).toBeVisible();
});

test("NEXUS Desktop is told what waits, and its messages for ORBIT stay as they are", async ({ page, request }) => {
  await page.addInitScript(() => {
    const posted: unknown[] = [];
    Object.assign(window, { posted });
    const chrome = (window as unknown as { chrome?: object }).chrome ?? {};
    Object.defineProperty(window, "chrome", { configurable: true, value: { ...chrome, webview: { postMessage: (m: unknown) => posted.push(m) } } });
  });
  await page.reload();
  const posted = () => page.evaluate(() => (window as unknown as { posted: unknown[] }).posted);
  await page.getByRole("button", { name: "Уведомления" }).click();
  await expect(page.getByRole("button", { name: "Уведомления" })).toHaveAttribute("aria-pressed", "true");
  await page.evaluate(() => (document.hasFocus = () => false));
  const { projects } = await call(request, "GET", "/state");
  const spec = { title: "Для трея", autonomy: "manual", tasks: [{ key: "a", title: "A" }] };
  const { id } = await call(request, "POST", `/projects/${projects[0].id}/objectives`, { spec });
  try {
    const url = `${base()}/objective/?id=${id}`;
    await expect.poll(posted).toEqual([{ type: "notify", title: "Согласовать план", body: "Для трея", url }]);
    await nav(page, "Интеграции").click();
    await page.getByRole("button", { name: "Подключить ORBIT" }).click();
    await expect.poll(async () => (await posted()).at(-1)).toBe("orbit-integrations");
  } finally {
    await call(request, "POST", `/objectives/${id}/cancel`, {});
  }
});
