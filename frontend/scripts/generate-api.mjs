// Generates src/api/Api.ts from the server's OpenAPI document.
// With --from-file, an existing openapi.json is used instead of running Python.
import { execFileSync } from "node:child_process";
import { existsSync, writeFileSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const frontendDir = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const repoRoot = resolve(frontendDir, "..");
const openapiPath = join(frontendDir, "openapi.json");

if (!process.argv.includes("--from-file")) {
  const venvPythons = [
    join(repoRoot, ".venv", "Scripts", "python.exe"),
    join(repoRoot, ".venv", "bin", "python"),
  ];
  const python = venvPythons.find(existsSync) ?? "python3";
  const document = execFileSync(python, [join(repoRoot, "src", "main.py"), "openapi"]);
  writeFileSync(openapiPath, document);
}

execFileSync(
  process.execPath,
  [
    join(frontendDir, "node_modules", "swagger-typescript-api", "dist", "cli.mjs"),
    "generate",
    "-p",
    openapiPath,
    "-o",
    join(frontendDir, "src", "api"),
    "-n",
    "Api.ts",
    "--api-class-name=OptimizerrApi",
    "--enum-style=union",
    "--type-only-imports",
    "--extract-response-body",
    "--silent",
  ],
  { stdio: "inherit" },
);
