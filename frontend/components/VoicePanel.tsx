"use client";

import { useEffect, useRef, type RefObject } from "react";
import type { VoiceMode } from "@/hooks/useVoice";

const MODE_LABEL: Record<VoiceMode, string> = {
  off: "Voice is off",
  starting: "Starting microphone…",
  listening: "Listening — just start talking",
  thinking: "Thinking…",
  speaking: "Speaking — talk any time to interrupt",
};

/** Mic waveform from the live AnalyserNode; synthetic bars while the agent speaks
 *  (speechSynthesis output can't be tapped by Web Audio). */
function Waveform({ analyser, mode }: { analyser: RefObject<AnalyserNode | null>; mode: VoiceMode }) {
  const canvas = useRef<HTMLCanvasElement>(null);
  const modeRef = useRef(mode);
  useEffect(() => {
    modeRef.current = mode;
  }, [mode]);

  useEffect(() => {
    let raf = 0;
    const data = new Uint8Array(1024);
    let t = 0;
    const draw = () => {
      raf = requestAnimationFrame(draw);
      const c = canvas.current;
      if (!c) return;
      const dpr = window.devicePixelRatio || 1;
      const w = c.clientWidth, h = c.clientHeight;
      if (c.width !== w * dpr) { c.width = w * dpr; c.height = h * dpr; }
      const g = c.getContext("2d")!;
      g.setTransform(dpr, 0, 0, dpr, 0, 0);
      g.clearRect(0, 0, w, h);
      const bars = 48, gap = 3, bw = (w - gap * (bars - 1)) / bars;
      const m = modeRef.current;
      const an = analyser.current;
      let levels: number[] = [];
      if (an && m !== "speaking") {
        an.getByteTimeDomainData(data);
        const step = Math.floor(an.fftSize / bars);
        for (let i = 0; i < bars; i++) {
          let peak = 0;
          for (let j = 0; j < step; j++) peak = Math.max(peak, Math.abs(data[i * step + j] - 128));
          levels.push(Math.min(1, (peak / 128) * 2.2));
        }
      } else if (m === "speaking") {
        t += 0.12;
        levels = Array.from({ length: bars }, (_, i) =>
          0.25 + 0.55 * Math.abs(Math.sin(t + i * 0.45) * Math.sin(t * 0.7 + i * 0.13)));
      } else {
        levels = Array(bars).fill(0.04);
      }
      const color = m === "speaking" ? "#14b8a6" : m === "thinking" ? "#a5b4fc" : "#6366f1";
      g.fillStyle = color;
      levels.forEach((lv, i) => {
        const bh = Math.max(3, lv * h * 0.9);
        const x = i * (bw + gap), y = (h - bh) / 2;
        g.beginPath();
        g.roundRect(x, y, bw, bh, bw / 2);
        g.fill();
      });
    };
    draw();
    return () => cancelAnimationFrame(raf);
  }, [analyser]);

  return <canvas ref={canvas} className="h-14 w-full" />;
}

export function VoicePanel(props: {
  mode: VoiceMode;
  interim: string;
  lastHeard: string;
  analyser: RefObject<AnalyserNode | null>;
  voiceError: string | null;
  supported: boolean;
  bargeIns: number;
  onStart: () => void;
  onStop: () => void;
  onInterrupt: () => void;
}) {
  const { mode } = props;
  const on = mode !== "off";
  return (
    <div className="rounded-2xl border border-slate-200 bg-white p-3 shadow-sm">
      <div className="flex items-center gap-3">
        <button
          onClick={on ? props.onStop : props.onStart}
          disabled={!props.supported}
          className={`flex h-12 w-12 shrink-0 items-center justify-center rounded-full text-xl text-white shadow transition ${
            on ? "bg-rose-500 hover:bg-rose-600" : "bg-indigo-600 hover:bg-indigo-700"
          } disabled:cursor-not-allowed disabled:bg-slate-300`}
          title={on ? "End voice session" : "Start voice session"}
        >
          {on ? "■" : "🎙"}
        </button>
        <div className="min-w-0 flex-1">
          <div className="flex items-center gap-2 text-xs">
            <span className={`h-2 w-2 rounded-full ${mode === "speaking" ? "bg-teal-500" : mode === "listening" ? "animate-pulse bg-indigo-500" : mode === "thinking" ? "bg-indigo-300" : "bg-slate-300"}`} />
            <span className="font-medium text-slate-700">{MODE_LABEL[mode]}</span>
            {props.bargeIns > 0 && <span className="text-slate-400">· {props.bargeIns} interruption{props.bargeIns > 1 ? "s" : ""} handled</span>}
            {(mode === "speaking" || mode === "thinking") && (
              <button onClick={props.onInterrupt} className="ml-auto rounded-md border border-slate-200 px-2 py-0.5 text-slate-600 hover:bg-slate-50">
                Interrupt
              </button>
            )}
          </div>
          <Waveform analyser={props.analyser} mode={mode} />
        </div>
      </div>
      <div className="mt-2 min-h-5 rounded-lg bg-slate-50 px-3 py-1.5 text-sm">
        {props.interim ? (
          <span className="text-slate-800">{props.interim}<span className="ml-0.5 animate-pulse text-indigo-500">▍</span></span>
        ) : props.lastHeard && on ? (
          <span className="text-slate-400">You said: “{props.lastHeard}”</span>
        ) : (
          <span className="text-slate-400">
            {props.supported
              ? on ? "Live transcript appears here." : "Start a voice session — memory is shared with the chat above."
              : "Voice needs Chrome, Edge or Safari (Web Speech API)."}
          </span>
        )}
      </div>
      {props.voiceError && <div className="mt-1 text-xs text-rose-600">{props.voiceError}</div>}
    </div>
  );
}
