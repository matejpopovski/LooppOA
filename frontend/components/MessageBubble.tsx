"use client";

import { useState } from "react";
import type { Message } from "@/lib/types";
import { RichText } from "./RichText";
import { StepTimeline } from "./StepTimeline";

const VERDICT: Record<string, { label: string; cls: string; tip: string }> = {
  grounded: { label: "Verified against sources", cls: "bg-emerald-50 text-emerald-700 ring-emerald-200", tip: "Every factual claim was found in the retrieved policies / tool results." },
  no_claims: { label: "No factual claims", cls: "bg-slate-50 text-slate-500 ring-slate-200", tip: "Nothing to verify." },
  partially_grounded: { label: "Partially verified", cls: "bg-amber-50 text-amber-700 ring-amber-200", tip: "A minor claim was not found in the sources." },
  ungrounded: { label: "Unverified — escalated", cls: "bg-rose-50 text-rose-700 ring-rose-200", tip: "A core claim was not supported by the sources." },
  unavailable: { label: "Verifier unavailable", cls: "bg-slate-50 text-slate-500 ring-slate-200", tip: "The grounding check could not run." },
};

export function MessageBubble({ m, onEscalate }: { m: Message; onEscalate: () => void }) {
  const [showSources, setShowSources] = useState(false);
  if (m.role === "user") {
    return (
      <div className="flex justify-end">
        <div className="max-w-[80%] rounded-2xl rounded-br-md bg-slate-900 px-4 py-2.5 text-sm text-white shadow-sm">
          {m.channel === "voice" && <span className="mr-1.5 text-xs opacity-70" title="spoken">🎙</span>}
          {m.text}
        </div>
      </div>
    );
  }
  const v = m.verification ? VERDICT[m.verification.verdict] : null;
  return (
    <div className="flex gap-3">
      <div className="mt-0.5 flex h-7 w-7 shrink-0 items-center justify-center rounded-full bg-gradient-to-br from-indigo-500 to-teal-500 text-xs font-bold text-white">
        K
      </div>
      <div className="min-w-0 max-w-[85%] flex-1">
        {m.steps && m.steps.length > 0 && <StepTimeline steps={m.steps} streaming={m.streaming} />}
        <div className="rounded-2xl rounded-tl-md bg-white px-4 py-2.5 text-sm text-slate-800 shadow-sm ring-1 ring-slate-200">
          {m.interrupted && m.heard !== undefined ? (
            <>
              {m.heard ? <RichText text={m.heard} sources={m.sources} /> : <span className="italic text-slate-400">(cut off before speaking)</span>}
              {m.text.length > m.heard.length && (
                <p className="mt-1 text-slate-400 line-through decoration-slate-300" title="Generated but never spoken. The agent's memory records only the spoken part.">
                  {m.text.slice(m.heard.length).trim()}
                </p>
              )}
            </>
          ) : m.text ? (
            <RichText text={m.text} sources={m.sources} />
          ) : m.streaming ? (
            <span className="inline-flex gap-1 py-1">
              {[0, 1, 2].map((i) => (
                <span key={i} className="h-1.5 w-1.5 animate-bounce rounded-full bg-slate-400" style={{ animationDelay: `${i * 120}ms` }} />
              ))}
            </span>
          ) : (
            <span className="italic text-slate-400">(no reply)</span>
          )}
          {m.streaming && m.text && <span className="ml-0.5 inline-block h-4 w-1.5 animate-pulse bg-indigo-400 align-middle" />}
          {m.interrupted && <div className="mt-1 text-xs italic text-amber-600">⏸ interrupted by the customer; only the spoken part is kept in memory</div>}
          {m.error && <div className="mt-1 text-xs text-rose-600">{m.error}</div>}
        </div>

        <div className="mt-1.5 flex flex-wrap items-center gap-1.5 text-[11px]">
          {m.channel === "voice" && <span className="rounded-full bg-teal-50 px-2 py-0.5 text-teal-700 ring-1 ring-teal-200">🎙 voice</span>}
          {v && !m.streaming && (
            <span title={m.verification?.unsupported_claims?.length ? `Unsupported: ${m.verification.unsupported_claims.join("; ")}` : v.tip}
                  className={`rounded-full px-2 py-0.5 ring-1 ${v.cls}`}>
              {v.label}
            </span>
          )}
          {m.degraded && <span className="rounded-full bg-amber-50 px-2 py-0.5 text-amber-700 ring-1 ring-amber-200">degraded mode</span>}
          {m.sources && m.sources.length > 0 && (
            <button onClick={() => setShowSources((s) => !s)} className="rounded-full bg-slate-100 px-2 py-0.5 text-slate-600 hover:bg-slate-200">
              {m.sources.length} source{m.sources.length > 1 ? "s" : ""} {m.retrievalLabel ? `· ${m.retrievalLabel} confidence` : ""} {showSources ? "▾" : "▸"}
            </button>
          )}
        </div>

        {showSources && m.sources && (
          <ol className="mt-2 space-y-1.5">
            {m.sources.map((s, i) => (
              <li key={`${i}-${s.chunk_id}`} className="rounded-lg border border-slate-200 bg-white p-2 text-xs">
                <div className="flex items-center gap-2">
                  <span className="rounded bg-indigo-100 px-1 font-semibold text-indigo-700">{i + 1}</span>
                  <span className="font-medium text-slate-700">{s.title} › {s.section}</span>
                  <span className="ml-auto tabular-nums text-slate-400">conf {s.score.toFixed(2)}</span>
                </div>
                <p className="mt-1 line-clamp-3 text-slate-500">{s.text}</p>
              </li>
            ))}
          </ol>
        )}

        {m.escalations?.map((t) => (
          <div key={t.ticket_id} className="mt-2 flex items-start gap-2 rounded-lg border border-violet-200 bg-violet-50 p-2.5 text-xs text-violet-900">
            <span>👤</span>
            <div>
              <div className="font-semibold">Escalated to a human · {t.ticket_id}</div>
              <div className="text-violet-700">Reason: {t.reason.replaceAll("_", " ")} · expected response {t.expected_response}</div>
            </div>
          </div>
        ))}
        {m.escalationOffer && !m.escalations?.length && !m.streaming && (
          <button onClick={onEscalate} className="mt-2 rounded-lg border border-violet-200 bg-white px-3 py-1.5 text-xs font-medium text-violet-700 hover:bg-violet-50">
            👤 Talk to a human instead
          </button>
        )}
      </div>
    </div>
  );
}
