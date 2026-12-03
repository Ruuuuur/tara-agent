import type { TraceDetail } from "./types";
export type TraceExperience = { id: string; guidance: string; version?: number; source_trace_id?: string; keywords?: string[]; match_reason?: string };
function record(value: unknown): Record<string, unknown> | undefined {
  return value !== null && typeof value === "object" && !Array.isArray(value) ? value as Record<string, unknown> : undefined;
}
function experiences(value: unknown): TraceExperience[] | undefined {
  if (!Array.isArray(value)) return undefined;
  return value.filter((item): item is TraceExperience => {
    const row = record(item);
    return typeof row?.id === "string" && typeof row?.guidance === "string";
  });
}
export function traceExperienceEvidence(trace: Pick<TraceDetail, "input_data" | "output_data" | "spans">) {
  const root = trace.spans.find(span => span.parent_span_id === null && record(span.input_data)?.conversation_context);
  const context = record(record(root?.input_data)?.conversation_context)
    ?? record(record(trace.input_data)?.conversation_context);
  const loaded = experiences(context?.learned_experiences)
    ?? experiences(record(trace.output_data)?.loaded_experiences);
  const answerSpans = trace.spans.filter(span => span.span_kind === "llm"
    && Object.prototype.hasOwnProperty.call(span.input_data ?? {}, "learned_experiences"));
  return {
    loaded,
    records: (loaded ?? []).map(item => ({ ...item, answerSpanId: answerSpans.find(span =>
      experiences(record(span.input_data)?.learned_experiences)?.some(entry => entry.id === item.id)
    )?.id })),
  };
}
