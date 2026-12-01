"use client";

import type { ReactNode } from "react";
import type { Source } from "@/lib/types";

/** Minimal, safe markdown: **bold**, bullet / numbered lists, paragraphs, [n] citation chips. */
function inline(text: string, sources: Source[] | undefined, key: string): ReactNode[] {
  const parts = text.split(/(\*\*[^*]+\*\*|\[\d+\])/g);
  return parts.map((p, i) => {
    const k = `${key}-${i}`;
    if (/^\*\*[^*]+\*\*$/.test(p)) return <strong key={k}>{p.slice(2, -2)}</strong>;
    const m = p.match(/^\[(\d+)\]$/);
    if (m) {
      const src = sources?.[Number(m[1]) - 1];
      return (
        <span
          key={k}
          title={src ? `${src.title} › ${src.section}\n\n${src.text.slice(0, 280)}…` : "source"}
          className="mx-0.5 inline-flex h-4 min-w-4 cursor-help items-center justify-center rounded bg-indigo-100 px-1 align-text-top text-[10px] font-semibold text-indigo-700"
        >
          {m[1]}
        </span>
      );
    }
    return <span key={k}>{p}</span>;
  });
}

export function RichText({ text, sources }: { text: string; sources?: Source[] }) {
  const blocks = text.split(/\n{2,}/);
  return (
    <div className="space-y-2 leading-relaxed">
      {blocks.map((b, bi) => {
        const lines = b.split("\n");
        if (lines.every((l) => /^\s*([-*•]|\d+\.)\s+/.test(l) || !l.trim())) {
          const ordered = /^\s*\d+\./.test(lines[0]);
          const L = ordered ? "ol" : "ul";
          return (
            <L key={bi} className={`${ordered ? "list-decimal" : "list-disc"} space-y-1 pl-5`}>
              {lines.filter((l) => l.trim()).map((l, li) => (
                <li key={li}>{inline(l.replace(/^\s*([-*•]|\d+\.)\s+/, ""), sources, `${bi}-${li}`)}</li>
              ))}
            </L>
          );
        }
        return (
          <p key={bi} className="whitespace-pre-wrap">
            {inline(b, sources, `${bi}`)}
          </p>
        );
      })}
    </div>
  );
}
