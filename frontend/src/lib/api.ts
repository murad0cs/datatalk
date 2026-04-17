const API_URL = process.env.NEXT_PUBLIC_API_URL || 'http://localhost:3001';

export interface ToolCallRecord {
  tool: string;
  purpose?: string;
  sql?: string;
  rowCount?: number;
  error?: string;
}

export interface Visualization {
  type: string;
  chart_type: 'bar' | 'line' | 'pie' | 'area' | 'scatter';
  title: string;
  data: any[];
  x_key: string;
  y_keys: string[];
  insight?: string;
}

export interface CorrectionResult {
  status: 'verified' | 'accepted' | 'rejected';
  reason: string;
}

export interface UsageInfo {
  prompt: number;
  cached: number;
  completion: number;
  paid_input_tokens: number;
  total: number;
  served_from_cache?: boolean;
}

export interface UnverifiedClaim {
  kind: 'currency' | 'percent' | 'count';
  value: number;
  raw: string;
}

export interface ChatResponse {
  conversationId: string;
  text: string;
  toolCalls: ToolCallRecord[];
  visualizations: Visualization[];
  confidence: 'high' | 'medium' | 'low';
  correction?: CorrectionResult | null;
  unverifiedClaims?: UnverifiedClaim[];
  usage?: UsageInfo;
  durationMs: number;
}

export interface StreamCallbacks {
  onStatus: (text: string) => void;
  onToken?: (chunk: string) => void;
  onReset?: () => void;
}

export async function sendMessageStream(
  message: string,
  conversationId: string | undefined,
  callbacks: ((text: string) => void) | StreamCallbacks,
): Promise<ChatResponse> {
  const start = performance.now();

  // Back-compat: old callers passed a single onStatus function.
  const cb: StreamCallbacks = typeof callbacks === 'function'
    ? { onStatus: callbacks }
    : callbacks;

  const res = await fetch(`${API_URL}/api/chat/stream`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ message, conversationId }),
  });

  if (!res.ok) {
    const body = await res.json().catch(() => null);
    throw new Error(body?.detail || `${res.status} ${res.statusText}`);
  }

  const reader = res.body?.getReader();
  if (!reader) throw new Error('No response stream');

  // These status prefixes indicate a new LLM iteration is starting — clear
  // any in-progress streamed text so intermediate "thinking" turns don't bleed
  // into the final response shown to the user.
  const isIterationMarker = (text: string) =>
    /^(thinking|reviewing|analyzing|querying)/i.test(text);

  const decoder = new TextDecoder();
  let buffer = '';
  let result: ChatResponse | null = null;
  let currentEvent: string | null = null;

  while (true) {
    const { done, value } = await reader.read();
    if (done) break;

    buffer += decoder.decode(value, { stream: true });
    const lines = buffer.split('\n');
    buffer = lines.pop() || '';

    for (const line of lines) {
      if (line.startsWith('event: ')) {
        currentEvent = line.slice(7).trim();
        continue;
      }
      if (line.startsWith('data: ')) {
        const raw = line.slice(6);
        try {
          const parsed = JSON.parse(raw);
          if (currentEvent === 'status') {
            if (isIterationMarker(parsed.text || '') && cb.onReset) cb.onReset();
            cb.onStatus(parsed.text);
          } else if (currentEvent === 'token') {
            if (cb.onToken && typeof parsed.text === 'string') cb.onToken(parsed.text);
          } else if (currentEvent === 'done' || (parsed.conversationId && !currentEvent)) {
            result = { ...parsed, durationMs: Math.round(performance.now() - start) };
          } else if (parsed.error) {
            throw new Error(parsed.error);
          }
        } catch (e) {
          if (e instanceof SyntaxError) continue;
          throw e;
        }
      } else if (line === '') {
        currentEvent = null;
      }
    }
  }

  if (!result) throw new Error('No response received');
  return result;
}
