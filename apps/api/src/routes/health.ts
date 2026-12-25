import { Router } from "express";
import type { HealthResponse } from "@quizmentor/shared";
import { env } from "../config/env";
import { checkDatabaseHealth } from "../config/database";
import { checkRedisHealth } from "../config/redis";
import { checkFirebaseHealth } from "../config/firebase";

export const healthRouter = Router();

healthRouter.get("/", async (_req, res) => {
  const [database, redis] = await Promise.all([
    checkDatabaseHealth(),
    checkRedisHealth(),
  ]);
  const firebase = checkFirebaseHealth();

  const isHealthy = database.status !== "unavailable";

  const payload: HealthResponse = {
    status: isHealthy ? "ok" : "degraded",
    service: "quizmentor-api",
    timestamp: new Date().toISOString(),
    uptimeSeconds: Math.round(process.uptime()),
    environment: env.nodeEnv,
    services: {
      database,
      redis,
      firebase,
    },
  };

  res.status(isHealthy ? 200 : 503).json(payload);
});
