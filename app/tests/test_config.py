from dataclasses import replace

from app.core.config import Settings


def test_settings_read_environment_when_instantiated(monkeypatch):
    monkeypatch.setenv("TRENDING_TOPIC_EVALUATION_LLM_MODEL", "topic-test-model")
    monkeypatch.setenv("RETURNED_MESSAGE_WORKER_COUNT", "4")

    settings = Settings()

    assert settings.trending_topic_evaluation_llm_model == "topic-test-model"
    assert settings.returned_message_worker_count == 4
    changed = replace(settings, trending_topic_evaluation_llm_model="other")
    assert changed.trending_topic_evaluation_llm_model == "other"
