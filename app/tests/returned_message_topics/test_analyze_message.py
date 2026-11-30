import asyncio
import json

import pytest
from pydantic import ValidationError

from app.features.returned_message_topics.nodes.analyze_message import (
    create_analyze_message_node,
)
from app.features.returned_message_topics.returned_message_topics_schemas import (
    ReturnedMessageAssessment,
    ReturnedMessageSelectedItem,
    ReturnedMessageTopic,
    ReturnedMessageTopicsInput,
)
from app.features.returned_message_topics.returned_message_topics_state import (
    ReturnedMessageTopicsState,
)
from app.shared.llm.model.response import LlmResponse


class FakeLlmClient:
    def __init__(self, content: dict):
        self.content = content
        self.requests = []

    async def generate(self, request):
        self.requests.append(request)
        return LlmResponse(
            content=json.dumps(self.content, ensure_ascii=False),
            model="fake-model",
        )


def make_state() -> ReturnedMessageTopicsState:
    return ReturnedMessageTopicsState(
        execution_id="execution-1",
        tenant_id="tenant-1",
        task_input=ReturnedMessageTopicsInput(
            request_id="request-1",
            user_id="user-1",
            absence_period_id="period-1",
            message_selection_ref="selection-1",
            selected_items=[
                ReturnedMessageSelectedItem(
                    source_item_key="message-2",
                    subject="  배포   일정 확인  ",
                    sequence=1,
                ),
                ReturnedMessageSelectedItem(
                    source_item_key="message-1",
                    subject="배포 일정 회신 요청",
                    sequence=0,
                ),
            ],
        ),
    )


def valid_analysis() -> dict:
    return {
        "topics": [
            {
                "t": "배포 일정",
                "s": "배포 일정 확인과 회신이 필요합니다.",
                "m": [
                    {
                        "id": "message-1",
                        "p": "N",
                        "p_r_y": "일반적인 배포 일정 회신 요청입니다.",
                        "r": True,
                        "r_r_y": "회신 요청이 명시되어 있습니다.",
                        "a": False,
                        "a_r_y": "명시적인 작업 요청이 없습니다.",
                    },
                    {
                        "id": "message-2",
                        "p": "N",
                        "p_r_y": "일반적인 배포 일정 확인 요청입니다.",
                        "r": False,
                        "r_r_y": "명시적인 회신 요청이 없습니다.",
                        "a": True,
                        "a_r_y": "배포 일정 확인을 요청했습니다.",
                    },
                ],
            }
        ],
    }


def test_analyze_message_calls_llm_once_with_json_object_output():
    llm_client = FakeLlmClient(valid_analysis())
    node = create_analyze_message_node(llm_client)
    result = asyncio.run(node(make_state()))

    assert len(llm_client.requests) == 1
    request = llm_client.requests[0]
    assert request.temperature == 0.1
    assert request.max_tokens == 10000
    assert request.response_format == {"type": "json_object"}
    payload = json.loads(request.messages[1].content)
    assert payload["messages"] == [
        {
            "messageRef": "message-1",
            "subject": "배포 일정 회신 요청",
            "sequence": 0,
        },
        {
            "messageRef": "message-2",
            "subject": "배포 일정 확인",
            "sequence": 1,
        },
    ]
    assert result["analysis_result"].topics[0].topic == "배포 일정"
    assert result["analysis_result"].topics[0].messages[0].priority == "NORMAL"


@pytest.mark.parametrize(
    ("code", "priority"),
    [("U", "URGENT"), ("H", "HIGH"), ("N", "NORMAL"), ("L", "LOW"), ("X", "UNKNOWN")],
)
def test_analyze_message_expands_priority_and_preserves_independent_assessments(
    code, priority
):
    response = valid_analysis()
    response["topics"][0]["m"][0]["p"] = code
    result = asyncio.run(create_analyze_message_node(FakeLlmClient(response))(make_state()))
    messages = result["analysis_result"].topics[0].messages
    assert messages[0].model_dump(mode="json") == {
        "message_ref": "message-1",
        "priority": priority,
        "priority_reason": "일반적인 배포 일정 회신 요청입니다.",
        "reply_required": True,
        "reply_reason": "회신 요청이 명시되어 있습니다.",
        "action_required": False,
        "action_reason": "명시적인 작업 요청이 없습니다.",
    }
    assert messages[1].priority == "NORMAL"
    assert messages[1].reply_required is False
    assert messages[1].action_required is True


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("p", "NORMAL"),
        ("p", "Z"),
        ("r", "false"),
        ("a", 1),
        ("p_r_y", ""),
        ("p_r_y", "가" * 51),
        ("r_r_y", "가" * 51),
        ("a_r_y", "가" * 51),
        ("why", "통합 근거"),
    ],
)
def test_analyze_message_rejects_invalid_compact_assessments(field, value):
    response = valid_analysis()
    response["topics"][0]["m"][0][field] = value
    with pytest.raises(ValidationError):
        asyncio.run(create_analyze_message_node(FakeLlmClient(response))(make_state()))


@pytest.mark.parametrize("field", ["p_r_y", "r_r_y", "a_r_y"])
def test_analyze_message_requires_each_separate_reason(field):
    response = valid_analysis()
    del response["topics"][0]["m"][0][field]
    with pytest.raises(ValidationError):
        asyncio.run(create_analyze_message_node(FakeLlmClient(response))(make_state()))


@pytest.mark.parametrize(
    "response",
    [
        {"topics": []},
        {"topics": [{"t": "배포 일정", "s": "일정 확인 요청", "m": []}]},
    ],
)
def test_analyze_message_rejects_empty_results(response):
    with pytest.raises(ValidationError):
        asyncio.run(create_analyze_message_node(FakeLlmClient(response))(make_state()))


def test_analyze_message_rejects_unknown_source_reference():
    response = valid_analysis()
    response["topics"][0]["m"][1]["id"] = "unknown"
    llm_client = FakeLlmClient(response)
    with pytest.raises(ValueError, match="contains unknown message references"):
        asyncio.run(create_analyze_message_node(llm_client)(make_state()))


def test_analyze_message_rejects_missing_source_reference():
    response = valid_analysis()
    response["topics"][0]["m"] = response["topics"][0]["m"][:1]
    llm_client = FakeLlmClient(response)
    with pytest.raises(ValueError, match="is missing message references"):
        asyncio.run(create_analyze_message_node(llm_client)(make_state()))


def test_analyze_message_rejects_duplicate_topic_reference():
    response = valid_analysis()
    response["topics"].append(
        {
            "t": "다른 토픽",
            "s": "중복 검증을 위한 토픽입니다.",
            "m": [response["topics"][0]["m"][0]],
        }
    )
    llm_client = FakeLlmClient(response)
    with pytest.raises(ValueError, match="contains duplicate message references"):
        asyncio.run(create_analyze_message_node(llm_client)(make_state()))


def test_analyze_message_rejects_duplicate_reference_within_topic():
    response = valid_analysis()
    response["topics"][0]["m"][1]["id"] = "message-1"
    with pytest.raises(ValueError, match="contains duplicate message references"):
        asyncio.run(create_analyze_message_node(FakeLlmClient(response))(make_state()))


def test_analysis_rejects_subject_generated_by_llm():
    response = valid_analysis()
    response["topics"][0]["m"][0]["subject"] = "임의로 생성한 제목"
    with pytest.raises(ValidationError):
        asyncio.run(create_analyze_message_node(FakeLlmClient(response))(make_state()))


def test_assessment_rejects_reason_longer_than_50_characters():
    with pytest.raises(ValidationError):
        ReturnedMessageAssessment(
            message_ref="message-1",
            priority="UNKNOWN",
            priority_reason="가" * 51,
            reply_required=False,
            reply_reason="답변 요청이 없습니다.",
            action_required=True,
            action_reason="일정 확인이 필요합니다.",
        )


def test_topic_rejects_empty_messages():
    with pytest.raises(ValidationError):
        ReturnedMessageTopic(topic="배포 일정", summary="일정 확인 요청", messages=[])
