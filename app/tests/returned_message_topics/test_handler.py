import asyncio

import pytest

from app.features.returned_message_topics.execution_service import _success_callback
from app.features.returned_message_topics.returned_message_topics_handler import (
    ReturnedMessageTopicsHandler,
)
from app.features.returned_message_topics.returned_message_topics_schemas import (
    ReturnedMessageSelectedItem,
    ReturnedMessageTopicsInput,
    ReturnedMessageTopicsRequest,
)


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
