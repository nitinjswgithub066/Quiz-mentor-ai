import fs from "node:fs";
import path from "node:path";
import dotenv from "dotenv";

/**
 * Walk upward from `startDir` to locate the monorepo root containing
 * `.env`, `.env.example`, or both `apps/` and `packages/`.
 */
export function findRepoRoot(startDir: string = process.cwd()): string {
  let current = path.resolve(startDir);

  while (true) {
    const hasEnv =
      fs.existsSync(path.join(current, ".env")) ||
      fs.existsSync(path.join(current, ".env.example"));
    const hasMonorepoDirs =
      fs.existsSync(path.join(current, "apps")) &&
      fs.existsSync(path.join(current, "packages"));

    if (hasEnv && hasMonorepoDirs) {
      return current;
    }

    const parent = path.dirname(current);
    if (parent === current) {
      return path.resolve(startDir);
    }
    current = parent;
  }
}

export interface LoadRootEnvResult {
  repoRoot: string;
  envPath: string;
  loaded: boolean;
}

/**
 * Load the single shared `.env` file from the monorepo root without
 * overriding already-set process environment variables.
 */
export function loadRootEnv(startDir: string = process.cwd()): LoadRootEnvResult {
  const repoRoot = findRepoRoot(startDir);
  const envPath = path.join(repoRoot, ".env");

  if (!fs.existsSync(envPath)) {
    return { repoRoot, envPath, loaded: false };
  }

  const result = dotenv.config({ path: envPath, override: false });
  return {
    repoRoot,
    envPath,
    loaded: !result.error,
  };
}
