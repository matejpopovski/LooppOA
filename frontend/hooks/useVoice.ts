"use client";

import { useCallback, useEffect, useRef, useState, useSyncExternalStore } from "react";
import type { AgentEvent } from "@/lib/api";

/*
 * Real-time voice loop, entirely in the browser:
 *   mic ─► Web Speech recognition (interim + final) ─► endpointing (silence) ─► agent turn (channel=voice)
 *   agent tokens ─► sentence chunker ─► speechSynthesis queue (speaks while the answer is still streaming)
 *   user speech while the agent is speaking ─► echo guard ─► BARGE-IN:
 *        stop TTS, tell the server exactly what was heard, abort the stream, keep listening.
 *
 * Echo guard: laptop speakers leak TTS into the mic. Instead of relying only on
 * acoustic echo cancellation, an interim transcript counts as a barge-in only if
 * it is >= 2 words AND mostly not words the agent is currently saying.
 */

export type VoiceMode = "off" | "starting" | "listening" | "thinking" | "speaking";

type Rec = any; // SpeechRecognition (vendor-prefixed, untyped in lib.dom)

const ENDPOINT_MS = 850; // silence after a final result before we send the utterance
const BARGE_MIN_WORDS = 2;

function words(s: string): string[] {
  return s.toLowerCase().replace(/[^a-z0-9' ]+/g, " ").split(/\s+/).filter(Boolean);
}

export function cleanForSpeech(s: string): string {
  return s
    .replace(/\[(\d+)\]/g, "")
    .replace(/\*\*|__|`|#+ /g, "")
    .replace(/^\s*[-*•]\s+/gm, "")
    .replace(/https?:\/\/\S+/g, "")
    .replace(/\s{2,}/g, " ")
    .trim();
}

function pickVoice(): SpeechSynthesisVoice | null {
  const vs = typeof window !== "undefined" ? window.speechSynthesis.getVoices() : [];
  const prefs = ["Samantha", "Google US English", "Microsoft Aria", "Microsoft Jenny", "Karen", "Daniel"];
  for (const p of prefs) {
    const v = vs.find((x) => x.name.includes(p));
    if (v) return v;
  }
  return vs.find((v) => v.lang?.startsWith("en")) ?? null;
}

export function useVoice(opts: {
  onUtterance: (text: string) => void;
  onBargeIn: (heard: string) => void;
  subscribe: (fn: (e: AgentEvent) => void) => () => void;
}) {
  const { onUtterance, onBargeIn, subscribe } = opts;
  const [mode, setMode] = useState<VoiceMode>("off");
  const [interim, setInterim] = useState("");
  const [lastHeard, setLastHeard] = useState("");
  const [voiceError, setVoiceError] = useState<string | null>(null);
  const supported = useSyncExternalStore(
    () => () => {},
    () => Boolean((window as any).SpeechRecognition || (window as any).webkitSpeechRecognition) && "speechSynthesis" in window,
    () => true,
  );
  const [bargeIns, setBargeIns] = useState(0);

  const modeRef = useRef<VoiceMode>("off");
  const recRef = useRef<Rec | null>(null);
  const streamRef = useRef<MediaStream | null>(null);
  const ctxRef = useRef<AudioContext | null>(null);
  const analyserRef = useRef<AnalyserNode | null>(null);

  // TTS state
  const queue = useRef<string[]>([]);
  const current = useRef<{ text: string; charIndex: number } | null>(null);
  const spoken = useRef(""); // text fully spoken in the current agent turn
  const pending = useRef(""); // streamed tokens not yet a full sentence
  const awaitingVoiceTurn = useRef(false); // speak tokens only for turns started by voice
  const streamDone = useRef(false);

  // STT state
  const finalBuf = useRef("");
  const endpointTimer = useRef<ReturnType<typeof setTimeout> | null>(null);

  const cb = useRef({ onUtterance, onBargeIn });
  useEffect(() => {
    cb.current = { onUtterance, onBargeIn };
  }, [onUtterance, onBargeIn]);

  const isOn = () => modeRef.current !== "off"; // a function: refs change between checks
  const set = (m: VoiceMode) => {
    modeRef.current = m;
    setMode(m);
  };

  useEffect(() => {
    window.speechSynthesis?.getVoices(); // voices load async; warm the list
  }, []);

  // ------------------------------------------------------------------ TTS
  const agentSpeaking = () => current.current !== null || queue.current.length > 0;

  const speakNext = useCallback(() => {
    if (current.current || !isOn()) return;
    const next = queue.current.shift();
    if (!next) {
      if (streamDone.current) {
        awaitingVoiceTurn.current = false;
        if (isOn()) set("listening");
      }
      return;
    }
    const u = new SpeechSynthesisUtterance(next);
    const v = pickVoice();
    if (v) u.voice = v;
    u.rate = 1.05;
    current.current = { text: next, charIndex: 0 };
    u.onstart = () => isOn() && set("speaking");
    u.onboundary = (e) => {
      if (current.current?.text === next) current.current.charIndex = e.charIndex;
    };
    const finish = () => {
      if (current.current?.text !== next) return; // cancelled / superseded
      spoken.current += next + " ";
      current.current = null;
      speakNext();
    };
    u.onend = finish;
    u.onerror = finish;
    window.speechSynthesis.speak(u);
  }, []);

  const stopSpeaking = useCallback(() => {
    queue.current = [];
    current.current = null;
    pending.current = "";
    window.speechSynthesis?.cancel();
  }, []);

  const heardSoFar = () => {
    const c = current.current;
    const partial = c ? c.text.slice(0, c.charIndex) : "";
    return (spoken.current + partial).trim();
  };

  const enqueueFromTokens = (flush: boolean) => {
    let buf = pending.current;
    const out: string[] = [];
    const re = /[.!?](?=\s|$)|\n/;
    for (;;) {
      const m = buf.match(re);
      if (!m || m.index === undefined) break;
      const end = m.index + 1;
      if (end === buf.length && !flush) break; // wait: might be "3." in "3.5"
      out.push(buf.slice(0, end));
      buf = buf.slice(end);
    }
    if (flush && buf.trim()) {
      out.push(buf);
      buf = "";
    }
    pending.current = buf;
    for (const s of out) {
      const c = cleanForSpeech(s);
      if (c) queue.current.push(c);
    }
    speakNext();
  };

  // Agent stream -> speech
  useEffect(
    () =>
      subscribe((e) => {
        if (!awaitingVoiceTurn.current || modeRef.current === "off") return;
        if (e.event === "token") {
          pending.current += e.data.text;
          enqueueFromTokens(false);
        } else if (e.event === "text_reset") {
          stopSpeaking();
          spoken.current = "";
        } else if (e.event === "done" || e.event === "stream_closed") {
          streamDone.current = true;
          enqueueFromTokens(true);
          if (!agentSpeaking()) speakNext();
        } else if (e.event === "interrupted") {
          stopSpeaking();
          awaitingVoiceTurn.current = false;
        }
      }),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [subscribe],
  );

  // ------------------------------------------------------------------ barge-in
  const isEcho = (candidate: string) => {
    const cw = words(candidate);
    if (!cw.length) return true;
    const ref = new Set(words([current.current?.text ?? "", ...queue.current.slice(0, 1), spoken.current.slice(-300)].join(" ")));
    const overlap = cw.filter((w) => ref.has(w)).length / cw.length;
    return overlap >= 0.6;
  };

  const bargeIn = () => {
    const heard = heardSoFar();
    stopSpeaking();
    awaitingVoiceTurn.current = false;
    setBargeIns((n) => n + 1);
    set("listening");
    cb.current.onBargeIn(heard);
  };

  // ------------------------------------------------------------------ STT
  const sendUtterance = () => {
    const text = finalBuf.current.trim();
    finalBuf.current = "";
    setInterim("");
    if (!text) return;
    setLastHeard(text);
    spoken.current = "";
    streamDone.current = false;
    awaitingVoiceTurn.current = true;
    set("thinking");
    cb.current.onUtterance(text);
  };

  const startRecognition = () => {
    const SR = (window as any).SpeechRecognition || (window as any).webkitSpeechRecognition;
    const rec: Rec = new SR();
    rec.continuous = true;
    rec.interimResults = true;
    rec.lang = "en-US";
    rec.onresult = (e: any) => {
      let fin = "";
      let inter = "";
      for (let i = e.resultIndex; i < e.results.length; i++) {
        const t = e.results[i][0].transcript;
        if (e.results[i].isFinal) fin += t;
        else inter += t;
      }
      const candidate = (fin + " " + inter).trim();
      const agentBusy = agentSpeaking() || modeRef.current === "speaking";
      if (agentBusy) {
        if (isEcho(candidate)) return; // our own TTS leaking into the mic
        if (words(candidate).length >= BARGE_MIN_WORDS) bargeIn();
        else return;
      } else if (modeRef.current === "thinking" && words(candidate).length >= BARGE_MIN_WORDS) {
        // user kept talking before the agent answered: cancel and treat as one new utterance
        cb.current.onBargeIn("");
        awaitingVoiceTurn.current = false;
        set("listening");
      }
      setInterim((finalBuf.current + " " + fin + " " + inter).trim());
      if (fin) {
        finalBuf.current = (finalBuf.current + " " + fin).trim();
        if (endpointTimer.current) clearTimeout(endpointTimer.current);
        endpointTimer.current = setTimeout(sendUtterance, ENDPOINT_MS);
      } else if (inter && endpointTimer.current) {
        clearTimeout(endpointTimer.current); // still talking
        endpointTimer.current = setTimeout(sendUtterance, ENDPOINT_MS + 700);
      }
    };
    rec.onerror = (e: any) => {
      if (e.error === "not-allowed" || e.error === "service-not-allowed") {
        setVoiceError("Microphone permission denied.");
        stop();
      }
    };
    rec.onend = () => {
      // Chrome ends recognition after silence; keep it alive while voice mode is on.
      if (modeRef.current !== "off") setTimeout(() => modeRef.current !== "off" && safeStart(rec), 150);
    };
    recRef.current = rec;
    safeStart(rec);
  };

  const safeStart = (rec: Rec) => {
    try {
      rec.start();
    } catch {
      /* already started */
    }
  };

  const start = useCallback(async () => {
    setVoiceError(null);
    set("starting");
    try {
      const stream = await navigator.mediaDevices.getUserMedia({
        audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true },
      });
      streamRef.current = stream;
      const ctx = new AudioContext();
      const src = ctx.createMediaStreamSource(stream);
      const an = ctx.createAnalyser();
      an.fftSize = 1024;
      an.smoothingTimeConstant = 0.7;
      src.connect(an);
      ctxRef.current = ctx;
      analyserRef.current = an;
      startRecognition();
      set("listening");
    } catch (e: any) {
      setVoiceError(e?.message ?? "Could not access the microphone.");
      set("off");
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const stop = useCallback(() => {
    set("off");
    stopSpeaking();
    awaitingVoiceTurn.current = false;
    if (endpointTimer.current) clearTimeout(endpointTimer.current);
    try {
      recRef.current?.abort();
    } catch {}
    recRef.current = null;
    streamRef.current?.getTracks().forEach((t) => t.stop());
    ctxRef.current?.close();
    analyserRef.current = null;
    setInterim("");
  }, [stopSpeaking]);

  useEffect(() => () => stop(), [stop]);

  return {
    mode,
    interim,
    lastHeard,
    supported,
    voiceError,
    bargeIns,
    analyser: analyserRef,
    start,
    stop,
    /** manual interrupt button */
    interruptNow: () => agentSpeaking() || modeRef.current === "thinking" ? bargeIn() : undefined,
  };
}
