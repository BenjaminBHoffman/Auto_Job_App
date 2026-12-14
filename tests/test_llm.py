"""Model calls: fallback lists, strict schemas, JSON replies, and the local backend (§6.2, §6.4, NFR-7.1, NFR-3.3)."""

from __future__ import annotations

import copy
import json
import os
import unittest
from dataclasses import dataclass, field
from typing import Any
from unittest import mock

from assistant.core.llm import (
    LLM,
    Completion,
    LLMError,
    LocalBackend,
    Message,
    ModelUnavailable,
    PlanLimitReached,
    Request,
    parse_json_object,
    strict,
)
from assistant.core.modelref import ModelRef
from assistant.core.telemetry import Telemetry, Usage
from tests.helpers import StandIn, TempDirTestCase, free_port

# Pydantic v2's documented output for `class Slot(BaseModel): name: str; value: str` and
# `class Intent(BaseModel): action: str; slots: list[Slot]; say: str`.
INTENT_SCHEMA: dict[str, Any] = {
    "$defs": {
        "Slot": {
            "properties": {"name": {"title": "Name", "type": "string"}, "value": {"title": "Value", "type": "string"}},
            "required": ["name", "value"],
            "title": "Slot",
            "type": "object",
        }
    },
    "properties": {
        "action": {"title": "Action", "type": "string"},
        "slots": {"items": {"$ref": "#/$defs/Slot"}, "title": "Slots", "type": "array"},
        "say": {"title": "Say", "type": "string"},
    },
    "required": ["action", "slots", "say"],
    "title": "Intent",
    "type": "object",
}
STRICT_INTENT: dict[str, Any] = {
    "type": "object",
    "properties": {
        "action": {"type": "string"},
        "slots": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"name": {"type": "string"}, "value": {"type": "string"}},
                "required": ["name", "value"],
                "additionalProperties": False,
            },
        },
        "say": {"type": "string"},
    },
    "required": ["action", "slots", "say"],
    "additionalProperties": False,
}
GOOD_INTENT = json.dumps({"action": "help", "slots": [], "say": "Here is what I can do."})


@dataclass
class FakeBackend:
    """Answers from a script: text, a Completion, or an exception to raise. The last answer repeats."""

    answers: list[Any]
    sees_schema: bool = True
    requests: list[tuple[ModelRef, Request]] = field(default_factory=list)

    def complete(self, ref: ModelRef, request: Request) -> Completion:
        self.requests.append((ref, request))
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(answer, BaseException):
            raise answer
        return answer if isinstance(answer, Completion) else Completion(answer)


def _intent(data: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(data.get("action"), str):
        raise ValueError("action must be text")
    return data


class StrictTests(unittest.TestCase):
    def test_a_pydantic_schema_becomes_strict(self) -> None:
        original = copy.deepcopy(INTENT_SCHEMA)
        self.assertEqual(strict(INTENT_SCHEMA), STRICT_INTENT)
        self.assertEqual(INTENT_SCHEMA, original)

    def test_annotations_go_but_a_property_named_title_stays(self) -> None:
        schema = {"type": "object", "title": "Job", "properties": {"title": {"title": "Title", "type": "string"},
                                                                    "notes": {"type": "string", "default": ""}}}
        self.assertEqual(strict(schema), {"type": "object",
                                          "properties": {"title": {"type": "string"}, "notes": {"type": "string"}},
                                          "required": ["title", "notes"], "additionalProperties": False})

    def test_optional_fields_and_described_references(self) -> None:
        schema = {
            "$defs": INTENT_SCHEMA["$defs"],
            "type": "object",
            "properties": {
                "deadline": {"anyOf": [{"type": "string"}, {"type": "null"}], "default": None, "title": "Deadline"},
                "slot": {"allOf": [{"$ref": "#/$defs/Slot"}], "description": "The one slot"},
            },
        }
        result = strict(schema)
        self.assertEqual(result["properties"]["deadline"], {"anyOf": [{"type": "string"}, {"type": "null"}]})
        self.assertEqual(result["properties"]["slot"]["description"], "The one slot")
        self.assertEqual(result["properties"]["slot"]["required"], ["name", "value"])
        self.assertEqual(result["required"], ["deadline", "slot"])

    def test_schemas_strict_mode_cannot_express_are_refused(self) -> None:
        recursive = {"$defs": {"Node": {"type": "object", "properties": {"child": {"$ref": "#/$defs/Node"}}}},
                     "$ref": "#/$defs/Node"}
        cases = [
            recursive,
            {"type": "object", "properties": {"x": {"$ref": "#/$defs/Missing"}}},
            {"type": "object", "properties": {"x": {"$ref": "https://example.com/schema.json"}}},
            {"type": "object", "properties": {"tags": {"type": "object", "additionalProperties": {"type": "string"}}}},
            {"type": "array", "items": {"type": "string"}},
        ]
        for schema in cases:
            with self.subTest(schema=schema), self.assertRaises(ValueError):
                strict(schema)


class ParseJsonTests(unittest.TestCase):
    def test_plain_fenced_and_wrapped_objects(self) -> None:
        for text in ('{"a": 1}', '```json\n{"a": 1}\n```', 'Sure! Here it is: {"a": 1} Hope that helps.'):
            with self.subTest(text=text):
                self.assertEqual(parse_json_object(text), {"a": 1})

    def test_anything_else_is_none(self) -> None:
        for text in ("", "not json", "[1, 2]", '{"a": ', "42"):
            with self.subTest(text=text):
                self.assertIsNone(parse_json_object(text))


class FallbackTests(unittest.TestCase):
    def test_an_unreachable_model_hands_over_with_a_warning_naming_both(self) -> None:
        llm = LLM({"local": FakeBackend([ModelUnavailable("down")]), "openai": FakeBackend(["Hello."])})
        with self.assertLogs("assistant.core.llm", level="WARNING") as logs:
            reply = llm.text(["local/qwen4", "openai/gpt-6-luna@low"], system="s", prompt="hi", step="brain")
        self.assertEqual(reply, "Hello.")
        self.assertIn("'local/qwen4'", logs.output[0])
        self.assertIn("'openai/gpt-6-luna@low'", logs.output[0])

    def test_an_empty_reply_hands_over_too(self) -> None:
        llm = LLM({"local": FakeBackend(["   "]), "openai": FakeBackend(["Fine."])})
        with self.assertLogs("assistant.core.llm", level="WARNING"):
            self.assertEqual(llm.text(["local/qwen4", "openai/gpt-6-luna"], system="s", prompt="p", step="x"), "Fine.")

    def test_when_every_model_fails_the_last_error_stands(self) -> None:
        llm = LLM({"local": FakeBackend([ModelUnavailable("down")]),
                   "openai": FakeBackend([PlanLimitReached("out of credit")])})
        with self.assertLogs("assistant.core.llm", level="WARNING"), self.assertRaises(PlanLimitReached):
            llm.text(["local/qwen4", "openai/gpt-6-luna"], system="s", prompt="p", step="brain")

    def test_an_exhausted_credit_still_stops_the_run_when_a_later_model_returns_nothing(self) -> None:
        llm = LLM({"openai": FakeBackend([PlanLimitReached("out of credit")]), "local": FakeBackend([""])})
        with self.assertLogs("assistant.core.llm", level="WARNING"), self.assertRaises(PlanLimitReached):
            llm.text(["openai/gpt-6-luna", "local/qwen4"], system="s", prompt="p", step="research")

    def test_nothing_usable_and_nothing_raised_is_empty(self) -> None:
        llm = LLM({"local": FakeBackend(["no json here"])})
        with self.assertLogs("assistant.core.llm", level="WARNING"):
            self.assertIsNone(llm.structured("local/qwen4", system="s", prompt="p", schema=INTENT_SCHEMA,
                                             parse=_intent, step="brain"))
        with self.assertLogs("assistant.core.llm", level="WARNING"):
            empty = LLM({"local": FakeBackend([""])}).text("local/qwen4", system="s", prompt="p", step="x")
        self.assertEqual(empty, "")

    def test_decision_models_are_skipped_and_alone_are_a_configuration_error(self) -> None:
        kev, local = FakeBackend(["never"]), FakeBackend(["ok"])
        llm = LLM({"kev": kev, "local": local})
        self.assertEqual(llm.text(["kev/default", "local/qwen4"], system="s", prompt="p", step="map_fields"), "ok")
        self.assertEqual(kev.requests, [])
        with self.assertRaises(LLMError):
            llm.text("kev/default", system="s", prompt="p", step="map_fields")

    def test_a_provider_without_a_backend_hands_over(self) -> None:
        llm = LLM({"local": FakeBackend(["ok"])})
        with self.assertLogs("assistant.core.llm", level="WARNING"):
            self.assertEqual(llm.text(["openai/gpt-6-luna", "local/qwen4"], system="s", prompt="p", step="x"), "ok")

    def test_programming_errors_are_not_swallowed(self) -> None:
        llm = LLM({"local": FakeBackend([KeyError("bug")]), "openai": FakeBackend(["ok"])})
        with self.assertRaises(KeyError):
            llm.text(["local/qwen4", "openai/gpt-6-luna"], system="s", prompt="p", step="x")

    def test_chat_passes_the_turns_in_order(self) -> None:
        backend = FakeBackend(["ok"])
        turns = [Message("user", "a"), Message("assistant", "b"), Message("user", "c")]
        LLM({"local": backend}).chat("local/qwen4", system="s", messages=turns, step="brain")
        self.assertEqual(backend.requests[0][1].messages, tuple(turns))


class StructuredTests(TempDirTestCase):
    def test_a_validated_object_comes_back_and_the_schema_sent_is_strict(self) -> None:
        backend = FakeBackend([GOOD_INTENT])
        result = LLM({"openai": backend}).structured("openai/gpt-6-luna@low", system="s", prompt="help",
                                                      schema=INTENT_SCHEMA, parse=_intent, step="brain")
        self.assertEqual(result and result["action"], "help")
        self.assertEqual(backend.requests[0][1].json_schema, STRICT_INTENT)

    def test_a_reply_that_fails_validation_or_parsing_hands_over(self) -> None:
        for bad in ('{"action": 3, "slots": [], "say": "x"}', "not json at all"):
            with self.subTest(bad=bad):
                llm = LLM({"local": FakeBackend([bad]), "openai": FakeBackend([GOOD_INTENT])})
                with self.assertLogs("assistant.core.llm", level="WARNING"):
                    result = llm.structured(["local/qwen4", "openai/gpt-6-luna"], system="s", prompt="p",
                                            schema=INTENT_SCHEMA, parse=_intent, step="brain")
                self.assertEqual(result and result["action"], "help")

    def test_grammar_only_backends_also_get_the_schema_in_the_prompt(self) -> None:
        for sees_schema in (False, True):
            with self.subTest(sees_schema=sees_schema):
                backend = FakeBackend([GOOD_INTENT], sees_schema=sees_schema)
                LLM({"local": backend}).structured("local/qwen4", system="Pick one action.", prompt="p",
                                                   schema=INTENT_SCHEMA, parse=_intent, step="brain")
                system = backend.requests[0][1].system
                if sees_schema:
                    self.assertEqual(system, "Pick one action.")
                else:
                    self.assertTrue(system.startswith("Pick one action.\n\n"))
                    self.assertIn('"additionalProperties":false', system)

    def test_usage_and_failures_reach_telemetry(self) -> None:
        telemetry = Telemetry(self.tmp / "telemetry.db", enabled=True)
        llm = LLM({"openai": FakeBackend([Completion("Hi.", Usage(10_000, 2_000))]),
                   "local": FakeBackend([ModelUnavailable("down")])}, telemetry=telemetry)
        llm.text("openai/gpt-6.2-sol@medium", system="s", prompt="p", step="tailor")
        with self.assertLogs("assistant.core.llm", level="WARNING"), self.assertRaises(ModelUnavailable):
            llm.text("local/qwen4", system="s", prompt="p", step="brain")
        steps = {stat.step: stat for stat in telemetry.report().steps}
        self.assertAlmostEqual(steps["tailor"].cost_usd, 0.04)
        self.assertEqual(steps["brain"].failures, 1)


def _ok(content: str) -> tuple[int, dict[str, str], dict[str, Any]]:
    return 200, {}, {"choices": [{"message": {"role": "assistant", "content": content}}],
                     "usage": {"prompt_tokens": 120, "completion_tokens": 30}}


class LocalBackendTests(unittest.TestCase):
    def test_the_request_follows_the_openai_compatible_shape(self) -> None:
        schema = strict(INTENT_SCHEMA)
        request = Request("system words", (Message("user", "hello"),), json_schema=schema, schema_name="intent",
                          max_output_tokens=400, timeout=5)
        with StandIn(_ok('{"a": 1}')) as server:
            completion = LocalBackend(server.url + "/v1").complete(ModelRef.parse("local/qwen4"), request)
        recorded = server.requests[0]
        self.assertEqual(recorded.path, "/v1/chat/completions")
        body = recorded.json()
        self.assertEqual(body["model"], "qwen4")
        self.assertEqual(body["messages"], [{"role": "system", "content": "system words"},
                                            {"role": "user", "content": "hello"}])
        self.assertEqual(body["max_tokens"], 400)
        self.assertEqual(body["response_format"], {"type": "json_schema",
                                                   "json_schema": {"name": "intent", "schema": schema, "strict": True}})
        self.assertEqual(completion, Completion('{"a": 1}', Usage(120, 30, 0)))

    def test_plain_text_requests_have_no_response_format_and_the_address_can_come_from_the_environment(self) -> None:
        with StandIn(_ok("hi")) as server, mock.patch.dict(os.environ, {"LOCAL_LLM_URL": server.url + "/v1/"}):
            LocalBackend().complete(ModelRef.parse("local/qwen4"), Request("s", (Message("user", "u"),), timeout=5))
        self.assertEqual(server.requests[0].path, "/v1/chat/completions")
        self.assertNotIn("response_format", server.requests[0].json())

    def test_failures_become_plain_errors(self) -> None:
        request = Request("s", (Message("user", "u"),), timeout=5)
        ref = ModelRef.parse("local/qwen4")
        with self.assertRaises(ModelUnavailable):
            LocalBackend(f"http://127.0.0.1:{free_port()}/v1").complete(ref, request)
        for answer, error in (((503, {}, {"error": {"message": "Loading model"}}), ModelUnavailable),
                              ((500, {}, {"error": {"message": "boom"}}), LLMError),
                              ((200, {}, "not json"), LLMError)):
            with self.subTest(status=answer[0]), StandIn(answer) as server, self.assertRaises(error) as caught:
                LocalBackend(server.url + "/v1").complete(ref, request)
            if answer[0] == 500:
                self.assertIn("boom", str(caught.exception))

    def test_a_structured_call_end_to_end_through_the_local_server(self) -> None:
        with StandIn(_ok('{"action": "help", "slots": [], "say": "Sure."}')) as server:
            llm = LLM({"local": LocalBackend(server.url + "/v1")})
            result = llm.structured("local/qwen4", system="Pick one action.", prompt="help", schema=INTENT_SCHEMA,
                                    parse=dict, step="brain", timeout=5)
        self.assertEqual(result and result["say"], "Sure.")
        body = server.requests[0].json()
        self.assertIn("matches this schema", body["messages"][0]["content"])
        self.assertEqual(body["response_format"]["json_schema"]["schema"], STRICT_INTENT)
