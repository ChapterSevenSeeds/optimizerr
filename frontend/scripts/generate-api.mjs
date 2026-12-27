import { execFileSync } from "node:child_process";
import { existsSync, mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const frontendDir = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const repoRoot = resolve(frontendDir, "..");
const openapiPath = join(frontendDir, "openapi.json");
const apiDir = join(frontendDir, "src", "api");
const fromFile = process.argv.includes("--from-file");

// The browser only talks to /api/*; the worker protocol is server-to-server.
// Generate the client from the server API only, and drop schemas it no longer
// references, so no broken binary methods are emitted.
function filterForClient(document) {
  const filtered = JSON.parse(JSON.stringify(document));
  filtered.paths = Object.fromEntries(
    Object.entries(filtered.paths ?? {}).filter(([path]) => path.startsWith("/api/")),
  );
  const schemas = filtered.components?.schemas ?? {};
  const used = new Set();
  const visit = (node) => {
    if (Array.isArray(node)) {
      node.forEach(visit);
      return;
    }
    if (node === null || typeof node !== "object") return;
    for (const [key, value] of Object.entries(node)) {
      if (key === "$ref" && typeof value === "string") {
        const prefix = "#/components/schemas/";
        if (value.startsWith(prefix)) {
          const name = value.slice(prefix.length);
          if (Object.hasOwn(schemas, name) && !used.has(name)) {
            used.add(name);
            visit(schemas[name]);
          }
        }
      } else {
        visit(value);
      }
    }
  };
  visit(filtered.paths);
  if (filtered.components?.schemas) {
    filtered.components.schemas = Object.fromEntries(
      Object.entries(schemas).filter(([name]) => used.has(name)),
    );
  }
  return filtered;
}

let documentText;
if (fromFile) {
  documentText = readFileSync(openapiPath, "utf8");
} else {
  const pythonCandidates = [
    process.env.PYTHON,
    join(repoRoot, ".venv", "Scripts", "python.exe"),
    join(repoRoot, ".venv", "bin", "python"),
  ].filter((candidate) => typeof candidate === "string" && candidate.length > 0);
  const systemPython = process.platform === "win32" ? "python" : "python3";

  const python =
    pythonCandidates.find((candidate) => existsSync(candidate)) ?? systemPython;
  documentText = execFileSync(
    python,
    [join(repoRoot, "src", "main.py"), "openapi"],
    { cwd: repoRoot, encoding: "utf8" },
  );
}
writeFileSync(openapiPath, JSON.stringify(filterForClient(JSON.parse(documentText)), null, 2));

mkdirSync(apiDir, { recursive: true });
const swaggerCli = join(frontendDir, "node_modules", "swagger-typescript-api", "dist", "cli.mjs");
execFileSync(
  process.execPath,
  [
    swaggerCli,
    "generate",
    "-p",
    openapiPath,
    "-o",
    apiDir,
    "-n",
    "Api.ts",
    "--api-class-name=OptimizerrApi",
    "--enum-style=union",
    "--type-only-imports",
    "--extract-response-body",
    "--silent",
  ],
  { cwd: frontendDir, stdio: "inherit" },
);
