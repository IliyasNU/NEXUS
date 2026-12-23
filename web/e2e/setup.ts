import { type ChildProcess, spawn } from "node:child_process";
import { mkdtempSync, rmSync } from "node:fs";
import { createServer } from "node:net";
import { tmpdir } from "node:os";
import path from "node:path";
import { createInterface } from "node:readline";
import { request } from "@playwright/test";

const REPOSITORY = path.join(import.meta.dirname, "../..");

function freePort(): Promise<number> {
  return new Promise((resolve) => {
    const server = createServer().listen(0, "127.0.0.1", () => {
      const { port } = server.address() as { port: number };
      server.close(() => resolve(port));
    });
  });
}

/** Starts a NEXUS with simulated agents and waits until it has printed its address. */
export default async function setup() {
  const root = mkdtempSync(path.join(tmpdir(), "nexus-e2e-"));
  const command = ["run", "python", "web/e2e/stage.py", root, String(await freePort())];
  const server = spawn("uv", command, { cwd: REPOSITORY, stdio: ["ignore", "pipe", "inherit"] });
  process.env.NEXUS_LINK = await address(server);
  process.env.NEXUS_STAGE = root;
  return async () => {
    await endAgents(process.env.NEXUS_LINK ?? "");
    const ended = new Promise((resolve) => server.once("exit", resolve));
    server.kill("SIGINT");
    await ended;
    rmSync(root, { recursive: true });
  };
}

function address(server: ChildProcess): Promise<string> {
  return new Promise((resolve, reject) => {
    server.once("exit", (code) => reject(new Error(`The stage ended with ${code}`)));
    createInterface({ input: server.stdout as NodeJS.ReadableStream }).on("line", (line) => {
      if (line.startsWith("{")) resolve(JSON.parse(line).url);
    });
  });
}

/** Agents outlive the server on purpose, so they have to be stopped before it. */
async function endAgents(link: string): Promise<void> {
  const [baseURL = "", token] = link.split("/#token=");
  const api = await request.newContext({ baseURL, extraHTTPHeaders: { Authorization: `Bearer ${token}` } });
  const state = async () => (await api.get("/api/state")).json();
  for (const objective of (await state()).objectives) {
    if (!["accepted", "cancelled"].includes(objective.state)) {
      await api.post(`/api/objectives/${objective.id}/cancel`, { data: {} });
    }
  }
  for (let i = 0; i < 100 && (await state()).active_runs.length; i++) await new Promise((r) => setTimeout(r, 100));
  await api.dispose();
}
