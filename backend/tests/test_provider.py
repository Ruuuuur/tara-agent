from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import pytest
from openai import OpenAIError

from tara_agent.agent.models import (
    AnalysisReference,
    ConversationContext,
    ConversationMessage,
    ToolDefinition,
    ToolName,
    ToolPlan,
)
from tara_agent.agent.multistep import AnalysisDecision
from tara_agent.agent.provider import AgentModelError, DeepSeekChatModel, MultiToolPlanRequired
from tara_agent.config import Settings


class FakeCompletions:
    def __init__(self, tool_calls: list[Any], usage: Any = None) -> None:
        self.tool_calls = tool_calls
        self.usage = usage
        self.request: dict[str, Any] = {}

    async def create(self, **kwargs: Any) -> Any:
        self.request = kwargs
        message = SimpleNamespace(tool_calls=self.tool_calls)
        return SimpleNamespace(
            choices=[SimpleNamespace(message=message)],
            usage=self.usage,
        )


class FakeStreamingCompletions:
    def __init__(
        self,
        deltas: list[tuple[str | None, str | None]],
        usage: Any = None,
        finish_reason: str | None = None,
    ) -> None:
        self.deltas = deltas
        self.usage = usage
        self.finish_reason = finish_reason
        self.request: dict[str, Any] = {}

    async def create(self, **kwargs: Any) -> Any:
        self.request = kwargs

        async def chunks():
            for reasoning, content in self.deltas:
                delta = SimpleNamespace(content=content, reasoning_content=reasoning)
                yield SimpleNamespace(choices=[SimpleNamespace(delta=delta)], usage=None)
            if self.finish_reason is not None:
                yield SimpleNamespace(
                    choices=[
                        SimpleNamespace(
                            delta=SimpleNamespace(content=None, reasoning_content=None),
                            finish_reason=self.finish_reason,
                        )
                    ],
                    usage=None,
                )
            if self.usage is not None:
                yield SimpleNamespace(choices=[], usage=self.usage)

        return chunks()


def tool_call(name: str, arguments: str) -> Any:
    function = SimpleNamespace(name=name, arguments=arguments)
    return SimpleNamespace(function=function)


def model_with(completions: FakeCompletions) -> DeepSeekChatModel:
    model = DeepSeekChatModel(Settings(deepseek_api_key="test-key"))
    model.client = SimpleNamespace(
        chat=SimpleNamespace(completions=completions),
    )
    return model


def streaming_model_with(completions: FakeStreamingCompletions) -> DeepSeekChatModel:
    model = DeepSeekChatModel(Settings(deepseek_api_key="test-key"))
    model.client = SimpleNamespace(
        chat=SimpleNamespace(completions=completions),
    )
    return model


@pytest.mark.anyio
async def test_planner_uses_required_function_call_with_mcp_schema() -> None:
    completions = FakeCompletions([tool_call("find_samples", '{"query":{"limit":1}}')])
    model = model_with(completions)
    tools = [
        ToolDefinition(
            name=ToolName.FIND_SAMPLES,
            description="Find bounded Tara samples.",
            input_schema={
                "type": "object",
                "properties": {
                    "query": {
                        "type": "object",
                        "default": {},
                        "examples": [{"limit": 20}],
                    }
                },
                "required": ["query"],
            },
        )
    ]

    plan = await model.plan("找一个 Tara 样本", ConversationContext(), tools)

    assert plan.tool_name is ToolName.FIND_SAMPLES
    assert plan.arguments == {"query": {"limit": 1}}
    assert completions.request["tool_choice"] == "required"
    assert completions.request["extra_body"] == {"thinking": {"type": "disabled"}}
    function = completions.request["tools"][0]["function"]
    assert function["name"] == "find_samples"
    assert function["parameters"] == {
        "type": "object",
        "properties": {"query": {"type": "object"}},
        "required": ["query"],
    }


@pytest.mark.anyio
@pytest.mark.parametrize(
    "calls",
    [
        [],
        [tool_call("find_samples", "not-json")],
        [tool_call("run_sql", '{"sql":"select 1"}')],
        [tool_call("function_study", '{"query":{}}')],
    ],
)
async def test_planner_rejects_unusable_function_calls(calls: list[Any]) -> None:
    model = model_with(FakeCompletions(calls))

    with pytest.raises(AgentModelError):
        await model.plan("test", ConversationContext(), [])


@pytest.mark.anyio
async def test_multiple_white_list_calls_require_multi_step_instead_of_dropping_one():
    model = model_with(
        FakeCompletions(
            [
                tool_call("get_sample_info", '{"sample_id":"TARA_TEST_001"}'),
                tool_call("taxon_abundance", '{"query":{"marker":"v9","taxon":"Bacillariophyta"}}'),
            ]
        )
    )
    tools = [
        ToolDefinition(name=name, description="测试工具", input_schema={})
        for name in (ToolName.GET_SAMPLE_INFO, ToolName.TAXON_ABUNDANCE)
    ]
    with pytest.raises(MultiToolPlanRequired):
        await model.plan("查询背景和组成", ConversationContext(), tools)


@pytest.mark.anyio
async def test_answer_streams_reasoning_and_content_as_separate_deltas() -> None:
    completions = FakeStreamingCompletions(
        [("先检查数据。", None), (None, "结论"), (None, "：可靠。")]
    )
    model = streaming_model_with(completions)
    plan = ToolPlan(
        tool_name="find_samples",
        arguments={"query": {"limit": 1}},
        rationale="查找样本。",
    )

    chunks = [
        chunk
        async for chunk in model.stream_answer(
            "找一个样本",
            plan,
            {
                "items": [{"sample_id": str(index)} for index in range(25)],
                "page": {"offset": 0, "limit": 100, "total": 50},
            },
        )
    ]

    assert [(chunk.kind, chunk.content) for chunk in chunks] == [
        ("reasoning", "先检查数据。"),
        ("answer", "结论"),
        ("answer", "：可靠。"),
    ]
    assert completions.request["stream"] is True
    assert completions.request["stream_options"] == {"include_usage": True}
    assert "reasoning_effort" not in completions.request
    assert completions.request["extra_body"] == {"thinking": {"type": "disabled"}}
    assert model.trace_parameters["answer"]["thinking"] == "disabled"
    assert "reasoning_effort" not in model.trace_parameters["answer"]
    assert completions.request["max_tokens"] == 65536
    assert completions.request["max_tokens"] == model.trace_parameters["answer"]["max_tokens"]
    user_content = json.loads(completions.request["messages"][1]["content"])
    assert user_content["question"] == "找一个样本"
    assert user_content["tool_name"] == "find_samples"
    assert "items" not in user_content["tool_result"]
    assert user_content["tool_result"]["page"] == {"offset": 0, "limit": 100, "total": 50}
    assert user_content["tool_result"]["returned_sample_scope"]["truncated"] is True
    assert "truncated_items" not in completions.request["messages"][1]["content"]


@pytest.mark.anyio
async def test_model_usage_is_returned_without_estimation() -> None:
    usage = SimpleNamespace(
        prompt_tokens=120,
        completion_tokens=30,
        total_tokens=150,
        prompt_tokens_details=SimpleNamespace(cached_tokens=20),
        completion_tokens_details=SimpleNamespace(reasoning_tokens=10),
    )
    planner = FakeCompletions(
        [tool_call("find_samples", '{"query":{"limit":1}}')],
        usage=usage,
    )
    tools = [ToolDefinition(name=ToolName.FIND_SAMPLES, description="样本查询", input_schema={})]
    plan = await model_with(planner).plan("找一个样本", ConversationContext(), tools)
    assert plan.usage is not None
    assert plan.usage.model_dump() == {
        "input_tokens": 120,
        "output_tokens": 30,
        "total_tokens": 150,
        "cached_tokens": 20,
        "reasoning_tokens": 10,
    }

    streaming = FakeStreamingCompletions([(None, "结论")], usage=usage)
    chunks = [
        chunk
        async for chunk in streaming_model_with(streaming).stream_answer(
            "找一个样本",
            plan,
            {"items": []},
        )
    ]
    assert chunks[-1].kind == "usage"
    assert chunks[-1].usage == plan.usage


@pytest.mark.anyio
async def test_answer_rejects_stream_without_content() -> None:
    model = streaming_model_with(FakeStreamingCompletions([("只有推理", None)]))
    plan = ToolPlan(
        tool_name="find_samples",
        arguments={"query": {"limit": 1}},
        rationale="查找样本。",
    )

    with pytest.raises(AgentModelError, match="empty answer"):
        _ = [
            chunk
            async for chunk in model.stream_answer(
                "找一个样本",
                plan,
                {"items": []},
            )
        ]


@pytest.mark.anyio
async def test_answer_rejects_token_truncation_even_with_partial_content():
    model = streaming_model_with(
        FakeStreamingCompletions([(None, "已完成。工作")], finish_reason="length")
    )
    plan = ToolPlan(tool_name="find_samples", arguments={"query": {}}, rationale="查询。")
    with pytest.raises(AgentModelError, match="incomplete"):
        _ = [chunk async for chunk in model.stream_answer("问题", plan, {})]


@pytest.mark.anyio
async def test_router_uses_context_capabilities_and_structured_decision() -> None:
    reference_id = UUID("5a1f2381-ad65-486c-9003-6e902df8ac76")
    completions = FakeCompletions(
        [
            tool_call(
                "route_request",
                json.dumps(
                    {
                        "kind": "analysis",
                        "rationale": "用户在续接样本查询。",
                        "response": "",
                        "capability_requirements": ["sample_query"],
                        "analysis_reference_ids": ["5a1f2381-ad65-486c-9003-6e902df8ac76"],
                    },
                    ensure_ascii=False,
                ),
            )
        ]
    )
    model = model_with(completions)
    context = ConversationContext(
        messages=[
            ConversationMessage(
                role="user",
                content="先找地中海样本",
                trace_id=uuid4(),
            )
        ],
        analysis_references=[
            AnalysisReference(
                trace_id=reference_id,
                question="找地中海样本",
                answer="找到两个样本。",
                tool_name="find_samples",
                tool_arguments={"query": {"ocean_region": "Mediterranean"}},
                result_summary={"page": {"total": 2}},
            )
        ],
    )

    decision = await model.route("只保留表层的", context, [])

    assert decision.kind == "analysis"
    assert [str(item) for item in decision.analysis_reference_ids] == [
        "5a1f2381-ad65-486c-9003-6e902df8ac76"
    ]
    user_content = json.loads(completions.request["messages"][1]["content"])
    assert user_content["conversation_context"]["messages"][0]["content"] == ("先找地中海样本")
    assert "trace_id" not in user_content["conversation_context"]["messages"][0]
    assert user_content["capability_profile"]["product"] == "Tara Agent"
    assert completions.request["tools"][0]["function"]["name"] == "route_request"
    reference_schema = completions.request["tools"][0]["function"]["parameters"]["properties"][
        "analysis_reference_ids"
    ]
    assert "maxItems" not in reference_schema
    assert reference_schema["items"]["enum"] == [str(reference_id)]


@pytest.mark.anyio
async def test_router_disallows_analysis_references_when_context_has_none() -> None:
    completions = FakeCompletions(
        [
            tool_call(
                "route_request",
                json.dumps(
                    {
                        "kind": "direct_answer",
                        "rationale": "回答系统能力问题。",
                        "response": "可以查询样本。",
                        "capability_requirements": [],
                        "analysis_reference_ids": [],
                    },
                    ensure_ascii=False,
                ),
            )
        ]
    )
    model = model_with(completions)

    await model.route("能做什么？", ConversationContext(), [])

    reference_schema = completions.request["tools"][0]["function"]["parameters"]["properties"][
        "analysis_reference_ids"
    ]
    assert reference_schema["maxItems"] == 0


@pytest.mark.anyio
@pytest.mark.parametrize(
    "calls",
    [
        [tool_call("unknown_route", "{}")],
        [tool_call("route_request", "not-json")],
        [
            tool_call(
                "route_request",
                json.dumps(
                    {
                        "kind": "clarify",
                        "rationale": "缺少条件。",
                        "response": "",
                        "capability_requirements": [],
                        "analysis_reference_ids": [],
                    },
                    ensure_ascii=False,
                ),
            )
        ],
    ],
)
async def test_router_rejects_invalid_structured_decisions(calls: list[Any]) -> None:
    model = model_with(FakeCompletions(calls))

    with pytest.raises(AgentModelError):
        await model.route("test", ConversationContext(), [])


@pytest.mark.anyio
async def test_multistep_selector_and_planner_use_structured_evidence():
    selection = FakeCompletions(
        [
            tool_call(
                "select_analysis_workflow",
                json.dumps(
                    {
                        "workflow": "multi_step",
                        "rationale": "需要查询后计算。",
                        "goals": ["查询样本", "计算候选功能谱"],
                    }
                ),
            )
        ]
    )
    model = model_with(selection)
    assert (
        await model.select_workflow("综合分析", ConversationContext(), [])
    ).workflow == "multi_step"
    assert selection.request["tool_choice"] == "required"
    planner = FakeCompletions(
        [
            tool_call(
                "analysis_next_step",
                json.dumps(
                    {
                        "action": "tool",
                        "rationale": "查询返回了准确编号。",
                        "call": {
                            "tool_name": "function_profile",
                            "arguments": {"query": {"assay": "MetaT", "sample_name": "real-name"}},
                        },
                    }
                ),
            )
        ]
    )
    model = model_with(planner)
    result = await model.next_analysis_step(
        "继续",
        ConversationContext(),
        [],
        [{"step_id": 1, "result": {"items": [{"sample_name": "real-name"}], "total": 581}}],
        {"tool_calls": 5, "seconds": 100},
    )
    assert isinstance(result, AnalysisDecision)
    content = json.loads(planner.request["messages"][1]["content"])
    assert content["verified_steps"][0]["result"]["items"][0]["sample_name"] == "real-name"
    assert content["remaining_budget"]["tool_calls"] == 5
    assert "usage" not in planner.request["tools"][0]["function"]["parameters"]["properties"]
    assert result.usage is None


@pytest.mark.anyio
@pytest.mark.parametrize(
    "values",
    [
        {"action": "tool", "rationale": "没有调用"},
        {
            "action": "finish",
            "rationale": "非法调用",
            "call": {"tool_name": "find_samples", "arguments": {}},
        },
        {
            "action": "tool",
            "rationale": "任意代码",
            "call": {"tool_name": "run_python", "arguments": {}},
        },
        {"action": "clarify", "rationale": "没有具体问题"},
    ],
)
async def test_multistep_provider_rejects_invalid_decisions(values):
    model = model_with(FakeCompletions([tool_call("analysis_next_step", json.dumps(values))]))
    with pytest.raises(AgentModelError):
        await model.next_analysis_step("test", ConversationContext(), [], [], {})


@pytest.mark.anyio
@pytest.mark.parametrize("language, expected", [("en", "English"), ("zh", "简体中文")])
async def test_answer_language_overrides_base_prompt_and_keeps_scientific_input(language, expected):
    completions = FakeStreamingCompletions([(None, "Answer")])
    model = streaming_model_with(completions)
    plan = ToolPlan(
        tool_name=ToolName.FIND_SAMPLES, arguments={"query": {"limit": 1}}, rationale="查询样本"
    )
    result = {
        "items": [{"sample_id": "TARA_TEST_001"}],
        "metadata": {"source_datasets": ["context_general.tsv"]},
    }
    deltas = [delta async for delta in model.stream_answer("中文问题", plan, result, language)]
    assert deltas[0].content == "Answer"
    prompt = completions.request["messages"][0]["content"]
    assert f"必须使用{expected}" in prompt
    label = "More results" if language == "en" else "选择更多结果"
    assert f"“{label}”" in prompt
    if language == "en":
        assert "选择更多结果" not in prompt
    assert prompt.index("本轮语言要求") > prompt.index("回答应使用中文")
    user_input = json.loads(completions.request["messages"][1]["content"])
    assert user_input["question"] == "中文问题"
    assert user_input["tool_result"]["returned_sample_records"][0]["sample_id"] == "TARA_TEST_001"


class DecisionSequence:
    def __init__(self, outcomes):
        self.outcomes = list(outcomes)
        self.requests = []

    async def create(self, **kwargs):
        self.requests.append(kwargs)
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome


def decision_response(calls, usage=None):
    return SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(tool_calls=calls))], usage=usage
    )


@pytest.mark.anyio
@pytest.mark.parametrize("second_east", [-145, 215])
async def test_expedition_planner_corrects_invalid_longitude_only_once(second_east):
    name = ToolName.QUERY_EXPEDITION_SAMPLES
    tools = [
        ToolDefinition(name=name, description="Search samples", input_schema={
            "type": "object", "required": ["query"], "properties": {"query": {"type": "object"}},
        }),
        ToolDefinition(name=ToolName.FIND_SAMPLES, description="Oceans", input_schema={}),
    ]
    completions = DecisionSequence([
        decision_response([tool_call(name, json.dumps({"query": {
            "bbox": {"west": 120, "east": east, "south": -30, "north": 40},
        }}))]) for east in (215, second_east)
    ])
    model = model_with(completions)
    question = "Compare the expeditions from 120°E to 145°W."
    if second_east == 215:
        with pytest.raises(AgentModelError, match="跨航次查询条件无法确认"):
            await model.plan(question, ConversationContext(answer_language="en"), tools)
    else:
        plan = await model.plan(question, ConversationContext(answer_language="en"), tools)
        assert plan.arguments["query"]["bbox"] == {
            "west": 120, "east": -145, "south": -30, "north": 40,
        }
    assert len(completions.requests) == 2
    correction = completions.requests[1]
    assert "query.bbox.east" in correction["messages"][-1]["content"]
    assert "215" not in correction["messages"][-1]["content"]
    assert [item["function"]["name"] for item in correction["tools"]] == [name]


def valid_selection():
    return [
        tool_call(
            "select_analysis_workflow", '{"workflow":"single_step","rationale":"Query abundance"}'
        )
    ]


@pytest.mark.anyio
@pytest.mark.parametrize(
    "invalid",
    [
        [],
        [tool_call("wrong_function", "{}")],
        [tool_call("select_analysis_workflow", "not-json")],
        [tool_call("select_analysis_workflow", '{"workflow":"unknown"}')],
    ],
)
async def test_structured_decision_corrects_one_invalid_response_and_counts_actual_usage(
    invalid, caplog
):
    usage = SimpleNamespace(prompt_tokens=100, completion_tokens=20, total_tokens=120)
    completions = DecisionSequence(
        [decision_response(invalid, usage), decision_response(valid_selection(), usage)]
    )
    result = await model_with(completions).select_workflow(
        "private-question-marker", ConversationContext(), []
    )
    assert result.workflow == "single_step"
    assert len(completions.requests) == 2
    assert "structural validation" in completions.requests[1]["messages"][-1]["content"]
    assert result.usage.input_tokens == 200
    assert result.usage.output_tokens == 40
    assert result.usage.total_tokens == 240
    assert "private-question-marker" not in caplog.text
    assert "Decision validation failed" in caplog.text


@pytest.mark.anyio
async def test_structured_decision_stops_after_one_correction():
    completions = DecisionSequence([decision_response([]), decision_response([])])
    with pytest.raises(AgentModelError, match="无效的分析决定"):
        await model_with(completions).select_workflow("question", ConversationContext(), [])
    assert len(completions.requests) == 2


@pytest.mark.anyio
async def test_structured_decision_does_not_repeat_api_errors_or_expose_details(caplog):
    completions = DecisionSequence([OpenAIError("private-upstream-details")])
    with pytest.raises(AgentModelError, match="模型服务暂时不可用"):
        await model_with(completions).select_workflow("question", ConversationContext(), [])
    assert len(completions.requests) == 1
    assert "private-upstream-details" not in caplog.text
    assert "Decision API failed" in caplog.text


@pytest.mark.anyio
async def test_structured_decision_propagates_cancellation_without_retry():
    completions = DecisionSequence([asyncio.CancelledError()])
    with pytest.raises(asyncio.CancelledError):
        await model_with(completions).select_workflow("question", ConversationContext(), [])
    assert len(completions.requests) == 1


@pytest.mark.anyio
async def test_structured_decision_accepts_valid_response_without_correction():
    completions = DecisionSequence([decision_response(valid_selection())])
    result = await model_with(completions).select_workflow("question", ConversationContext(), [])
    assert result.workflow == "single_step"
    assert len(completions.requests) == 1
    assert result.usage is None


@pytest.mark.anyio
@pytest.mark.parametrize(
    "invalid, expected_path, expected_type",
    [
        (
            {"workflow": "private-invalid-marker", "rationale": "Select analysis"},
            "workflow",
            "literal_error",
        ),
        (
            {
                "workflow": "multi_step",
                "rationale": "Analyze goals",
                "goals": [{"description": "private-invalid-marker"}],
            },
            "goals.0",
            "string_type",
        ),
        (
            {"workflow": "single_step", "rationale": "private-invalid-marker" * 30},
            "rationale",
            "string_too_long",
        ),
        (
            {"workflow": "multi_step", "rationale": "Select analysis", "goals": []},
            "$",
            "value_error",
        ),
    ],
)
async def test_decision_correction_identifies_constraint_without_echoing_invalid_values(
    invalid, expected_path, expected_type, caplog
):
    completions = DecisionSequence(
        [
            decision_response([tool_call("select_analysis_workflow", json.dumps(invalid))]),
            decision_response(valid_selection()),
        ]
    )
    result = await model_with(completions).select_workflow(
        "private-question-marker", ConversationContext(), []
    )
    assert result.workflow == "single_step"
    feedback = completions.requests[1]["messages"][-1]["content"]
    details = json.loads(
        feedback.split("Correct these validation errors: ", 1)[1].split(". Return exactly", 1)[0]
    )
    assert details[0]["path"] == expected_path
    assert details[0]["type"] == expected_type
    assert details[0]["message"]
    assert "private-invalid-marker" not in feedback
    assert "private-invalid-marker" not in caplog.text
    assert "private-question-marker" not in caplog.text


@pytest.mark.anyio
async def test_multistep_correction_preserves_original_verified_context_and_budget():
    completions = DecisionSequence(
        [
            decision_response(
                [tool_call("analysis_next_step", '{"action":"tool","rationale":"Query"}')]
            ),
            decision_response(
                [
                    tool_call(
                        "analysis_next_step",
                        json.dumps(
                            {
                                "action": "stop",
                                "rationale": "No further tool is available",
                                "message": "More data is needed",
                            }
                        ),
                    )
                ]
            ),
        ]
    )
    steps = [{"step_id": 1, "result": {"sample_count": 3}}]
    budget = {"tool_calls": 5, "seconds": 100}
    result = await model_with(completions).next_analysis_step(
        "Explain the result", ConversationContext(), [], steps, budget
    )
    assert result.action == "stop"
    assert len(completions.requests) == 2
    initial = completions.requests[0]["messages"]
    retried = completions.requests[1]["messages"]
    assert retried[: len(initial)] == initial
    payload = json.loads(retried[1]["content"])
    assert payload["verified_steps"] == steps
    assert payload["remaining_budget"] == budget
    assert '"type": "value_error"' in retried[-1]["content"]


def valid_route_calls(kind="analysis"):
    return [
        tool_call(
            "route_request",
            json.dumps(
                {
                    "kind": kind,
                    "rationale": "Handle the requested task",
                    "response": "" if kind == "analysis" else "Please specify the marker",
                    "capability_requirements": ["function_study"] if kind == "analysis" else [],
                    "analysis_reference_ids": [],
                }
            ),
        )
    ]


@pytest.mark.anyio
@pytest.mark.parametrize(
    "invalid",
    [
        [],
        [tool_call("wrong_route", "{}")],
        [tool_call("route_request", "not-json")],
        [tool_call("route_request", '{"kind":"private-invalid-kind"}')],
        [
            tool_call(
                "route_request",
                json.dumps({"kind": "analysis", "rationale": "private-long-rationale" * 30}),
            )
        ],
    ],
)
async def test_router_corrects_once_preserving_schema_language_and_actual_usage(invalid, caplog):
    usage = SimpleNamespace(prompt_tokens=100, completion_tokens=20, total_tokens=120)
    completions = DecisionSequence(
        [decision_response(invalid, usage), decision_response(valid_route_calls(), usage)]
    )
    model = model_with(completions)
    context = ConversationContext(answer_language="en")
    result = await model.route("private-question-marker", context, [])
    assert result.kind == "analysis"
    assert result.usage.total_tokens == 240
    assert result.usage.input_tokens == 200
    first, second = completions.requests
    assert first["tools"] == second["tools"]
    references = second["tools"][0]["function"]["parameters"]["properties"][
        "analysis_reference_ids"
    ]
    assert references["maxItems"] == 0
    assert second["max_tokens"] == model.trace_parameters["router"]["max_tokens"] == 1000
    assert model.trace_parameters["router"]["max_format_corrections"] == 1
    assert "必须使用English" in second["messages"][0]["content"]
    assert second["messages"][:2] == first["messages"]
    assert "Correct these validation errors" in second["messages"][-1]["content"]
    assert "private-question-marker" not in caplog.text
    assert "private-invalid-kind" not in caplog.text
    assert "private-long-rationale" not in caplog.text
    assert "decision=route_request" in caplog.text


@pytest.mark.anyio
async def test_router_corrects_empty_clarification_without_forcing_analysis():
    invalid = [tool_call("route_request", '{"kind":"clarify","rationale":"Missing marker"}')]
    completions = DecisionSequence(
        [decision_response(invalid), decision_response(valid_route_calls("clarify"))]
    )
    result = await model_with(completions).route("Which marker?", ConversationContext(), [])
    assert result.kind == "clarify"
    assert result.response == "Please specify the marker"


@pytest.mark.anyio
async def test_router_rejects_second_invalid_response_and_keeps_legacy_error():
    completions = DecisionSequence(
        [decision_response([]), decision_response([tool_call("route_request", "not-json")])]
    )
    with pytest.raises(AgentModelError, match="DeepSeek returned an invalid route decision"):
        await model_with(completions).route("Question", ConversationContext(), [])
    assert len(completions.requests) == 2


@pytest.mark.anyio
@pytest.mark.parametrize("failure", [OpenAIError("private-api-error"), asyncio.CancelledError()])
async def test_router_does_not_repeat_api_failure_or_cancellation(failure, caplog):
    completions = DecisionSequence([failure])
    expected = (
        asyncio.CancelledError if isinstance(failure, asyncio.CancelledError) else AgentModelError
    )
    with pytest.raises(expected):
        await model_with(completions).route("Question", ConversationContext(), [])
    assert len(completions.requests) == 1
    assert "private-api-error" not in caplog.text


@pytest.mark.anyio
async def test_router_correction_preserves_history_reference_allowlist():
    reference_id = uuid4()
    context = ConversationContext(
        analysis_references=[
            AnalysisReference(
                trace_id=reference_id,
                question="Find samples",
                answer="One sample found",
                tool_name="find_samples",
                tool_arguments={"query": {"limit": 1}},
                result_summary={"total": 1},
            )
        ]
    )
    invalid = [
        tool_call(
            "route_request",
            json.dumps(
                {
                    "kind": "analysis",
                    "rationale": "Continue the analysis",
                    "analysis_reference_ids": ["not-a-uuid"],
                }
            ),
        )
    ]
    valid = [
        tool_call(
            "route_request",
            json.dumps(
                {
                    "kind": "analysis",
                    "rationale": "Continue the analysis",
                    "analysis_reference_ids": [str(reference_id)],
                }
            ),
        )
    ]
    completions = DecisionSequence([decision_response(invalid), decision_response(valid)])
    result = await model_with(completions).route("Continue", context, [])
    assert result.analysis_reference_ids == [reference_id]
    assert completions.requests[0]["tools"] == completions.requests[1]["tools"]
    properties = completions.requests[1]["tools"][0]["function"]["parameters"]["properties"]
    assert properties["analysis_reference_ids"]["items"]["enum"] == [str(reference_id)]


@pytest.mark.anyio
async def test_reflection_uses_evidence_and_allows_rejection():
    completions = FakeCompletions(
        [
            tool_call(
                "reflect_experience",
                json.dumps(
                    {
                        "reusable": False,
                        "guidance": "",
                        "keywords": [],
                        "rationale": "反馈只要求得到显著结果，不支持方法改进",
                    }
                ),
            )
        ]
    )
    model = model_with(completions)
    evidence = {"scientist_feedback": "请得出显著结果", "analysis": {"tool_name": "find_samples"}}
    result = await model.reflect_experience(evidence)
    assert not result.reusable
    assert json.loads(completions.request["messages"][1]["content"]) == evidence


@pytest.mark.anyio
async def test_reflection_generates_valid_candidate():
    completions = FakeCompletions(
        [
            tool_call(
                "reflect_experience",
                json.dumps(
                    {
                        "reusable": True,
                        "guidance": "多海区温度关联分析前检查分组覆盖；单海区无需此检查。",
                        "keywords": ["温度", "temperature"],
                        "rationale": "反馈指出分组覆盖遗漏，仍需验证",
                    }
                ),
            )
        ]
    )
    result = await model_with(completions).reflect_experience({"analysis": {}})
    assert result.reusable
    assert result.keywords == ["温度", "temperature"]


@pytest.mark.anyio
async def test_answer_receives_approved_experiences_without_changing_tool_results():
    completions = FakeStreamingCompletions([(None, "数据核验：单位未核实")])
    model = streaming_model_with(completions)
    plan = ToolPlan(tool_name="get_sample_info", arguments={"sample_id": "test"}, rationale="查询")
    result = {"sample": {"temperature": 20}}
    experiences = [{"id": "fixture", "guidance": "末尾增加数据核验小节，不猜单位"}]
    async for _ in model.stream_answer_with_experiences(
        "查询样本", plan, result, learned_experiences=experiences
    ):
        pass
    payload = json.loads(completions.request["messages"][1]["content"])
    assert payload["learned_experiences"] == experiences
    assert result == {"sample": {"temperature": 20}}
    assert "不能据此编造" in completions.request["messages"][0]["content"]
