"use client";

import type { Account, Chaos, Persona, Ticket } from "@/lib/types";

function Section({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <section className="space-y-2">
      <h3 className="text-[11px] font-semibold uppercase tracking-wide text-slate-400">{title}</h3>
      {children}
    </section>
  );
}

function Check({ ok, label }: { ok: boolean; label: string }) {
  return (
    <li className="flex items-center gap-2">
      <span className={`flex h-4 w-4 items-center justify-center rounded-full text-[9px] ${ok ? "bg-emerald-500 text-white" : "bg-slate-200 text-slate-400"}`}>
        {ok ? "✓" : ""}
      </span>
      <span className={ok ? "text-slate-700" : "text-slate-400"}>{label}</span>
    </li>
  );
}

const TOOLS = ["verify_identity", "get_subscription", "get_contract_status", "search_knowledge_base", "execute_action"];

export function Sidebar(props: {
  personas: Persona[];
  account: Account | null;
  chaos: Chaos | null;
  tickets: Ticket[];
  onUse: (text: string) => void;
  onChaos: (c: Chaos) => void;
}) {
  const { account: a, chaos } = props;
  const set = (patch: Partial<Chaos>) => chaos && props.onChaos({ ...chaos, ...patch });
  return (
    <div className="space-y-6 p-4 text-xs">
      <Section title="Demo customers">
        <p className="text-slate-400">Fictional accounts in the mock backend. Click to paste credentials.</p>
        <div className="space-y-1.5">
          {props.personas.map((p) => (
            <div key={p.email} className="rounded-lg border border-slate-200 bg-white p-2">
              <div className="flex items-baseline gap-2">
                <span className="font-medium text-slate-800">{p.name}</span>
                <span className="text-[10px] text-slate-400">{p.tier}</span>
              </div>
              <div className="mt-1 flex flex-wrap gap-1">
                <button onClick={() => props.onUse(`${p.email}, PIN ${p.pin}`)} className="rounded bg-slate-100 px-1.5 py-0.5 font-mono text-[10px] text-slate-600 hover:bg-slate-200">
                  {p.email} · {p.pin}
                </button>
                <button onClick={() => props.onUse(p.try)} className="rounded bg-indigo-50 px-1.5 py-0.5 text-[10px] text-indigo-700 hover:bg-indigo-100" title={p.try}>
                  try ↗
                </button>
              </div>
            </div>
          ))}
        </div>
      </Section>

      <Section title="Workflow state">
        <div className="rounded-lg border border-slate-200 bg-white p-2.5">
          {a?.verified_customer_id ? (
            <div className="mb-2 font-medium text-slate-800">
              {a.customer_name} <span className="text-slate-400">· {a.tier ?? "tier ?"}</span>
            </div>
          ) : (
            <div className="mb-2 text-slate-400">{a?.locked ? "🔒 Locked after 3 failed attempts" : "Not verified"}</div>
          )}
          <ul className="space-y-1">
            <Check ok={!!a?.verified_customer_id} label={`Identity verified${a?.failed_verifications ? ` (${a.failed_verifications} failed)` : ""}`} />
            <Check ok={!!a?.subscription_checked} label="Subscription tier checked" />
            <Check ok={!!a?.contract_checked} label="Contract status checked" />
            <Check ok={!!a?.tier && !!a?.kb_tiers_consulted.includes(a.tier)} label="Tier-specific policy pulled" />
          </ul>
          <p className="mt-2 text-[10px] text-slate-400">execute_action is blocked server-side until all four are ✓ and the customer confirms.</p>
        </div>
      </Section>

      <Section title="Resilience lab">
        <p className="text-slate-400">Inject failures into this session to watch retries, fallbacks and escalation.</p>
        {chaos && (
          <div className="space-y-2 rounded-lg border border-slate-200 bg-white p-2.5">
            <label className="flex items-center gap-2">
              <input type="checkbox" checked={chaos.llm_rate_limit} onChange={(e) => set({ llm_rate_limit: e.target.checked })} />
              <span>Primary LLM rate-limited (429)</span>
            </label>
            <label className="flex items-center gap-2">
              <input type="checkbox" checked={chaos.llm_timeout} onChange={(e) => set({ llm_timeout: e.target.checked })} />
              <span>Primary LLM times out</span>
            </label>
            <label className="block">
              <span>Always fail tool</span>
              <select value={chaos.fail_tool ?? ""} onChange={(e) => set({ fail_tool: e.target.value || null })}
                      className="mt-1 w-full rounded border border-slate-200 bg-white px-1.5 py-1">
                <option value="">— none —</option>
                {TOOLS.map((t) => <option key={t} value={t}>{t}</option>)}
              </select>
            </label>
            <label className="block">
              <span>Random tool failure rate: {Math.round(chaos.tool_failure_rate * 100)}%</span>
              <input type="range" min={0} max={0.8} step={0.1} value={chaos.tool_failure_rate}
                     onChange={(e) => set({ tool_failure_rate: Number(e.target.value) })} className="w-full" />
            </label>
            <label className="block">
              <span>Extra tool latency: {chaos.slow_tools_ms}ms</span>
              <input type="range" min={0} max={3000} step={250} value={chaos.slow_tools_ms}
                     onChange={(e) => set({ slow_tools_ms: Number(e.target.value) })} className="w-full" />
            </label>
          </div>
        )}
      </Section>

      {props.tickets.length > 0 && (
        <Section title="Escalation tickets">
          {props.tickets.map((t) => (
            <div key={t.ticket_id} className="rounded-lg border border-violet-200 bg-violet-50 p-2 text-violet-900">
              <div className="font-mono text-[10px]">{t.ticket_id} · {t.priority}</div>
              <div>{t.reason.replaceAll("_", " ")}</div>
            </div>
          ))}
        </Section>
      )}
    </div>
  );
}
