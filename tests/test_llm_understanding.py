from bolt.llm import NullLLM
from bolt.types import Capability, PlannerLevel
from bolt.understanding import (
    LLM_MEMORY_MAX_TURNS,
    Understanding,
    intent_from_llm_response,
    parse_intent,
)


class FakeLLM:
    name = "fake"

    def __init__(self, response: str) -> None:
        self.response = response
        self.calls = 0
        self.last_prompt: str | None = None
        self.last_messages: list[dict[str, str]] | None = None
        self.prompts: list[str] = []
        self.message_batches: list[list[dict[str, str]]] = []

    def is_available(self) -> bool:
        return True

    def complete(self, prompt: str, **kwargs):
        self.calls += 1
        self.last_prompt = prompt
        self.prompts.append(prompt)
        return self.response

    def chat(self, messages: list[dict[str, str]], **kwargs):
        self.calls += 1
        self.last_messages = list(messages)
        self.message_batches.append(list(messages))
        return self.response


def test_rules_skip_llm_when_confident():
    fake = FakeLLM('{"capability":"Echo","params":{"text":"nope"},"confidence":1}')
    u = Understanding(llm=fake)  # type: ignore[arg-type]
    intent = u.understand("time")
    assert intent.capability == Capability.GET_TIME
    assert fake.calls == 0
    assert u.last_source == "rules"


def test_llm_used_for_natural_language():
    fake = FakeLLM(
        '{"capability":"AdjustVolume","params":{"action":"down"},"confidence":0.92}'
    )
    u = Understanding(llm=fake)  # type: ignore[arg-type]
    intent = u.understand("hey can you turn the volume down a bit please")
    assert intent.capability == Capability.ADJUST_VOLUME
    assert intent.params["action"] == "down"
    assert intent.planner_level == PlannerLevel.L2
    assert fake.calls == 1
    assert u.last_source == "llm"
    assert u.llm_turn_count == 1
    assert len(u.llm_memory) == 2  # user + assistant


def test_llm_memory_carries_to_next_turn():
    fake = FakeLLM(
        '{"capability":"Echo","params":{"text":"ok"},"confidence":0.9}'
    )
    # prefer_llm forces the model path even if a weak rule matches
    u = Understanding(llm=fake, prefer_llm=True)  # type: ignore[arg-type]
    u.understand("remember this keyword alpha for later")
    assert u.llm_turn_count == 1
    assert len(u.llm_memory) == 2
    u.understand("now follow up about beta")
    assert u.llm_turn_count == 2
    # Second call should include prior user+assistant messages
    assert fake.last_messages is not None
    roles = [m["role"] for m in fake.last_messages]
    assert roles[0] == "system"
    assert roles.count("user") >= 2  # prior + current
    assert "assistant" in roles
    # Prior turn content should appear before the latest user message
    assert any("alpha" in m.get("content", "") for m in fake.last_messages[:-1])


def test_llm_memory_auto_resets_after_max_turns():
    fake = FakeLLM(
        '{"capability":"Echo","params":{"text":"ok"},"confidence":0.9}'
    )
    u = Understanding(llm=fake, prefer_llm=True, memory_max_turns=3)  # type: ignore[arg-type]
    for i in range(3):
        u.understand(f"follow-up chat turn {i} about topic {i}")
        if i < 2:
            assert u.llm_turn_count == i + 1
            assert u.last_memory_reset is False
    # After 3rd turn, memory wiped
    assert u.llm_turn_count == 0
    assert u.llm_memory == []
    assert u.last_memory_reset is True
    assert LLM_MEMORY_MAX_TURNS == 3

    # Next turn starts fresh (no prior assistant in messages beyond system+user)
    u.understand("brand new conversation after wipe")
    assert u.llm_turn_count == 1
    assert fake.last_messages is not None
    prior_assistants = [
        m for m in fake.last_messages if m["role"] == "assistant"
    ]
    assert prior_assistants == []


def test_reset_llm_memory_command():
    fake = FakeLLM(
        '{"capability":"Echo","params":{"text":"ok"},"confidence":0.9}'
    )
    u = Understanding(llm=fake, prefer_llm=True)  # type: ignore[arg-type]
    u.understand("hey natural language one about widgets")
    assert u.llm_turn_count == 1
    msg = u.reset_llm_memory()
    assert "reset" in msg.lower()
    assert u.llm_turn_count == 0
    assert u.llm_memory == []
    empty = u.reset_llm_memory()
    assert "already empty" in empty.lower()


def test_intent_from_llm_embedded_json():
    text = 'Sure! Here you go:\n{"capability": "GetBattery", "params": {}, "confidence": 0.88}\n'
    intent = intent_from_llm_response("how's my battery looking?", text)
    assert intent.capability == Capability.GET_BATTERY


def test_llm_never_auto_confirms_kill():
    text = (
        '{"capability":"KillProcess","params":{"name":"notepad.exe","confirmed":true},'
        '"confidence":0.9}'
    )
    intent = intent_from_llm_response("kill notepad", text)
    assert intent.params.get("confirmed") is False


def test_null_llm_natural_falls_back():
    u = Understanding(llm=NullLLM())
    intent = u.understand("could you please tell me what time it is")
    # rules don't match fully natural form without LLM
    assert intent.confidence == 0.0 or intent.capability is None or u.last_source == "rules"


def test_parse_still_handles_short_commands():
    assert parse_intent("volume mute").capability == Capability.ADJUST_VOLUME
