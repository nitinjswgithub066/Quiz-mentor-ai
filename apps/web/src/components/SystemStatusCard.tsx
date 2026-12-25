"use client";

import { useCallback, useEffect, useState } from "react";
import type {
  ApiMetaResponse,
  HealthResponse,
  ServiceHealthState,
  SubsystemHealth,
} from "@quizmentor/shared";
import { fetchApiHealth, fetchApiMeta } from "@/lib/api";
import { webEnv } from "@/lib/env";

function statusBadgeClasses(status: ServiceHealthState | "ok" | "degraded" | "offline") {
  switch (status) {
    case "healthy":
    case "ok":
      return "border-emerald-500/30 bg-emerald-500/15 text-emerald-300";
    case "unconfigured":
    case "degraded":
      return "border-amber-500/30 bg-amber-500/15 text-amber-300";
    case "unavailable":
    case "offline":
    default:
      return "border-rose-500/30 bg-rose-500/15 text-rose-300";
  }
}

function SubsystemRow({
  title,
  subsystem,
}: {
  title: string;
  subsystem: SubsystemHealth;
}) {
  return (
    <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-4">
      <div className="flex items-center justify-between gap-3">
        <h3 className="text-sm font-semibold text-slate-100">{title}</h3>
        <span
          className={`rounded-full border px-2.5 py-0.5 text-xs font-medium capitalize ${statusBadgeClasses(
            subsystem.status
          )}`}
        >
          {subsystem.status}
        </span>
      </div>
      <p className="mt-2 text-xs leading-relaxed text-slate-400">{subsystem.message}</p>
      {typeof subsystem.latencyMs === "number" && (
        <p className="mt-1.5 text-[11px] text-slate-500">
          Latency: {subsystem.latencyMs} ms
        </p>
      )}
    </div>
  );
}

export function SystemStatusCard() {
  const [health, setHealth] = useState<HealthResponse | null>(null);
  const [meta, setMeta] = useState<ApiMetaResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState<boolean>(true);

  const loadStatus = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const [healthPayload, metaPayload] = await Promise.all([
        fetchApiHealth(),
        fetchApiMeta(),
      ]);
      setHealth(healthPayload);
      setMeta(metaPayload.data);
    } catch (err) {
      setError(
        err instanceof Error
          ? err.message
          : "Unable to reach the QuizMentor Node.js API."
      );
      setHealth(null);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadStatus();
  }, [loadStatus]);

  return (
    <section className="rounded-2xl border border-slate-800 bg-slate-900/60 p-6 shadow-xl backdrop-blur">
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <p className="text-xs font-semibold uppercase tracking-wider text-cyan-400">
            Live Backend Connectivity
          </p>
          <h2 className="mt-1 text-xl font-semibold text-white">
            API, Neon PostgreSQL, Redis Cache &amp; Firebase
          </h2>
          <p className="mt-1 text-xs text-slate-400">
            Endpoint: <code className="text-slate-300">{webEnv.apiUrl}</code>
          </p>
        </div>

        <div className="flex items-center gap-3">
          {health ? (
            <span
              className={`rounded-full border px-3 py-1 text-xs font-semibold uppercase ${statusBadgeClasses(
                health.status
              )}`}
            >
              API {health.status}
            </span>
          ) : (
            <span
              className={`rounded-full border px-3 py-1 text-xs font-semibold uppercase ${statusBadgeClasses(
                loading ? "degraded" : "offline"
              )}`}
            >
              {loading ? "Checking..." : "API Offline"}
            </span>
          )}
          <button
            type="button"
            onClick={() => void loadStatus()}
            disabled={loading}
            className="rounded-lg border border-slate-700 bg-slate-800 px-3 py-1.5 text-xs font-medium text-slate-200 transition hover:border-cyan-500/50 hover:bg-slate-700 disabled:opacity-50"
          >
            {loading ? "Refreshing..." : "Refresh"}
          </button>
        </div>
      </div>

      {error && (
        <div className="mt-4 rounded-xl border border-rose-500/30 bg-rose-500/10 p-4 text-xs text-rose-200">
          {error}
        </div>
      )}

      {health && (
        <div className="mt-5 grid gap-4 md:grid-cols-2 lg:grid-cols-4">
          <SubsystemRow title="Neon PostgreSQL" subsystem={health.services.database} />
          <SubsystemRow title="Redis Cache" subsystem={health.services.redis} />
          <SubsystemRow title="Firebase Admin (API)" subsystem={health.services.firebase} />
          <SubsystemRow
            title="Firebase Client (Web)"
            subsystem={{
              status: webEnv.isFirebaseConfigured ? "healthy" : "unconfigured",
              configured: webEnv.isFirebaseConfigured,
              message: webEnv.isFirebaseConfigured
                ? "Client Firebase web SDK keys loaded from shared root .env."
                : "NEXT_PUBLIC_FIREBASE_* placeholders detected in root .env.",
            }}
          />
        </div>
      )}

      {meta && (
        <div className="mt-5 flex flex-wrap items-center justify-between gap-3 rounded-xl border border-slate-800 bg-slate-950/60 px-4 py-3 text-xs text-slate-300">
          <div className="flex flex-wrap items-center gap-2">
            <span className="font-medium text-slate-400">Shared Languages:</span>
            {meta.languages.map((lang) => (
              <span
                key={lang.slug}
                className="rounded-md border border-slate-700 bg-slate-900 px-2 py-0.5 text-slate-200"
              >
                {lang.name}
              </span>
            ))}
          </div>
          <div className="flex items-center gap-4 text-slate-400">
            <span>
              Cache source:{" "}
              <strong className="text-cyan-300">{meta.cache.source}</strong>
            </span>
            <span>
              AI link:{" "}
              <strong className="text-slate-200">
                {meta.aiConnectionEnabled ? "enabled" : "isolated (off)"}
              </strong>
            </span>
          </div>
        </div>
      )}
    </section>
  );
}
