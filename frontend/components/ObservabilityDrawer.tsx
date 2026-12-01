"use client";

import { useState } from "react";
import type { LLMCall, Trace } from "@/lib/types";

const fmt$ = (n: number) => (n < 0.01 ? `$${n.toFixed(5)}` : `$${n.toFixed(4)}`);
const fmtN = (n: number) => n.toLocaleString();

function Stat({ label, value, sub }: { label: string; value: string; sub?: string }) {
  return (
    <div className="rounded-lg bg-slate-50 px-2.5 py-2">
      <div className="text-[10px] uppercase tracking-wide text-slate-400">{label}</div>
      <div className="text-sm font-semibold tabular-nums text-slate-800">{value}</div>
      {sub && <div className="text-[10px] text-slate-400">{sub}</div>}
    </div>
  );
}

const BAR: Record<string, string> = {
  llm: "bg-indigo-400", tool: "bg-teal-400", verify: "bg-emerald-400", retry: "bg-amber-400",
  fallback: "bg-amber-500", guard: "bg-slate-300", escalation: "bg-violet-400", memory: "bg-slate-400",
};

function Waterfall({ t }: { t: Trace }) {
  const total = Math.max(t.total_ms, 1);
  return (
    <div className="space-y-0.5">
      {t.steps.map((s) => {
        const left = (s.started_ms / total) * 100;
        const width = Math.max(0.8, ((s.latency_ms ?? 0) / total) * 100);
        return (
          <div key={s.id} className="flex items-center gap-2 text-[10px]">
            <span className={`w-28 truncate ${s.status === "error" ? "text-rose-600" : "text-slate-500"}`} title={s.detail}>
              {s.kind === "llm" ? `LLM ${s.name.replace("claude-", "")}` : s.name}
            </span>
            <div className="relative h-2.5 flex-1 rounded bg-slate-100">
              <div className={`absolute h-2.5 rounded ${s.status === "error" ? "bg-rose-400" : BAR[s.kind] ?? "bg-slate-300"}`}
                   style={{ left: `${left}%`, width: `${Math.min(width, 100 - left)}%` }} />
            </div>
            <span className="w-12 text-right tabular-nums text-slate-400">{s.latency_ms != null ? `${Math.round(s.latency_ms)}ms` : ""}</span>
          </div>
        );
      })}
    </div>
  );
}

function CallRow({ c }: { c: LLMCall }) {
  const [open, setOpen] = useState(false);
  const u = c.usage;
  return (
    <>
      <tr className={`cursor-pointer border-t border-slate-100 hover:bg-slate-50 ${c.status === "error" ? "text-rose-600" : ""}`} onClick={() => setOpen((o) => !o)}>
        <td className="py-1 pr-2">{c.purpose}</td>
        <td className="pr-2 font-mono">{c.model.replace("claude-", "")}{c.model !== c.requested_model && <span title={`requested ${c.requested_model}`}> ⤵</span>}</td>
        <td className="pr-2 text-right tabular-nums">{fmtN(u.input_tokens)}{u.cache_read_input_tokens ? <span className="text-emerald-600"> +{fmtN(u.cache_read_input_tokens)}c</span> : ""}</td>
        <td className="pr-2 text-right tabular-nums">{fmtN(u.output_tokens)}</td>
        <td className="pr-2 text-right tabular-nums">{c.ttft_ms != null ? Math.round(c.ttft_ms) : "–"}</td>
        <td className="pr-2 text-right tabular-nums">{Math.round(c.latency_ms)}</td>
        <td className="text-right tabular-nums">{c.status === "error" ? "err" : fmt$(c.cost_usd)}</td>
      </tr>
      {open && (
        <tr>
          <td colSpan={7} className="pb-2">
            {c.error && <div className="mb-1 rounded bg-rose-50 p-1.5 text-rose-700">{c.error}</div>}
            {c.request != null && (
              <details open className="rounded bg-slate-900 p-2 text-[10px] text-slate-100">
                <summary className="cursor-pointer text-slate-400">prompt trace (request)</summary>
                <pre className="max-h-72 overflow-auto whitespace-pre-wrap">{JSON.stringify(c.request, null, 2)}</pre>
              </details>
            )}
            {c.response != null && (
              <details className="mt-1 rounded bg-slate-900 p-2 text-[10px] text-slate-100">
                <summary className="cursor-pointer text-slate-400">response · stop_reason={c.stop_reason}</summary>
                <pre className="max-h-72 overflow-auto whitespace-pre-wrap">{JSON.stringify(c.response, null, 2)}</pre>
              </details>
            )}
          </td>
        </tr>
      )}
    </>
  );
}

function TurnCard({ t, idx }: { t: Trace; idx: number }) {
  const [open, setOpen] = useState(idx === 0);
  return (
    <div className="rounded-xl border border-slate-200 bg-white">
      <button onClick={() => setOpen((o) => !o)} className="flex w-full items-start gap-2 p-3 text-left">
        <span className="mt-0.5 text-xs">{t.channel === "voice" ? "🎙" : "💬"}</span>
        <div className="min-w-0 flex-1">
          <div className="truncate text-xs font-medium text-slate-700">{t.user_text}</div>
          <div className="mt-0.5 flex flex-wrap gap-x-2 text-[10px] text-slate-400">
            <span>{Math.round(t.total_ms)}ms total</span>
            {t.ttft_ms != null && <span>TTFT {Math.round(t.ttft_ms)}ms</span>}
            <span>{fmtN(t.totals.input_tokens + t.totals.cache_read_input_tokens)}→{fmtN(t.totals.output_tokens)} tok</span>
            <span>{fmt$(t.totals.cost_usd)}</span>
            {t.interrupted && <span className="text-amber-600">interrupted</span>}
            {t.degraded && <span className="text-amber-600">degraded</span>}
            {t.error && <span className="text-rose-600">error</span>}
          </div>
        </div>
        <span className="text-slate-400">{open ? "▾" : "▸"}</span>
      </button>
      {open && (
        <div className="space-y-3 border-t border-slate-100 p-3 text-[11px]">
          <Waterfall t={t} />
          <div>
            <div className="mb-1 font-semibold text-slate-600">LLM calls</div>
            <table className="w-full text-[10px] text-slate-600">
              <thead className="text-slate-400">
                <tr><th className="text-left font-normal">purpose</th><th className="text-left font-normal">model</th><th className="text-right font-normal">in</th><th className="text-right font-normal">out</th><th className="text-right font-normal">ttft</th><th className="text-right font-normal">ms</th><th className="text-right font-normal">cost</th></tr>
              </thead>
              <tbody>{t.llm_calls.map((c, i) => <CallRow key={i} c={c} />)}</tbody>
            </table>
          </div>
          {t.retrievals.length > 0 && (
            <div>
              <div className="mb-1 font-semibold text-slate-600">Retrieval</div>
              {t.retrievals.map((r, i) => (
                <div key={i} className="mb-1.5 rounded-lg bg-slate-50 p-2">
                  <div className="flex gap-2">
                    <span className="truncate text-slate-700">“{r.query}”</span>
                    <span className="ml-auto shrink-0 text-slate-400">tier={r.tier}</span>
                  </div>
                  <div className="mt-0.5 flex gap-2 text-[10px]">
                    <span className={r.label === "high" ? "text-emerald-600" : r.label === "medium" ? "text-amber-600" : "text-rose-600"}>
                      confidence {r.confidence.toFixed(2)} ({r.label})
                    </span>
                    <span className="text-slate-400">{Object.entries(r.timings_ms).map(([k, v]) => `${k} ${v}ms`).join(" · ")}</span>
                  </div>
                  <ol className="mt-1 space-y-0.5">
                    {r.hits.map((h, j) => (
                      <li key={j} className="flex gap-2 text-[10px] text-slate-500">
                        <span className="w-8 tabular-nums">{h.score.toFixed(2)}</span>
                        <span className="truncate">{h.title} › {h.section}</span>
                      </li>
                    ))}
                  </ol>
                </div>
              ))}
            </div>
          )}
          {t.verification && (
            <div>
              <div className="mb-1 font-semibold text-slate-600">Grounding verification</div>
              <div className="rounded-lg bg-slate-50 p-2 text-slate-600">
                <b>{t.verification.verdict}</b>
                {t.verification.unsupported_claims?.length > 0 && <div className="text-rose-600">unsupported: {t.verification.unsupported_claims.join("; ")}</div>}
                {t.verification.notes && <div className="text-slate-400">{t.verification.notes}</div>}
              </div>
            </div>
          )}
          {t.flags.length > 0 && <div className="text-slate-500">flags: {t.flags.join(", ")}</div>}
        </div>
      )}
    </div>
  );
}

export function ObservabilityDrawer({ traces, onClose }: { traces: Trace[]; onClose: () => void }) {
  const tot = traces.reduce(
    (a, t) => ({
      cost: a.cost + t.totals.cost_usd,
      inp: a.inp + t.totals.input_tokens + t.totals.cache_read_input_tokens,
      cache: a.cache + t.totals.cache_read_input_tokens,
      out: a.out + t.totals.output_tokens,
      ms: a.ms + t.total_ms,
      ttft: t.ttft_ms != null ? [...a.ttft, t.ttft_ms] : a.ttft,
      calls: a.calls + t.totals.llm_calls,
      tools: a.tools + t.totals.tool_calls,
    }),
    { cost: 0, inp: 0, cache: 0, out: 0, ms: 0, ttft: [] as number[], calls: 0, tools: 0 },
  );
  const sorted = [...tot.ttft].sort((a, b) => a - b);
  const p50 = sorted.length ? Math.round(sorted[Math.floor(sorted.length / 2)]) : null;
  return (
    <aside className="flex h-full w-full flex-col border-l border-slate-200 bg-slate-50/80 backdrop-blur">
      <div className="flex items-center gap-2 border-b border-slate-200 px-4 py-3">
        <span className="text-sm font-semibold text-slate-800">Observability</span>
        <span className="text-xs text-slate-400">{traces.length} turn{traces.length === 1 ? "" : "s"}</span>
        <button onClick={onClose} className="ml-auto rounded-md px-2 text-slate-400 hover:bg-slate-200 hover:text-slate-700">✕</button>
      </div>
      <div className="grid grid-cols-3 gap-2 p-3">
        <Stat label="Est. cost" value={fmt$(tot.cost)} sub={`${tot.calls} LLM calls`} />
        <Stat label="Tokens" value={`${fmtN(tot.inp)} / ${fmtN(tot.out)}`} sub={tot.inp ? `in / out · ${Math.round((tot.cache / tot.inp) * 100)}% cached` : "in / out"} />
        <Stat label="TTFT p50" value={p50 != null ? `${p50}ms` : "–"} sub={traces.length ? `avg turn ${Math.round(tot.ms / traces.length)}ms` : ""} />
      </div>
      <div className="flex-1 space-y-2 overflow-y-auto px-3 pb-4">
        {traces.length === 0 && <div className="p-6 text-center text-xs text-slate-400">Traces appear here after each turn: step waterfall, prompt traces, tokens, latency and cost.</div>}
        {[...traces].reverse().map((t, i) => <TurnCard key={t.turn_id} t={t} idx={i} />)}
      </div>
    </aside>
  );
}
