"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { api, streamChat, type AgentEvent } from "@/lib/api";
import type { Account, Channel, Chaos, Message, Step, Ticket, Trace } from "@/lib/types";

const SESSION_KEY = "kestrel.session";

type Listener = (e: AgentEvent) => void;

function fromTranscript(t: any[]): Message[] {
  return t.map((m) => ({
    id: m.id,
    role: m.role,
    text: m.text,
    channel: m.channel,
    turnId: m.turn_id,
    steps: m.steps,
    sources: m.sources,
    verification: m.verification,
    escalations: m.escalations,
    interrupted: m.interrupted,
    heard: m.heard,
    degraded: m.degraded,
  }));
}

/** Owns the conversation: session, messages, streaming, traces, interruption. */
export function useAgent() {
  const [sessionId, setSessionId] = useState<string | null>(null);
  const [messages, setMessages] = useState<Message[]>([]);
  const [traces, setTraces] = useState<Trace[]>([]);
  const [account, setAccount] = useState<Account | null>(null);
  const [tickets, setTickets] = useState<Ticket[]>([]);
  const [chaos, setChaosState] = useState<Chaos | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const abortRef = useRef<AbortController | null>(null);
  const activeIdRef = useRef<string | null>(null);
  const sessionRef = useRef<string | null>(null);
  const listeners = useRef(new Set<Listener>());

  const hydrate = useCallback((s: any) => {
    sessionRef.current = s.session_id;
    setSessionId(s.session_id);
    localStorage.setItem(SESSION_KEY, s.session_id);
    setMessages(fromTranscript(s.transcript ?? []));
    setTraces(s.traces ?? []);
    setAccount(s.account ?? null);
    setTickets(s.tickets ?? []);
    setChaosState(s.chaos ?? null);
  }, []);

  useEffect(() => {
    const saved = localStorage.getItem(SESSION_KEY);
    (saved ? api.getSession(saved).catch(() => api.newSession()) : api.newSession())
      .then(hydrate)
      .catch((e) => setError(`Backend unreachable: ${e.message}`));
  }, [hydrate]);

  const subscribe = useCallback((fn: Listener) => {
    listeners.current.add(fn);
    return () => listeners.current.delete(fn);
  }, []);

  const patch = (id: string, f: (m: Message) => Message) =>
    setMessages((ms) => ms.map((m) => (m.id === id ? f(m) : m)));

  const upsertStep = (steps: Step[] = [], s: Step) => {
    const i = steps.findIndex((x) => x.id === s.id);
    if (i === -1) return [...steps, s];
    const next = steps.slice();
    next[i] = s;
    return next;
  };

  /** Stop the running turn. `heard` = what the user actually heard (voice barge-in). */
  const interrupt = useCallback(async (heard: string | null = null) => {
    const id = activeIdRef.current;
    if (!sessionRef.current) return;
    if (!id) {
      // Stream already finished but speech was still playing (text outruns TTS):
      // tell the server what was heard so memory matches what the customer got.
      if (heard === null) return;
      const r = await api.interrupt(sessionRef.current, heard).catch(() => null);
      if (r?.interrupted)
        setMessages((ms) => {
          const i = ms.map((m) => m.role).lastIndexOf("assistant");
          if (i < 0) return ms;
          const next = ms.slice();
          next[i] = { ...ms[i], interrupted: true, heard };
          return next;
        });
      listeners.current.forEach((l) => l({ event: "interrupted", data: {} }));
      return;
    }
    activeIdRef.current = null;
    try {
      await api.interrupt(sessionRef.current, heard);
    } catch {
      /* best effort - aborting the stream also cancels server-side */
    }
    abortRef.current?.abort();
    patch(id, (m) => ({
      ...m,
      streaming: false,
      interrupted: true,
      heard: heard ?? undefined,
      steps: m.steps?.map((s) => (s.status === "running" ? { ...s, status: "skipped" } : s)),
    }));
    setBusy(false);
    listeners.current.forEach((l) => l({ event: "interrupted", data: {} }));
  }, []);

  const send = useCallback(
    async (text: string, channel: Channel) => {
      const msg = text.trim();
      if (!msg) return;
      if (activeIdRef.current) await interrupt(null); // typing over the agent = interruption
      setError(null);
      const uid = `u-${Date.now()}`;
      const aid = `a-${Date.now()}`;
      activeIdRef.current = aid;
      setMessages((ms) => [
        ...ms,
        { id: uid, role: "user", text: msg, channel },
        { id: aid, role: "assistant", text: "", channel, streaming: true, steps: [], sources: [] },
      ]);
      setBusy(true);
      const ac = new AbortController();
      abortRef.current = ac;

      const onEvent = (e: AgentEvent) => {
        if (activeIdRef.current !== aid) return; // stale (interrupted) stream
        listeners.current.forEach((l) => l(e));
        const d = e.data;
        switch (e.event) {
          case "session":
            if (d.session_id !== sessionRef.current) {
              sessionRef.current = d.session_id;
              setSessionId(d.session_id);
              localStorage.setItem(SESSION_KEY, d.session_id);
            }
            break;
          case "turn_start":
            patch(aid, (m) => ({ ...m, turnId: d.turn_id }));
            break;
          case "step":
            patch(aid, (m) => ({ ...m, steps: upsertStep(m.steps, d) }));
            break;
          case "token":
            patch(aid, (m) => ({ ...m, text: m.text + d.text }));
            break;
          case "text_reset":
            patch(aid, (m) => ({ ...m, text: d.text }));
            break;
          case "citations":
            // appended in order: index i is citation [i+1] (numbered per turn by the server)
            patch(aid, (m) => ({ ...m, retrievalLabel: d.label, sources: [...(m.sources ?? []), ...d.sources] }));
            break;
          case "verification":
            patch(aid, (m) => ({ ...m, verification: d }));
            break;
          case "escalation":
            patch(aid, (m) => ({ ...m, escalations: [...(m.escalations ?? []), d] }));
            setTickets((t) => [...t, d]);
            break;
          case "escalation_offer":
            patch(aid, (m) => ({ ...m, escalationOffer: true }));
            break;
          case "state":
            setAccount(d);
            break;
          case "trace":
            setTraces((t) => [...t, d]);
            patch(aid, (m) => ({ ...m, degraded: d.degraded }));
            break;
          case "error":
            patch(aid, (m) => ({ ...m, error: d.message }));
            break;
          case "done":
            patch(aid, (m) => ({ ...m, streaming: false }));
            break;
        }
      };

      try {
        await streamChat({ session_id: sessionRef.current, message: msg, channel }, onEvent, ac.signal);
      } catch (e: any) {
        if (e?.name !== "AbortError" && activeIdRef.current === aid) {
          patch(aid, (m) => ({
            ...m,
            streaming: false,
            error: "Connection to the support service was lost. Please retry.",
          }));
          setError(e?.message ?? String(e));
        }
      } finally {
        if (activeIdRef.current === aid) {
          activeIdRef.current = null;
          patch(aid, (m) => ({ ...m, streaming: false }));
          setBusy(false);
          listeners.current.forEach((l) => l({ event: "stream_closed", data: {} }));
        }
      }
    },
    [interrupt],
  );

  const reset = useCallback(async () => {
    await interrupt(null);
    localStorage.removeItem(SESSION_KEY);
    hydrate(await api.newSession());
  }, [hydrate, interrupt]);

  const setChaos = useCallback(async (c: Partial<Chaos>) => {
    if (!sessionRef.current) return;
    setChaosState(await api.setChaos(sessionRef.current, c));
  }, []);

  return { sessionId, messages, traces, account, tickets, chaos, busy, error, send, interrupt, reset, setChaos, subscribe };
}
