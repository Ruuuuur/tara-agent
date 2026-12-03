import assert from "node:assert/strict";
import { test } from "node:test";
import { traceExperienceEvidence } from "../src/lib/trace-experiences";
import type { TraceSpan } from "../src/lib/types";
const rule = {id:"experience-a", guidance:"检查单位",match_reason:"source_task"};
const span = (value: Partial<TraceSpan>) => value as TraceSpan;
test("finds context in root span rather than top-level request and verifies model delivery", () => {
  const result=traceExperienceEvidence({input_data:{question:"查询样本"},output_data:null,spans:[
    span({id:"root",parent_span_id:null,input_data:{conversation_context:{learned_experiences:[rule]}}}),
    span({id:"answer",parent_span_id:"node",span_kind:"llm",input_data:{learned_experiences:[rule]}}),
  ]});
  assert.equal(result.records[0].guidance,"检查单位");
  assert.equal(result.records[0].answerSpanId,"answer");
});
test("does not equate loading with model delivery", () => {
  const result=traceExperienceEvidence({input_data:null,output_data:{loaded_experiences:[rule]},spans:[]});
  assert.equal(result.records.length,1);
  assert.equal(result.records[0].answerSpanId,undefined);
});
test("distinguishes no experience from missing historical evidence", () => {
  assert.equal(traceExperienceEvidence({input_data:null,output_data:null,spans:[]}).loaded,undefined);
  assert.deepEqual(traceExperienceEvidence({input_data:{conversation_context:{learned_experiences:[]}},output_data:null,spans:[]}).loaded,[]);
});
