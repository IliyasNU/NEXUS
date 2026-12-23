import path from "node:path";
import type { NextConfig } from "next";

// A folder of static files that FastAPI serves (docs/adr/0008). There is no Node process at run time.
const config: NextConfig = {
  output: "export",
  trailingSlash: true,
  reactStrictMode: true,
  // One level up, because the Russian texts are shared with the server: src/nexus/messages.ru.json
  turbopack: { root: path.join(import.meta.dirname, "..") },
};

export default config;
