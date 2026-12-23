"use client";

import { createContext, type ReactNode, useContext, useEffect, useState } from "react";
import { refresh } from "./api";

export type Connection = "connecting" | "online" | "offline";
type Activity = Record<string, number>;

const ConnectionContext = createContext<Connection>("connecting");
export const useConnection = () => useContext(ConnectionContext);

const listeners = new Set<(activity: Activity) => void>();

/** Calls back when agents have produced new output. */
export function onActivity(listener: (activity: Activity) => void): () => void {
  listeners.add(listener);
  return () => void listeners.delete(listener);
}

function throttle(work: () => void, wait: number) {
  let timer: ReturnType<typeof setTimeout> | undefined;
  return {
    call: () => {
      timer ??= setTimeout(() => {
        timer = undefined;
        work();
      }, wait);
    },
    stop: () => clearTimeout(timer),
  };
}

/** Follows the server's event stream and refreshes what is on screen. Hidden tabs disconnect. */
export function Live({ children }: { children: ReactNode }) {
  const [connection, setConnection] = useState<Connection>("connecting");

  useEffect(() => {
    const everything = throttle(refresh, 250);
    const overview = throttle(() => refresh((path) => path === "/api/state"), 1000);
    let source: EventSource | undefined;

    const connect = () => {
      source = new EventSource("/api/stream");
      source.addEventListener("hello", () => {
        setConnection("online");
        everything.call(); // whatever happened while nobody was listening
      });
      source.onmessage = (message) => {
        const { events, activity } = JSON.parse(message.data) as { events: unknown[]; activity: Activity };
        if (events.length) everything.call();
        if (Object.keys(activity).length) {
          overview.call();
          for (const listener of listeners) listener(activity);
        }
      };
      source.onerror = () => setConnection("offline"); // the browser reconnects by itself
    };
    // A browser allows six connections per server, and every open tab would hold one.
    const visibility = () => {
      source?.close();
      if (!document.hidden) connect();
    };
    visibility();
    document.addEventListener("visibilitychange", visibility);
    return () => {
      document.removeEventListener("visibilitychange", visibility);
      source?.close();
      everything.stop();
      overview.stop();
    };
  }, []);

  return <ConnectionContext value={connection}>{children}</ConnectionContext>;
}
