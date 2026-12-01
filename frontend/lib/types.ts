export type Channel = "chat" | "voice";

export type StepStatus = "running" | "done" | "error" | "retry" | "skipped";

export interface Step {
  id: string;
  kind: "guard" | "llm" | "tool" | "retry" | "fallback" | "verify" | "escalation" | "memory";
  name: string;
  label: string;
  status: StepStatus;
  detail: string;
  started_ms: number;
  latency_ms: number | null;
  meta: Record<string, unknown>;
}

export interface Source {
  chunk_id: string;
  doc_id: string;
  title: string;
  section: string;
  text: string;
  tiers: string[];
  score: number;
}

export interface Verification {
  verdict: "grounded" | "partially_grounded" | "ungrounded" | "no_claims" | "not_applicable" | "unavailable" | "unknown";
  unsupported_claims: string[];
  notes: string;
}

export interface Ticket {
  ticket_id: string;
  reason: string;
  priority: string;
  summary: string;
  expected_response: string;
  status: string;
}

export interface Usage {
  input_tokens: number;
  output_tokens: number;
  cache_read_input_tokens: number;
  cache_creation_input_tokens: number;
}

export interface LLMCall {
  purpose: "agent" | "verifier" | "summarize";
  model: string;
  requested_model: string;
  attempt: number;
  status: "ok" | "error";
  latency_ms: number;
  ttft_ms: number | null;
  usage: Usage;
  cost_usd: number;
  stop_reason: string | null;
  error: string | null;
  request?: unknown;
  response?: unknown;
}

export interface Retrieval {
  query: string;
  tier: string;
  confidence: number;
  label: "high" | "medium" | "low";
  timings_ms: Record<string, number>;
  hits: Source[];
}

export interface Trace {
  turn_id: string;
  channel: Channel;
  user_text: string;
  started_at: number;
  total_ms: number;
  ttft_ms: number | null;
  model: string | null;
  steps: Step[];
  llm_calls: LLMCall[];
  retrievals: Retrieval[];
  verification: Verification | null;
  flags: string[];
  escalations: Ticket[];
  degraded: boolean;
  interrupted: boolean;
  error: string | null;
  totals: Usage & { cost_usd: number; llm_calls: number; tool_calls: number };
}

export interface Account {
  verified_customer_id: string | null;
  customer_name: string | null;
  tier: string | null;
  failed_verifications: number;
  subscription_checked: boolean;
  contract_checked: boolean;
  kb_tiers_consulted: string[];
  locked: boolean;
}

export interface Chaos {
  tool_failure_rate: number;
  fail_tool: string | null;
  slow_tools_ms: number;
  llm_rate_limit: boolean;
  llm_timeout: boolean;
}

export interface Message {
  id: string;
  role: "user" | "assistant";
  text: string;
  channel: Channel;
  turnId?: string;
  streaming?: boolean;
  steps?: Step[];
  sources?: Source[];
  retrievalLabel?: string;
  verification?: Verification | null;
  escalations?: Ticket[];
  escalationOffer?: boolean;
  interrupted?: boolean;
  heard?: string; // voice barge-in: what the customer actually heard before cutting in
  degraded?: boolean;
  error?: string;
}

export interface Persona {
  name: string;
  email: string;
  pin: string;
  tier: string;
  try: string;
}

export interface Health {
  provider: string;
  agent_model: string;
  fallback_model: string;
  verifier_model: string;
  kb_chunks: number;
  vector_db: string;
}
