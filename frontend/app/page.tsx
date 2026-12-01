"use client";

import { useCallback, useEffect, useRef, useState, useSyncExternalStore } from "react";
import { MessageBubble } from "@/components/MessageBubble";
import { ObservabilityDrawer } from "@/components/ObservabilityDrawer";
import { Sidebar } from "@/components/Sidebar";
import { VoicePanel } from "@/components/VoicePanel";
import { useAgent } from "@/hooks/useAgent";
import { useVoice } from "@/hooks/useVoice";
import { api } from "@/lib/api";
import type { Health, Persona } from "@/lib/types";

const SUGGESTIONS = [
  "What's the refund window for annual plans?",
  "I was charged last week and want a refund",
  "Do Pro customers get compensated for downtime?",
  "What's the weather in Paris?",
];

function useWide(query = "(min-width: 1100px)") {
  return useSyncExternalStore(
    (cb) => {
      const mq = window.matchMedia(query);
      mq.addEventListener("change", cb);
      return () => mq.removeEventListener("change", cb);
    },
    () => window.matchMedia(query).matches,
    () => true,
  );
}

export default function Home() {
  const agent = useAgent();
  const [input, setInput] = useState("");
  // null = follow screen width; a click pins the user's choice
  const wide = useWide();
  const [drawerPref, setDrawerPref] = useState<boolean | null>(null);
  const [sidebarPref, setSidebarPref] = useState<boolean | null>(null);
  const drawer = drawerPref ?? wide;
  const sidebar = sidebarPref ?? wide;
  const setDrawer = (f: boolean | ((d: boolean) => boolean)) =>
    setDrawerPref(typeof f === "function" ? f(drawer) : f);
  const setSidebar = (f: (s: boolean) => boolean) => setSidebarPref(f(sidebar));
  const [health, setHealth] = useState<Health | null>(null);
  const [personas, setPersonas] = useState<Persona[]>([]);
  const endRef = useRef<HTMLDivElement>(null);
  const inputRef = useRef<HTMLTextAreaElement>(null);

  const voice = useVoice({
    onUtterance: (t) => agent.send(t, "voice"),
    onBargeIn: (heard) => agent.interrupt(heard),
    subscribe: agent.subscribe,
  });

  useEffect(() => {
    api.health().then(setHealth).catch(() => {});
    api.personas().then(setPersonas).catch(() => {});
  }, []);

  useEffect(() => {
    endRef.current?.scrollIntoView({ behavior: "smooth", block: "end" });
  }, [agent.messages]);

  const submit = useCallback(() => {
    if (!input.trim()) return;
    agent.send(input, "chat");
    setInput("");
  }, [agent, input]);

  const useText = (t: string) => {
    setInput(t);
    inputRef.current?.focus();
  };

  const mock = health?.provider === "mock";

  return (
    <div className="flex h-dvh flex-col bg-slate-100 text-slate-900">
      <header className="flex items-center gap-3 border-b border-slate-200 bg-white px-4 py-2.5">
        <button onClick={() => setSidebar((s) => !s)} className="rounded-md px-2 py-1 text-slate-500 hover:bg-slate-100" title="Toggle panel">☰</button>
        <div className="flex h-7 w-7 items-center justify-center rounded-lg bg-gradient-to-br from-indigo-500 to-teal-500 text-sm font-bold text-white">K</div>
        <div className="leading-tight">
          <div className="text-sm font-semibold">Kestrel Support</div>
          <div className="text-[11px] text-slate-400">AI agent · chat + voice · grounded on {health?.kb_chunks ?? "…"} policy chunks</div>
        </div>
        <div className="ml-auto flex items-center gap-2 text-[11px]">
          {health && (
            <span className={`hidden rounded-full px-2 py-0.5 ring-1 sm:inline ${mock ? "bg-amber-50 text-amber-700 ring-amber-200" : "bg-emerald-50 text-emerald-700 ring-emerald-200"}`}
                  title={mock ? "No ANTHROPIC_API_KEY configured: a deterministic offline planner stands in for Claude" : `fallback ${health.fallback_model} · verifier ${health.verifier_model}`}>
              {mock ? "offline demo planner" : health.agent_model}
            </span>
          )}
          <button onClick={agent.reset} className="rounded-md border border-slate-200 px-2.5 py-1 text-slate-600 hover:bg-slate-50">New session</button>
          <button onClick={() => setDrawer((d) => !d)}
                  className={`rounded-md px-2.5 py-1 ${drawer ? "bg-slate-900 text-white" : "border border-slate-200 text-slate-600 hover:bg-slate-50"}`}>
            Observability
          </button>
        </div>
      </header>

      <div className="flex min-h-0 flex-1">
        {sidebar && (
          <aside className="hidden w-72 shrink-0 overflow-y-auto border-r border-slate-200 bg-slate-50 md:block">
            <Sidebar personas={personas} account={agent.account} chaos={agent.chaos} tickets={agent.tickets}
                     onUse={useText} onChaos={agent.setChaos} />
          </aside>
        )}

        <main className="flex min-w-0 flex-1 flex-col">
          <div className="flex-1 overflow-y-auto">
            <div className="mx-auto max-w-3xl space-y-5 px-4 py-6">
              {agent.messages.length === 0 && (
                <div className="rounded-2xl border border-dashed border-slate-300 bg-white/60 p-6 text-center">
                  <div className="text-base font-semibold text-slate-800">How can we help?</div>
                  <p className="mx-auto mt-1 max-w-md text-sm text-slate-500">
                    Ask about Kestrel policies, or sort out your account: refunds, SLA credits, payments, 2FA. Switch to voice at any time; the conversation carries over.
                  </p>
                  <div className="mt-4 flex flex-wrap justify-center gap-2">
                    {SUGGESTIONS.map((s) => (
                      <button key={s} onClick={() => agent.send(s, "chat")} className="rounded-full border border-slate-200 bg-white px-3 py-1.5 text-xs text-slate-600 hover:border-indigo-300 hover:text-indigo-700">
                        {s}
                      </button>
                    ))}
                  </div>
                </div>
              )}
              {agent.messages.map((m) => (
                <MessageBubble key={m.id} m={m} onEscalate={() => agent.send("I'd like to talk to a human, please.", "chat")} />
              ))}
              {agent.error && <div className="rounded-lg bg-rose-50 p-2 text-xs text-rose-700">{agent.error}</div>}
              <div ref={endRef} />
            </div>
          </div>

          <div className="border-t border-slate-200 bg-slate-100/80 px-4 pb-4 pt-3">
            <div className="mx-auto max-w-3xl space-y-2">
              <VoicePanel
                mode={voice.mode} interim={voice.interim} lastHeard={voice.lastHeard} analyser={voice.analyser}
                voiceError={voice.voiceError} supported={voice.supported} bargeIns={voice.bargeIns}
                onStart={voice.start} onStop={voice.stop} onInterrupt={voice.interruptNow}
              />
              <div className="flex items-end gap-2 rounded-2xl border border-slate-200 bg-white p-2 shadow-sm focus-within:border-indigo-300">
                <textarea
                  ref={inputRef}
                  value={input}
                  onChange={(e) => setInput(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); submit(); }
                  }}
                  rows={1}
                  placeholder={voice.mode !== "off" ? "Voice is on — you can still type" : "Message Kestrel Support…"}
                  className="max-h-40 min-h-9 flex-1 resize-none bg-transparent px-2 py-1.5 text-sm outline-none placeholder:text-slate-400"
                />
                {agent.busy && (
                  <button onClick={() => agent.interrupt(null)} className="rounded-xl border border-slate-200 px-3 py-2 text-xs text-slate-600 hover:bg-slate-50" title="Stop generating">
                    ■ Stop
                  </button>
                )}
                <button onClick={submit} disabled={!input.trim()} className="rounded-xl bg-indigo-600 px-4 py-2 text-sm font-medium text-white hover:bg-indigo-700 disabled:bg-slate-300">
                  Send
                </button>
              </div>
              <div className="text-center text-[10px] text-slate-400">
                Session {agent.sessionId ?? "…"} · demo app with fictional data — don&apos;t enter real personal or payment details
              </div>
            </div>
          </div>
        </main>

        {drawer && (
          <div className="hidden w-[420px] shrink-0 lg:block">
            <ObservabilityDrawer traces={agent.traces} onClose={() => setDrawer(false)} />
          </div>
        )}
      </div>
      {drawer && (
        <div className="fixed inset-0 z-20 bg-black/20 lg:hidden" onClick={() => setDrawer(false)}>
          <div className="absolute inset-y-0 right-0 w-[min(420px,92vw)]" onClick={(e) => e.stopPropagation()}>
            <ObservabilityDrawer traces={agent.traces} onClose={() => setDrawer(false)} />
          </div>
        </div>
      )}
    </div>
  );
}
