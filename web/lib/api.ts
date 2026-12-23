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

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  let response: Response;
  try {
    response = await fetch(path, init);
  } catch {
    throw new ApiError(0, t.errors.unreachable);
  }
  if (!response.ok) {
    const body = await response.json().catch(() => null);
    throw new ApiError(response.status, body?.error?.message ?? t.errors.status(response.status), body?.error?.detail);
  }
  return response.json();
}

export const get = <T>(path: string) => request<T>(path);

export function send<T = unknown>(path: string, body: unknown = {}, method: "POST" | "PATCH" = "POST"): Promise<T> {
  return request<T>(path, { method, body: JSON.stringify(body), headers: { "Content-Type": "application/json" } });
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
