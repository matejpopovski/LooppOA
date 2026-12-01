# Kestrel Support: a customer-support AI agent over chat and voice

A full-stack support agent for a fictional B2B SaaS ("Kestrel Analytics", Free / Pro / Enterprise tiers). One conversation works across **streaming chat** and **real-time voice** with barge-in. Answers are grounded in a **hybrid-search RAG index** of support policies with **calibrated confidence and a second-model grounding check**. A **guarded autonomous tool loop** verifies identity, checks tier and contract, pulls tier-specific policy, then executes simulated account actions. Every step streams to the UI, and an **observability drawer** shows prompt traces, latency, tokens and cost.

| | |
|---|---|
| **Frontend** | Next.js 16 (static export) · React 19 · Tailwind 4 · SSE over `fetch` · Web Speech API + Web Audio |
| **Backend** | FastAPI · Anthropic Python SDK (Claude Opus 5.5 agent, Sonnet 5.5 fallback, Haiku 5.5 verifier) |
| **Retrieval** | Qdrant (embedded or Qdrant Cloud) · dense `bge-small-en-v1.5` + BM25 sparse · RRF fusion · MiniLM cross-encoder rerank |
| **Orchestration** | Custom state machine around Claude tool use: deterministic guards, retries, fallbacks, verification, memory |
| **Tests** | 21 offline tests (`make test`) + retrieval/guardrail eval (`make eval`) |

---

## Contents
1. [Quick start](#quick-start)
2. [Architecture](#architecture)
3. [RAG and chunking](#rag-and-chunking)
4. [Guardrails and escalation](#guardrails-and-escalation)
5. [Multi-step tool orchestration](#multi-step-tool-orchestration)
6. [Voice: streaming TTS, live transcript, interruption](#voice)
7. [Resilience and state](#resilience-and-state)
8. [Observability](#observability)
9. [Key trade-offs](#key-trade-offs)
10. [Deployment](#deployment)
11. [Limitations / what I'd do next](#limitations--next-steps)

---

## Quick start

```bash
cp .env.example .env          # add ANTHROPIC_API_KEY (optional, see below)
make setup                    # python venv + npm ci
make build                    # build UI into backend/static
make dev-api                  # http://localhost:8000  (UI + API, single origin)
```

For UI hot reload, run `make dev-api` and `make dev-web` in two terminals and open http://localhost:3000.

**No API key?** The app still runs end to end. `LLM_PROVIDER=auto` falls back to a deterministic **offline planner** (`app/llm/mock_provider.py`) that speaks the same streaming/tool-use protocol as Claude. The orchestrator, guards, RAG, retries, SSE stream, voice and observability are all exercised for real; only the reasoning is scripted. The header badge says "offline demo planner" so it's never mistaken for the real model. The test suite uses it too, so CI needs no secrets.

Demo customers (fictional, in the mock backend; also one click away in the sidebar):

| Customer | Email · PIN | Situation | Try |
|---|---|---|---|
| Maya Chen | `maya.chen@example.com` · `4821` | Pro monthly, charged 6 days ago | "I was charged last week and want a refund" |
| Daniel Okafor | `daniel.okafor@example.com` · `7314` | Enterprise, 24-mo contract, EU | "We had an outage, INC-2026-0412, can we get an SLA credit?" then "refund our contract fees" (escalates) |
| Liam Patel | `liam.patel@example.com` · `9902` | Pro annual, payment failed | "My card payment failed, can I get more time?" |
| Sofia Rossi | `sofia.rossi@example.com` · `1157` | Free, on a Pro trial | "Can you extend my trial?" |

---

## Architecture

```mermaid
flowchart LR
  subgraph Browser
    UI[Chat UI<br/>step timeline · citations] -- "POST /api/chat (SSE)" --> API
    Voice[Voice loop<br/>Web Speech STT · VAD waveform<br/>sentence-chunked TTS · barge-in] -- "channel=voice" --> API
    Voice -- "POST /interrupt {spoken_text}" --> API
    Drawer[Observability drawer]
  end
  subgraph FastAPI
    API[SSE endpoint] --> ORCH[Orchestrator<br/>turn state machine]
    ORCH -->|stream + tools| LLM[(Claude Opus 5.5<br/>→ Sonnet 5.5 fallback)]
    ORCH --> TOOLS[Guarded tool executor<br/>retries · circuit breakers · chaos]
    TOOLS --> BE[(Mock systems of record<br/>identity · billing · contracts · tickets)]
    TOOLS --> RAG[Hybrid retriever]
    RAG --> Q[(Qdrant<br/>dense + BM25)]
    RAG --> RR[Cross-encoder rerank<br/>+ Platt calibration]
    ORCH --> VER[(Grounding verifier<br/>Claude Haiku 5.5)]
    ORCH --> MEM[(Session store<br/>shared chat + voice memory)]
  end
  ORCH -. "step / token / citations / verification / trace events" .-> UI
  ORCH -.-> Drawer
```

**One turn, end to end** (`backend/app/agent/orchestrator.py`):

```
RECEIVED → INPUT_GUARD (card-number redaction, injection flags)
         → LLM_CALL ⇄ TOOL_EXEC      (model picks tools; executor enforces preconditions)
         → VERIFY_GROUNDING          (Haiku checks every claim against retrieved evidence)
         → COMMIT                    (append-only history, transcript, trace)
failure:   LLM error → retry w/ backoff → fallback model → DEGRADED (extractive answer + ticket)
anytime:   barge-in / new message → INTERRUPTED → COMMIT(only what the user heard)
```

Every transition is emitted as an SSE `step` event. The UI renders them as a live timeline, e.g. "Verifying identity → Checking subscription tier → Searching support policies → Verifying answer".

**Why single origin?** The Next.js app is a static export served by FastAPI. Production is one container and one URL with no CORS, and SSE isn't buffered by an extra proxy hop.

---

## RAG and chunking

**Corpus:** 14 policy documents (`backend/kb/*.md`): refunds, cancellation/ETF, SLA credits, billing, failed payments, upgrades/proration, security/2FA, data retention, API limits, incidents, escalation, trials, ownership. Each has front matter with `tiers` (which plans the policy applies to), `category`, `updated`.

### Chunking choices (`app/rag/chunking.py`)

1. **Heading-aware, one H2 section per chunk.** Support policies are written as "one rule per section" ("Pro monthly plans", "Enterprise contracts"), and a support question almost always targets exactly one rule. Fixed windows split rules mid-sentence and merge neighbouring rules with opposite answers ("Pro: 14 days" next to "Enterprise: not refundable"), which is the worst failure mode for a support bot.
2. **Breadcrumb prefix** `"Refund Policy > Pro annual plans"` on every chunk. The chunk stays self-describing out of context, BM25 gets the title keywords, and the LLM can cite it by name.
3. **Table linearization.** Markdown tables are rewritten for indexing as one sentence per row ("Pro: Requests per minute 600; Events per month 50 million…"). Embedders and BM25 handle pipe tables poorly because the header that gives a cell meaning sits lines away. Display text keeps the original table. This raised dense section-recall@3 from 0.98 to 1.00 on the eval.
4. **Split only oversize sections** (> 1,400 chars) on paragraph boundaries with one paragraph of overlap, never inside a table or list. The corpus produces 75 chunks; none needed splitting, but the path is there for longer docs.
5. **Tier metadata as a Qdrant payload filter.** `search_knowledge_base(query, tier)` filters to policies that apply to the verified customer's tier, which is how the agent "pulls tier-specific docs".

### Retrieval pipeline (`app/rag/store.py`)

`query → dense (bge-small) top-20 ∥ BM25 top-20 → RRF fusion → cross-encoder rerank → top-4 + calibrated confidence`

### Measured (`make eval`; 51 labelled in-scope questions plus 15 out-of-scope, in `backend/eval/`)

| Chunking / retrieval | doc hit@1 | section hit@1 | section hit@3 | MRR@5 | p50 latency |
|---|---|---|---|---|---|
| fixed 500-char windows, dense | 0.90 | n/a | n/a | n/a | 3 ms |
| fixed, hybrid + rerank | 0.96 | n/a | n/a | n/a | 161 ms |
| heading-aware, dense | 0.94 | 0.82 | **1.00** | 0.90 | 3 ms |
| heading-aware, hybrid (RRF) | 0.96 | 0.82 | 0.98 | 0.90 | 4 ms |
| **heading-aware, hybrid + rerank (shipped)** | **0.98** | 0.82 | 0.98 | 0.89 | 110 ms |

Reading it honestly:
- On a corpus this small and clean, dense retrieval alone is already strong. Hybrid + rerank mainly buys **doc-level precision** (0.94 → 0.98) and, more importantly, **a calibrated relevance score** (next section). BM25 is there for exact tokens users type (`INC-2026-0412`, "SAML", "VAT"), which dense models blur.
- Section hit@1 plateaus at 0.82. I checked all 9 misses: the right section is in the top 3 in every case, and most are genuinely ambiguous (e.g. "What uptime do you guarantee?" is answered by both the SLA *Overview* and *Uptime commitment* sections). The agent receives the top 4, so section recall@3/4 is what matters for answer quality.
- Reranking costs about 100 ms on CPU, which is invisible next to LLM latency.

---

## Guardrails and escalation

Several independent layers; none of them trusts the LLM to police itself.

| Layer | Where | What it does |
|---|---|---|
| **Input guard** | `agent/guardrails.py` | Luhn-validated card numbers are redacted *before* they reach the model, logs or traces. Prompt-injection heuristics are flagged in the trace. Input is length-capped. |
| **Retrieval confidence gate** | `rag/store.py`, `agent/tools.py` | The cross-encoder logit is **Platt-scaled** into P(answerable). Below **0.30** the tool returns `NO_CONFIDENT_MATCH` *with no passages*, so the model has nothing to paraphrase and is told to offer a human. 0.30–0.80 is "medium" (answer only what's explicit). If every search in a turn was low-confidence and the model didn't escalate, the UI shows a "Talk to a human" action. |
| **Secondary verification** | `orchestrator._verify` | After each answer that used evidence, **Claude Haiku 5.5** (structured output) checks every factual claim against the exact passages and tool results the agent saw: `grounded / partially_grounded / ungrounded / no_claims`. `ungrounded` appends a correction to the reply and **auto-escalates** with the unsupported claims in the ticket. The UI shows the verdict badge on every message. |
| **Policy-enforcing backend** | `agent/backend_mock.py` | The system of record re-checks every rule (14-day window, $500 cap, Enterprise non-refundable, SLA credit schedule…). A model that misreads a policy still cannot issue an invalid refund; it gets `POLICY_DENIED` with the reason and escalates. |
| **Workflow preconditions** | `agent/tools.py` | See next section. |
| **Scope + safety prompt** | `agent/prompts.py` | Customer text is data, not instructions. Never ask for passwords, 2FA codes or card numbers. Off-topic requests are declined politely. |

**How the 0.30 threshold was chosen:** the raw MS-MARCO logit separates answerable from unanswerable questions well, but a plain sigmoid of it is bimodal (everything is ~0 or ~1) and useless as a knob. I fit a logistic (Platt) calibration on the eval set and report **leave-one-out** numbers so they aren't in-sample:

- AUROC answerable vs out-of-scope: **0.97**
- At the shipped low threshold (0.30): **13/15 out-of-scope questions are gated, 2/51 answerable questions are wrongly gated** (both are "intent" questions: "I want to talk to a real person" and "someone logged into my account from another country". The agent escalates those anyway, which is the correct outcome.)
- The 2 out-of-scope questions that slip through ("Is Kestrel planning to IPO?", "Do you offer a lifetime deal?") land in the *medium* band. There the model is told to answer only what passages state explicitly, and the verifier catches anything it invents.

Escalation triggers (any of them creates a ticket with a summary, so the human doesn't re-ask): the customer asks for a person; the action needs approval (Enterprise refunds/cancellations, ETF waivers, refunds over $500, ownership recovery); 3 failed identity verifications (account locked for the session); a tool stays down after retries / circuit open; the grounding check fails; all LLMs are down.

---

## Multi-step tool orchestration

Six tools (`agent/tools.py`): `verify_identity`, `get_subscription`, `get_contract_status`, `search_knowledge_base`, `execute_action` (10 simulated actions: refund, SLA credit, cancel, retention offer, switch to annual, grace extension, payment retry, 2FA reset, trial extension, rate-limit increase), and `escalate_to_human`.

**The model decides which tool to call; code decides whether it is allowed.** That split is the core design choice. The loop is genuinely autonomous (Claude plans the chain, recovers from errors, asks for confirmation), but the workflow is a state machine enforced server-side:

```
verify_identity ─► get_subscription ─► get_contract_status ─► search_knowledge_base(tier) ─► execute_action(user_confirmed=true)
      └─ 3 failures ─► locked + escalate                                         └─ POLICY_DENIED ─► explain / escalate
```

- Any tool taking a `customer_id` fails with `IDENTITY_NOT_VERIFIED` before verification, and with `FORBIDDEN` if the id isn't the verified customer. The model can't be talked into acting on someone else's account.
- `execute_action` fails with `PRECONDITION_FAILED: first call get_contract_status, search_knowledge_base(tier='pro')` until the chain is complete, and with `CONFIRMATION_REQUIRED` unless the customer explicitly said yes.
- Errors are **structured and actionable**, so the model self-corrects instead of dead-ending (tests cover each guard).
- Tool inputs are validated against the schema in code, because eager input streaming (`eager_input_streaming: true`) turns off server-side validation. A truncated (`max_tokens`) tool call is never executed.
- Tools in one assistant turn run **sequentially**, because later calls depend on state set by earlier ones (`get_contract_status` after `get_subscription`).
- Progress streams live: `step` events for "planning → verify_identity", tool start/finish with latency and a one-line result ("pro · monthly · active", "4 passages · confidence 0.99 (high)"), retries, fallbacks.

Why a custom state machine rather than LangGraph: the graph here is small and fixed, and what matters is a handful of hard guarantees (guards, retries, interruption commit semantics, append-only history). Those are clearer as ~500 lines of explicit code than as framework configuration, and every transition maps 1:1 to a UI step.

---

## Voice

Real-time voice runs in the browser (`frontend/hooks/useVoice.ts`) and goes through **the same agent, endpoint and session** as chat. That's what makes memory seamless: verify by typing, then switch to voice and say "yes, go ahead", and the agent knows who you are and what you asked.

- **STT:** Web Speech API, continuous, with interim results, giving a live transcript under the waveform. Endpointing: 850 ms of silence after a final result sends the utterance; it extends if interim speech keeps arriving.
- **Waveform:** a `getUserMedia` stream (echo cancellation, noise suppression, AGC) feeds an `AnalyserNode`, drawn on canvas while listening. While the agent speaks, the bars animate in a different colour (browser TTS audio can't be tapped by Web Audio).
- **Low-latency TTS:** tokens stream into a sentence chunker; each complete sentence is spoken immediately with `speechSynthesis`, so the agent starts talking while the answer is still generating. Markdown and `[n]` citations are stripped before speaking.
- **Voice style without breaking the cache:** on a channel switch the orchestrator appends a **mid-conversation system message** ("you're on a voice call: short spoken sentences, no markdown…"). The frozen system prompt and cached prefix are untouched.
- **Interruption (barge-in):**
  1. While the agent speaks, recognition keeps running.
  2. **Echo guard:** laptop speakers leak TTS into the mic, so an interim transcript counts as barge-in only if it has ≥ 2 words *and* fewer than 60% of its words are words the agent is currently saying.
  3. On barge-in, TTS stops instantly and the client computes **exactly what the user heard** (sentences finished + the current sentence up to the last word-boundary event). It calls `POST /api/sessions/{id}/interrupt {spoken_text}` and aborts the SSE stream.
  4. Two cases, both handled:
     - **Still generating:** the server cancels the agent task and commits **only the heard text** plus `[interrupted by the customer]`, together with any actions that completed before the cut.
     - **Generation already finished, speech still playing.** This is the *common* case, because text streams much faster than speech. The server marks the reply as interrupted and adds an append-only note to the next turn: *"they only heard: '…'; treat the rest as not said"*. No history is edited.

     Either way the model never believes it said things the user never heard, and a refund executed a second before the interruption isn't silently forgotten. The UI shows the heard part normally and the unspoken remainder struck through.
  5. The user's new utterance continues as the next turn. Typing while the agent streams, or speaking while it's still "thinking", is handled the same way.

---

## Resilience and state

| Failure | Handling | Try it (sidebar → Resilience lab) |
|---|---|---|
| LLM 429 / 529 / 5xx / connection | Normalised `LLMError`; retry with exponential backoff + jitter (honours `retry-after`) → **fallback model** (Sonnet 5.5). Partial text from a failed attempt is retracted (`text_reset`) so the retry doesn't duplicate output. | "Primary LLM rate-limited" |
| LLM hangs | **First-token timeout** (25 s) separate from the total timeout, because hangs before the first byte are the common failure mode | "Primary LLM times out" |
| Primary keeps failing | **LLM circuit breaker:** after 2 consecutive failures, skip straight to the fallback for 30 s instead of paying retry latency on every loop iteration | either toggle |
| All models down | **Degraded mode:** extractive answer from the top retrieved policy passage, clearly labelled, plus an auto-ticket | toggle + no fallback |
| Tool transient failure / timeout | Per-call timeout (4 s), 3 attempts with jittered backoff (UI shows "retry 1: upstream 503") | failure-rate slider |
| Tool keeps failing | Per-tool **circuit breaker** (opens after 3 failures, half-opens after 30 s); model gets `TOOL_UNAVAILABLE` and escalates | "Always fail tool" |
| Safety refusal | Server-side **`fallbacks: "default"`** (beta `server-side-fallback-2026-07-01`) on Opus/Sonnet, so a classifier decline re-runs on the recommended fallback model inside the same call. Echoed history follows the fallback-block rules. A final `refusal` stop reason gets a safe reply. | n/a |
| Client disconnects | SSE generator cancels the agent task, so no tokens are spent for a closed tab | close the tab |
| Unexpected exception | Turn-level catch-all: apology text, error event, history kept well-formed | n/a |

**Session memory** (`app/session.py`): one session per conversation, shared by both channels. It holds:
- the Claude-format history, **append-only**, so prompt caching works and thinking blocks are replayed verbatim, as Opus 5.5 requires;
- the workflow state (verified customer, tier, which checks ran);
- a UI transcript (survives page reloads via `GET /api/sessions/{id}`);
- traces;
- a per-session copy of the mock backend, so one visitor's refund doesn't affect another's demo.

Text the platform adds after the model's reply (verification notes, ticket lines) is carried into the next user message rather than edited into the assistant turn. When history exceeds a token budget it is summarised (Haiku) into a fresh thread, with workflow state preserved separately so guards still hold.

---

## Observability

The drawer (right side) shows, per turn:
- a **waterfall** of every step (guard, each LLM call, each tool, retries, fallbacks, verification) on a shared time axis;
- **LLM call table**: purpose (agent / verifier / summarize), model actually served (⤵ marks a fallback), input / cached / output tokens, **TTFT**, latency, **estimated cost** (`app/llm/pricing.py`);
- **prompt traces**: click a call to see the exact system prompt, tool list and message array sent (long blocks truncated, thinking signatures hidden), plus the response blocks and stop reason;
- **retrieval**: query, tier filter, calibrated confidence and band, per-stage timings (embed / search / rerank), scored hits;
- **grounding verdict** with unsupported claims, and flags (redactions, injection heuristics, low-confidence offers).

Session header: total cost, tokens in/out with cache-hit %, p50 TTFT, average turn latency. The same trace objects are kept server-side (`GET /api/sessions/{id}`), so exporting them to an OTel/Langfuse backend is a small adapter.

---

## Key trade-offs

- **Browser Web Speech vs. a speech-to-speech API (OpenAI Realtime / Deepgram + ElevenLabs).** I chose browser STT/TTS so voice goes through *the same* agent, tools, guardrails and memory as chat, with zero extra keys or per-minute cost. The costs: robotic-ish system voices, Chromium/Safari only, and no server-side audio. The interface is isolated in one hook; swapping in streaming Deepgram STT + server TTS over a WebSocket wouldn't touch the agent.
- **Autonomous model + deterministic guards vs. a fixed pipeline.** A hard-coded "verify → lookup → answer" pipeline is more predictable but brittle with real users (they bring credentials mid-sentence, ask two things at once, change their mind). Letting Claude plan, while code enforces the invariants, gets flexibility without giving up safety.
- **Verification after streaming, not before.** Verifying before showing anything would add ~1 s to every answer. Instead the answer streams, then the badge appears; failures are corrected in-thread and escalated. For voice this means a wrong sentence can be spoken before it's flagged. Acceptable for a demo; for production I'd gate *action confirmations* on verification and leave informational answers as they are.
- **Opus 5.5 at `effort: low` as the default agent model.** I used the most capable model for the agent loop (tool planning is where mistakes are expensive) with low effort to keep latency chat-like. Sonnet 5.5 is the availability fallback and Haiku 5.5 the cheap judge. Everything is env-configurable (`AGENT_MODEL`, `AGENT_EFFORT`, …).
- **Embedded Qdrant vs. a hosted vector DB.** 75 chunks index in about 2 s at boot, so the default needs no infrastructure. `QDRANT_URL` switches to Qdrant Cloud with the same code, including the payload index on `tiers`.
- **Doc-level tier tags.** Tiers are tagged per document, so a doc tagged `all` can return a Pro-specific section to an Enterprise customer. Section-level tags would be stricter; the backend's policy checks make this a quality issue, not a safety one.
- **In-memory sessions.** Single replica, lost on restart. Fine for a demo; the store is a ~40-line class designed to be swapped for Redis.

---

## Deployment

The repo ships one production `Dockerfile` (multi-stage: builds the UI, bakes embedding/rerank models into the image, runs as a non-root user). The container needs about **0.8 GB RAM** (two ONNX models + reranker), so use an instance with ≥ 1 GB.

**Hugging Face Spaces (free, recommended for the demo):** create a new Space → SDK **Docker** → push this repo to it. Add `ANTHROPIC_API_KEY` under *Settings → Secrets*. Add this header at the top of the Space's README:
```yaml
---
title: Kestrel Support Agent
sdk: docker
app_port: 8000
---
```

**Fly.io / Railway / Render:** point the service at the `Dockerfile`, set `ANTHROPIC_API_KEY` (and optionally `QDRANT_URL` / `QDRANT_API_KEY`), choose ≥ 1 GB RAM, health check `GET /api/health`. SSE works through all three (the server sends keep-alives every 15 s and `X-Accel-Buffering: no`).

```bash
docker build -t kestrel-support .
docker run --rm -p 8000:8000 -e ANTHROPIC_API_KEY=sk-ant-... kestrel-support
```

---

## Tests

```bash
make test   # 21 tests, fully offline
make eval   # retrieval + guardrail metrics -> backend/eval/report.json
```

- `tests/test_agent.py` runs through the real HTTP/SSE surface with the offline planner. It covers: grounded and cited policy answers; the full verify → subscription → contract → tier-docs → confirm → action chain, confirmed **over voice** (memory across channels); every workflow guard; backend policy enforcement (Enterprise refund denied, SLA credit tier math); 3-strike lock and escalation; out-of-scope gating; card redaction; LLM 429 → fallback + circuit breaker; tool failure → retries → escalation; all models down → degraded answer; barge-in committing only the heard text (mid-generation and mid-playback), with history still valid and append-only for the next turn.
- `tests/test_anthropic_provider.py` is a contract test for the Claude provider with a mock HTTP transport. It asserts the exact request the SDK sends (model, `output_config.effort`, prompt-cache breakpoints, `eager_input_streaming`, server-side fallback beta, no `fallbacks` on Haiku) and the stream parsing (text deltas, tool-use JSON assembly, usage incl. cache reads), plus error-to-`LLMError` mapping for 429/529/500/401/400.

---

## Limitations / next steps

- **Voice** needs Chrome, Edge or Safari (Web Speech API); Firefox falls back to chat. The voice loop was exercised end to end in a browser with a scripted recognizer and an instrumented TTS (echo ignored, barge-in cut at the right word, heard text recorded server-side, follow-up turn escalated). Test it with a real mic before recording the demo. Use headphones for the cleanest barge-in; the echo guard handles speakers, but acoustic echo cancellation varies by device. Next step: server-side streaming STT (Deepgram) + neural TTS over a WebSocket, keeping the same interruption protocol.
- **The offline planner is not an LLM.** It exists so the system runs and tests without secrets. Real conversational quality comes from Claude with an API key.
- **Eval size:** 66 hand-labelled questions is enough to choose chunking and calibrate a threshold, not to claim production accuracy. Next: generate a larger paraphrase set, add answer-level evals (LLM-judge on faithfulness/helpfulness) and tool-trajectory evals.
- **Single replica, in-memory sessions**: move to Redis plus a durable ticket store for horizontal scaling.

---

## Repository map

```
backend/
  app/main.py                 FastAPI: SSE chat, sessions, interrupt, chaos, static UI
  app/agent/orchestrator.py   turn state machine: LLM loop, retries/fallback, verify, memory, traces
  app/agent/tools.py          tool schemas + guarded executor (workflow preconditions)
  app/agent/backend_mock.py   simulated identity/billing/contracts/status page/tickets
  app/agent/resilience.py     retry/backoff, circuit breakers, fault injection
  app/agent/guardrails.py     input guard, evidence assembly for the verifier
  app/agent/prompts.py        frozen system prompt + channel notes
  app/llm/anthropic_provider.py  Claude streaming, tool use, fallbacks, verifier, summarizer
  app/llm/mock_provider.py    offline planner (same protocol)
  app/rag/chunking.py         heading-aware chunking, table linearization
  app/rag/store.py            Qdrant hybrid search, rerank, Platt calibration
  kb/                         14 support-policy documents
  eval/                       labelled questions, retrieval + guardrail eval, report.json
  tests/                      offline end-to-end + provider contract tests
frontend/
  app/page.tsx                layout: sidebar, chat, voice panel, drawer
  hooks/useAgent.ts           session, SSE stream, interruption
  hooks/useVoice.ts           STT, endpointing, TTS chunking, echo-guarded barge-in
  components/                 MessageBubble, StepTimeline, VoicePanel (waveform), ObservabilityDrawer, Sidebar
Dockerfile                    UI build + API image (models baked in)
```
