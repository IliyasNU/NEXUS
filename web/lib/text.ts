import messages from "../../src/nexus/messages.ru.json";
import type { Tone } from "./types";

const texts: Record<string, Record<string, string>> = messages;

/** The Russian wording for a code. The server uses the same file, so a state has one name everywhere. */
export function label(section: keyof typeof messages, code: string | null | undefined): string {
  return code ? (texts[section]?.[code] ?? code) : "";
}

/** Products keep their names, everything else has a Russian one. */
export const adapterTitle = (name: string, title: string) => texts.adapter?.[name] ?? title;

export const codes = (section: keyof typeof messages): string[] => Object.keys(texts[section] ?? {});

const TONES: Record<Tone, string> = {
  active: "planning active verifying running reviewing integrating",
  attention: "plan_review acceptance",
  good: "accepted done completed passed ready_agent approved approve available ready_health",
  warn: "waiting partly quota_exhausted interrupted provider_error expired handed_back exhausted request_changes rejected",
  critical: "blocked failed timeout auth_error billing_blocked setup_failed checks_tampered agent_unavailable unavailable",
  idle: "",
};

/** How much attention a state deserves. Everything not listed is idle. */
export function tone(code: string): Tone {
  for (const [name, list] of Object.entries(TONES)) if (list.split(" ").includes(code)) return name as Tone;
  return "idle";
}
