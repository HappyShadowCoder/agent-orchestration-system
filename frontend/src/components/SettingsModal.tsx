import {
  CheckCircle,
  Eye,
  EyeSlash,
  FloppyDisk,
  Key,
  PlugsConnected,
  Robot,
  SlidersHorizontal,
  Trash,
  WarningCircle,
  X,
} from "@phosphor-icons/react";
import { useEffect, useState } from "react";
import { api } from "../api";
import type { AppSettingsResponse, HealthResponse, TokenTestResult } from "../types";
import { StatusBadge } from "./StatusBadge";

interface SettingsModalProps {
  open: boolean;
  health: HealthResponse | null;
  onClose: () => void;
  onSaved: () => void;
}

type ModalTab = "tokens" | "models" | "guardrails";
type Provider = "openai" | "anthropic";

export function SettingsModal({ open, health, onClose, onSaved }: SettingsModalProps) {
  const [tab, setTab] = useState<ModalTab>("tokens");
  const [data, setData] = useState<AppSettingsResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [saveMessage, setSaveMessage] = useState<{ ok: boolean; text: string } | null>(null);

  // Token drafts (blank means keep currently saved value)
  const [openaiKey, setOpenaiKey] = useState("");
  const [anthropicKey, setAnthropicKey] = useState("");
  const [githubToken, setGithubToken] = useState("");
  const [webhookSecret, setWebhookSecret] = useState("");
  const [clearTokens, setClearTokens] = useState<string[]>([]);
  const [showKey, setShowKey] = useState<Record<string, boolean>>({});

  // Test token states
  const [testing, setTesting] = useState<Record<string, boolean>>({});
  const [testResults, setTestResults] = useState<Record<string, TokenTestResult>>({});

  // Model drafts
  const [supProvider, setSupProvider] = useState<Provider>("openai");
  const [supModel, setSupModel] = useState("gpt-4o");
  const [wrkProvider, setWrkProvider] = useState<Provider>("openai");
  const [wrkModel, setWrkModel] = useState("gpt-4o-mini");
  const [fbProvider, setFbProvider] = useState<Provider>("openai");
  const [fbModel, setFbModel] = useState("gpt-4o");
  const [embModel, setEmbModel] = useState("text-embedding-3-small");

  // Guardrails
  const [maxIter, setMaxIter] = useState(8);
  const [confThreshold, setConfThreshold] = useState(0.75);
  const [requireCritical, setRequireCritical] = useState(true);

  useEffect(() => {
    if (!open) return;
    setSaveMessage(null);
    setTestResults({});
    setOpenaiKey("");
    setAnthropicKey("");
    setGithubToken("");
    setWebhookSecret("");
    setClearTokens([]);

    setLoading(true);
    api
      .getSettings()
      .then((res) => {
        setData(res);
        setSupProvider(res.models.supervisor_provider);
        setSupModel(res.models.supervisor_model);
        setWrkProvider(res.models.worker_provider);
        setWrkModel(res.models.worker_model);
        setFbProvider(res.models.fallback_provider);
        setFbModel(res.models.fallback_model);
        setEmbModel(res.models.embedding_model);
        setMaxIter(res.guardrails.max_iterations);
        setConfThreshold(res.guardrails.hitl_confidence_threshold);
        setRequireCritical(res.guardrails.hitl_require_approval_for_critical);
      })
      .finally(() => setLoading(false));
  }, [open]);

  // Close on Escape
  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open, onClose]);

  if (!open) return null;

  async function handleTest(target: "openai" | "anthropic" | "github") {
    const tokenDraft =
      target === "openai" ? openaiKey : target === "anthropic" ? anthropicKey : githubToken;
    const modelDraft =
      target === "openai"
        ? wrkProvider === "openai"
          ? wrkModel
          : supProvider === "openai"
            ? supModel
            : "gpt-4o-mini"
        : undefined;

    setTesting((p) => ({ ...p, [target]: true }));
    try {
      const res = await api.testToken(target, tokenDraft, modelDraft);
      setTestResults((p) => ({ ...p, [target]: res }));
    } catch (err) {
      setTestResults((p) => ({
        ...p,
        [target]: {
          ok: false,
          target,
          message: err instanceof Error ? err.message : "Test request failed.",
        },
      }));
    } finally {
      setTesting((p) => ({ ...p, [target]: false }));
    }
  }

  function queueClearToken(key: string) {
    setClearTokens((prev) => (prev.includes(key) ? prev : [...prev, key]));
    if (key === "openai_api_key") setOpenaiKey("");
    if (key === "anthropic_api_key") setAnthropicKey("");
    if (key === "github_token") setGithubToken("");
    if (key === "github_webhook_secret") setWebhookSecret("");
  }

  function handleProviderChange(
    role: "sup" | "wrk" | "fb",
    nextProvider: Provider
  ) {
    const defaults = data?.catalog[nextProvider] ?? [];
    const fallbackFirst = defaults[0] ?? (nextProvider === "openai" ? "gpt-4o" : "claude-sonnet-4-20250514");
    if (role === "sup") {
      setSupProvider(nextProvider);
      if (!defaults.includes(supModel)) setSupModel(fallbackFirst);
    } else if (role === "wrk") {
      setWrkProvider(nextProvider);
      const preferred = nextProvider === "openai" ? "gpt-4o-mini" : defaults[defaults.length - 1] ?? fallbackFirst;
      if (!defaults.includes(wrkModel)) setWrkModel(preferred);
    } else {
      setFbProvider(nextProvider);
      if (!defaults.includes(fbModel)) setFbModel(fallbackFirst);
    }
  }

  async function handleSave() {
    setSaving(true);
    setSaveMessage(null);
    try {
      const updated = await api.updateSettings({
        openai_api_key: openaiKey.trim() || undefined,
        anthropic_api_key: anthropicKey.trim() || undefined,
        github_token: githubToken.trim() || undefined,
        github_webhook_secret: webhookSecret.trim() || undefined,
        clear_tokens: clearTokens,
        supervisor_provider: supProvider,
        supervisor_model: supModel.trim(),
        worker_provider: wrkProvider,
        worker_model: wrkModel.trim(),
        fallback_provider: fbProvider,
        fallback_model: fbModel.trim(),
        embedding_model: embModel.trim(),
        max_iterations: maxIter,
        hitl_confidence_threshold: confThreshold,
        hitl_require_approval_for_critical: requireCritical,
      });
      setData(updated);
      setOpenaiKey("");
      setAnthropicKey("");
      setGithubToken("");
      setWebhookSecret("");
      setClearTokens([]);
      setSaveMessage({
        ok: true,
        text: "Saved to PostgreSQL. FastAPI & Celery now use these tokens and models immediately.",
      });
      onSaved();
    } catch (err) {
      setSaveMessage({
        ok: false,
        text: err instanceof Error ? err.message : "Failed to save settings.",
      });
    } finally {
      setSaving(false);
    }
  }

  const tokenRows: Array<{
    key: "openai_api_key" | "anthropic_api_key" | "github_token" | "github_webhook_secret";
    label: string;
    helper: string;
    placeholder: string;
    value: string;
    onChange: (v: string) => void;
    testTarget?: "openai" | "anthropic" | "github";
  }> = [
    {
      key: "openai_api_key",
      label: "OpenAI API Key",
      helper: "Used for OpenAI Supervisor/Worker models and ChromaDB embeddings.",
      placeholder: "sk-proj-...",
      value: openaiKey,
      onChange: setOpenaiKey,
      testTarget: "openai",
    },
    {
      key: "anthropic_api_key",
      label: "Anthropic API Key",
      helper: "Optional. Required only if you select Claude models below.",
      placeholder: "sk-ant-...",
      value: anthropicKey,
      onChange: setAnthropicKey,
      testTarget: "anthropic",
    },
    {
      key: "github_token",
      label: "GitHub Token",
      helper: "Optional. Required for private repos and posting review comments to PRs.",
      placeholder: "github_pat_... or ghp_...",
      value: githubToken,
      onChange: setGithubToken,
      testTarget: "github",
    },
    {
      key: "github_webhook_secret",
      label: "GitHub Webhook Secret",
      helper: "Optional HMAC-SHA256 secret to verify incoming /webhooks/github events.",
      placeholder: "whsec_...",
      value: webhookSecret,
      onChange: setWebhookSecret,
    },
  ];

  function applyRecommendedModels() {
    const hasAnthropic = !!data?.tokens.anthropic_api_key.configured;
    if (hasAnthropic) {
      setSupProvider("anthropic");
      setSupModel("claude-sonnet-4-20250514");
      setWrkProvider("anthropic");
      setWrkModel("claude-sonnet-4-20250514");
    } else {
      setSupProvider("openai");
      setSupModel("gpt-4o");
      setWrkProvider("openai");
      setWrkModel("gpt-4o");
    }
    setFbProvider("openai");
    setFbModel("gpt-4o");
    setEmbModel("text-embedding-3-small");
  }

  function renderModelPicker(
    label: string,
    description: string,
    provider: Provider,
    model: string,
    onProvider: (p: Provider) => void,
    onModel: (m: string) => void
  ) {
    const options = data?.catalog[provider] ?? [];
    const meta = data?.model_meta?.[model];
    const listId = `model-options-${label.replace(/\s+/g, "-").toLowerCase()}`;
    return (
      <div className="rounded-lg border border-[#26262C] bg-[#1A1A1F] p-4 space-y-3">
        <div>
          <p className="text-sm font-medium text-[#F5F5F4]">{label}</p>
          <p className="text-xs text-[#8B8B95]">{description}</p>
        </div>
        <div className="grid grid-cols-1 sm:grid-cols-3 gap-2.5">
          <div>
            <label className="block text-[11px] uppercase tracking-[0.05em] text-[#8B8B95] mb-1">
              Provider
            </label>
            <select
              value={provider}
              onChange={(e) => onProvider(e.target.value as Provider)}
              className="w-full rounded-md border border-[#26262C] bg-[#0C0C0E] px-3 py-2 text-xs text-[#F5F5F4] focus:outline-none focus:border-[#F97316]"
            >
              <option value="openai">OpenAI</option>
              <option value="anthropic">Anthropic</option>
            </select>
          </div>
          <div className="sm:col-span-2">
            <label className="block text-[11px] uppercase tracking-[0.05em] text-[#8B8B95] mb-1">
              Model (select or type custom ID)
            </label>
            <input
              list={listId}
              value={model}
              onChange={(e) => onModel(e.target.value)}
              placeholder="e.g. gpt-4o"
              className="w-full rounded-md border border-[#26262C] bg-[#0C0C0E] px-3 py-2 font-mono text-xs text-[#F5F5F4] focus:outline-none focus:border-[#F97316]"
            />
            <datalist id={listId}>
              {options.map((opt) => (
                <option key={opt} value={opt} />
              ))}
            </datalist>
            <div className="mt-2 flex flex-wrap gap-1.5">
              {options.map((opt) => {
                const isRec = data?.model_meta?.[opt]?.tier === "Recommended";
                return (
                  <button
                    key={opt}
                    type="button"
                    onClick={() => onModel(opt)}
                    className={`px-2 py-0.5 rounded font-mono text-[10px] border transition-colors ${
                      model === opt
                        ? "bg-[#F97316]/15 border-[#F97316]/45 text-[#FB923C]"
                        : "bg-[#0C0C0E] border-[#26262C] text-[#8B8B95] hover:text-[#F5F5F4]"
                    }`}
                  >
                    {opt}
                    {isRec ? " ★" : ""}
                  </button>
                );
              })}
            </div>
          </div>
        </div>

        {/* What to expect for the selected model */}
        {meta && (
          <div className="rounded-md border border-[#26262C] bg-[#0C0C0E] px-3 py-2 flex items-start justify-between gap-3 text-[11px]">
            <div className="min-w-0">
              <div className="flex items-center gap-2 mb-0.5 flex-wrap">
                <span
                  className={`inline-flex items-center rounded-full px-2 py-0.5 text-[10px] font-medium uppercase tracking-[0.05em] ${
                    meta.tier === "Recommended"
                      ? "bg-[#F97316]/15 text-[#FB923C] border border-[#F97316]/35"
                      : meta.tier.includes("Budget") || meta.tier.includes("Ultra")
                        ? "bg-[#F59E0B]/15 text-[#FCD34D] border border-[#F59E0B]/30"
                        : "bg-[#27272A] text-[#D4D4D8] border border-[#3F3F46]"
                  }`}
                >
                  {meta.tier}
                </span>
                <span className="font-mono text-[10px] text-[#8B8B95]">
                  Speed: {meta.speed} · Cost: {meta.cost}
                </span>
              </div>
              <p className="text-[#D4D4D8] leading-snug">{meta.expect}</p>
            </div>
          </div>
        )}
      </div>
    );
  }

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/75 backdrop-blur-sm p-4"
      onClick={onClose}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-label="Application Settings"
        onClick={(e) => e.stopPropagation()}
        className="w-full max-w-2xl max-h-[88vh] flex flex-col rounded-xl border border-[#26262C] bg-[#141417] text-[#F5F5F4] animate-enter overflow-hidden"
      >
        {/* Header */}
        <div className="px-6 py-4 border-b border-[#26262C] flex items-center justify-between gap-4">
          <div>
            <h2 className="text-xl font-semibold tracking-[-0.025em] text-[#F4F4F5]">Settings</h2>
            <p className="text-xs text-[#8B8B95]">
              Manage API tokens, validate connections, and choose AI models at runtime.
            </p>
          </div>
          <button
            type="button"
            onClick={onClose}
            className="btn-ghost p-2 text-[#8B8B95] hover:text-[#F5F5F4]"
            aria-label="Close settings"
          >
            <X weight="bold" className="w-4 h-4" />
          </button>
        </div>

        {/* Tabs */}
        <div className="px-6 pt-3 flex items-center gap-1 border-b border-[#26262C]">
          {(
            [
              { id: "tokens", label: "API Tokens", Icon: Key },
              { id: "models", label: "AI Models", Icon: Robot },
              { id: "guardrails", label: "HITL Guardrails", Icon: SlidersHorizontal },
            ] as const
          ).map(({ id, label, Icon }) => (
            <button
              key={id}
              type="button"
              onClick={() => setTab(id)}
              className={`inline-flex items-center gap-1.5 px-3 py-2 text-xs font-medium border-b-2 transition-colors ${
                tab === id
                  ? "border-[#F97316] text-[#F5F5F4]"
                  : "border-transparent text-[#8B8B95] hover:text-[#F5F5F4]"
              }`}
            >
              <Icon weight="bold" className="w-3.5 h-3.5" />
              {label}
            </button>
          ))}
        </div>

        {/* Body */}
        <div className="flex-1 overflow-y-auto px-6 py-5 space-y-4">
          {/* Connected Services Status */}
          <div className="rounded-lg border border-[#26262C] bg-[#0C0C0E] px-4 py-3 flex items-center justify-between gap-3 flex-wrap">
            <span className="text-[11px] uppercase tracking-[0.06em] text-[#8B8B95]">
              Service Status
            </span>
            <div className="flex items-center gap-4 font-mono text-xs">
              {(
                [
                  ["PostgreSQL", health?.services.postgres],
                  ["Redis", health?.services.redis],
                  ["ChromaDB", health?.services.chromadb],
                ] as const
              ).map(([label, ok]) => (
                <span key={label} className="inline-flex items-center gap-2 text-[#D4D4D8]">
                  <span
                    className={`w-2 h-2 rounded-full ${
                      ok ? "bg-[#22C55E]" : ok === false ? "bg-[#EF4444]" : "bg-[#52525B]"
                    }`}
                  />
                  {label}
                </span>
              ))}
            </div>
          </div>

          {loading || !data ? (
            <p className="text-xs text-[#8B8B95] py-8 text-center">Loading settings...</p>
          ) : tab === "tokens" ? (
            <div className="space-y-4">
              {tokenRows.map((row) => {
                const status = data.tokens[row.key];
                const isCleared = clearTokens.includes(row.key);
                const result = row.testTarget ? testResults[row.testTarget] : undefined;
                const isVisible = !!showKey[row.key];
                return (
                  <div
                    key={row.key}
                    className="rounded-lg border border-[#26262C] bg-[#1A1A1F] p-4 space-y-2.5"
                  >
                    <div className="flex items-start justify-between gap-2 flex-wrap">
                      <div>
                        <div className="flex items-center gap-2">
                          <label className="text-sm font-medium text-[#F5F5F4]">
                            {row.label}
                          </label>
                          <StatusBadge
                            value={
                              isCleared
                                ? "pending"
                                : status.configured
                                  ? "approved"
                                  : "skipped"
                            }
                          />
                        </div>
                        <p className="text-xs text-[#8B8B95] mt-0.5">{row.helper}</p>
                      </div>
                      {status.preview && !isCleared && (
                        <span className="font-mono text-[11px] text-[#FDBA74]">
                          {status.preview}
                        </span>
                      )}
                    </div>

                    <div className="flex flex-col sm:flex-row gap-2">
                      <div className="relative flex-1">
                        <input
                          type={isVisible ? "text" : "password"}
                          value={row.value}
                          onChange={(e) => {
                            row.onChange(e.target.value);
                            if (isCleared) {
                              setClearTokens((p) => p.filter((k) => k !== row.key));
                            }
                          }}
                          placeholder={
                            status.configured && !isCleared
                              ? "Leave blank to keep saved token, or paste new one"
                              : row.placeholder
                          }
                          className="w-full rounded-md border border-[#26262C] bg-[#0C0C0E] pl-3 pr-9 py-2 font-mono text-xs text-[#F5F5F4] placeholder:text-[#52525B] focus:outline-none focus:border-[#F97316]"
                        />
                        <button
                          type="button"
                          onClick={() =>
                            setShowKey((p) => ({ ...p, [row.key]: !p[row.key] }))
                          }
                          className="absolute right-2.5 top-1/2 -translate-y-1/2 text-[#71717A] hover:text-[#F5F5F4]"
                          aria-label="Toggle token visibility"
                        >
                          {isVisible ? (
                            <EyeSlash className="w-3.5 h-3.5" />
                          ) : (
                            <Eye className="w-3.5 h-3.5" />
                          )}
                        </button>
                      </div>

                      {row.testTarget && (
                        <button
                          type="button"
                          disabled={testing[row.testTarget]}
                          onClick={() => handleTest(row.testTarget!)}
                          className="btn-ghost inline-flex items-center justify-center gap-1.5 px-3 py-2 text-xs font-medium shrink-0"
                        >
                          <PlugsConnected weight="bold" className="w-3.5 h-3.5 text-[#F97316]" />
                          {testing[row.testTarget] ? "Testing..." : "Test Token"}
                        </button>
                      )}

                      {status.configured && !isCleared && (
                        <button
                          type="button"
                          onClick={() => queueClearToken(row.key)}
                          className="btn-ghost px-2.5 py-2 text-[#8B8B95] hover:text-[#FCA5A5] shrink-0"
                          title="Clear saved token on Save"
                        >
                          <Trash className="w-3.5 h-3.5" />
                        </button>
                      )}
                    </div>

                    {isCleared && (
                      <p className="text-[11px] text-[#FCD34D]">
                        Marked to clear when you click Save Settings.
                      </p>
                    )}

                    {result && (
                      <div
                        className={`flex items-start gap-2 rounded-md border px-3 py-2 text-xs ${
                          result.ok
                            ? "border-[#F97316]/35 bg-[#F97316]/10 text-[#FDBA74]"
                            : "border-[#EF4444]/35 bg-[#EF4444]/10 text-[#FCA5A5]"
                        }`}
                      >
                        {result.ok ? (
                          <CheckCircle weight="bold" className="w-4 h-4 shrink-0 mt-0.5" />
                        ) : (
                          <WarningCircle weight="bold" className="w-4 h-4 shrink-0 mt-0.5" />
                        )}
                        <span>
                          {result.message}
                          {result.latency_ms !== undefined ? ` (${result.latency_ms}ms)` : ""}
                        </span>
                      </div>
                    )}
                  </div>
                );
              })}
            </div>
          ) : tab === "models" ? (
            <div className="space-y-4">
              <div className="rounded-lg border border-[#F97316]/30 bg-[#F97316]/10 px-4 py-3 flex items-center justify-between gap-3 flex-wrap">
                <div className="text-xs">
                  <p className="font-medium text-[#F5F5F4]">Recommended for real PR reviews</p>
                  <p className="text-[#D4D4D8] mt-0.5">
                    Use <code className="text-[#FDBA74]">gpt-4o</code> or{" "}
                    <code className="text-[#FDBA74]">claude-sonnet-4-20250514</code> for Workers to
                    catch subtle security flaws (IDOR, auth bypass, timing attacks) with fewer false positives.
                  </p>
                </div>
                <button
                  type="button"
                  onClick={applyRecommendedModels}
                  className="btn-primary px-3 py-1.5 text-xs shrink-0"
                >
                  Apply Recommended
                </button>
              </div>
              {renderModelPicker(
                "Supervisor Agent",
                "Handles worker delegation, HITL escalation routing, and final triage summary.",
                supProvider,
                supModel,
                (p) => handleProviderChange("sup", p),
                setSupModel
              )}
              {renderModelPicker(
                "Worker Agents",
                "Used by the Security Agent and Performance & Style Agent for diff analysis.",
                wrkProvider,
                wrkModel,
                (p) => handleProviderChange("wrk", p),
                setWrkModel
              )}
              {renderModelPicker(
                "Fallback Model",
                "Automatically used if the primary provider errors or hits rate limits.",
                fbProvider,
                fbModel,
                (p) => handleProviderChange("fb", p),
                setFbModel
              )}
              <div className="rounded-lg border border-[#26262C] bg-[#1A1A1F] p-4 space-y-2.5">
                <div>
                  <p className="text-sm font-medium text-[#F5F5F4]">Embedding Model</p>
                  <p className="text-xs text-[#8B8B95]">
                    OpenAI model used to vectorize coding guidelines and episodic memory in ChromaDB.
                  </p>
                </div>
                <select
                  value={embModel}
                  onChange={(e) => setEmbModel(e.target.value)}
                  className="w-full rounded-md border border-[#26262C] bg-[#0C0C0E] px-3 py-2 font-mono text-xs text-[#F5F5F4] focus:outline-none focus:border-[#F97316]"
                >
                  {data.catalog.embeddings.map((m) => (
                    <option key={m} value={m}>
                      {m}
                    </option>
                  ))}
                </select>
                {data.model_meta?.[embModel] && (
                  <p className="text-[11px] text-[#8B8B95]">
                    <span className="text-[#FDBA74] font-medium">
                      {data.model_meta[embModel].tier} · {data.model_meta[embModel].cost}
                    </span>{" "}
                    — {data.model_meta[embModel].expect}
                  </p>
                )}
              </div>
            </div>
          ) : (
            <div className="space-y-4">
              <div className="rounded-lg border border-[#26262C] bg-[#1A1A1F] p-4 space-y-2">
                <div className="flex items-center justify-between">
                  <label className="text-sm font-medium text-[#F5F5F4]">Max Iterations</label>
                  <span className="font-mono text-xs text-[#FB923C]">{maxIter}</span>
                </div>
                <p className="text-xs text-[#8B8B95]">
                  Hard limit on Supervisor → Worker loops to prevent runaway API spend.
                </p>
                <input
                  type="range"
                  min={2}
                  max={20}
                  value={maxIter}
                  onChange={(e) => setMaxIter(Number(e.target.value))}
                  className="w-full accent-[#F97316]"
                />
              </div>

              <div className="rounded-lg border border-[#26262C] bg-[#1A1A1F] p-4 space-y-2">
                <div className="flex items-center justify-between">
                  <label className="text-sm font-medium text-[#F5F5F4]">
                    HITL Confidence Threshold
                  </label>
                  <span className="font-mono text-xs text-[#FB923C]">
                    {confThreshold.toFixed(2)}
                  </span>
                </div>
                <p className="text-xs text-[#8B8B95]">
                  Escalate to human review whenever Supervisor confidence falls below this value.
                </p>
                <input
                  type="range"
                  min={0}
                  max={1}
                  step={0.05}
                  value={confThreshold}
                  onChange={(e) => setConfThreshold(Number(e.target.value))}
                  className="w-full accent-[#F97316]"
                />
              </div>

              <label className="rounded-lg border border-[#26262C] bg-[#1A1A1F] p-4 flex items-center justify-between gap-4 cursor-pointer">
                <div>
                  <p className="text-sm font-medium text-[#F5F5F4]">
                    Require approval for critical findings
                  </p>
                  <p className="text-xs text-[#8B8B95]">
                    Always trigger LangGraph interrupt() on critical security alerts before continuing.
                  </p>
                </div>
                <input
                  type="checkbox"
                  checked={requireCritical}
                  onChange={(e) => setRequireCritical(e.target.checked)}
                  className="w-4 h-4 accent-[#F97316]"
                />
              </label>
            </div>
          )}

          {saveMessage && (
            <div
              className={`rounded-md border px-3 py-2 text-xs ${
                saveMessage.ok
                  ? "border-[#F97316]/35 bg-[#F97316]/10 text-[#FDBA74]"
                  : "border-[#EF4444]/35 bg-[#EF4444]/10 text-[#FCA5A5]"
              }`}
            >
              {saveMessage.text}
            </div>
          )}
        </div>

        {/* Footer */}
        <div className="px-6 py-4 border-t border-[#26262C] bg-[#0C0C0E] flex items-center justify-between gap-3 flex-wrap">
          <span className="text-[11px] font-mono text-[#71717A]">
            Stored in Postgres · No restart needed
          </span>
          <div className="flex items-center gap-2">
            <button type="button" onClick={onClose} className="btn-ghost px-4 py-2 text-xs">
              Close
            </button>
            <button
              type="button"
              disabled={saving || loading || !data}
              onClick={handleSave}
              className="btn-primary inline-flex items-center gap-1.5 px-4 py-2 text-xs"
            >
              <FloppyDisk weight="bold" className="w-3.5 h-3.5" />
              {saving ? "Saving..." : "Save Settings"}
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}
