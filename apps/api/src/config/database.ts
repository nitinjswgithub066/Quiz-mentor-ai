import { Pool } from "pg";
import type { SubsystemHealth } from "@quizmentor/shared";
import { env } from "./env";

let pool: Pool | null = null;

/**
 * Lazily return the shared Neon PostgreSQL connection pool.
 * Returns null if `DATABASE_URL` is not configured.
 */
export function getDbPool(): Pool | null {
  if (!env.database.configured || !env.database.url) {
    return null;
  }

  if (!pool) {
    const requiresSsl =
      env.database.url.includes("neon.tech") ||
      env.database.url.includes("sslmode=require");

    pool = new Pool({
      connectionString: env.database.url,
      max: 10,
      idleTimeoutMillis: 30_000,
      connectionTimeoutMillis: 5_000,
      ssl: requiresSsl ? { rejectUnauthorized: true } : undefined,
    });

    pool.on("error", (err) => {
      console.error("[db] Unexpected PostgreSQL pool error:", err.message);
    });
  }

  return pool;
}

/**
 * Run a strictly read-only health check (`SELECT`) against Neon PostgreSQL.
 */
export async function checkDatabaseHealth(): Promise<SubsystemHealth> {
  const dbPool = getDbPool();
  if (!dbPool) {
    return {
      status: "unconfigured",
      configured: false,
      message: "DATABASE_URL is not configured in the root .env file.",
    };
  }

  const startedAt = Date.now();
  try {
    const result = await dbPool.query<{
      ok: number;
      database_name: string;
    }>("SELECT 1 AS ok, current_database() AS database_name;");

    const row = result.rows[0];
    return {
      status: "healthy",
      configured: true,
      latencyMs: Date.now() - startedAt,
      message: "Connected to Neon PostgreSQL (read-only check).",
      details: {
        database: row?.database_name ?? null,
      },
    };
  } catch (error) {
    const message = error instanceof Error ? error.message : "Unknown database error";
    return {
      status: "unavailable",
      configured: true,
      latencyMs: Date.now() - startedAt,
      message: `Neon PostgreSQL connection failed: ${message}`,
    };
  }
}

export async function closeDbPool(): Promise<void> {
  if (pool) {
    await pool.end();
    pool = null;
  }
}
