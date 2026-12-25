import type { NextFunction, Request, Response } from "express";
import type { ApiErrorPayload } from "@quizmentor/shared";

export class HttpError extends Error {
  public readonly statusCode: number;
  public readonly code: string;

  constructor(statusCode: number, code: string, message: string) {
    super(message);
    this.statusCode = statusCode;
    this.code = code;
  }
}

export function notFoundHandler(req: Request, res: Response): void {
  const payload: ApiErrorPayload = {
    error: {
      code: "NOT_FOUND",
      message: `Route ${req.method} ${req.originalUrl} not found.`,
      statusCode: 404,
    },
    timestamp: new Date().toISOString(),
  };
  res.status(404).json(payload);
}

export function errorHandler(
  err: unknown,
  _req: Request,
  res: Response,
  _next: NextFunction
): void {
  if (err instanceof HttpError) {
    const payload: ApiErrorPayload = {
      error: {
        code: err.code,
        message: err.message,
        statusCode: err.statusCode,
      },
      timestamp: new Date().toISOString(),
    };
    res.status(err.statusCode).json(payload);
    return;
  }

  const message = err instanceof Error ? err.message : "Internal server error";
  console.error("[api] Unhandled error:", message);

  const payload: ApiErrorPayload = {
    error: {
      code: "INTERNAL_SERVER_ERROR",
      message: "An unexpected error occurred.",
      statusCode: 500,
    },
    timestamp: new Date().toISOString(),
  };
  res.status(500).json(payload);
}
