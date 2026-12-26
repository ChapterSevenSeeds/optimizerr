import { execFileSync } from "node:child_process";
import { existsSync, mkdirSync, writeFileSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const frontendDir = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const repoRoot = resolve(frontendDir, "..");
const openapiPath = join(frontendDir, "openapi.json");
const apiDir = join(frontendDir, "src", "api");
const fromFile = process.argv.includes("--from-file");

if (!fromFile) {
  const pythonCandidates = [
    process.env.PYTHON,
    join(repoRoot, ".venv", "Scripts", "python.exe"),
    join(repoRoot, ".venv", "bin", "python"),
  ].filter((candidate) => typeof candidate === "string" && candidate.length > 0);
  const systemPython = process.platform === "win32" ? "python" : "python3";

  const python =
    pythonCandidates.find((candidate) => existsSync(candidate)) ?? systemPython;
  const document = execFileSync(
    python,
    [join(repoRoot, "src", "main.py"), "openapi"],
    { cwd: repoRoot, encoding: "utf8" },
  );
  writeFileSync(openapiPath, document);
}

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
