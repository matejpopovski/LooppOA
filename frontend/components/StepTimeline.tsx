"use client";

import { useState } from "react";
import type { Step } from "@/lib/types";

const KIND_ICON: Record<string, string> = {
  guard: "🛡",
  llm: "✦",
  tool: "⚙",
  retry: "↻",
  fallback: "⤵",
  verify: "✓",
  escalation: "👤",
  memory: "🗂",
};

function Dot({ status }: { status: Step["status"] }) {
  if (status === "running" || status === "retry")
    return (
      <span className="relative flex h-2.5 w-2.5">
        <span className={`absolute inline-flex h-full w-full animate-ping rounded-full ${status === "retry" ? "bg-amber-400" : "bg-indigo-400"} opacity-60`} />
        <span className={`relative inline-flex h-2.5 w-2.5 rounded-full ${status === "retry" ? "bg-amber-500" : "bg-indigo-500"}`} />
      </span>
    );
  const color = status === "done" ? "bg-emerald-500" : status === "error" ? "bg-rose-500" : "bg-slate-300";
  return <span className={`inline-flex h-2.5 w-2.5 rounded-full ${color}`} />;
}

/** Live view of what the agent is doing: guard → LLM → tools → verification. */
export function StepTimeline({ steps, streaming }: { steps: Step[]; streaming?: boolean }) {
  const [open, setOpen] = useState(false);
  const visible = steps.filter((s) => s.kind !== "guard" || s.detail !== "clean");
  if (!visible.length) return null;
  const tools = steps.filter((s) => s.kind === "tool");
  const errors = steps.filter((s) => s.status === "error").length;
  const expanded = streaming || open;
  const last = visible[visible.length - 1];
  return (
    <div className="mb-2 rounded-lg border border-slate-200 bg-slate-50/70 text-xs">
      <button
        onClick={() => setOpen((o) => !o)}
        className="flex w-full items-center gap-2 px-3 py-1.5 text-left text-slate-600 hover:text-slate-900"
      >
        <Dot status={streaming ? last.status : errors ? "error" : "done"} />
        <span className="font-medium">
          {streaming ? last.label : `${tools.length} tool call${tools.length === 1 ? "" : "s"} · ${visible.length} steps`}
        </span>
        {!streaming && errors > 0 && <span className="text-rose-600">{errors} recovered/failed</span>}
        <span className="ml-auto text-slate-400">{expanded ? "▾" : "▸"}</span>
      </button>
      {expanded && (
        <ol className="space-y-1 border-t border-slate-200 px-3 py-2">
          {visible.map((s) => (
            <li key={s.id} className="flex items-start gap-2">
              <span className="mt-1"><Dot status={s.status} /></span>
              <span className="w-4 text-center text-slate-400">{KIND_ICON[s.kind] ?? "•"}</span>
              <div className="min-w-0 flex-1">
                <span className="font-medium text-slate-700">{s.label}</span>
                {s.kind === "llm" && <span className="ml-1 font-mono text-[10px] text-slate-400">{s.name}</span>}
                {s.detail && <span className={`ml-2 ${s.status === "error" ? "text-rose-600" : "text-slate-500"}`}>{s.detail}</span>}
              </div>
              {s.latency_ms != null && <span className="tabular-nums text-slate-400">{Math.round(s.latency_ms)}ms</span>}
            </li>
          ))}
        </ol>
      )}
    </div>
  );
}
