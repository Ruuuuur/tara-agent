"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import { useLanguage } from "@/components/language-provider";
import { experienceCategory, type ExperienceCategory } from "@/lib/experience-category";
import { conversationHref, sessionFromSearch } from "@/lib/conversation-location";

type Experience = { id: string; guidance: string; feedback: string; source_trace_id: string; keywords: string[]; status: string };
const labels: Record<string, string> = { draft: "待审核", active: "已采用", disabled: "已停用", rejected: "已停用" };
export default function Experiences() {
  const { t } = useLanguage();
  const [category, setCategory] = useState<ExperienceCategory>("active");
  const groups = [{id:"active" as const, name:"已采用"}, {id:"draft" as const, name:"待审核"}, {id:"disabled" as const, name:"已停用"}];
  const [backHref, setBackHref] = useState("/");
  const [items, setItems] = useState<Experience[]>([]);
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState("");
  async function load() {
    const response = await fetch("/api/v1/experiences", { credentials: "include" });
    if (!response.ok) throw new Error(t("无法读取经验，请确认已登录。"));
    setItems(await response.json());
  }
  useEffect(() => { setBackHref(conversationHref(sessionFromSearch(window.location.search))); load().catch(e => setError(String(e))); }, []);
  async function review(id: string, status: string) {
    setBusy(id); setError("");
    try {
      const response = await fetch(`/api/v1/experiences/${id}/review`, { method: "POST", credentials: "include", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ status }) });
      if (!response.ok) { const data = await response.json(); throw new Error(typeof data.detail === "string" ? data.detail : t("操作失败")); }
      await load();
    } catch (e) { setError(e instanceof Error ? e.message : String(e)); } finally { setBusy(null); }
  }
  async function remove(item: Experience) {
    if (!window.confirm(t("删除这条经验？删除后不再展示或用于后续分析，历史分析记录保留。"))) return;
    setBusy(item.id); setError("");
    try {
      const response = await fetch(`/api/v1/experiences/${item.id}`, { method: "DELETE", credentials: "include" });
      if (!response.ok) { const data = await response.json(); throw new Error(typeof data.detail === "string" ? data.detail : t("删除失败")); }
      await load();
    } catch (e) { setError(e instanceof Error ? e.message : String(e)); } finally { setBusy(null); }
  }
  const visibleItems = items.filter(item => experienceCategory(item.status) === category);
  return <main className="experience-management"><Link href={backHref}>{t("← 返回原对话")}</Link><h1>{t("分析经验")}</h1><p className="intro">{t("Agent 从你的反馈中提炼建议。确认内容合适后，直接审核启用。")}</p>
    {error && <p role="alert" className="error">{error}</p>}
    {!items.length && <section className="empty"><h2>{t("还没有经验")}</h2><p>{t("回到对话，在分析回答上方点击“提出改进意见”。提交反馈后，Agent 会自动提炼建议。")}</p><Link href="/">{t("开始一次分析 →")}</Link></section>}
    <nav className="category-tabs" aria-label={t("经验分类")}>{groups.map(group => <button key={group.id} aria-pressed={category === group.id} onClick={() => setCategory(group.id)}>{t(group.name)}<span>{items.filter(item => experienceCategory(item.status) === group.id).length}</span></button>)}</nav>
    {items.length > 0 && visibleItems.length === 0 && <p className="category-empty">{category === "active" ? t("还没有采用的经验，可到“待审核”中确认建议。") : category === "draft" ? t("没有待审核的经验。") : t("没有已停用的经验。")}</p>}
    {visibleItems.map(item => <article key={item.id}><span className="status">{t(labels[item.status] || item.status)}</span><p className="guidance">{item.guidance}</p><div className="actions">
      {item.status !== "active" && <button disabled={busy !== null} className="primary" onClick={() => review(item.id, "active")}>{busy === item.id ? t("正在保存…") : t("审核并启用")}</button>}
      {item.status === "active" ? <button disabled={busy !== null} onClick={() => review(item.id, "disabled")}>{t("停用")}</button> : <button disabled={busy !== null} onClick={() => review(item.id, "disabled")}>{t("不采用")}</button>}
      <button className="delete" disabled={busy !== null} onClick={() => remove(item)}>{t("删除")}</button>
    </div><details><summary>{t("查看来源")}</summary><p>{t("你的反馈：")} {item.feedback}</p><p>{t("适用关键词：")} {item.keywords.join("、")}</p><p>{t("来源记录：")} {item.source_trace_id}</p></details></article>)}
    <p className="footnote">{t("经验仅对你的个人账号生效。人工审核不代表已完成独立效果验证。")}</p>
    <style jsx>{`.experience-management{max-width:840px;margin:0 auto;padding:36px 24px 80px;font:inherit;color:var(--ink)}h1{font-size:26px;font-weight:600;margin:28px 0 12px}.intro,.footnote{color:var(--muted);font-size:14px;line-height:1.8}article,.empty{padding:24px;background:var(--surface);border:1px solid var(--line);border-radius:12px;margin:20px 0}.status{font-size:13px;color:var(--accent-dark);background:var(--accent-soft);padding:5px 9px;border-radius:5px}.guidance{font-size:15px;line-height:1.9;margin:18px 0}.actions{display:flex;gap:10px;flex-wrap:wrap}.actions .delete{margin-left:auto;color:var(--danger);border-color:transparent;background:transparent}.category-tabs{display:flex;gap:6px;border-bottom:1px solid var(--line);margin-top:26px}.category-tabs button{border:0;border-bottom:2px solid transparent;border-radius:0;background:transparent;padding:12px 16px;color:var(--muted)}.category-tabs button[aria-pressed=true]{border-bottom-color:var(--accent);color:var(--accent-dark);font-weight:600}.category-tabs span{margin-left:8px;font-size:12px;background:var(--accent-soft);padding:2px 6px;border-radius:10px}.category-empty{padding:32px 0;color:var(--muted);font-size:14px}button{font:inherit;font-size:14px;border:1px solid var(--line-strong);border-radius:7px;background:white;padding:9px 16px;color:var(--ink);cursor:pointer}button.primary{background:var(--accent);color:white;border-color:var(--accent)}button:disabled{opacity:.5;cursor:default}details{margin-top:18px;color:var(--muted);font-size:13px;line-height:1.8;overflow-wrap:anywhere}summary{cursor:pointer}.error{color:var(--danger)}h2{font-size:18px;font-weight:600}`}</style>
  </main>;
}
