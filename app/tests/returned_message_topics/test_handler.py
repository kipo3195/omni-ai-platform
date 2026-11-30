import asyncio
import json

import pytest

from app.features.returned_message_topics.execution_service import _success_callback
from app.features.returned_message_topics.returned_message_topics_graph import (
    create_returned_message_topics_graph,
)
from app.features.returned_message_topics.returned_message_topics_handler import (
    ReturnedMessageTopicsHandler,
)
from app.features.returned_message_topics.returned_message_topics_schemas import (
    ReturnedMessageSelectedItem,
    ReturnedMessageTopicsInput,
    ReturnedMessageTopicsRequest,
)
from app.shared.llm.model.response import LlmResponse


class FakeRunner:
    async def ainvoke(self, state):
        return {
            "analysis_result": {
                "topics": [
                    {
                        "topic": "운영 점검",
                        "summary": "운영 점검 체크리스트 업데이트 요청입니다.",
                        "messages": [
                            {
                                "message_ref": "message-1",
                                "priority": "HIGH",
                                "priority_reason": "마감이 명시된 요청입니다.",
                                "reply_required": False,
                                "reply_reason": "명시적인 회신 요청이 없습니다.",
                                "action_required": True,
                                "action_reason": "체크리스트 업데이트 요청입니다.",
                            }
                        ],
                    }
                ],
            }
        }


@pytest.mark.parametrize(
    "subject",
    ["운영 점검 체크리스트 업데이트 요청", "  운영   점검  ", "", None],
)
def test_handler_adds_generated_at_and_original_subject_to_analysis_result(subject):
    task_input = ReturnedMessageTopicsInput(
        request_id="request-1",
        user_id="user-1",
        absence_period_id="period-1",
        message_selection_ref="selection-1",
        selected_items=[
            ReturnedMessageSelectedItem(
                source_item_key="message-1",
                subject=subject,
                sequence=0,
            )
        ],
    )
    result = asyncio.run(
        ReturnedMessageTopicsHandler(FakeRunner()).execute(
            execution_id="execution-1",
            tenant_id="tenant-1",
            task_input=task_input,
        )
    )

    assert result.topics[0].messages[0].message_ref == "message-1"
    assert result.topics[0].messages[0].subject == subject
    assert result.model_dump(mode="json")["topics"][0]["messages"][0]["subject"] == subject
    assert result.generated_at.tzinfo is not None

    request = ReturnedMessageTopicsRequest(
        execution_id="execution-1",
        tenant_id="tenant-1",
        task_type="RETURNED_MESSAGE_TOPICS",
        contract_version=2,
        input=task_input,
    )
    callback = _success_callback(request, result)
    assert callback["result"]["topics"][0]["messages"][0]["subject"] == subject
    assert "messageAssessments" not in callback["result"]
    message = callback["result"]["topics"][0]["messages"][0]
    assert message["replyRequired"] is False
    assert message["replyReason"] == "명시적인 회신 요청이 없습니다."
    assert message["actionRequired"] is True
    assert message["actionReason"] == "체크리스트 업데이트 요청입니다."


def test_handler_matches_subjects_by_reference_when_assessments_are_reordered():
    class ReorderedRunner(FakeRunner):
        async def ainvoke(self, state):
            result = await super().ainvoke(state)
            assessment = result["analysis_result"]["topics"][0]["messages"][0]
            result["analysis_result"]["topics"][0]["messages"] = [
                {**assessment, "message_ref": "message-2"},
                assessment,
            ]
            return result

    result = asyncio.run(
        ReturnedMessageTopicsHandler(ReorderedRunner()).execute(
            execution_id="execution-1",
            tenant_id="tenant-1",
            task_input=ReturnedMessageTopicsInput(
                request_id="request-1",
                user_id="user-1",
                absence_period_id="period-1",
                message_selection_ref="selection-1",
                selected_items=[
                    ReturnedMessageSelectedItem(
                        source_item_key="message-1", subject="첫 번째 제목", sequence=0
                    ),
                    ReturnedMessageSelectedItem(
                        source_item_key="message-2", subject="두 번째 제목", sequence=1
                    ),
                ],
            ),
        )
    )
    assert [(item.message_ref, item.subject) for item in result.topics[0].messages] == [
        ("message-2", "두 번째 제목"),
        ("message-1", "첫 번째 제목"),
    ]


def test_compact_llm_output_preserves_v2_result_and_callback_contract():
    class CompactLlmClient:
        async def generate(self, request):
            return LlmResponse(
                content=json.dumps({
                    "topics": [{
                        "t": "운영 점검",
                        "s": "체크리스트 업데이트 및 회신 요청",
                        "m": [{
                            "id": "message-1",
                            "p": "H",
                            "p_r_y": "마감이 명시된 중요 요청",
                            "r": True,
                            "r_r_y": "결과 회신을 명시적으로 요청",
                            "a": True,
                            "a_r_y": "체크리스트 업데이트를 요청",
                        }],
                    }],
                }, ensure_ascii=False)
            )

    task_input = ReturnedMessageTopicsInput(
        request_id="request-1",
        user_id="user-1",
        absence_period_id="period-1",
        message_selection_ref="selection-1",
        selected_items=[ReturnedMessageSelectedItem(
            source_item_key="message-1",
            subject="  중요: 오늘까지 체크리스트 업데이트 및 결과 회신 요청  ",
            sequence=0,
        )],
    )
    result = asyncio.run(
        ReturnedMessageTopicsHandler(
            create_returned_message_topics_graph(CompactLlmClient())
        ).execute(
            execution_id="execution-1", tenant_id="tenant-1", task_input=task_input
        )
    )
    expected_message = {
        "message_ref": "message-1",
        "subject": task_input.selected_items[0].subject,
        "priority": "HIGH",
        "priority_reason": "마감이 명시된 중요 요청",
        "reply_required": True,
        "reply_reason": "결과 회신을 명시적으로 요청",
        "action_required": True,
        "action_reason": "체크리스트 업데이트를 요청",
    }
    assert result.model_dump(mode="json") == {
        "topics": [{
            "topic": "운영 점검",
            "summary": "체크리스트 업데이트 및 회신 요청",
            "messages": [expected_message],
        }],
        "generated_at": result.generated_at.isoformat().replace("+00:00", "Z"),
    }
    callback = _success_callback(
        ReturnedMessageTopicsRequest(
            execution_id="execution-1", tenant_id="tenant-1",
            task_type="RETURNED_MESSAGE_TOPICS", contract_version=2, input=task_input,
        ),
        result,
    )
    assert callback == {
        "tenantId": "tenant-1", "userId": "user-1", "executionId": "execution-1",
        "taskType": "RETURNED_MESSAGE_TOPICS", "contractVersion": 2,
        "status": "SUCCEEDED",
        "result": {
            "topics": [{
                "topic": "운영 점검",
                "summary": "체크리스트 업데이트 및 회신 요청",
                "messages": [{
                    "messageRef": "message-1", "subject": expected_message["subject"],
                    "priority": "HIGH", "priorityReason": expected_message["priority_reason"],
                    "replyRequired": True, "replyReason": expected_message["reply_reason"],
                    "actionRequired": True, "actionReason": expected_message["action_reason"],
                }],
            }],
            "generatedAt": result.generated_at.isoformat().replace("+00:00", "Z"),
        },
    }
