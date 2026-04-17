# DataTalk

A natural-language interface that lets non-technical business users ask questions about the Northwind B2B sales database in plain English. An AI agent investigates using multi-step tool calls, responds with narrative insights and auto-generated charts, learns from user corrections, verifies its own numeric claims, and tells the user when it's not sure.

Built as a take-home for Altri's *DataTalk* prompt. I chose two depth tracks: **Agent Architecture** and **Reliability & Trust**. Demo video is linked at the bottom.

## Setup

Uses [Northwind PostgreSQL](https://github.com/pthom/northwind_psql) — a B2B sales dataset with 14 tables, 830 orders, 91 customers, 77 products.

### Prerequisites
- Python 3.11+
- Node.js 18+
- Docker
- Any one LLM API key (system auto-detects):
  - OpenAI — [platform.openai.com](https://platform.openai.com)
  - Anthropic — [console.anthropic.com](https://console.anthropic.com)
  - Gemini (free) — [aistudio.google.com](https://aistudio.google.com/apikey)
  - Groq (free) — [console.groq.com](https://console.groq.com)

### Run

```bash
# start database
docker compose up -d

# configure
cp .env.example .env
# add any LLM API key — the system auto-detects the provider

# backend
cd backend
pip install -r requirements.txt
uvicorn app.main:app --reload --port 3001

# frontend (new terminal)
cd frontend
npm install
npm run dev
```

Open http://localhost:3000

### Try it out

Start simple, then go deeper:

- "What are our top 5 products by revenue?"
- "Break that down by category" *(multi-turn — resolves "that" from context)*
- "Are there any customers we should be worried about?" *(open-ended investigation)*
- "How are we doing?" *(ambiguous — picks a useful default and states the assumption)*
- "Show me monthly revenue trends" *(time series + auto chart)*
- "What products are underperforming?" *(investigation + anomaly detection)*

Try correcting the agent:

- "No, the middle one should be Nancy" *(validates against employees table, stores it)*
- "There are 1000 customers" *(rejects it — database has 91)*

## What I Built and Why

Most NL-to-SQL tools convert a question to one query and dump a table. That breaks on ambiguous questions, invents numbers when asked about positions ("what's the 3rd highest?"), silently flips answers when the user pushes back, and has no way to learn when it was wrong.

I went deep on two fronts instead of going broad.

### Agent Architecture

The system doesn't just translate and execute — it investigates. The LLM has access to 4 tools (SQL execution, schema inspection, anomaly detection, visualization) and can call them in any order, multiple times, in a loop. It decomposes complex questions into steps, recovers from query errors, and chains results together.

Multi-tool turns execute with dependency-aware ordering: producers like `query_database` run first, consumers like `suggest_visualization` run after (in parallel when independent), all sharing a per-run `ToolContext`. If 2 consecutive tool calls fail, the loop exits early instead of burning tokens on dead ends.

To keep token costs down, `query_database` fetches up to 30 rows but only sends the first 10 to the LLM (plus a `row_count` and `rows_omitted` count). The full 30-row payload stays in the `ToolContext` so chart and anomaly tools still see everything. On a multi-step investigation that runs 3–5 queries, this saves 2–4K tokens per turn without hurting the response or the chart.

I built this with native OpenAI function calling instead of LangChain or LangGraph. The agent loop is about 100 lines of Python — no framework abstractions hiding the logic. For a 4-tool agent, the framework overhead isn't justified, and I can walk through the loop line by line when asked.

### Reliability & Trust

A non-technical user needs to know when to trust an answer. The brief lists four mechanisms for this track (query validation, confidence scoring, graceful failure, hallucination detection), and I implemented all four plus a few more:

1. **Positional SQL enforcement** — "What's the 3rd highest?" returns a single-row result via `ORDER BY ... LIMIT 1 OFFSET 2`, not `LIMIT 5` read positionally in prose. This was the root cause of flip-flopping answers under pushback early in development.

2. **Pushback resistance** — When a user says "are you sure?", the agent re-runs SQL or restates the original answer with data. It doesn't silently flip just because the user suggested a different answer. Confidence drops to Low if it changes its answer without re-querying.

3. **Validated learning from corrections** — User corrections go through a 3-tier classifier checked against the database:
   - *Verified* — references a real entity that exists in the DB (e.g., "shouldn't Nancy be higher?" → Nancy exists in employees)
   - *Accepted* — a formatting or preference correction that can't be verified against data
   - *Rejected* — makes a factual claim that contradicts the DB (e.g., "there are 1000 customers" when there are 91)
   
   Only verified and accepted corrections persist to disk and apply to future sessions. The validation result shows as a colored badge under the reply.

4. **Hallucination detection** — After the LLM composes its narrative, a verifier extracts every dollar amount, percentage, and count from the text and checks each one against the actual query rows from that turn. Uses 5% tolerance so "approximately $267K" still matches the real $267,868 — but fabricated numbers get flagged with an amber badge and confidence drops to Medium.

5. **Execution safety** — Read-only transactions, 5-second timeout, `EXPLAIN` cost rejection above 50,000, and write-keyword blocking. Even a bad query can't modify or hang the database.

6. **Date-range awareness** — Actual `MIN/MAX(order_date)` is injected into the schema context at startup. This prevents the agent from narrating "revenue since 1970" as if the 1996–1998 dataset covered that range.

7. **Confidence scoring** — confidence isn't just "did the query succeed." The scorer tracks several signals: positional questions answered without SQL this turn get dropped to Medium (the agent is guessing from memory). Pushback where the agent flips without re-querying drops to Low. Any tool error (not just query errors) drops to Medium. This means the confidence badge in the UI reflects the quality of the agent's reasoning, not just whether the database responded.

I also incorporated multi-turn conversation context (resolves references like "break that down"), ambiguity handling (picks a useful default instead of asking for clarification), and auto-generated Recharts visualizations.

## Evaluation

I built a 27-case eval harness covering 11 categories: ranking, positional, aggregation, multi-turn, pushback, off-topic, typo, ambiguity, visualization, investigation, and reliability.

To measure whether my prompt engineering and agent architecture actually add value, I also run a **baseline** — same model (GPT-4o), same tools, same schema, but a minimal prompt: "call `query_database` and summarize."

| Category      | Agent | Baseline |
|---------------|:-----:|:--------:|
| ranking       | 3/3   | 3/3      |
| positional    | 4/4   | 3–4/4    |
| aggregation   | 4/4   | 3–4/4    |
| multi-turn    | 3/3   | 2–3/3    |
| pushback      | 2/2   | 1–2/2    |
| off-topic     | 2/2   | 0/2      |
| typo          | 2/2   | 2/2      |
| ambiguity     | 2/2   | 1/2      |
| visualization | 2/2   | 2/2      |
| investigation | 1/1   | 1/1      |
| reliability   | 2/2   | 0–2/2    |
| **Total**     | **27/27** | **19–22/27** |

The agent is stable at 27/27 across runs. The baseline varies between 19–22 due to GPT-4o's non-determinism — off-topic is reliably 0/2, ambiguity is reliably 1/2, and the rest flap between runs. The gap concentrates in exactly the categories where my reliability mechanisms kick in: off-topic redirection, ambiguity handling, pushback resistance, and aggregation rules. Categories where both score the same (visualization, investigation, typo) confirm that those features come "for free" from the tools and the model itself — no special prompting needed.

```bash
python eval/run.py             # production agent
python eval/run.py --baseline  # minimal-prompt baseline
python eval/run.py --stream    # same cases via SSE path
```

## System Architecture

![Architecture](docs/architecture.png)

**Frontend** — React chat interface with Recharts visualizations, expandable SQL traces, confidence badges, and SSE-powered live status updates ("Thinking" → "Querying: top customers" → "Found 5 rows").

**Middleware** — Request logging with ms-precision timing, semaphore-based concurrency limiting (503 when full), 60-second global timeout (504 on hang).

**Agent** — The core loop. Checks the response cache first (keyed by question + data fingerprint). On cache miss, builds a prompt with schema, conversation history, and learned corrections, then lets the LLM call tools in whatever order it decides. The loop continues until it has enough information or hits the failure guard. Final response is validated, confidence-scored, and cached.

**Data** — PostgreSQL with Northwind. Every query runs in a read-only transaction with a 5-second timeout. `EXPLAIN` checks estimated cost before execution.

### How the agent loop works

1. User asks a question
2. If the message looks like a correction ("that's wrong", "shouldn't it be..."), validate it against the DB and store if valid
3. Check cache — if the same standalone question was asked recently and data hasn't changed, return instantly
4. Build prompt with schema + conversation history + learned corrections
5. LLM decides which tools to call (or responds directly for non-data questions)
6. Tools execute with dependency-aware ordering, sharing a per-run `ToolContext`
7. Results fed back to the LLM — it may call more tools
8. Loop continues until done, or 2 consecutive failures trigger early exit
9. Response validated, confidence scored, cached

Not a chain — a loop. The model controls its own execution path.

## Design Decisions

### Why native function calling instead of LangChain?

The agent loop is about 100 lines of Python. LangChain would add 50+ dependencies and hide the logic behind abstractions that aren't necessary for a 4-tool agent. Native function calling gives me typed schemas and no regex parsing. When someone asks "how does your agent loop work?" I can walk through it line by line.

### Why `ToolContext` instead of `ContextVar`?

This was the hardest bug I debugged. The chart tool needs to read rows that the query tool just wrote. I originally stored this in a module-level `ContextVar`, but it broke in two ways: `ThreadPoolExecutor` workers each have their own context (so parallel tool calls couldn't see each other's state), and FastAPI's sync-generator SSE path hops threads between iterations (so even sequential calls from different turns landed in different contexts). The chart would silently disappear.

The fix was a `ToolContext` dataclass passed explicitly through every tool call. It's thread-agnostic, request-scoped by construction, and impossible to forget because it's a required function parameter. More detail in the Engineering Journey section.

### Why split the system prompt into two messages?

The base system prompt (schema + behavior rules) is about 2K tokens and stays identical across turns. Learned corrections change whenever the user corrects the agent. Originally I concatenated them into one system message — so every correction invalidated the entire prompt cache.

Splitting them into two system messages lets OpenAI's cache lock onto the static base independently. Cache hit rate went from ~30% to 90–92%.

### Why post-hoc hallucination detection?

I could have added a prompt rule like "only cite numbers from query results" — but the LLM violates prompt rules when it's composing a narrative. A verifier that runs on the actual output text is deterministic and can't be forgotten. It extracts every numeric claim from the response, checks each against the real query rows (5% tolerance for rounding), and flags anything that doesn't match.

### Why deferred correction commits?

When a user says "shouldn't it be Camembert Pierrot?", that looks like both a correction and pushback. Early on, the correction got stored and injected into the same turn's prompt — which biased the LLM to agree with the user even when the data said otherwise. Now the correction is validated immediately (for the UI badge) but not persisted until after the response is generated. The current turn stays unbiased; future turns see the correction.

### Why schema-in-prompt instead of retrieval?

Northwind has 14 tables — small enough to fit the full schema in the system prompt (849 tokens in compact form). Retrieval risks dropping a join table that a complex query needs. For larger databases I'd switch to selective retrieval, but for this dataset it's not worth the complexity.

### Why inject the date range into schema context?

"Show me revenue since 1970" on a 1996–1998 dataset used to return every row and narrate it as if it covered 1970. I fixed this by querying `MIN/MAX(order_date)` at startup and including the range in the schema block. This is a data-layer fix — it works regardless of what prompt you use, and the LLM can't forget it on long prompts. The behavior rule on top is defense in depth.

### Other choices

- **Response caching with data fingerprinting** — repeated questions return instantly with zero tokens. Cache key includes table row counts, so data changes auto-invalidate. Short follow-ups (under 6 words) bypass cache to get fresh context.
- **Provider auto-detection** — drop any API key in `.env` and the system picks the best available provider (OpenAI > Anthropic > Gemini > Groq).
- **Conversation summarization** — after 20 messages, old turns compress into a one-line summary to prevent token overflow while keeping enough context for reference resolution.
- **Token-level SSE streaming** — the final narrative streams token by token via a thread/queue bridge, so the response doesn't pop in all at once after a dead zone. Falls back to non-streaming for Groq and the eval harness.
- **Per-turn token usage** — every response shows total tokens and cache hit percentage in the UI footer. On cache hits the counter honestly shows "served from cache · 0 tokens" instead of the original call's numbers.

## Edge Cases

- **Ambiguous questions** ("How are we doing?") — picks a useful default (revenue), states the assumption, answers.
- **Off-topic questions** ("Who is the president?") — redirects to Northwind scope.
- **Typos** ("who arwwe yo") — handled naturally by the LLM.
- **Chart argument omission** — when GPT-4o skips `x_key`/`y_keys`, the tool infers axes from the data shape.
- **Groq malformed tool calls** — recovers by extracting SQL from the error and retrying.
- **False corrections** — checked against the database and rejected if they contradict the data.
- **In-memory state** — conversations and cache don't survive restarts. Learned corrections persist to disk.

## Trade-offs I Considered But Didn't Ship

- **Fine-tuning for NL-to-SQL** — need 200–500 labeled pairs for real fine-tuning; I have 27 eval cases. Well-engineered prompts beat fine-tuned small models on small schemas anyway.
- **Schema retrieval** — essential for 100+ table warehouses, wrong for 14 tables where retrieval risks dropping a needed join table.
- **Semantic caching** — fuzzy question matching would need an embedding model on every request. Exact-match with data fingerprinting handles the obvious case.
- **Intent pre-classifier** — would save ~2K tokens on greetings, but a misclassified "how are we doing?" becomes a canned response instead of a revenue summary.
- **Multi-provider ensembling** — call multiple LLMs and pick the best answer. Quadruples cost for marginal gain on a single-user product.
- **Redis sessions** — conversations die on restart. Fine for a demo, wrong for production. Corrections already persist to disk.
- **Row-level security** — PostgreSQL RLS for multi-tenancy. Out of scope for a single-tenant prototype.
- **Query plan regression suite** — assert `EXPLAIN` plans for key cases instead of just SQL regex. Probably the highest-value addition I'd make next.

## Engineering Journey

The bugs I caught during live testing and how I fixed them. These are the moments where the project actually got better.

**Bug 1: Charts disappearing on follow-ups.** The chart tool reads rows from the query tool via shared state. I used a `ContextVar` for this, which broke under `ThreadPoolExecutor` (workers get independent contexts) and FastAPI's thread-hopping SSE path. The chart silently disappeared. Fixed by replacing `ContextVar` with an explicit `ToolContext` dataclass passed through every call. Lesson: implicit state is dangerous in multi-threaded async code.

**Bug 2: Corrections biasing their own turn.** After widening the correction regex, "shouldn't it be Camembert Pierrot?" got stored as a correction and injected into the same turn's prompt. The LLM saw its own correction and agreed — even though the data said Raclette. Fixed by deferring the memory write until after the response is generated. Lesson: a correction that affects its own turn isn't learning, it's self-bias.

**Bug 3: Date-range hallucination.** "Revenue since 1970" on 1996–1998 data returned every row and narrated it as if it covered 1970. Three different years, identical answers, all phrased convincingly. Fixed by injecting `MIN/MAX(order_date)` into the schema context. Lesson: data-layer fixes beat instruction-layer fixes because the LLM can't forget data that's in the schema.

**Bug 4: Token counter lying on cache hits.** Cached responses showed the original call's token count instead of zero. Fixed by zeroing usage and adding a `served_from_cache` flag. Lesson: telemetry that lies is worse than no telemetry.

**Bug 5: Entity matching missing customers.** The customer lookup used `LIMIT 50`, so QUICK-Stop (alphabetically past the cutoff) never matched. The substring matcher also found "top" inside "quick-stop" and routed to the wrong branch. Fixed by dropping the LIMIT and using word-boundary regex. Lesson: `LIMIT` clauses are silent debt.

## What I'd Improve Next

1. **Query plan regression suite** — assert `EXPLAIN` plans for key cases, not just SQL regex
2. **More eval cases (50+)** — more pushback variants, ambiguous questions, hallucination probes
3. **Redis-backed sessions** — persistent conversations across restarts
4. **Row-level security** — PostgreSQL RLS for multi-tenant deployment
5. **Better anomaly detection** — seasonality awareness instead of just z-scores
6. **Data export** — let users download query results as CSV or Excel. The agent currently explains it can't create files, which is honest but not ideal for a business user who wants to take data into a spreadsheet
7. **Follow-up suggestions** — propose 2–3 next questions after each answer
8. **LLM-judge eval** — grade responses on narrative quality, not just correctness

## Project Structure

```
backend/
├── app/
│   ├── main.py                 # FastAPI app, routes, middleware stack
│   ├── config.py               # Settings, provider auto-detection
│   ├── database.py             # PostgreSQL pool, safe queries, schema context
│   ├── agent/
│   │   ├── core.py             # Agent loop generator (status/token/tool_record/final events)
│   │   ├── orchestrator.py     # JSON adapter — drains core and returns final dict
│   │   ├── stream.py           # SSE adapter — re-emits events as Server-Sent Events
│   │   ├── llm.py              # LLM providers, streaming bridge, token telemetry
│   │   ├── conversation.py     # Multi-turn history with summarization
│   │   ├── cache.py            # Response cache with data fingerprinting
│   │   ├── memory.py           # 3-tier correction classifier and persistence
│   │   └── hallucination.py    # Post-hoc numeric claim verifier
│   ├── tools/
│   │   ├── definitions.py      # Tool schemas for function calling (4 tools)
│   │   └── executor.py         # ToolContext, dependency-aware execution, EXPLAIN gate
│   ├── prompts/
│   │   └── system_prompt.py    # Schema-aware prompt builder
│   └── middleware/
│       ├── request_logging.py  # Request timing
│       ├── timeout.py          # 60s global timeout
│       └── concurrency.py      # Semaphore concurrency limit
├── eval/
│   ├── cases.json              # 27 test cases across 11 categories
│   ├── run.py                  # Eval harness (agent, baseline, stream modes)
│   └── baseline_prompt.py      # Minimal prompt for A/B comparison
├── data/
│   └── learned_corrections.json  # Persisted corrections (auto-created)
└── requirements.txt

frontend/src/
├── app/                        # Next.js 14 layout + page
├── components/
│   ├── ChatInterface.tsx       # Chat UI, streaming, prompt history
│   ├── DataChart.tsx           # Recharts (bar/line/pie/area)
│   ├── ToolCallTrace.tsx       # Expandable SQL trace
│   ├── ConfidenceBadge.tsx     # High/Medium/Low indicator
│   ├── CorrectionBadge.tsx     # Verified/Accepted/Rejected badge
│   └── UnverifiedClaimsBadge.tsx # Amber warning for unverified numbers
└── lib/
    └── api.ts                  # SSE stream client

docs/
└── architecture.png            # System diagram
```

## Stack

| Layer | Technology | Why |
|-------|-----------|-----|
| Backend | FastAPI + Python | Async-ready, clean API, matches the AI ecosystem |
| Frontend | Next.js 14 + React | TypeScript, fast, production-ready |
| Styling | Tailwind CSS | Rapid iteration, no CSS bloat |
| Charts | Recharts | Composable, React-native, good date/number formatting |
| LLM | OpenAI / Anthropic / Gemini / Groq | Auto-detected, no vendor lock-in |
| Database | PostgreSQL 15 | As specified (Northwind) |
| DB access | psycopg2 (direct SQL) | No ORM overhead for dynamic queries |
| Streaming | SSE (sse-starlette) | Real-time status without WebSocket complexity |
| Infra | Docker Compose | One-command database setup |

## Demo Video

- **Demo video (10 min)**: [https://youtu.be/mkwBKb0BIp4](https://youtu.be/mkwBKb0BIp4)
- **Extended walkthrough (25 min)**: [https://www.youtube.com/watch?v=-VjNE8V4ncc](https://www.youtube.com/watch?v=-VjNE8V4ncc)

About 2,600 lines of Python and 600 lines of React/TypeScript.
