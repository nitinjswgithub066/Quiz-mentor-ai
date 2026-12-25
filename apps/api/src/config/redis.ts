import Redis from "ioredis";
import type { SubsystemHealth } from "@quizmentor/shared";
import { env } from "./env";

let redisClient: Redis | null = null;
let lastRedisError: string | null = null;

function createRedisClient(): Redis {
  const baseOptions = {
    keyPrefix: env.redis.keyPrefix,
    lazyConnect: true,
    enableOfflineQueue: false,
    connectTimeout: 2_000,
    maxRetriesPerRequest: 1,
    retryStrategy: () => null,
  };

  const client = env.redis.url
    ? new Redis(env.redis.url, {
        ...baseOptions,
        tls: env.redis.tls ? {} : undefined,
      })
    : new Redis({
        ...baseOptions,
        host: env.redis.host,
        port: env.redis.port,
        password: env.redis.password,
        tls: env.redis.tls ? {} : undefined,
      });

  client.on("ready", () => {
    lastRedisError = null;
  });

  client.on("error", (err) => {
    lastRedisError = err.message;
  });

  return client;
}

export function getRedisClient(): Redis {
  if (!redisClient) {
    redisClient = createRedisClient();
  }
  return redisClient;
}

async function ensureRedisReady(): Promise<Redis | null> {
  const client = getRedisClient();
  if (client.status === "ready") {
    return client;
  }

  try {
    if (client.status === "end") {
      const freshClient = createRedisClient();
      redisClient = freshClient;
      await freshClient.connect();
      return freshClient.status === "ready" ? freshClient : null;
    }
    if (client.status === "wait") {
      await client.connect();
    }
    const activeClient = getRedisClient();
    return activeClient.status === "ready" ? activeClient : null;
  } catch (error) {
    lastRedisError = error instanceof Error ? error.message : "Redis connection failed";
    return null;
  }
}

export async function getCachedJson<T>(key: string): Promise<T | null> {
  const client = await ensureRedisReady();
  if (!client) {
    return null;
  }

  try {
    const raw = await client.get(key);
    if (!raw) {
      return null;
    }
    return JSON.parse(raw) as T;
  } catch {
    return null;
  }
}

export async function setCachedJson(
  key: string,
  value: unknown,
  ttlSeconds: number = env.redis.defaultTtlSeconds
): Promise<boolean> {
  const client = await ensureRedisReady();
  if (!client) {
    return false;
  }

  try {
    await client.set(key, JSON.stringify(value), "EX", ttlSeconds);
    return true;
  } catch {
    return false;
  }
}

export async function deleteCachedKey(key: string): Promise<void> {
  const client = await ensureRedisReady();
  if (!client) {
    return;
  }

  try {
    await client.del(key);
  } catch {
    // Best-effort cache invalidation
  }
}

export async function checkRedisHealth(): Promise<SubsystemHealth> {
  const startedAt = Date.now();
  const client = await ensureRedisReady();

  if (!client) {
    return {
      status: "unavailable",
      configured: true,
      latencyMs: Date.now() - startedAt,
      message: lastRedisError
        ? `Redis cache unavailable: ${lastRedisError}`
        : "Redis cache is not reachable.",
      details: {
        host: env.redis.host,
        port: env.redis.port,
      },
    };
  }

  try {
    const pong = await client.ping();
    return {
      status: pong === "PONG" ? "healthy" : "degraded",
      configured: true,
      latencyMs: Date.now() - startedAt,
      message: "Connected to Redis cache.",
      details: {
        host: env.redis.host,
        port: env.redis.port,
        keyPrefix: env.redis.keyPrefix,
      },
    };
  } catch (error) {
    const message = error instanceof Error ? error.message : "Redis ping failed";
    return {
      status: "unavailable",
      configured: true,
      latencyMs: Date.now() - startedAt,
      message: `Redis ping failed: ${message}`,
      details: {
        host: env.redis.host,
        port: env.redis.port,
      },
    };
  }
}

export async function closeRedisClient(): Promise<void> {
  if (redisClient) {
    try {
      await redisClient.quit();
    } catch {
      redisClient.disconnect();
    }
    redisClient = null;
  }
}
