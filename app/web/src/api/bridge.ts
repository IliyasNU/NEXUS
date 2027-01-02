import type { RepairCode } from "./types";

/**
 * Private in-memory bridge to the C# WebView2 host (or dev mock handshake).
 * Credentials live ONLY inside this module closure — never in URL, DOM,
 * localStorage/sessionStorage, window globals, files, or console logs.
 */

export interface SessionCredentials {
  key: string;
  userKey: string;
  version: string;
  isMock: boolean;
}

interface WebViewHost {
  postMessage: (message: unknown) => void;
  addEventListener: (type: "message", listener: (event: { data: unknown }) => void) => void;
  removeEventListener: (type: "message", listener: (event: { data: unknown }) => void) => void;
}

declare global {
  interface Window {
    chrome?: {
      webview?: WebViewHost;
    };
  }
}

/** Only `vite` and `vite build --mode mock` know the mock server. A release build does not contain any of it. */
export const MOCK = import.meta.env.DEV || import.meta.env.MODE === "mock";

let credentials: SessionCredentials | null = null;
let initPromise: Promise<SessionCredentials> | null = null;

function getWebView(): WebViewHost | null {
  return typeof window !== "undefined" ? window.chrome?.webview ?? null : null;
}

export function isDesktopHost(): boolean {
  return getWebView() !== null;
}

export function getCredentials(): SessionCredentials | null {
  return credentials;
}

export function isMockMode(): boolean {
  return credentials?.isMock ?? false;
}

export function initBridge(): Promise<SessionCredentials> {
  if (credentials) return Promise.resolve(credentials);
  if (initPromise) return initPromise;

  const webview = getWebView();
  if (webview) {
    initPromise = new Promise<SessionCredentials>((resolve, reject) => {
      const timer = window.setTimeout(() => {
        webview.removeEventListener("message", onMessage);
        initPromise = null;
        reject(new Error("Не удалось получить ключи доступа от окна NEXUS 2"));
      }, 15_000);

      const onMessage = (event: { data: unknown }) => {
        const msg = event.data as Record<string, unknown> | null;
        if (!msg || typeof msg !== "object" || msg.type !== "keys") return;
        if (typeof msg.key !== "string" || typeof msg.user_key !== "string") return;
        window.clearTimeout(timer);
        webview.removeEventListener("message", onMessage);
        credentials = {
          key: msg.key,
          userKey: msg.user_key,
          version: typeof msg.version === "string" ? msg.version : "2.0.0",
          isMock: false,
        };
        resolve(credentials);
      };

      webview.addEventListener("message", onMessage);
      webview.postMessage({ type: "ready" });
    });
    return initPromise;
  }

  if (!MOCK) {
    return Promise.reject(new Error("Откройте NEXUS через его значок: ключи есть только у окна программы."));
  }

  // Dev/mock server handshake: ephemeral in-memory keys without ever touching URL or storage.
  initPromise = fetch("/__mock__/handshake", {
    method: "POST",
    credentials: "same-origin",
  })
    .then(async (res) => {
      if (!res.ok) {
        throw new Error(`Служба недоступна (${res.status})`);
      }
      const body = (await res.json()) as {
        key?: string;
        user_key?: string;
        version?: string;
        mock?: boolean;
      };
      if (!body.key || !body.user_key) {
        throw new Error("Некорректный ответ при подключении к службе");
      }
      credentials = {
        key: body.key,
        userKey: body.user_key,
        version: body.version ?? "2.0.0-mock",
        isMock: Boolean(body.mock),
      };
      return credentials;
    })
    .catch((err) => {
      initPromise = null;
      throw err;
    });

  return initPromise;
}

/** Native Windows folder picker over WebView2 bridge; null in browser mode. */
export function pickFolderNative(): Promise<string | null> {
  const webview = getWebView();
  if (!webview) return Promise.resolve(null);

  return new Promise<string | null>((resolve) => {
    const onMessage = (event: { data: unknown }) => {
      const msg = event.data as Record<string, unknown> | null;
      if (!msg || typeof msg !== "object" || msg.type !== "folder_picked") return;
      webview.removeEventListener("message", onMessage);
      resolve(typeof msg.path === "string" && msg.path.trim() ? msg.path : null);
    };
    webview.addEventListener("message", onMessage);
    webview.postMessage({ type: "pick_folder" });
  });
}

/** Allowed fixed repair codes sent to C# host — never raw commands. */
const ALLOWED_REPAIRS = new Set<RepairCode>(["git", "claude", "codex", "webview2"]);

export function requestRepair(code: RepairCode): void {
  const webview = getWebView();
  if (!webview || !ALLOWED_REPAIRS.has(code)) return;
  webview.postMessage({ type: "repair", code });
}

export function notifyHost(title: string, body: string, chatId?: string): void {
  const webview = getWebView();
  if (!webview) return;
  webview.postMessage({ type: "notify", title, body, chat_id: chatId ?? null });
}
