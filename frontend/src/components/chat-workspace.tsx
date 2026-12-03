"use client";

import { ResponseLanguageProvider, useResponseLanguage } from "@/components/response-language-provider";
import { responseLanguage } from "@/lib/response-language";
import { warningMessage } from "@/lib/warning-message";
import { answerUiLabels } from "@/lib/answer-ui-labels";
import { LanguageToggle, useLanguage } from "@/components/language-provider";

import {
  Activity,
  ChartNoAxesCombined,
  AlertTriangle,
  ArrowUp,
  BrainCircuit,
  Check,
  ChevronDown,
  Copy,
  FileText,
  Info,
  LoaderCircle,
  Network,
  UserRound,
} from "lucide-react";
import dynamic from "next/dynamic";
import Link from "next/link";
import { type FormEvent, type ReactNode, useEffect, useMemo, useRef, useState } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";

import { findTables, ResultTableSection } from "@/components/result-table";
import { ArtifactHeading, DataSourceList } from "@/components/artifact-heading";
import { chartKindLabels, chartSummary } from "@/lib/artifact-summary";
import { artifactChoices, type ArtifactChoice } from "@/lib/artifact-presentation";
import { processPresentation } from "@/lib/process-presentation";
import { ConversationNavigation } from "@/components/conversation-navigation";
import { AnswerFeedback } from "@/components/answer-feedback";
import { AvailableData } from "@/components/available-data";
import { ResponseCardGroup, useResponseCard } from "@/components/response-card-group";
import { QuestionSuggestions } from "@/components/question-suggestions";
import { ProjectIntro } from "@/components/project-intro";
import { SessionSidebar } from "@/components/session-sidebar";
import { apiBaseUrl, getSession, readApiError } from "@/lib/api";
import { conversationHref, experiencesHref, sessionFromSearch } from "@/lib/conversation-location";
import { formatDateTime } from "@/lib/format";
import { formatQuotedQuestion, parseQuotedQuestion, quotePreview, type AnswerQuote } from "@/lib/quoted-question";
import type {
  AgentResponse,
  AgentStep,
  AgentStreamEvent,
  ChatMessage,
  SessionDetail,
} from "@/lib/types";

const AnalysisChart = dynamic(
  () => import("@/components/analysis-chart").then((module) => module.AnalysisChart),
  { ssr: false, loading: ChartLoading },
);

function ChartLoading() {
  const { t } = useLanguage();
  return <div className="analysis-chart chart-loading">{t("正在加载图表…")}</div>;
}

type Run = {
  id: string;
  question: string;
  createdAt: string;
  completedAt?: string;
  steps: AgentStep[];
  streamedReasoning: string;
  streamedAnswer: string;
  response?: AgentResponse;
  error?: string;
  historical?: boolean;
  model?: string;
  sources?: string[];
  traceId?: string;
  historyLoadFailed?: boolean;
};

export function ChatWorkspace() {
  const { t } = useLanguage();
  const [question, setQuestion] = useState("");
  const [quote, setQuote] = useState<AnswerQuote | null>(null);
  const [runs, setRuns] = useState<Run[]>([]);
  const [sessionId, setSessionId] = useState<string>();
  const [historyVersion, setHistoryVersion] = useState(0);
  const [loadingSession, setLoadingSession] = useState(false);
  const [busy, setBusy] = useState(false);
  const runSequence = useRef(0);
  const historyRequest = useRef<AbortController | null>(null);
  const followOutput = useRef(true);
  const composerRef = useRef<HTMLTextAreaElement>(null);
  const quoteTooLong = formatQuotedQuestion(question, quote).length > 2000;
  const canSubmit = question.trim().length > 0 && !busy && !loadingSession && !quoteTooLong;
  const latestRun = runs[runs.length - 1];
  const indexedRuns = runs.filter((run) => !run.historyLoadFailed);
  const latestTracedRun = [...runs].reverse().find((run) => run.traceId);
  const currentTraceHref = sessionId && latestTracedRun?.traceId
    ? traceHref(sessionId, latestTracedRun.traceId)
    : undefined;
  const traceIsRunning = Boolean(busy && latestRun?.traceId === latestTracedRun?.traceId);

  useEffect(() => {
    function updateFollowPreference() {
      const remaining = document.documentElement.scrollHeight - window.scrollY - window.innerHeight;
      // 浏览历史后由“回到底部”或新提问明确恢复跟随，程序滚动不重新开启。
      followOutput.current = followOutput.current && remaining < 180;
    }

    window.addEventListener("scroll", updateFollowPreference, { passive: true });
    return () => window.removeEventListener("scroll", updateFollowPreference);
  }, []);

  useEffect(() => {
    // 空会话没有待跟随的回答，避免手机首页和新建对话被拉到底部。
    if (runs.length === 0 || !followOutput.current) {
      return;
    }
    const frame = requestAnimationFrame(() => {
      window.scrollTo({ top: document.documentElement.scrollHeight, behavior: "auto" });
    });
    return () => cancelAnimationFrame(frame);
  }, [runs]);

  useEffect(() => {
    // URL 是当前会话的唯一导航状态；返回或刷新均从持久化消息恢复。
    function restore() {
      const id = sessionFromSearch(window.location.search);
      if (id) void selectSession(id, false);
      else startNewSession(false);
    }
    restore();
    window.addEventListener("popstate", restore);
    return () => { window.removeEventListener("popstate", restore); historyRequest.current?.abort(); };
  }, []);

  function writeSessionLocation(id: string | undefined, push = false) {
    const href = conversationHref(id);
    if (window.location.pathname + window.location.search === href) return;
    if (push) window.history.pushState(window.history.state, "", href);
    else window.history.replaceState(window.history.state, "", href);
  }

  async function submit(nextQuestion: string) {
    const normalized = formatQuotedQuestion(nextQuestion, quote);
    if (!nextQuestion.trim() || normalized.length > 2000 || busy || loadingSession) {
      return;
    }
    // 仅用于当前页面的临时行标识；校内 HTTP 下不能依赖安全上下文 UUID 接口。
    const id = `pending-run-${++runSequence.current}`;
    followOutput.current = true;
    setRuns((current) => [
      ...current,
      {
        id,
        question: normalized,
        createdAt: new Date().toISOString(),
        steps: [],
        streamedReasoning: "",
        streamedAnswer: "",
      },
    ]);
    setQuestion("");
    setQuote(null);
    setBusy(true);

    let pendingDelta = "";
    let pendingEvent: "reasoning_delta" | "answer_delta" | null = null;
    let flushTimer: number | null = null;

    const applyToRun = (event: AgentStreamEvent) => {
      setRuns((current) =>
        current.map((run) => (run.id === id ? applyEvent(run, event) : run)),
      );
    };

    const flushDelta = () => {
      flushTimer = null;
      if (!pendingDelta || !pendingEvent) {
        return;
      }
      const delta = pendingDelta;
      const event = pendingEvent;
      pendingDelta = "";
      pendingEvent = null;
      applyToRun({ event, delta });
    };

    const handleEvent = (event: AgentStreamEvent) => {
      if (event.event === "run_started" && event.session_id) {
        setSessionId(event.session_id);
        writeSessionLocation(event.session_id);
      }
      if (event.event === "complete" || event.event === "error") {
        setHistoryVersion((current) => current + 1);
      }
      if (
        (event.event === "reasoning_delta" || event.event === "answer_delta") &&
        event.delta
      ) {
        if (pendingEvent !== null && pendingEvent !== event.event) {
          if (flushTimer !== null) {
            window.clearTimeout(flushTimer);
          }
          flushDelta();
        }
        pendingEvent = event.event;
        pendingDelta += event.delta;
        if (flushTimer === null) {
          flushTimer = window.setTimeout(flushDelta, 40);
        }
        return;
      }

      if (flushTimer !== null) {
        window.clearTimeout(flushTimer);
      }
      flushDelta();
      applyToRun(event);
    };

    try {
      await streamQuestion(normalized, sessionId, handleEvent);
    } catch (error) {
      const message = error instanceof Error ? error.message : "请求失败";
      setRuns((current) =>
        current.map((run) => (
          run.id === id
            ? { ...run, error: message, completedAt: new Date().toISOString() }
            : run
        )),
      );
    } finally {
      if (flushTimer !== null) {
        window.clearTimeout(flushTimer);
      }
      flushDelta();
      setBusy(false);
    }
  }

  function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    void submit(question);
  }

  function quoteAnswer(selection: string, traceId?: string) {
    setQuote({ text: selection.trim().slice(0, 700), traceId });
    composerRef.current?.focus();
    window.scrollTo({ top: document.documentElement.scrollHeight, behavior: "smooth" });
  }

  function startNewSession(updateLocation = true) {
    historyRequest.current?.abort();
    setLoadingSession(false);
    if (updateLocation) writeSessionLocation(undefined, true);
    followOutput.current = true;
    setSessionId(undefined);
    setRuns([]);
    setQuestion("");
    setQuote(null);
    window.scrollTo({ top: 0, behavior: "auto" });
  }

  function navigateConversation(target: "top" | "bottom" | { id: string }) {
    followOutput.current = target === "bottom";
    if (typeof target === "string") {
      window.scrollTo({
        top: target === "top" ? 0 : document.documentElement.scrollHeight,
        behavior: "auto",
      });
    } else {
      const turn = document.getElementById(`analysis-run-${target.id}`);
      turn?.scrollIntoView({ block: "start", behavior: "auto" });
      turn?.focus({ preventScroll: true });
    }
  }

  function handleSessionsDeleted(sessionIds: string[]) {
    if (sessionId && sessionIds.includes(sessionId)) {
      startNewSession();
    }
  }

  async function selectSession(nextSessionId: string, updateLocation = true) {
    if (updateLocation && (busy || loadingSession || nextSessionId === sessionId)) {
      return;
    }
    historyRequest.current?.abort();
    const controller = new AbortController();
    historyRequest.current = controller;
    setLoadingSession(true);
    followOutput.current = false;
    try {
      const session = await getSession(nextSessionId, controller.signal);
      if (controller.signal.aborted) return;
      if (updateLocation) writeSessionLocation(session.id, true);
      setSessionId(session.id);
      setRuns(runsFromSession(session));
      window.scrollTo({ top: 0, behavior: "auto" });
    } catch (error) {
      if (controller.signal.aborted) return;
      setSessionId(undefined);
      const message = error instanceof Error ? error.message : "无法加载对话";
      setRuns([failedHistoryRun(nextSessionId, message)]);
    } finally {
      if (!controller.signal.aborted) setLoadingSession(false);
    }
  }

  return (
    <div className="app-shell">
      <SessionSidebar
        activeSessionId={sessionId}
        refreshVersion={historyVersion}
        disabled={busy || loadingSession}
        onNewSession={() => startNewSession()}
        onSelectSession={(id) => void selectSession(id)}
        onSessionsDeleted={handleSessionsDeleted}
      />

      <main className={`workspace${!loadingSession && runs.length === 0 ? " workspace-empty" : ""}`}>
        <header className="topbar">
          <div>
            <span className="context-label">Tara Agent</span>
            <h1>{t("海洋数据分析")}</h1>
          </div>
          <div className="topbar-actions">
            <AvailableData />
            <LanguageToggle />
            <a className="topbar-trace-link" href={experiencesHref(sessionId)}>{t("管理经验")}</a>
            {currentTraceHref ? (
            <Link
              className="topbar-trace-link"
              href={currentTraceHref}
              target={traceIsRunning ? "_blank" : undefined}
              rel={traceIsRunning ? "noopener noreferrer" : undefined}
            >
              <Activity size={15} aria-hidden="true" />
              {traceIsRunning ? t("查看实时链路") : t("查看链路")}
            </Link>
            ) : null}
          </div>
        </header>

        <div className={`conversation${!loadingSession && runs.length === 0 ? " conversation-empty" : ""}`} aria-live="polite">
          {loadingSession ? <div className="workspace-loading"><LoaderCircle className="spin" />{t("正在加载对话…")}</div> : null}
          {!loadingSession && runs.length === 0 ? <EmptyState onExample={submit} /> : null}
          {runs.map((run, index) => <AnalysisRun key={run.id} run={run} turn={index + 1} onQuote={quoteAnswer}
 />)}
        </div>

        {!loadingSession && indexedRuns.length > 0 ? (
          <ConversationNavigation key={sessionId ?? "new-session"}
            items={indexedRuns} onNavigate={navigateConversation} />
        ) : null}

        <div className="composer-wrap">
          {quote ? (
            <div className="composer-quote" aria-label={t("已引用此前回答")}>
              <span>{t("已引用此前回答")}: {quotePreview(quote.text, 55)}</span>
              <button type="button" onClick={() => setQuote(null)} aria-label={t("移除引用")}>{t("移除引用")}</button>
            </div>
          ) : null}
          <form className="composer" onSubmit={onSubmit}>
            <textarea
              ref={composerRef}
              value={question}
              onChange={(event) => setQuestion(event.target.value)}
              onKeyDown={(event) => {
                if (event.key === "Enter" && !event.shiftKey) {
                  event.preventDefault();
                  if (canSubmit) {
                    void submit(question);
                  }
                }
              }}
              maxLength={2000}
              rows={2}
              placeholder={quote ? t("输入你的追问…") : t("询问样本、分类群、丰度、多样性或环境关联…")}
              aria-label={t("输入 Tara 数据问题")}
            />
            <button className="send-button" type="submit" disabled={!canSubmit}
              aria-label={busy ? t("分析中") : t("发送")}>
              {busy ? <LoaderCircle className="spin" size={18} /> : <ArrowUp size={18} />}
              <span>{busy ? t("分析中") : t("发送")}</span>
            </button>
          </form>
          {quoteTooLong ? <p className="composer-hint">{t("追问和引用合计不能超过 2000 字，请缩短追问。")}</p> : null}
        </div>
      </main>
    </div>
  );
}

function EmptyState({ onExample }: { onExample: (question: string) => Promise<void> }) {
  const { t } = useLanguage();
  return (
    <section className="empty-state">
      <details className="workspace-intro">
        <summary>{t("5 分钟上手 Tara Agent")}<ChevronDown size={16} aria-hidden="true" /></summary>
        <ProjectIntro variant="workspace" />
      </details>
      <QuestionSuggestions onSelect={onExample} />
    </section>
  );
}

function AnalysisRun({ run, turn, onQuote }: {
  run: Run;
  turn: number;
  onQuote: (selection: string, traceId?: string) => void;
}) {
  const { t } = useLanguage();
  const inProgress = !run.historical && !run.response && !run.error;
  const reasoningActive = inProgress && !run.streamedAnswer;
  const answer = run.response?.answer ?? run.streamedAnswer;
  const analysis = run.response?.route?.kind === "analysis"
    || run.steps.some((step) => step.stage === "execute" || step.stage === "answer");

  return (
    <article className="analysis-run" id={`analysis-run-${run.id}`}
      tabIndex={-1} aria-label={t("第 {0} 轮对话", [turn])}>
      <UserMessage question={run.question} createdAt={run.createdAt} />
      <ResponseLanguageProvider language={responseLanguage(answer || run.streamedReasoning, run.question)}>
      <div className="agent-response">
        <div className={`agent-avatar${inProgress ? " running" : ""}`} aria-hidden="true">
          {inProgress ? <Activity className="analysis-running-icon" size={18} /> : <Network size={17} />}
        </div>
        <div className="agent-message">
          <ResponseCardGroup showControls={!run.historical || Boolean(run.response || answer || run.streamedReasoning)}>
          <div className="response-content">
            {!run.historical || run.response ? (
              <ProcessPanel
                steps={run.steps}
                response={run.response}
                active={inProgress}
                analysis={analysis}
              />
            ) : null}
            {run.streamedReasoning ? (
              <ReasoningPanel reasoning={run.streamedReasoning} active={reasoningActive} />
            ) : null}
            {run.response?.loaded_experiences?.length ? <details className="loaded-experiences"><summary>{t("本轮已加载 {0} 条经验", [run.response.loaded_experiences.length])}</summary><p>{t("已传入模型上下文，不等于工具已执行全部建议。")}</p>{run.response.loaded_experiences.map(item => <p key={item.id}>{item.guidance}</p>)}</details> : null}
            {answer ? (
              <AnswerPanel
                answer={answer}
                active={inProgress}
                analysis={analysis}
                incomplete={run.response?.result.status === "partial"}
                traceId={run.response?.trace_id ?? run.traceId}
                onQuote={onQuote}
              />
            ) : null}
            {run.error ? (
              <div className="request-error"><AlertTriangle size={17} />{t(run.error)}</div>
            ) : null}
            {run.response ? (
              <CompletedArtifacts
                response={run.response}
                question={run.question}
                timestamp={run.completedAt ?? run.createdAt}
              />
            ) : null}
          </div>
          {run.historical && !run.response ? (
            <HistoricalMeta run={run} />
          ) : !run.response ? (
            <div className="message-meta agent-message-meta">
              <time dateTime={run.completedAt ?? run.createdAt}>
                {formatDateTime(run.completedAt ?? run.createdAt)}
              </time>
            </div>
          ) : null}
          </ResponseCardGroup>
        </div>
      </div>
      </ResponseLanguageProvider>
    </article>
  );
}

function UserMessage({ question, createdAt }: { question: string; createdAt: string }) {
  const { t } = useLanguage();
  const quoted = parseQuotedQuestion(question);
  const [copied, setCopied] = useState(false);
  const resetTimer = useRef<number | null>(null);

  useEffect(() => () => {
    if (resetTimer.current !== null) {
      window.clearTimeout(resetTimer.current);
    }
  }, []);

  async function copyQuestion() {
    try {
      await navigator.clipboard.writeText(question);
    } catch {
      return;
    }
    setCopied(true);
    if (resetTimer.current !== null) {
      window.clearTimeout(resetTimer.current);
    }
    resetTimer.current = window.setTimeout(() => setCopied(false), 1_500);
  }

  return (
    <div className="user-turn">
      <div className="user-message-block">
        <div className="user-message">
          {quoted ? <span className="message-quote-chip">{t("引用此前回答")} · {quotePreview(quoted.quote.text, 55)}</span> : null}
          <span>{quoted?.question ?? question}</span>
        </div>
        <div className="message-meta user-message-meta">
          <time dateTime={createdAt}>{formatDateTime(createdAt)}</time>
          <button
            type="button"
            className="copy-message"
            onClick={() => void copyQuestion()}
            aria-label={copied ? t("已复制问题") : t("复制问题")}
            title={copied ? t("已复制") : t("复制问题")}
          >
            {copied ? <Check size={13} /> : <Copy size={13} />}
          </button>
        </div>
      </div>
      <div className="user-avatar" aria-hidden="true"><UserRound size={16} /></div>
    </div>
  );
}

function SourceFiles({ sources }: { sources: string[] }) {
  return <DataSourceList sources={sources} />;
}

function HistoricalMeta({ run }: { run: Run }) {
  const { t } = useLanguage();
  return (
    <footer className="provenance">
      <time dateTime={run.completedAt ?? run.createdAt}>
        {formatDateTime(run.completedAt ?? run.createdAt)}
      </time>
      {run.model ? <span>{t("模型")}{run.model}</span> : null}
      {run.sources && run.sources.length > 0 ? (
        <SourceFiles sources={run.sources} />
      ) : null}
    </footer>
  );
}

type ProcessPanelProps = {
  steps: AgentStep[];
  response?: AgentResponse;
  active: boolean;
  analysis: boolean;
};

function ProcessPanel({ steps, response, active, analysis }: ProcessPanelProps) {
  const { t } = useLanguage();
  const { label } = useResponseLanguage();
  const serializedArguments = useMemo(
    () => response?.tool ? JSON.stringify(response.tool.arguments, null, 2) : "",
    [response],
  );
  return (
    <DisclosureSection
      className={`process-panel${active ? " active" : ""}`}
      icon={active ? <LoaderCircle className="spin" size={16} /> : <Network size={16} />}
      title={analysis ? t("分析过程") : t("处理过程")}
      meta={active ? t("正在进行") : t("{0}{1} 个步骤", [response?.result.status === "partial" ? t("部分完成 · ") : "", steps.length])}
    >
      {steps.length > 0 ? (
        <ol>
          {steps.map(processPresentation).map((step, index) => <li key={`${step.stage}-${index}`}><strong>{label(step.title)}</strong><span>{label(step.detail)}</span></li>)}
        </ol>
      ) : (
        <p className="progress-placeholder">
          {t("正在理解问题")}<span className="progress-dots" aria-hidden="true"><i /><i /><i /></span>
        </p>
      )}
      {response?.tool ? (
        <div className="tool-call">
          <span>{t("调用工具")}</span><code>{response.tool.name}</code>
          <pre>{serializedArguments}</pre>
        </div>
      ) : null}
    </DisclosureSection>
  );
}

function ReasoningPanel({ reasoning, active }: { reasoning: string; active: boolean }) {
  const { t } = useLanguage();
  const [open, setOpen] = useResponseCard(active);
  const contentRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!active || !open) {
      return;
    }
    const content = contentRef.current;
    content?.scrollTo({ top: content.scrollHeight, behavior: "auto" });
  }, [active, open, reasoning]);

  return (
    <details
      className={`response-section reasoning-panel${active ? " active" : ""}`}
      open={open}
      onToggle={(event) => setOpen(event.currentTarget.open)}
    >
      <summary>
        <BrainCircuit size={16} />
        <span>{active ? t("正在思考") : t("模型思考")}</span>
        <small>{active ? t("实时生成") : t("已完成")}</small>
        <ChevronDown size={16} />
      </summary>
      <div className="section-body">
        <div ref={contentRef} className="reasoning-content">
          <ReactMarkdown remarkPlugins={[remarkGfm]}>{reasoning}</ReactMarkdown>
        </div>
      </div>
    </details>
  );
}

function AnswerPanel({
  answer,
  active,
  analysis,
  incomplete,
  traceId,
  onQuote,
}: {
  answer: string;
  active: boolean;
  analysis: boolean;
  incomplete?: boolean;
  traceId?: string;
  onQuote: (selection: string, traceId?: string) => void;
}) {
  const { t } = useLanguage();
  const answerRef = useRef<HTMLDivElement>(null);
  const [selection, setSelection] = useState("");

  function captureSelection() {
    const selected = window.getSelection();
    const container = answerRef.current;
    if (!selected || !container || !selected.anchorNode || !selected.focusNode
      || !container.contains(selected.anchorNode) || !container.contains(selected.focusNode)) {
      setSelection("");
      return;
    }
    setSelection(selected.toString().trim().slice(0, 700));
  }
  return (
    <>
      {!active ? (
        <div className="answer-quote-action">

          <span>{selection ? t("已选中回答片段，可以引用后追问。") : t("选中回答中的文字，再点击引用；未选中时引用回答开头。")}</span>
          <button type="button" onClick={() => { onQuote(selection || answer.slice(0, 700), traceId); setSelection(""); }}>
            {t(selection ? "引用所选内容追问" : "引用这条回答追问")}
          </button>
        </div>
      ) : null}
      {!active && analysis && traceId ? <AnswerFeedback traceId={traceId} /> : null}
      <DisclosureSection
      className="answer-panel"
      icon={<FileText size={16} />}
      title={analysis ? t("分析结论") : t("回答")}
      meta={active ? t("正在生成") : incomplete ? t("部分完成") : t("已完成")}
    >
      <div ref={answerRef} className={active ? "streaming-answer" : undefined}
        onMouseUp={captureSelection} onKeyUp={captureSelection} onTouchEnd={captureSelection}>
        <MarkdownAnswer answer={answer} />
        {active ? <span className="stream-caret" aria-hidden="true" /> : null}
      </div>
      </DisclosureSection>
    </>
  );
}

function MarkdownAnswer({ answer }: { answer: string }) {
  const { language } = useResponseLanguage();
  return (
    <div className="answer-text">
      <ReactMarkdown remarkPlugins={[remarkGfm, [answerUiLabels, { language }]]}>{answer}</ReactMarkdown>
    </div>
  );
}

function OgaHandoff({ response, question }: { response: AgentResponse; question: string }) {
  const { t } = useLanguage();
  const [copied, setCopied] = useState(false);
  const toolName = response.tool?.name ?? "";
  const pfam = question.match(/PF\d{5}/i)?.[0]?.toUpperCase();
  const hasMatouResult = response.sources.some((source) => /MATOU-v1\.5\.(?:metaG|metaT)\.occurrences\.gz/i.test(source));
  const hasFunctionalTool = ["function_study", "function_atlas", "compare_function_signals", "function_environment", "diatom_function_analysis"].includes(toolName);
  const completedFunctionalStep = response.steps.some((step) =>
    /\b(?:function_study|function_atlas|compare_function_signals|function_environment|diatom_function_analysis)\b/.test(step.detail)
    && /完成|completed/i.test(step.title));
  if (!pfam || (!hasMatouResult && !hasFunctionalTool && !completedFunctionalStep)) {
    return null;
  }

  async function copyPfam() {
    try {
      await navigator.clipboard.writeText(pfam!);
      setCopied(true);
    } catch {
      setCopied(false);
    }
  }

  return (
    <section className="oga-handoff" aria-label={t("Ocean Gene Atlas 查询指引")}>
      <strong>{t("在 Ocean Gene Atlas 继续探索")}</strong>
      <p>{t("OGA 支持 Pfam ID，输入框需先选择查询方式。")}</p>
      <div className="oga-actions">
        <button type="button" onClick={() => void copyPfam()}>{copied ? t("已复制") : `${t("复制")} ${pfam}`}</button>
        <a href="https://oga.mio.osupytheas.fr/ocean-gene-atlas/" target="_blank" rel="noopener noreferrer">{t("打开 OGA ↗")}</a>
      </div>
      <ol>
        <li>{t("在 OGA 的 Dataset 中选 MATOUv1+G（DNA）或 MATOUv1+T（RNA）。")}</li>
        <li>{t("点击“❹ or Pfam ID”前的圆形选项，启用旁边的输入框。")}</li>
        <li>{t("粘贴 Pfam 编号，检查参数后点击 Submit。")}</li>
      </ol>
      <p>{t("OGA 会用对应的 HMM 检索所选数据库；两边结果的样本、版本和单位尚未自动核对，请勿直接比较数值。")}</p>
    </section>
  );
}

function CompletedArtifacts({
  response,
  question,
  timestamp,
}: {
  response: AgentResponse;
  question: string;
  timestamp: string;
}) {
  const { t } = useLanguage();
  const { language, label, t: contentText } = useResponseLanguage();
  const [selectedExtras, setSelectedExtras] = useState<string[]>([]);
  const tables = useMemo(() => findTables(response.result, response.sources), [response]);
  const choices = useMemo(() => artifactChoices(response, tables), [response, tables]);
  const displayCharts = useMemo(() => response.charts.map((chart, index) => ({
    ...chart,
    title: choices.find((choice) => choice.kind === "chart" && choice.index === index)?.label ?? chart.title,
  })), [response, choices]);
  const primary = choices.filter((choice) => choice.primary);
  const extras = choices.filter((choice) => !choice.primary);
  const groups = [...new Set(primary.map((choice) => choice.group ?? "核心结果"))];
  function renderArtifact(choice: ArtifactChoice) {
    if (choice.kind === "table") {
      const table = tables[choice.index];
      return <ResultTableSection key={choice.id} label={table.label} rows={table.rows}
        scope={table.scope} sources={table.sources} />;
    }
    const chart = displayCharts[choice.index];
    return (
      <DisclosureSection key={choice.id} className="chart-panel"
        icon={<ChartNoAxesCombined size={18} />}
        title={<ArtifactHeading prefix={choice.resultRole === "intermediate" ? t("【中间步骤结果】") : t("【最终结果】")} title={choice.label} {...chartSummary(chart, response)} />}
        meta={t(chartKindLabels[chart.kind])}>
        <AnalysisChart chart={chart} />
      </DisclosureSection>
    );
  }
  return (
    <>
      <OgaHandoff response={response} question={question} />
      {response.warnings.length > 0 ? (
        <DisclosureSection
          className="notes-panel"
          icon={<Info size={16} />}
          title={t("数据说明")}
          meta={t("{0} 项", [response.warnings.length])}
        >
          <div className="analysis-notes">
            {response.warnings.map((warning, index) => (
              <div key={`${warning.code}-${index}`}>
                <strong>{contentText(warningTitle(warning.code))}</strong>
                <span>{warningMessage(warning, language)}</span>
              </div>
            ))}
          </div>
        </DisclosureSection>
      ) : null}

      {groups.map((group, index) => (
        <section className="core-result-group" key={group} aria-label={label(group)}>
          {group !== "核心结果" ? <h3>{index + 1}. {label(group)}</h3> : null}
          {primary.filter((choice) => (choice.group ?? "核心结果") === group).map(renderArtifact)}
        </section>
      ))}

      <footer className="provenance">
        <time dateTime={timestamp}>{formatDateTime(timestamp)}</time>
        <span>{t("模型")}{response.model}</span>
        {response.tool || response.sources.length > 0 ? (
          <SourceFiles sources={response.sources} />
        ) : null}
      </footer>
      {extras.length > 0 ? (
        <div className="additional-artifacts">
          <p>{primary.length ? t("已展示核心结果。") : t("本轮结果已保留。")}{t("还需查看补充图表或中间步骤？勾选后在下方显示。")}</p>
          <details className="artifact-picker">
            <summary>{t("选择更多结果（")}{extras.length} {t("项")}{selectedExtras.length ? t("，已选 {0} 项", [selectedExtras.length]) : ""}）</summary>
            <div className="artifact-picker-options">
              {extras.map((choice) => (
                <label key={choice.id}>
                  <input type="checkbox" checked={selectedExtras.includes(choice.id)}
                    onChange={(event) => setSelectedExtras((current) => event.target.checked
                      ? [...current, choice.id] : current.filter((id) => id !== choice.id))} />
                  <span>{choice.kind === "chart" ? t("图") : t("表")} · {label(choice.label)}</span>
                </label>
              ))}
            </div>
          </details>
          {selectedExtras.length > 0 ? <button type="button" className="artifact-picker-clear"
            onClick={() => setSelectedExtras([])}>{t("收起所选补充结果")}</button> : null}
          <div className="selected-artifacts">
            {extras.filter((choice) => selectedExtras.includes(choice.id)).map(renderArtifact)}
          </div>
        </div>
      ) : null}
    </>
  );
}

type DisclosureSectionProps = {
  className?: string;
  icon: ReactNode;
  title: ReactNode;
  meta?: string;
  children: ReactNode;
};

function DisclosureSection({ className = "", icon, title, meta, children }: DisclosureSectionProps) {
  const [open, setOpen] = useResponseCard();

  return (
    <details
      className={`response-section ${className}`.trim()}
      open={open}
      onToggle={(event) => setOpen(event.currentTarget.open)}
    >
      <summary>
        {icon}
        <span>{title}</span>
        {meta ? <small>{meta}</small> : null}
        <ChevronDown size={16} />
      </summary>
      <div className="section-body">{children}</div>
    </details>
  );
}

function warningTitle(code: string): string {
  const titles: Record<string, string> = {
    pacific_profile_interpretation: "指标解释",
    pacific_profile_missing: "样本覆盖范围",
    pacific_motu_unknown: "匹配结果",
    pacific_motu_labels: "结果解释",
    sampling_design_differs: "样本覆盖范围",
    expedition_pending: "样本覆盖范围",
    analysis_incomplete: "分析部分完成",
    missing_filter_values_excluded: "缺失值处理",
    missing_environment_values_excluded: "缺失值处理",
    missing_group_values_excluded: "缺失值处理",
    samples_missing_marker_excluded: "样本覆盖范围",
    read_count_is_not_cell_abundance: "指标解释",
    unrarefied_diversity: "计算方法",
    asymptotic_p_value_caution: "统计解释",
    insufficient_samples: "样本量限制",
    constant_input: "统计限制",
    undefined_correlation: "统计限制",
    taxon_not_found: "匹配结果",
    zero_reads_in_analysis_set: "零读数处理",
    zero_read_library: "零读数处理",
  };
  return titles[code] ?? "结果解释";
}

function runsFromSession(session: SessionDetail): Run[] {
  const assistantsByParent = new Map<string, ChatMessage>();
  for (const message of session.messages) {
    if (message.role === "assistant" && message.parent_message_id) {
      assistantsByParent.set(message.parent_message_id, message);
    }
  }

  return session.messages
    .filter((message) => message.role === "user")
    .map((userMessage) => {
      const assistant = assistantsByParent.get(userMessage.id);
      const failed = assistant?.status === "failed";
      const response = assistant?.agent_response ?? undefined;
      return {
        id: userMessage.trace_id ?? userMessage.id,
        question: userMessage.content,
        createdAt: userMessage.created_at,
        completedAt: assistant?.updated_at,
        steps: response?.steps ?? [],
        streamedReasoning: response?.reasoning ?? reasoningFromMessage(assistant),
        streamedAnswer: response?.answer ?? assistant?.content ?? "",
        response,
        error: failed ? errorFromMessage(assistant) : undefined,
        historical: true,
        model: stringMetadata(assistant, "model"),
        sources: stringListMetadata(assistant, "sources"),
        traceId: userMessage.trace_id ?? undefined,
      };
    });
}

function reasoningFromMessage(message?: ChatMessage): string {
  if (!message) {
    return "";
  }
  const part = message.content_parts.find((item) => item.type === "reasoning");
  return part && typeof part.content === "string" ? part.content : "";
}

function errorFromMessage(message?: ChatMessage): string {
  const value = message?.metadata.error_message;
  return typeof value === "string" && value ? value : "本次分析未完成";
}

function stringMetadata(message: ChatMessage | undefined, key: string): string | undefined {
  const value = message?.metadata[key];
  return typeof value === "string" && value ? value : undefined;
}

function stringListMetadata(message: ChatMessage | undefined, key: string): string[] {
  const value = message?.metadata[key];
  if (!Array.isArray(value)) {
    return [];
  }
  return value.filter((item): item is string => typeof item === "string" && item.length > 0);
}

function failedHistoryRun(sessionId: string, message: string): Run {
  const now = new Date().toISOString();
  return {
    id: `history-error-${sessionId}`,
    historyLoadFailed: true,
    question: "加载历史对话",
    createdAt: now,
    completedAt: now,
    steps: [],
    streamedReasoning: "",
    streamedAnswer: "",
    error: message,
    historical: true,
  };
}

function applyEvent(run: Run, event: AgentStreamEvent): Run {
  if (event.event === "run_started" && event.trace_id) {
    return { ...run, traceId: event.trace_id };
  }
  if (event.event === "step" && event.step) {
    return { ...run, steps: [...run.steps, event.step] };
  }
  if (event.event === "answer_delta" && event.delta) {
    return { ...run, streamedAnswer: run.streamedAnswer + event.delta };
  }
  if (event.event === "reasoning_delta" && event.delta) {
    return { ...run, streamedReasoning: run.streamedReasoning + event.delta };
  }
  if (event.event === "complete" && event.response) {
    return {
      ...run,
      response: event.response,
      steps: event.response.steps,
      streamedReasoning: event.response.reasoning,
      streamedAnswer: event.response.answer,
      completedAt: new Date().toISOString(),
    };
  }
  if (event.event === "error") {
    return {
      ...run,
      error: event.error ?? "分析失败",
      completedAt: new Date().toISOString(),
    };
  }
  return run;
}

function traceHref(sessionId: string, traceId: string): string {
  return `/sessions/${encodeURIComponent(sessionId)}/traces/${encodeURIComponent(traceId)}`;
}

async function streamQuestion(
  question: string,
  sessionId: string | undefined,
  onEvent: (event: AgentStreamEvent) => void,
) {
  const response = await fetch(`${apiBaseUrl}/api/v1/chat/stream`, {
    method: "POST",
    headers: { "Content-Type": "application/json", Accept: "text/event-stream" },
    credentials: "include",
    body: JSON.stringify({ question, session_id: sessionId }),
  });
  if (!response.ok) throw await readApiError(response);
  if (!response.body) throw new Error("服务器未返回响应内容，请重试。");

  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  let terminalEventReceived = false;

  function emitBlock(block: string) {
    const data = block
      .split("\n")
      .filter((line) => line.startsWith("data:"))
      .map((line) => line.slice(5).trimStart())
      .join("\n");
    if (!data) {
      return;
    }
    const event = JSON.parse(data) as AgentStreamEvent;
    if (event.event === "complete" || event.event === "error") {
      terminalEventReceived = true;
    }
    onEvent(event);
  }

  while (true) {
    const { done, value } = await reader.read();
    buffer += decoder.decode(value, { stream: !done }).replaceAll("\r\n", "\n");
    const blocks = buffer.split("\n\n");
    buffer = blocks.pop() ?? "";
    for (const block of blocks) {
      emitBlock(block);
    }
    if (done) {
      break;
    }
  }
  if (buffer.trim()) {
    emitBlock(buffer);
  }
  if (!terminalEventReceived) {
    throw new Error("流式响应意外中断，请重试");
  }
}
