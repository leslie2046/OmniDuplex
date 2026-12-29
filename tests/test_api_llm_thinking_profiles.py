"""GPU-free tests of the explicit application thinking capability contract."""
import unittest
from copy import deepcopy

from omniduplex_native.llm_thinking_profiles import (
    BUDGET, EFFORT, MODE, compile_profile, profile_for, validate_overrides, wire_overrides,
)


def field(name, kind, **values):
    return dict(name=name, scope="thinking", type=kind, label={"zh_Hans": "示例", "en_US": "Example"}, **values)


def entry(provider, mode="toggle", params=None):
    return dict(model_type="llm", model_properties={"mode": "chat",
                "app_thinking": {"mode": mode, "adapter": provider}},
                parameter_rules=params if params is not None else [field(MODE, "boolean")])


class Thinking(unittest.TestCase):
    def test_existing_upstream_metadata_never_enables_application_config(self):
        self.assertIsNone(profile_for("deepseek", "unknown-fixture-model"))
        self.assertIsNone(profile_for("qwen", "unknown-fixture-model"))
        data = {"model_type": "llm", "model_properties": {"mode": "chat"},
                "parameter_rules": [{"name": MODE, "scope": "upstream", "type": "boolean"}]}
        self.assertIsNone(compile_profile("qwen", data))
        self.assertEqual(validate_overrides(None, {}), {})
        self.assertEqual(wire_overrides(None, None), {})
        with self.assertRaises(ValueError):
            validate_overrides(None, {MODE: True})

    def test_provider_wire_not_generic_map(self):
        toggle = field(MODE, "boolean")
        effort = field(EFFORT, "string", options=["low", "high", "max"])
        budget = field(BUDGET, "int", min=1, max=2048, step=1)
        p = compile_profile("deepseek", entry("deepseek", params=[toggle, effort]))
        self.assertEqual(wire_overrides(p, {MODE: True, EFFORT: "high"}),
                         {"thinking": {"type": "enabled"}, EFFORT: "high"})
        self.assertEqual(wire_overrides(p, {MODE: False}), {"thinking": {"type": "disabled"}})
        for adapter in ("qwen", "siliconflow"):
            p = compile_profile(adapter, entry(adapter, params=[toggle, budget]))
            self.assertEqual(wire_overrides(p, {MODE: True, BUDGET: 64}), {MODE: True, BUDGET: 64})
        p = compile_profile("minimax", entry("minimax", params=[toggle, effort]))
        self.assertEqual(wire_overrides(p, {MODE: True, EFFORT: "max"}),
                         {"thinking": {"type": "adaptive"}, "output_config": {"effort": "max"}})

    def test_fixed_mode_has_effort_but_never_toggle(self):
        p = compile_profile("minimax", entry("minimax", "fixed", [
            field(EFFORT, "string", options=["high", "max"])]))
        self.assertEqual(wire_overrides(p, {}), {})
        self.assertEqual(wire_overrides(p, {EFFORT: "high"}), {"output_config": {"effort": "high"}})
        with self.assertRaises(ValueError):
            validate_overrides(p, {MODE: False})

    def test_ranges_types_dependencies_and_inheritance(self):
        p = compile_profile("qwen", entry("qwen", params=[field(MODE, "boolean"),
            field(BUDGET, "int", min=1, max=100, step=1)]))
        for invalid in ({MODE: 1}, {MODE: "true"}, {MODE: False, BUDGET: 5},
                        {BUDGET: 5}, {MODE: True, BUDGET: True}, {MODE: True, BUDGET: 0},
                        {MODE: True, BUDGET: 101}, {MODE: True, BUDGET: 1.0},
                        {MODE: True, "credential": "fixture"}):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                validate_overrides(p, invalid)
        self.assertEqual(wire_overrides(p, {BUDGET: 5}, inherited=True), {BUDGET: 5})
        self.assertEqual(wire_overrides(p, {}, inherited=True), {})

    def test_invalid_declarations_reject(self):
        base = entry("deepseek")
        cases = []
        wrong = deepcopy(base);wrong["model_properties"]["app_thinking"]["adapter"]="qwen";cases.append(wrong)
        wrong = deepcopy(base);wrong["parameter_rules"].append(field(BUDGET,"int",min=1,max=10,step=1));cases.append(wrong)
        wrong = deepcopy(base);wrong["parameter_rules"].append(field(EFFORT,"string",options=["none","high"]));cases.append(wrong)
        wrong = deepcopy(base);wrong["model_properties"]["app_thinking"]["mode"]="fixed";cases.append(wrong)
        wrong = deepcopy(base);wrong["parameter_rules"][0]["default"]=1;cases.append(wrong)
        for obj in cases:
            with self.subTest(obj=obj), self.assertRaises(ValueError):
                compile_profile("deepseek", obj)
