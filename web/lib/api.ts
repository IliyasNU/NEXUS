"use client";

import { useCallback, useState } from "react";
import useSWR, { mutate, type SWRConfiguration } from "swr";
import { t } from "@/strings/ru";

export class ApiError extends Error {
  constructor(
    readonly status: number,
    message: string,
    readonly detail = "",
  ) {
    super(message);
  }
}

/** Belongs to this address and port alone. A cookie would also go to every other program on this computer. */
const KEY = "nexus-key";
export const signIn = (key: string) => localStorage.setItem(KEY, key);

async function request(path: string, init?: RequestInit): Promise<Response> {
  let response: Response;
  try {
    const headers = { ...init?.headers, Authorization: `Bearer ${localStorage.getItem(KEY) ?? ""}` };
    response = await fetch(path, { ...init, headers });
  } catch {
    throw new ApiError(0, t.errors.unreachable);
  }
  if (!response.ok) {
    const body = await response.json().catch(() => null);
    throw new ApiError(response.status, body?.error?.message ?? t.errors.status(response.status), body?.error?.detail);
  }
  return response;
}

export const get = async <T>(path: string): Promise<T> => (await request(path)).json();

/** The end of a log, and how long all of it is. */
export async function getLog(path: string): Promise<{ text: string; size: number }> {
  const response = await request(path);
  return { text: await response.text(), size: Number(response.headers.get("X-Full-Size")) };
}

export async function send<T = unknown>(path: string, body: unknown = {}, method: "POST" | "PATCH" | "DELETE" = "POST"): Promise<T> {
  const headers = { "Content-Type": "application/json" };
  return (await request(path, { method, body: JSON.stringify(body), headers })).json();
}

/** Save a file. A plain link would not carry the key. */
export async function download(path: string, called = "nexus"): Promise<void> {
  const response = await request(path);
  const name = /filename="([^"]+)"/.exec(response.headers.get("Content-Disposition") ?? "")?.[1] ?? called;
  const href = URL.createObjectURL(await response.blob());
  Object.assign(document.createElement("a"), { href, download: name }).click();
  setTimeout(() => URL.revokeObjectURL(href), 10_000);
}

/** A picture as an address that `<img>` can load, because it cannot send the key itself. */
export async function picture(path: string): Promise<string> {
  const content = await (await request(path)).blob();
  // Browsers recognise pictures by their first bytes, except for this kind, which is text. In `<img>` it runs no scripts.
  return URL.createObjectURL(new Blob([content], { type: /\.svg(&|$)/i.test(path) ? "image/svg+xml" : "" }));
}

/** The server sends at least a sign of life every 15 seconds. After sleep a connection can be dead without an end. */
const SILENCE = 40_000;

/** Server-sent events, until the connection ends. The browser's own EventSource cannot send the key. */
export async function follow(path: string, signal: AbortSignal, each: (event: string, data: string) => void) {
  const { body } = await request(path, { signal });
  if (!body) return;
  const reader = body.pipeThrough(new TextDecoderStream()).getReader();
  for (let rest = ""; ; ) {
    const silence = setTimeout(() => void reader.cancel(), SILENCE);
    const { value, done } = await reader.read().finally(() => clearTimeout(silence));
    if (done) return;
    const blocks = (rest + value).split("\n\n");
    rest = blocks.pop() ?? "";
    for (const block of blocks) {
      const field = (name: string) => new RegExp(`^${name}: (.*)$`, "m").exec(block)?.[1];
      const data = field("data"); // a block without any only keeps the connection open
      if (data) each(field("event") ?? "message", data);
    }
  }
}

/** Read something and keep it fresh: live.tsx refreshes whatever is on screen when something changes. */
export function useApi<T>(path: string | null, options?: SWRConfiguration<T, ApiError>) {
  return useSWR<T, ApiError>(path, get<T>, { keepPreviousData: true, shouldRetryOnError: false, ...options });
}

/** Changes and packets are final. The list of programs starts each of them, so it is read only when asked for. */
const settled = (key: unknown) => typeof key === "string" && /^\/api\/(diff\/|handoffs\/|adapters)/.test(key);

export function refresh(only?: (path: string) => boolean): void {
  void mutate((key) => typeof key === "string" && !settled(key) && (!only || only(key)));
}

/** A command the user triggers, with its progress and its refusal. */
export function useAction() {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string>();
  const run = useCallback(async (work: () => Promise<unknown>): Promise<boolean> => {
    setBusy(true);
    setError(undefined);
    try {
      await work();
      return true;
    } catch (problem) {
      setError(problem instanceof Error ? problem.message : String(problem));
      return false;
    } finally {
      setBusy(false);
      refresh();
    }
  }, []);
  return { run, busy, error, clear: () => setError(undefined) };
}
