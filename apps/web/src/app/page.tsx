import { DIFFICULTY_LEVELS, SUPPORTED_LANGUAGES } from "@quizmentor/shared";
import { SystemStatusCard } from "@/components/SystemStatusCard";

export default function HomePage() {
  return (
    <main className="mx-auto flex min-h-screen max-w-6xl flex-col gap-8 px-6 py-12">
      <header className="flex flex-col gap-3">
        <div className="inline-flex w-fit items-center gap-2 rounded-full border border-cyan-500/30 bg-cyan-500/10 px-3 py-1 text-xs font-medium text-cyan-300">
          Milestone Setup · Web + API Foundation
        </div>
        <h1 className="text-4xl font-bold tracking-tight text-white sm:text-5xl">
          QuizMentor AI
        </h1>
        <p className="max-w-2xl text-base text-slate-300">
          Next.js, Tailwind CSS, and TypeScript frontend wired to the Node.js +
          Redis + Neon PostgreSQL + Firebase backend through{" "}
          <code className="rounded bg-slate-900 px-1.5 py-0.5 text-sm text-cyan-300">
            @quizmentor/shared
          </code>
          . AI engine integration remains decoupled for later milestones.
        </p>
      </header>

      <SystemStatusCard />

      <section className="grid gap-4 md:grid-cols-2">
        <div className="rounded-2xl border border-slate-800 bg-slate-900/50 p-6">
          <h2 className="text-base font-semibold text-white">
            Shared Curriculum Tracks
          </h2>
          <p className="mt-1 text-xs text-slate-400">
            Loaded from <code className="text-slate-300">packages/shared</code>
          </p>
          <div className="mt-4 grid grid-cols-2 gap-2.5 sm:grid-cols-3">
            {SUPPORTED_LANGUAGES.map((lang) => (
              <div
                key={lang.slug}
                className="rounded-xl border border-slate-800 bg-slate-950/70 px-3 py-2.5 text-sm font-medium text-slate-200"
              >
                {lang.name}
              </div>
            ))}
          </div>
        </div>

        <div className="rounded-2xl border border-slate-800 bg-slate-900/50 p-6">
          <h2 className="text-base font-semibold text-white">
            Adaptive Difficulty Tiers
          </h2>
          <p className="mt-1 text-xs text-slate-400">
            Shared skill-score thresholds across API, Web, and AI Models
          </p>
          <div className="mt-4 space-y-2.5">
            {DIFFICULTY_LEVELS.map((tier) => (
              <div
                key={tier.level}
                className="flex items-center justify-between rounded-xl border border-slate-800 bg-slate-950/70 px-3.5 py-2.5 text-sm"
              >
                <span className="font-medium capitalize text-slate-200">
                  Level {tier.level} · {tier.label}
                </span>
                <span className="text-xs text-slate-400">
                  Score {tier.minScore}–{tier.maxScore}
                </span>
              </div>
            ))}
          </div>
        </div>
      </section>
    </main>
  );
}
