import rawConstants from "../domain/constants.json";

export type SupportedLanguageSlug =
  | "python"
  | "java"
  | "c"
  | "html"
  | "css"
  | "javascript";

export type DifficultyTier = 1 | 2 | 3;
export type DifficultyLabel = "basic" | "intermediate" | "advanced";

export type SourceType = "link" | "pdf" | "book" | "note";
export type SourceStatus = "pending" | "processing" | "processed" | "failed";
export type SummaryStatus = "success" | "failed";

export interface LanguageDefinition {
  slug: SupportedLanguageSlug;
  name: string;
}

export interface DifficultyDefinition {
  level: DifficultyTier;
  label: DifficultyLabel;
  minScore: number;
  maxScore: number;
}

export const SUPPORTED_LANGUAGES =
  rawConstants.languages as readonly LanguageDefinition[];

export const DIFFICULTY_LEVELS =
  rawConstants.difficultyLevels as readonly DifficultyDefinition[];

export const SKILL_SCORING = rawConstants.skillScoring as Readonly<{
  minScore: number;
  maxScore: number;
  emaAlpha: number;
}>;

export const SOURCE_TYPES = rawConstants.sourceTypes as readonly SourceType[];
export const SOURCE_STATUSES =
  rawConstants.sourceStatuses as readonly SourceStatus[];
export const SUMMARY_STATUSES =
  rawConstants.summaryStatuses as readonly SummaryStatus[];

export const SHARED_DEFAULTS = rawConstants.defaults as Readonly<{
  apiPort: number;
  webPort: number;
  redisPort: number;
  redisKeyPrefix: string;
  redisDefaultTtlSeconds: number;
}>;

const PLACEHOLDER_MARKERS = [
  "your-",
  "your_",
  "replace-with-",
  "ep-example-host",
  "user:password@",
];

export function isPlaceholderValue(value: string | undefined | null): boolean {
  if (!value) {
    return true;
  }
  const normalized = value.trim().toLowerCase();
  if (!normalized) {
    return true;
  }
  return PLACEHOLDER_MARKERS.some((marker) => normalized.includes(marker));
}

export function scoreToDifficulty(score: number): DifficultyTier {
  if (score < 34) {
    return 1;
  }
  if (score < 67) {
    return 2;
  }
  return 3;
}
