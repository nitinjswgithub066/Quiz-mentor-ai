import assert from "node:assert/strict";
import http from "node:http";
import test from "node:test";
import type { AddressInfo } from "node:net";
import { createApp } from "../src/app";

async function withServer(
  fn: (baseUrl: string) => Promise<void>
): Promise<void> {
  const app = createApp();
  const server = http.createServer(app);
  await new Promise<void>((resolve) => {
    server.listen(0, "127.0.0.1", () => resolve());
  });
  const address = server.address() as AddressInfo;
  const baseUrl = `http://127.0.0.1:${address.port}`;
  try {
    await fn(baseUrl);
  } finally {
    await new Promise<void>((resolve, reject) => {
      server.close((err) => (err ? reject(err) : resolve()));
    });
  }
}

test("GET / returns running status with aiConnectionEnabled=false", async () => {
  await withServer(async (baseUrl) => {
    const res = await fetch(`${baseUrl}/`);
    assert.equal(res.status, 200);
    const body = (await res.json()) as Record<string, unknown>;
    assert.equal(body.service, "quizmentor-api");
    assert.equal(body.status, "running");
    assert.equal(body.aiConnectionEnabled, false);
  });
});

test("GET /api/v1/meta returns shared languages and difficulty levels", async () => {
  await withServer(async (baseUrl) => {
    const res = await fetch(`${baseUrl}/api/v1/meta`);
    assert.equal(res.status, 200);
    const body = (await res.json()) as {
      data: {
        name: string;
        aiConnectionEnabled: boolean;
        languages: Array<{ slug: string }>;
        difficultyLevels: Array<{ level: number }>;
      };
    };
    assert.equal(body.data.name, "QuizMentor API");
    assert.equal(body.data.aiConnectionEnabled, false);
    assert.equal(body.data.languages.length, 6);
    assert.equal(body.data.difficultyLevels.length, 3);
  });
});

test("GET /nonexistent returns standardized 404 payload", async () => {
  await withServer(async (baseUrl) => {
    const res = await fetch(`${baseUrl}/api/v1/does-not-exist`);
    assert.equal(res.status, 404);
    const body = (await res.json()) as {
      error: { code: string; statusCode: number };
    };
    assert.equal(body.error.code, "NOT_FOUND");
    assert.equal(body.error.statusCode, 404);
  });
});
