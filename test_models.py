#!/usr/bin/env python3
"""Headless tests for model list parsing and MOAT pricing extraction."""
import unittest

from extract_moat import match_models, parse_moat_table
from model_selector import (default_model, effective_price, parse_models,
                            parse_prices, price_summary)

SAMPLE = """\
Available models  ·  115 models

Open Source

deepseek/deepseek-v4-pro                hybrid-attention long-context reasoning
deepseek/deepseek-v4.1-flash            V4.1 hybrid-attention reasoning with vision (default)
subquadratic/subq-savant-1.4            long-context reasoning model with 4M context
subquadratic/subq-savant-1.4:free       FREE long-context reasoning model with 4M context

Stealth
stealth/glyph-cluster:free              FREE stealth reasoning model in early access

Anthropic
claude-sonnet-5-5                       best combo of speed & intelligence (recommended)
claude-haiku-4-5                        prev Haiku, still fast for quick tasks

OpenAI
gpt-6-astra                             most capable OpenAI model
gpt-5.4-mini                            fast, cost-effective model for everyday tasks

Pass the full id, or just the short name after the last "/":
cmd --model moonshotai/kimi-k2.5
cmd --model kimi-k2.5

Docs:  https://commandcode.ai/docs/reference/cli/models

Decision models (headless only)
typesafe/jev  typed questions in, probabilities out, $0.042 per 1M input tokens
"""


class ParseModelsTest(unittest.TestCase):
    def test_parses_model_lines_only(self):
        models = parse_models(SAMPLE)
        ids = [m for m, _desc in models]
        self.assertEqual(ids, [
            "deepseek/deepseek-v4-pro",
            "deepseek/deepseek-v4.1-flash",
            "subquadratic/subq-savant-1.4",
            "subquadratic/subq-savant-1.4:free",
            "stealth/glyph-cluster:free",
            "claude-sonnet-5-5",
            "claude-haiku-4-5",
            "gpt-6-astra",
            "gpt-5.4-mini",
        ])
        # headless-only decision models are excluded
        self.assertNotIn("typesafe/jev", ids)

    def test_descriptions_kept(self):
        models = dict(parse_models(SAMPLE))
        self.assertIn("hybrid-attention", models["deepseek/deepseek-v4-pro"])
        self.assertIn("(default)", models["deepseek/deepseek-v4.1-flash"])

    def test_dedupes(self):
        text = "a/b   one\na/b   two\n"
        self.assertEqual(parse_models(text), [("a/b", "one")])

    def test_empty_and_garbage(self):
        self.assertEqual(parse_models(""), [])
        self.assertEqual(parse_models("no models here\njust prose\n"), [])

    def test_default_model(self):
        self.assertEqual(default_model(parse_models(SAMPLE)),
                         "deepseek/deepseek-v4.1-flash")
        self.assertIsNone(default_model([]))


MOAT_HTML = """<table><thead><tr>
<th>Model</th><th>Context</th><th>Intelligence</th><th>Input</th>
<th>Output</th><th>Cache read</th><th>Cache write</th><th>Caps</th>
</tr></thead><tbody>
<tr><td>Foo Bar 1.0 <span>-50%</span></td><td>1M</td><td>20.0</td>
<td><span>$1.00</span> <span>$0.50</span></td><td>$2.00 $1.00</td>
<td>$0.10</td><td>—</td><td>+1</td>
<tr><td>Baz 2</td><td>128K</td><td>—</td><td>$0.10</td><td>$0.30</td>
<td>—</td><td>—</td><td></td>
</tbody></table>"""


class PriceTest(unittest.TestCase):
    def test_parse_prices(self):
        self.assertEqual(parse_prices("$0.15 $0.06 +1"), [0.15, 0.06])
        self.assertEqual(parse_prices("$2.00"), [2.0])
        self.assertEqual(parse_prices("—"), [])

    def test_effective_price_is_discounted(self):
        self.assertEqual(effective_price("$0.15 $0.06 +1"), 0.06)
        self.assertEqual(effective_price("$2.00"), 2.0)
        self.assertIsNone(effective_price(""))

    def test_price_summary(self):
        row = {"input": "$1.50", "output": "$4.50", "context": "1M",
               "intelligence": "40.2"}
        self.assertEqual(price_summary(row), "in $1.5 · out $4.5 · 1M ctx · int 40.2")
        self.assertEqual(price_summary({}), "")


class MoatExtractTest(unittest.TestCase):
    def test_parse_table_with_omitted_end_tags(self):
        rows = parse_moat_table(MOAT_HTML)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["name"], "Foo Bar 1.0 -50%")
        self.assertEqual(rows[0]["context"], "1M")
        self.assertEqual(rows[0]["input"], "$1.00 $0.50")
        self.assertEqual(rows[1]["name"], "Baz 2")

    def test_match_models(self):
        rows = parse_moat_table(MOAT_HTML)
        matched, unmatched_moat, unmatched_cli = match_models(
            rows, ["vendor/foo-bar-1.0", "vendor/baz-2", "vendor/other"])
        self.assertIn("vendor/foo-bar-1.0", matched)
        self.assertIn("vendor/baz-2", matched)
        self.assertEqual(unmatched_cli, ["vendor/other"])
        self.assertEqual(unmatched_moat, [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
