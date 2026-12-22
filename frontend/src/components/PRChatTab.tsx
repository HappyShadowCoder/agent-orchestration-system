import { BookmarkSimple, Check, Copy, PaperPlaneTilt } from "@phosphor-icons/react";
import { Fragment, useEffect, useState } from "react";
import { api } from "../api";
import type { ChatMessage } from "../types";

interface PRChatTabProps {
  threadId: string;
}

const QUICK_PROMPTS = [
  "Why is the top finding risky?",
  "Rewrite the flagged code safely",
  "Summarize this PR in 2 bullet points",
];

function CodeBlock({ language, code }: { language: string; code: string }) {
  const [copied, setCopied] = useState(false);

  function copy() {
    navigator.clipboard.writeText(code).then(() => {
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1500);
    });
  }

  return (
    <div className="my-2.5 rounded-md border border-[#26262C] bg-[#0C0C0E] overflow-hidden">
      <div className="px-3 py-1.5 border-b border-[#26262C] bg-[#141417] flex items-center justify-between">
        <span className="font-mono text-[10px] uppercase tracking-[0.05em] text-[#8B8B95]">
          {language || "code"}
        </span>
        <button
          type="button"
          onClick={copy}
          className="inline-flex items-center gap-1 text-[10px] font-mono text-[#8B8B95] hover:text-[#F5F5F4] transition-colors"
        >
          {copied ? (
            <>
              <Check weight="bold" className="w-3 h-3 text-[#FB923C]" />
              Copied
            </>
          ) : (
            <>
              <Copy weight="regular" className="w-3 h-3" />
              Copy
            </>
          )}
        </button>
      </div>
      <pre className="p-3 overflow-x-auto font-mono text-[11px] leading-relaxed text-[#FDBA74]">
        {code}
      </pre>
    </div>
  );
}

function renderInline(text: string) {
  // Safely render **bold** and `inline code` without dangerouslySetInnerHTML
  const tokens = text.split(/(`[^`]+`|\*\*[^*]+\*\*)/g);
  return tokens.map((tok, i) => {
    if (tok.startsWith("`") && tok.endsWith("`") && tok.length >= 2) {
      return (
        <code
          key={i}
          className="rounded bg-[#0C0C0E] border border-[#26262C] px-1.5 py-0.5 font-mono text-[11px] text-[#FDBA74]"
        >
          {tok.slice(1, -1)}
        </code>
      );
    }
    if (tok.startsWith("**") && tok.endsWith("**") && tok.length >= 4) {
      return (
        <strong key={i} className="font-semibold text-[#F5F5F4]">
          {tok.slice(2, -2)}
        </strong>
      );
    }
    return <Fragment key={i}>{tok}</Fragment>;
  });
}

function FormattedMessage({ content }: { content: string }) {
  const segments = content.split(/```([a-zA-Z0-9_-]*)\n?([\s\S]*?)```/g);
  const nodes: React.ReactNode[] = [];

  for (let i = 0; i < segments.length; i += 3) {
    const plain = segments[i];
    if (plain) {
      nodes.push(
        <div key={`t-${i}`} className="whitespace-pre-wrap leading-relaxed">
          {renderInline(plain.trim())}
        </div>
      );
    }
    if (i + 2 < segments.length) {
      const lang = segments[i + 1] ?? "";
      const code = (segments[i + 2] ?? "").replace(/\n$/, "");
      nodes.push(<CodeBlock key={`c-${i}`} language={lang} code={code} />);
    }
  }

  return <div className="space-y-1.5">{nodes}</div>;
}

export function PRChatTab({ threadId }: PRChatTabProps) {
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [input, setInput] = useState("");
  const [saveAsLearning, setSaveAsLearning] = useState(false);
  const [sending, setSending] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    api
      .listChatMessages(threadId)
      .then((rows) => {
        if (!cancelled) setMessages(rows);
      })
      .catch(() => {});
    return () => {
      cancelled = true;
    };
  }, [threadId]);

  async function send(text: string) {
    const trimmed = text.trim();
    if (!trimmed || sending) return;
    setSending(true);
    setError(null);
    setInput("");

    const tempUser: ChatMessage = {
      id: -Date.now(),
      thread_id: threadId,
      role: "user",
      content: trimmed,
      created_at: new Date().toISOString(),
    };
    setMessages((prev) => [...prev, tempUser]);

    try {
      const reply = await api.sendChatMessage(threadId, trimmed, saveAsLearning);
      setMessages((prev) => [...prev, reply]);
      setSaveAsLearning(false);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to send message.");
      setMessages((prev) => prev.filter((m) => m.id !== tempUser.id));
    } finally {
      setSending(false);
    }
  }

  return (
    <div className="space-y-4">
      {messages.length === 0 && (
        <div className="rounded-md border border-[#26262C] bg-[#0C0C0E] p-4 space-y-3">
          <p className="text-xs text-[#D4D4D8]">
            Ask follow-up questions grounded in this PR&apos;s diff, findings, and ChromaDB coding guidelines. Messages are saved in this run&apos;s history.
          </p>
          <div className="flex flex-wrap gap-2">
            {QUICK_PROMPTS.map((q) => (
              <button
                key={q}
                type="button"
                onClick={() => send(q)}
                className="btn-ghost px-2.5 py-1 text-xs"
              >
                {q}
              </button>
            ))}
          </div>
        </div>
      )}

      {messages.length > 0 && (
        <div className="space-y-3 max-h-[460px] overflow-y-auto pr-1">
          {messages.map((msg) => (
            <div
              key={msg.id}
              className={`rounded-md border p-3 text-xs ${
                msg.role === "user"
                  ? "border-[#F97316]/35 bg-[#F97316]/10 text-[#F5F5F4] ml-8"
                  : "border-[#26262C] bg-[#1A1A1F] text-[#D4D4D8] mr-8"
              }`}
            >
              <div className="flex items-center justify-between mb-1.5 font-mono text-[10px] text-[#8B8B95]">
                <span className={msg.role === "user" ? "text-[#FB923C]" : "text-[#A1A1AA]"}>
                  {msg.role === "user" ? "You" : "Reviewer"}
                </span>
                <span>
                  {new Date(msg.created_at).toLocaleTimeString([], {
                    hour: "2-digit",
                    minute: "2-digit",
                  })}
                </span>
              </div>
              {msg.role === "assistant" ? (
                <FormattedMessage content={msg.content} />
              ) : (
                <div className="whitespace-pre-wrap leading-relaxed">{msg.content}</div>
              )}
            </div>
          ))}
        </div>
      )}

      {error && (
        <p className="rounded-md border border-[#EF4444]/30 bg-[#EF4444]/10 px-3 py-2 text-xs text-[#FCA5A5]">
          {error}
        </p>
      )}

      <form
        onSubmit={(e) => {
          e.preventDefault();
          send(input);
        }}
        className="space-y-2 pt-2 border-t border-[#26262C]"
      >
        <div className="flex gap-2">
          <input
            type="text"
            value={input}
            onChange={(e) => setInput(e.target.value)}
            placeholder="Ask about this PR or share a coding preference..."
            className="flex-1 rounded-md border border-[#26262C] bg-[#0C0C0E] px-3 py-2 text-xs text-[#F5F5F4] placeholder:text-[#52525B] focus:outline-none focus:border-[#F97316]"
          />
          <button
            type="submit"
            disabled={sending || !input.trim()}
            className="btn-primary inline-flex items-center gap-1.5 px-3.5 py-2 text-xs shrink-0"
          >
            <PaperPlaneTilt weight="bold" className="w-3.5 h-3.5" />
            {sending ? "Thinking..." : "Send"}
          </button>
        </div>

        <label className="inline-flex items-center gap-2 text-[11px] text-[#8B8B95] cursor-pointer select-none">
          <input
            type="checkbox"
            checked={saveAsLearning}
            onChange={(e) => setSaveAsLearning(e.target.checked)}
            className="accent-[#F97316]"
          />
          <BookmarkSimple weight="regular" className="w-3.5 h-3.5 text-[#F97316]" />
          Save this note to ChromaDB Memory (applied to future reviews)
        </label>
      </form>
    </div>
  );
}
