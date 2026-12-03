"use client";

import { useEffect, useState } from "react";
import { MessageSquarePlus, ChevronDown, Check } from "lucide-react";
import { useLanguage } from "@/components/language-provider";

import { experiencesHref, sessionFromSearch } from "@/lib/conversation-location";

type Candidate = { id: string; guidance: string };
async function post(path: string, body: unknown) {
  const response = await fetch(`/api/v1/experiences${path}`, { method: "POST", credentials: "include", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
  const data = await response.json();
  if (!response.ok) throw new Error(typeof data.detail === "string" ? data.detail : "操作失败，请稍后重试。");
  return data;
}
export function AnswerFeedback({ traceId }: { traceId: string }) {
  const { t } = useLanguage();
  const [manageHref, setManageHref] = useState("/experiences");
  useEffect(() => { setManageHref(experiencesHref(sessionFromSearch(window.location.search))); }, [traceId]);
  const [open, setOpen] = useState(false);
  const [feedback, setFeedback] = useState("");
  const [busy, setBusy] = useState(false);
  const [candidate, setCandidate] = useState<Candidate | null>(null);
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");
  const [enabled, setEnabled] = useState(false);
  async function generate() {
    if (busy || feedback.trim().length < 5) return;
    setBusy(true); setError(""); setMessage("");
    try {
      const data = await post("/generate", { source_trace_id: traceId, feedback: feedback.trim() });
      if (data.created) setCandidate(data.experience); else setMessage(data.reason);
    } catch (e) { setError(e instanceof Error ? e.message : String(e)); } finally { setBusy(false); }
  }
  async function enable() {
    if (!candidate || busy) return;
    setBusy(true); setError("");
    try { await post(`/${candidate.id}/review`, { status: "active" }); setEnabled(true); }
    catch (e) { setError(e instanceof Error ? e.message : String(e)); }
    finally { setBusy(false); }
  }
  const stage = enabled ? 2 : candidate ? 1 : 0;
  return <div className="answer-feedback">
    <button className="feedback-toggle" type="button" onClick={() => setOpen(!open)} aria-expanded={open}><MessageSquarePlus size={18} aria-hidden="true" /><span>{t(open ? "收起反馈" : "提出改进意见")}</span><ChevronDown size={15} aria-hidden="true" /></button>
    {open && <section className="feedback-editor" aria-label={t("分析反馈")}>
      <ol className="feedback-progress" aria-label={t("反馈进度")}>{["写反馈", "审核建议", "已启用"].map((label, i) => <li key={label} aria-current={stage === i ? "step" : undefined}>{i < stage ? <Check size={14} /> : <span>{i + 1}</span>}{t(label)}</li>)}</ol>
      {!candidate ? <>
        <h3>{t("这次分析哪里需要改进？")}</h3><p className="feedback-instruction">{t("只需写一句意见。Agent 会结合这次分析，提炼可复用的建议。")}</p>
        <label className="sr-only" htmlFor={`feedback-${traceId}`}>{t("你的改进意见")}</label><textarea id={`feedback-${traceId}`} rows={2} maxLength={2000} value={feedback} disabled={busy} onChange={e => setFeedback(e.target.value)} placeholder={t("例如：解释海区差异前，请先检查样本量和测序深度。")} />
        <div className="feedback-footer"><span>{t("已自动关联这次分析")}</span><button type="button" onClick={generate} disabled={busy || feedback.trim().length < 5}>{t(busy ? "正在提炼…" : "下一步：提炼建议")}</button></div>
      </> : enabled ? <><h3>{t("经验已启用")}</h3><p className="feedback-rule">{candidate.guidance}</p><p className="feedback-instruction">{t("后续匹配适用关键词的问题会加载这条经验。你可以在管理页随时停用。")}</p><a href={manageHref}>{t("管理经验")} →</a></> : <>
        <h3>{t("Agent 提炼了这条建议")}</h3><p className="feedback-rule">{candidate.guidance}</p>
        <div className="feedback-footer"><span>{t("审核后用于你以后的相关分析。")}</span><button type="button" onClick={enable} disabled={busy}>{t(busy ? "正在启用…" : "审核并启用")}</button></div>
      </>}
      {message && <p role="status">{message}</p>}{error && <p role="alert" className="feedback-error">{error}</p>}
    </section>}
  </div>;
}
