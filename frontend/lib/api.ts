import type { Channel, Chaos } from "./types";

export const API_BASE = process.env.NEXT_PUBLIC_API_BASE ?? "";

export type AgentEvent = { event: string; data: any };

/**
 * POST a chat turn and parse the Server-Sent Events response.
 * EventSource only supports GET, so this reads the fetch body stream directly.
 * Aborting `signal` closes the connection, which the server treats as an interruption.
 */
export async function streamChat(
  body: { session_id: string | null; message: string; channel: Channel },
  onEvent: (e: AgentEvent) => void,
  signal: AbortSignal,
): Promise<void> {
  const res = await fetch(`${API_BASE}/api/chat`, {
    method: "POST",
    headers: { "Content-Type": "application/json", Accept: "text/event-stream" },
    body: JSON.stringify(body),
    signal,
  });
  if (!res.ok || !res.body) throw new Error(`chat failed: HTTP ${res.status}`);
  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buf = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buf += decoder.decode(value, { stream: true });
    let idx: number;
    while ((idx = buf.indexOf("\n\n")) !== -1) {
      const raw = buf.slice(0, idx);
      buf = buf.slice(idx + 2);
      let event = "message";
      const data: string[] = [];
      for (const line of raw.split("\n")) {
        if (line.startsWith("event: ")) event = line.slice(7);
        else if (line.startsWith("data: ")) data.push(line.slice(6));
      }
      if (data.length) onEvent({ event, data: JSON.parse(data.join("\n")) });
    }
  }
}

async function j<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`${API_BASE}${path}`, {
    ...init,
    headers: { "Content-Type": "application/json", ...(init?.headers ?? {}) },
  });
  if (!res.ok) throw new Error(`${path}: HTTP ${res.status}`);
  return res.json();
}

export const api = {
  newSession: () => j<any>("/api/sessions", { method: "POST" }),
  getSession: (id: string) => j<any>(`/api/sessions/${id}`),
  interrupt: (id: string, spoken_text: string | null) =>
    j<{ interrupted: boolean; mode?: string }>(`/api/sessions/${id}/interrupt`, {
      method: "POST",
      body: JSON.stringify({ spoken_text }),
    }),
  setChaos: (id: string, chaos: Partial<Chaos>) =>
    j<Chaos>(`/api/sessions/${id}/chaos`, { method: "PUT", body: JSON.stringify(chaos) }),
  health: () => j<any>("/api/health"),
  personas: () => j<any[]>("/api/personas"),
};
