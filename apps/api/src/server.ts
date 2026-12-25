import { env } from "./config/env";
import { closeDbPool } from "./config/database";
import { closeRedisClient } from "./config/redis";
import { createApp } from "./app";

const app = createApp();

const server = app.listen(env.port, () => {
  console.info(
    `[api] QuizMentor API listening on ${env.apiUrl} (env=${env.nodeEnv}, rootEnvLoaded=${env.rootEnvLoaded})`
  );
});

async function shutdown(signal: string): Promise<void> {
  console.info(`[api] Received ${signal}; shutting down gracefully...`);
  server.close(async () => {
    await Promise.allSettled([closeDbPool(), closeRedisClient()]);
    process.exit(0);
  });
}

process.on("SIGINT", () => {
  void shutdown("SIGINT");
});
process.on("SIGTERM", () => {
  void shutdown("SIGTERM");
});
