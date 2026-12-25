import type { ApiMetaResponse, ApiResponse, HealthResponse } from "@quizmentor/shared";
import { webEnv } from "./env";

export async function fetchApiHealth(): Promise<HealthResponse> {
  const response = await fetch(`${webEnv.apiUrl}/api/v1/health`, {
    cache: "no-store",
  });

  if (!response.ok && response.status !== 503) {
    throw new Error(`API health request failed with status ${response.status}`);
  }

  return (await response.json()) as HealthResponse;
}

export async function fetchApiMeta(): Promise<ApiResponse<ApiMetaResponse>> {
  const response = await fetch(`${webEnv.apiUrl}/api/v1/meta`, {
    cache: "no-store",
  });

  if (!response.ok) {
    throw new Error(`API meta request failed with status ${response.status}`);
  }

  return (await response.json()) as ApiResponse<ApiMetaResponse>;
}
