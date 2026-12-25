import { Router } from "express";
import {
  DIFFICULTY_LEVELS,
  SUPPORTED_LANGUAGES,
  type ApiMetaResponse,
  type ApiResponse,
} from "@quizmentor/shared";
import { env } from "../config/env";
import { getCachedJson, setCachedJson } from "../config/redis";

const META_CACHE_KEY = "meta:platform";

export const metaRouter = Router();

metaRouter.get("/", async (_req, res) => {
  const ttlSeconds = env.redis.defaultTtlSeconds;
  const cached = await getCachedJson<Omit<ApiMetaResponse, "cache">>(META_CACHE_KEY);

  if (cached) {
    const response: ApiResponse<ApiMetaResponse> = {
      data: {
        ...cached,
        cache: {
          source: "redis",
          key: `${env.redis.keyPrefix}${META_CACHE_KEY}`,
          ttlSeconds,
        },
      },
      timestamp: new Date().toISOString(),
    };
    res.json(response);
    return;
  }

  const originPayload: Omit<ApiMetaResponse, "cache"> = {
    name: "QuizMentor API",
    version: "0.1.0",
    aiConnectionEnabled: false,
    languages: SUPPORTED_LANGUAGES,
    difficultyLevels: DIFFICULTY_LEVELS,
  };

  await setCachedJson(META_CACHE_KEY, originPayload, ttlSeconds);

  const response: ApiResponse<ApiMetaResponse> = {
    data: {
      ...originPayload,
      cache: {
        source: "origin",
        key: `${env.redis.keyPrefix}${META_CACHE_KEY}`,
        ttlSeconds,
      },
    },
    timestamp: new Date().toISOString(),
  };

  res.json(response);
});
