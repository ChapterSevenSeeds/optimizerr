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
    join(repoRoot, ".venv", "bin", "python"),
    "python3",
  ].filter((candidate) => typeof candidate === "string" && candidate.length > 0);

  const python =
    pythonCandidates.find(
      (candidate) => candidate === "python3" || existsSync(candidate),
    ) ?? "python3";
  const document = execFileSync(
    python,
    [join(repoRoot, "src", "main.py"), "--emit-openapi"],
    { cwd: repoRoot, encoding: "utf8" },
  );
  writeFileSync(openapiPath, document);
}

mkdirSync(apiDir, { recursive: true });
const generatedBinary = process.platform === "win32" ? "swagger-typescript-api.cmd" : "swagger-typescript-api";
execFileSync(
  join(frontendDir, "node_modules", ".bin", generatedBinary),
  [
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
