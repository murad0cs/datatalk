'use client';

import { useState, useRef, useEffect } from 'react';
import ReactMarkdown from 'react-markdown';
import { Send, MessageSquare, Plus, Clock } from 'lucide-react';
import { sendMessageStream, ChatResponse } from '@/lib/api';
import DataChart from './DataChart';
import ToolCallTrace from './ToolCallTrace';
import ConfidenceBadge from './ConfidenceBadge';
import CorrectionBadge from './CorrectionBadge';
import UnverifiedClaimsBadge from './UnverifiedClaimsBadge';

interface ChatMessage {
  role: 'user' | 'assistant';
  content: string;
  response?: ChatResponse;
}

const SUGGESTED = [
  'Which product categories generate the most revenue?',
  'Who are our top 5 customers by total spending?',
  'Show me monthly revenue trends over time',
  'Are there any customers we might be losing?',
  'Which employees handle the most orders?',
  'What products are underperforming?',
];

export default function ChatInterface() {
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [input, setInput] = useState('');
  const [loading, setLoading] = useState(false);
  const [status, setStatus] = useState('');
  const [streamingText, setStreamingText] = useState('');
  const [conversationId, setConversationId] = useState<string | undefined>();
  const [promptHistory, setPromptHistory] = useState<string[]>([]);
  const [historyIndex, setHistoryIndex] = useState(-1);
  const endRef = useRef<HTMLDivElement>(null);
  const inputRef = useRef<HTMLTextAreaElement>(null);

  useEffect(() => {
    endRef.current?.scrollIntoView({ behavior: 'smooth' });
  }, [messages, loading, status, streamingText]);

  const handleSend = async (text?: string) => {
    const message = text || input.trim();
    if (!message || loading) return;

    setInput('');
    setPromptHistory((prev) => [...prev, message]);
    setHistoryIndex(-1);
    setMessages((prev) => [...prev, { role: 'user', content: message }]);
    setLoading(true);
    setStatus('Thinking');

    try {
      const response = await sendMessageStream(message, conversationId, {
        onStatus: (s) => setStatus(s),
        onToken: (chunk) => setStreamingText((prev) => prev + chunk),
        onReset: () => setStreamingText(''),
      });
      setConversationId(response.conversationId);
      setStreamingText('');
      setMessages((prev) => [...prev, { role: 'assistant', content: response.text, response }]);
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err);
      const friendly = msg.includes('rate_limit') || msg.includes('429')
        ? 'Rate limit reached. Please wait a minute and try again.'
        : msg.includes('fetch') || msg.includes('NetworkError')
        ? 'Cannot reach the server. Is the backend running?'
        : msg;
      setMessages((prev) => [...prev, { role: 'assistant', content: friendly }]);
    } finally {
      setLoading(false);
      setStatus('');
      setStreamingText('');
      inputRef.current?.focus();
    }
  };

  const handleKeyDown = (e: React.KeyboardEvent) => {
    if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); handleSend(); return; }
    if (e.key === 'ArrowUp' && promptHistory.length > 0) {
      e.preventDefault();
      const idx = historyIndex === -1 ? promptHistory.length - 1 : Math.max(0, historyIndex - 1);
      setHistoryIndex(idx);
      setInput(promptHistory[idx]);
      return;
    }
    if (e.key === 'ArrowDown' && historyIndex !== -1) {
      e.preventDefault();
      if (historyIndex >= promptHistory.length - 1) { setHistoryIndex(-1); setInput(''); }
      else { const idx = historyIndex + 1; setHistoryIndex(idx); setInput(promptHistory[idx]); }
    }
  };

  return (
    <div className="flex flex-col h-screen max-w-3xl mx-auto border-x border-gray-100">
      <header className="flex items-center gap-3 px-5 py-3 border-b border-gray-200 bg-white sticky top-0 z-10">
        <MessageSquare size={20} className="text-blue-600" />
        <div className="flex-1">
          <h1 className="text-sm font-semibold text-gray-900">DataTalk</h1>
          <p className="text-[11px] text-gray-400">Northwind Database</p>
        </div>
        <button
          onClick={() => { setMessages([]); setConversationId(undefined); inputRef.current?.focus(); }}
          className={`text-[11px] flex items-center gap-1 px-2.5 py-1 rounded-md transition-colors ${
            messages.length > 0
              ? 'text-gray-500 hover:text-gray-700 hover:bg-gray-100'
              : 'text-gray-300 cursor-default'
          }`}
          disabled={messages.length === 0}
        >
          <Plus size={12} /> New chat
        </button>
      </header>

      <div className="flex-1 overflow-y-auto px-5 py-4">
        {messages.length === 0 && (
          <div className="flex flex-col items-center justify-center h-full">
            <p className="text-sm text-gray-400 mb-6">Ask a question about your sales data</p>
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-2 w-full max-w-xl">
              {SUGGESTED.map((q, i) => (
                <button
                  key={i}
                  onClick={() => handleSend(q)}
                  className="text-left text-[13px] px-3.5 py-2.5 rounded-lg border border-gray-200 hover:border-gray-300 hover:bg-gray-50 text-gray-600 transition-colors"
                >
                  {q}
                </button>
              ))}
            </div>
          </div>
        )}

        <div className="space-y-4">
          {messages.map((msg, i) => (
            <div key={i} className={`flex ${msg.role === 'user' ? 'justify-end' : 'justify-start'}`}>
              <div
                className={`max-w-[85%] ${
                  msg.role === 'user'
                    ? 'bg-blue-600 text-white rounded-2xl rounded-br-sm px-4 py-2.5'
                    : 'bg-gray-50 rounded-2xl rounded-bl-sm px-4 py-3'
                }`}
              >
                {msg.role === 'user' ? (
                  <p className="text-sm">{msg.content}</p>
                ) : (
                  <>
                    <div className="prose-chat text-sm text-gray-700">
                      <ReactMarkdown>{msg.content}</ReactMarkdown>
                    </div>
                    {msg.response?.correction && (
                      <CorrectionBadge correction={msg.response.correction} />
                    )}
                    {msg.response?.unverifiedClaims && msg.response.unverifiedClaims.length > 0 && (
                      <UnverifiedClaimsBadge claims={msg.response.unverifiedClaims} />
                    )}
                    {msg.response?.visualizations?.map((viz, vi) => (
                      <DataChart key={vi} viz={viz} />
                    ))}
                    {msg.response?.toolCalls && msg.response.toolCalls.length > 0 && (
                      <ToolCallTrace calls={msg.response.toolCalls} />
                    )}
                    {msg.response && (
                      <div className="mt-2 pt-2 border-t border-gray-200/60 flex items-center gap-2.5 flex-wrap">
                        <ConfidenceBadge level={msg.response.confidence} />
                        {msg.response.durationMs > 0 && (
                          <span className="text-[10px] text-gray-300 flex items-center gap-1">
                            <Clock size={9} />
                            {(msg.response.durationMs / 1000).toFixed(1)}s
                          </span>
                        )}
                        {msg.response.usage?.served_from_cache ? (
                          <span
                            className="text-[10px] text-green-600"
                            title="Served instantly from response cache — no LLM call made"
                          >
                            served from cache · 0 tokens
                          </span>
                        ) : (
                          msg.response.usage && msg.response.usage.total > 0 && (
                            <span
                              className="text-[10px] text-gray-300"
                              title={`prompt ${msg.response.usage.prompt} (${msg.response.usage.cached} cached) + completion ${msg.response.usage.completion}`}
                            >
                              {msg.response.usage.total.toLocaleString()} tokens
                              {msg.response.usage.cached > 0 && (
                                <span className="ml-1 text-green-500">
                                  · {Math.round(100 * msg.response.usage.cached / msg.response.usage.prompt)}% cached
                                </span>
                              )}
                            </span>
                          )
                        )}
                      </div>
                    )}
                  </>
                )}
              </div>
            </div>
          ))}

          {loading && (
            <div className="flex justify-start">
              <div className="bg-gray-50 rounded-2xl rounded-bl-sm px-4 py-3 max-w-[85%]">
                <div className="flex items-center gap-2">
                  <div className="w-4 h-4 border-2 border-gray-300 border-t-blue-500 rounded-full animate-spin" />
                  <span className="text-sm text-gray-500">{status}</span>
                </div>
                {streamingText ? (
                  <div className="prose-chat text-sm text-gray-700 mt-2">
                    <ReactMarkdown>{streamingText}</ReactMarkdown>
                  </div>
                ) : (
                  <div className="flex gap-1 mt-2 ml-6">
                    <div className="w-1.5 h-1.5 bg-gray-300 rounded-full thinking-dot" />
                    <div className="w-1.5 h-1.5 bg-gray-300 rounded-full thinking-dot" />
                    <div className="w-1.5 h-1.5 bg-gray-300 rounded-full thinking-dot" />
                  </div>
                )}
              </div>
            </div>
          )}
        </div>
        <div ref={endRef} />
      </div>

      <div className="px-5 py-3 border-t border-gray-200 bg-white">
        <div className="flex items-end gap-2">
          <textarea
            ref={inputRef}
            value={input}
            onChange={(e) => { setInput(e.target.value); setHistoryIndex(-1); }}
            onKeyDown={handleKeyDown}
            placeholder="Ask a question..."
            rows={1}
            className="flex-1 resize-none rounded-lg border border-gray-300 px-3 py-2 text-sm focus:outline-none focus:ring-1 focus:ring-blue-500 focus:border-blue-500 placeholder-gray-400"
            style={{ minHeight: '38px', maxHeight: '100px' }}
            onInput={(e) => {
              const t = e.target as HTMLTextAreaElement;
              t.style.height = 'auto';
              t.style.height = Math.min(t.scrollHeight, 100) + 'px';
            }}
          />
          <button
            onClick={() => handleSend()}
            disabled={!input.trim() || loading}
            className="p-2 bg-blue-600 text-white rounded-lg hover:bg-blue-700 disabled:opacity-30 transition-colors"
          >
            <Send size={16} />
          </button>
        </div>
        <p className="text-[10px] text-gray-300 mt-1.5 text-center">
          Read-only queries · Arrow keys for history
        </p>
      </div>
    </div>
  );
}
