"""Model strings and fallback lists (spec §6.4)."""

from __future__ import annotations

import unittest

from assistant.core.modelref import ModelRef, ModelStringError, candidates, primary, provider


class ParseTests(unittest.TestCase):
    def test_every_prefix(self) -> None:
        cases = {
            "openai/gpt-6.2-sol@medium": ("openai", "gpt-6.2-sol", "medium"),
            "codex/gpt-6.2-sol@high": ("codex", "gpt-6.2-sol", "high"),
            "local/qwen4": ("local", "qwen4", None),
            "ollama/qwen4:35b": ("ollama", "qwen4:35b", None),
            "magnitude/qwen4": ("magnitude", "qwen4", None),
            "kev/default": ("kev", "default", None),
            "claude-code/opus@medium": ("claude-code", "opus", "medium"),
            "claude-opus-5-5@medium": ("anthropic", "claude-opus-5-5", "medium"),
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                ref = ModelRef.parse(text)
                self.assertEqual((ref.provider, ref.model, ref.effort), expected)
                self.assertEqual(str(ref), text)

    def test_a_missing_prefix_gets_a_suggestion(self) -> None:
        with self.assertRaises(ModelStringError) as caught:
            ModelRef.parse("gpt-6.2-sol")
        self.assertIn("openai/gpt-6.2-sol", str(caught.exception))

    def test_bad_strings_are_refused_with_a_reason(self) -> None:
        for text in ("", "   ", "openai/", "local/qwen4@", "openai/gpt-6-luna@turbo", "local/qwen4@low",
                     "kev/default@high", "openai/gpt-6.2-sol@none", "openai/ bad name"):
            with self.subTest(text=text), self.assertRaises(ModelStringError):
                ModelRef.parse(text)

    def test_luna_accepts_none_but_sol_does_not(self) -> None:
        self.assertEqual(ModelRef.parse("openai/gpt-6-luna@none").effort, "none")
        with self.assertRaises(ModelStringError) as caught:
            ModelRef.parse("codex/gpt-6.2-sol@none")
        self.assertIn("rejects", str(caught.exception))

    def test_decision_models_are_flagged(self) -> None:
        self.assertTrue(ModelRef.parse("kev/default").is_decision_model)
        self.assertFalse(ModelRef.parse("local/qwen4").is_decision_model)


class ListTests(unittest.TestCase):
    def test_a_single_string_is_a_list_of_one(self) -> None:
        self.assertEqual(candidates("local/qwen4"), ["local/qwen4"])

    def test_lists_keep_their_order_without_repeats(self) -> None:
        setting = ["local/qwen4", "openai/gpt-6-luna@low", " local/qwen4 "]
        self.assertEqual(candidates(setting), ["local/qwen4", "openai/gpt-6-luna@low"])
        self.assertEqual(primary(setting), "local/qwen4")
        self.assertEqual(provider(setting), "local")
        self.assertEqual(provider("claude-opus-5-5"), "anthropic")

    def test_empty_lists_and_non_strings_are_refused(self) -> None:
        for setting in ([], ["local/qwen4", 3]):
            with self.subTest(setting=setting), self.assertRaises(ModelStringError):
                candidates(setting)  # type: ignore[arg-type]
