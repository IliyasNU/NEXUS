const clock = new Intl.DateTimeFormat("ru", { hour: "2-digit", minute: "2-digit" });
const seconds = new Intl.DateTimeFormat("ru", { hour: "2-digit", minute: "2-digit", second: "2-digit" });
const day = new Intl.DateTimeFormat("ru", { day: "numeric", month: "short" });
const date = new Intl.DateTimeFormat("ru", { day: "numeric", month: "long", year: "numeric" });
const full = new Intl.DateTimeFormat("ru", { dateStyle: "long", timeStyle: "medium" });
const integer = new Intl.NumberFormat("ru");
const compactNumber = new Intl.NumberFormat("ru", { notation: "compact", maximumFractionDigits: 1 });
const percentage = new Intl.NumberFormat("ru", { style: "percent", maximumFractionDigits: 0 });

export const timeOf = (value: string, exact = false) => (exact ? seconds : clock).format(new Date(value));
export const dayOf = (value: string | Date) => date.format(new Date(value));

/** Time of day, with the date in front unless it is today. */
export function when(value: string | null | undefined, exact = false): string {
  if (!value) return "";
  const time = timeOf(value, exact);
  return dayOf(value) === dayOf(new Date()) ? time : `${day.format(new Date(value))}, ${time}`;
}

export const fullTime = (value: string) => full.format(new Date(value));

export function duration(ms: number): string {
  const s = Math.max(0, ms) / 1000;
  if (s < 10) return `${integer.format(Math.round(s * 10) / 10)} с`;
  if (s < 90) return `${Math.round(s)} с`;
  if (s < 5400) return `${Math.round(s / 60)} мин`;
  const minutes = Math.round(s / 60);
  if (s < 86400 * 2) return `${Math.floor(minutes / 60)} ч ${minutes % 60} мин`;
  return `${Math.round(s / 86400)} дн`;
}

export const between = (from: string | null, to: string | null) =>
  from ? duration((to ? Date.parse(to) : Date.now()) - Date.parse(from)) : "";

export const count = (value: number) => integer.format(value);
export const compact = (value: number) => (value < 10_000 ? integer.format(value) : compactNumber.format(value));
export const percent = (value: number) => percentage.format(value);
export const bytes = (value: number) => (value < 1e6 ? `${count(Math.round(value / 1e3))} КБ` : `${count(Math.round(value / 1e5) / 10)} МБ`);
export const money = (value: number) => `$${value.toFixed(value && value < 0.1 ? 4 : 2)}`;
export const commit = (sha: string | null | undefined) => sha?.slice(0, 10) ?? "";

export const upper = (text: string) => text.charAt(0).toUpperCase() + text.slice(1);

/** Russian plural: `plural(3, "задача", "задачи", "задач")`. */
export function plural(n: number, one: string, few: string, many: string): string {
  const form = new Intl.PluralRules("ru").select(n);
  return `${integer.format(n)} ${form === "one" ? one : form === "few" ? few : many}`;
}
