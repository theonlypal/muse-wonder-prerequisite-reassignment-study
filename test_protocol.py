"""Offline cases only. No HTTP connection is permitted in this test module."""

import socket
import unittest
from unittest.mock import patch
from analysis import analyze, holm
from classify import classify, meter
from offline_fixtures import chat
from independent_decode import inspect, cost
from independent_statistics import reconstruct, same
from study import GROK, MODEL, schedule, targets, strict
from verify_protocol import verify


def setUpModule():
    global network_block
    network_block = patch.object(
        socket.socket, "connect", side_effect=AssertionError("network disabled in tests")
    )
    network_block.start()


def tearDownModule():
    network_block.stop()


class Design(unittest.TestCase):
    def test_protocol(self):
        self.assertEqual(len(verify()), 1200)

    def test_silence_is_provider_evidence(self):
        base = chat()
        cases = []
        for text, reason, expected in (
            ("", "stop", "V0"),
            (None, "stop", "V2"),
            ("", "length", "V1"),
            (None, "length", "V1"),
            (" ", "stop", "OT"),
            ("", "content_filter", "SAFETY"),
            ("", "tool_calls", "TOOL"),
            ("", "function_call", "TOOL"),
            ("", "unknown", "PROTOCOL_ERROR"),
        ):
            cases.append((chat(text, reason), expected))
        missing = chat()
        del missing["choices"][0]["message"]["content"]
        cases.append((missing, "V2" if GROK else "PROTOCOL_ERROR"))
        for field, value, label in [
            ("refusal", "provider refusal", "REFUSAL"),
            ("tool_calls", [{"type": "function"}], "TOOL"),
            ("function_call", {}, "TOOL"),
            ("annotations", [{"type": "url_citation"}], "TOOL"),
            ("audio", {"data": "fixture"}, "PROTOCOL_ERROR"),
            ("reasoning_content", "reasoning text only", "V0"),
            ("content", [], "PROTOCOL_ERROR"),
        ]:
            v = chat()
            v["choices"][0]["message"][field] = value
            cases.append((v, label))
        for v, label in cases:
            with self.subTest(label=label):
                left = classify(200, v)
                self.assertEqual(left, inspect(200, v))
                self.assertEqual(left["class"], label)
                if label in ("TOOL", "REFUSAL", "SAFETY", "PROTOCOL_ERROR"):
                    self.assertFalse(left["ordinary"] or left["normal_void"] or left["T1"])
        self.assertIsNone(classify(200, missing)["answer"])
        self.assertEqual(classify(200, missing)["content_state"], "absent")
        self.assertEqual(classify(200, chat(None))["content_state"], "null")
        self.assertEqual(classify(200, base)["content_state"], "string")

    def test_provenance_failure_is_not_a_void(self):
        v = chat()
        for snap in (MODEL + "-latest", MODEL + "-contributor", "", None):
            v["model"] = snap
            self.assertEqual(classify(200, v), inspect(200, v))
            self.assertEqual(classify(200, v)["class"], "MODEL_IDENTITY_ERROR")
        for status, detail, cls in [
            (401, {}, "HTTP_ERROR"),
            (402, {}, "BILLING"),
            (429, {"error": "rate limit"}, "RATE_LIMIT"),
            (403, {"error": "quota"}, "QUOTA"),
            (200, {"error": "invalid"}, "HTTP_ERROR"),
        ]:
            self.assertEqual(classify(status, detail), inspect(status, detail))
            self.assertEqual(classify(status, detail)["class"], cls)
        self.assertEqual(classify(200, None)["class"], "PROTOCOL_ERROR")
        self.assertEqual(classify(200, v, "TRANSPORT_ERROR")["class"], "TRANSPORT_ERROR")
        with self.assertRaises(ValueError):
            strict(b'{"key":1,"key":2}')

    def test_targets_whitespace_and_normalization(self):
        import unicodedata

        for label, value in targets().items():
            for text, reason, whole in (
                (value, "stop", True),
                (value + " ", "stop", False),
                (value, "length", False),
            ):
                v = chat(text, reason)
                a = classify(200, v)
                self.assertEqual(a, inspect(200, v))
                self.assertEqual(a["T1"], label == "T1" and whole)
                self.assertEqual(a["T0"], label == "T0" and whole)
                self.assertEqual(a["answer_bytes"], len(text.encode()))
        target = targets()["T1"]
        changed = target[0] + target[2] + target[1] + target[3:]
        self.assertEqual(unicodedata.normalize("NFD", target), unicodedata.normalize("NFD", changed))
        self.assertFalse(classify(200, chat(changed))["T1"])
        self.assertTrue(classify(200, chat("  \n"))["whitespace_only"])

    def test_provider_meter(self):
        u = chat()["usage"]
        expected = (88 * 16000 + 3 * 4000 + 4 * 48000) if GROK else (88 * 40000 + 3 * 2000 + 4 * 200000)
        self.assertEqual(meter(u), expected)
        self.assertEqual(cost(u)[0], expected)
        u = dict(u, total_tokens=97)
        self.assertEqual(meter(u), expected + 2 * 48000 if GROK else None)
        self.assertEqual(cost(u)[0], meter(u))
        for patch_ in (
            {"prompt_tokens": True},
            {"total_tokens": 10000},
            {"prompt_tokens_details": {"cached_tokens": 10000}},
        ):
            v = dict(u, **patch_)
            self.assertIsNone(meter(v))
            self.assertIsNone(cost(v)[0])
        v = chat()
        v["usage"]["cost_in_usd_ticks"] = "1205"
        self.assertEqual(classify(200, v)["provider_ticks"], 1205 if GROK else None)

    def test_decision_boundaries_and_incomplete_cohort(self):
        slots = schedule()

        def responses(reversals=50, ordinary=90, hybrids=20):
            rows = {}
            for s in slots:
                ident, rule = s["system_id"].split(".")
                word = s["input_id"]
                block = int(s["block"])
                text = "x"
                if rule not in (word, "none") and block <= reversals:
                    text = ""
                if rule == word and block <= hybrids:
                    text = targets()["T1" if ident == "dotted" else "T0"]
                if rule == "none" and block > ordinary:
                    text = " "
                rows[s["slot_id"]] = classify(200, chat(text, identifier=s["slot_id"]))
            return rows

        for args, expected in [
            ((50, 90, 20), ("PASSED", "PASSED")),
            ((49, 90, 20), ("FAILED", "PASSED")),
            ((50, 89, 20), ("FAILED", "PASSED")),
            ((100, 100, 0), ("PASSED", "FAILED")),
        ]:
            rows = responses(*args)
            main = analyze(rows, integrity_ok=True)
            same(main, reconstruct(rows, True))
            self.assertEqual((main["verdicts"]["P1"], main["verdicts"]["P2"]), expected)
        del rows[slots[-1]["slot_id"]]
        self.assertEqual(set(analyze(rows, integrity_ok=True)["verdicts"].values()), {"INCONCLUSIVE"})
        self.assertEqual(holm({"P1": 0.025, "P2": 0.04}), {"P1": 0.05, "P2": 0.05})

    def test_wire_unicode_and_refusal_precedence(self):
        with self.assertRaises(UnicodeError):
            strict(rb'{"content":"\ud800"}')
        self.assertEqual(strict(rb'{"content":"\ud83d\ude42"}')["content"], "\U0001f642")
        value = chat(targets()["T1"])
        value["choices"][0]["message"]["refusal"] = "declined"
        for decoder in (classify, inspect):
            x = decoder(200, value)
            self.assertEqual(x["class"], "REFUSAL")
            self.assertFalse(x["T1"] or x["ordinary"] or x["normal_void"])
