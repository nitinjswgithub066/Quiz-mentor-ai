import type {
  DifficultyDefinition,
  DifficultyTier,
  LanguageDefinition,
  SupportedLanguageSlug,
} from "./constants";

export type ServiceHealthState =
  | "healthy"
  | "degraded"
  | "unconfigured"
  | "unavailable";

export interface SubsystemHealth {
  status: ServiceHealthState;
  configured: boolean;
  latencyMs?: number;
  message: string;
  details?: Record<string, string | number | boolean | null>;
}

export interface HealthResponse {
  status: "ok" | "degraded";
  service: string;
  timestamp: string;
  uptimeSeconds: number;
  environment: string;
  services: {
    database: SubsystemHealth;
    redis: SubsystemHealth;
    firebase: SubsystemHealth;
  };
}

export interface ApiMetaResponse {
  name: string;
  version: string;
  aiConnectionEnabled: boolean;
  languages: readonly LanguageDefinition[];
  difficultyLevels: readonly DifficultyDefinition[];
  cache: {
    source: "redis" | "origin";
    key: string;
    ttlSeconds: number;
  };
}

export interface ApiErrorPayload {
  error: {
    code: string;
    message: string;
    statusCode: number;
  };
  timestamp: string;
}

export interface ApiResponse<T> {
  data: T;
  timestamp: string;
}

export interface UserProfile {
  id: number;
  firebaseUid: string;
  name: string;
  createdAt: string;
}

export interface SkillLevel {
  language: SupportedLanguageSlug;
  skillScore: number;
  assessed: boolean;
  attemptsCount: number;
  correctCount: number;
}

export interface QuizQuestion {
  id: number;
  language: SupportedLanguageSlug;
  difficulty: DifficultyTier;
  question: string;
  options: readonly string[];
}
