import { z } from "zod";
import { SHARED_DEFAULTS, isPlaceholderValue } from "@quizmentor/shared";
import { loadRootEnv } from "@quizmentor/shared/env";

const rootEnv = loadRootEnv(__dirname);

const rawEnvSchema = z.object({
  NODE_ENV: z.enum(["development", "test", "production"]).default("development"),
  PORT: z.coerce.number().int().min(1).max(65535).default(SHARED_DEFAULTS.apiPort),
  API_URL: z.string().url().default(`http://localhost:${SHARED_DEFAULTS.apiPort}`),
  WEB_URL: z.string().url().default(`http://localhost:${SHARED_DEFAULTS.webPort}`),
  CORS_ORIGIN: z.string().default(`http://localhost:${SHARED_DEFAULTS.webPort}`),
  DATABASE_URL: z.string().optional(),
  REDIS_URL: z.string().optional(),
  REDIS_HOST: z.string().default("localhost"),
  REDIS_PORT: z.coerce.number().int().min(1).max(65535).default(SHARED_DEFAULTS.redisPort),
  REDIS_PASSWORD: z.string().optional(),
  REDIS_TLS: z.string().optional(),
  REDIS_KEY_PREFIX: z.string().default(SHARED_DEFAULTS.redisKeyPrefix),
  REDIS_DEFAULT_TTL_SECONDS: z.coerce
    .number()
    .int()
    .min(1)
    .default(SHARED_DEFAULTS.redisDefaultTtlSeconds),
  FIREBASE_PROJECT_ID: z.string().optional(),
  FIREBASE_CLIENT_EMAIL: z.string().optional(),
  FIREBASE_PRIVATE_KEY: z.string().optional(),
});

const parsed = rawEnvSchema.parse(process.env);

const corsOrigins = parsed.CORS_ORIGIN.split(",")
  .map((origin) => origin.trim())
  .filter(Boolean);

const databaseUrl =
  parsed.DATABASE_URL && !isPlaceholderValue(parsed.DATABASE_URL)
    ? parsed.DATABASE_URL.trim()
    : null;

const firebaseProjectId =
  parsed.FIREBASE_PROJECT_ID && !isPlaceholderValue(parsed.FIREBASE_PROJECT_ID)
    ? parsed.FIREBASE_PROJECT_ID.trim()
    : null;

const firebaseClientEmail =
  parsed.FIREBASE_CLIENT_EMAIL && !isPlaceholderValue(parsed.FIREBASE_CLIENT_EMAIL)
    ? parsed.FIREBASE_CLIENT_EMAIL.trim()
    : null;

const firebasePrivateKey =
  parsed.FIREBASE_PRIVATE_KEY && !isPlaceholderValue(parsed.FIREBASE_PRIVATE_KEY)
    ? parsed.FIREBASE_PRIVATE_KEY.replace(/\\n/g, "\n").trim()
    : null;

const redisUrl =
  parsed.REDIS_URL && !isPlaceholderValue(parsed.REDIS_URL)
    ? parsed.REDIS_URL.trim()
    : null;

export const env = {
  repoRoot: rootEnv.repoRoot,
  rootEnvLoaded: rootEnv.loaded,
  nodeEnv: parsed.NODE_ENV,
  port: parsed.PORT,
  apiUrl: parsed.API_URL,
  webUrl: parsed.WEB_URL,
  corsOrigins,
  database: {
    url: databaseUrl,
    configured: Boolean(databaseUrl),
  },
  redis: {
    url: redisUrl,
    host: parsed.REDIS_HOST.trim() || "localhost",
    port: parsed.REDIS_PORT,
    password: parsed.REDIS_PASSWORD?.trim() || undefined,
    tls: parsed.REDIS_TLS?.trim().toLowerCase() === "true",
    keyPrefix: parsed.REDIS_KEY_PREFIX,
    defaultTtlSeconds: parsed.REDIS_DEFAULT_TTL_SECONDS,
  },
  firebase: {
    projectId: firebaseProjectId,
    clientEmail: firebaseClientEmail,
    privateKey: firebasePrivateKey,
    configured: Boolean(firebaseProjectId && firebaseClientEmail && firebasePrivateKey),
  },
} as const;
