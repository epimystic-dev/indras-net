# SPDX-License-Identifier: Apache-2.0
"""The guide, the example, the module lists and the notes on the source say what the code does and what was agreed."""
from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import re
import unittest
import warnings
from unittest import mock

import indras_net
from indras_net import centres as C, demo
from indras_net.cli import main

from . import _centre_logs as L
from . import calibrate_centres as K

IMPL = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ROOT = os.path.dirname(os.path.dirname(IMPL))
NEW = (
    "indras_net/centres.py", "indras_net/centres_io.py", "CENTRES.md", "DERIVATION.md", "examples/council.jsonl", "examples/council_mandates.json",
    "tests/_centre_logs.py", "tests/calibrate_centres.py", "tests/test_centres.py", "tests/test_centres_io.py", "tests/test_centres_docs.py",
)
# The start of the SHA-256 of each sentence that may be quoted from the books. The sentences themselves stand in
# DERIVATION.md and nowhere else.
APPROVED = {
    "890d29c3c0777cdf", "d43548bcb8432214", "35b4e1519f9f1cf9", "bfc509a17f087b52", "c8df3ee348c4ed65", "f63f660ef3a7570c",
    "30801cf834cb058e", "cf06b6af8e1a4058", "ecf937afefe8b54b", "82c1e75ee66f300e", "0f7e2aa978525c01", "4bfeb0780f00aece",
}


def read(*parts, root=IMPL):
    with open(os.path.join(root, *parts), encoding="utf-8", newline="") as fh:
        return fh.read().replace("\r\n", "\n")


def blocks(text, language):
    return re.findall(r"(?ms)^```%s\n(.*?)^```$" % language, text)


@contextlib.contextmanager
def inside(folder):
    here = os.getcwd()
    os.chdir(folder)
    try:
        yield
    finally:
        os.chdir(here)


class TestGuide(L.FileCase):
    guide = read("CENTRES.md")

    def section(self, mark):
        parts = self.guide.split("<!-- %s -->" % mark)
        self.assertEqual(len(parts), 2, mark)
        return re.split(r"(?m)^#+ ", parts[1])[0]

    def block(self, *words):
        found = [b for b in blocks(self.guide, "python") if all(w in b for w in words)]
        self.assertEqual(len(found), 1, words)
        return found[0]

    def test_rule_table_is_the_registry(self):
        rows = re.findall(r"^\| (CEN-[0-9]{3}) \| ([A-Z]+) \| (.+) \|$", self.section("rules"), re.M)
        self.assertEqual(rows, [(r.rule, r.severity.value, r.title) for r in C.CENTRE_RULES])
        self.assertEqual(set(re.findall(r"CEN-[0-9]+", self.guide)), {r.rule for r in C.CENTRE_RULES})

    def test_set_points_are_the_constants(self):
        rows = re.findall(r"^\| `([A-Z_]+)` \| ([0-9.]+) \|$", self.section("set-points"), re.M)
        self.assertEqual({name for name, _ in rows}, {name for name, value in vars(C).items() if name.isupper() and name[0] != "_" and isinstance(value, (int, float))})
        for name, value in rows:
            self.assertEqual(getattr(C, name), float(value), name)

    def test_verdict_table(self):
        rows = re.findall(r"(?m)^\| `([a-z-]+)` \| ([0-9]) \|", self.guide)
        self.assertEqual(rows, [("healthy", "0"), ("needs-attention", "1"), ("unhealthy", "2"), ("unknown", "2")])

    def test_field_table_names_every_field(self):
        rows = re.findall(r"(?m)^\| `([a-z]+)` \| (?:yes|no|see below|with `reads`|with mandates) \|", self.guide)
        self.assertEqual(sorted(rows), ["agent", "id", "item", "reads", "round", "says", "scope", "when"])

    def test_example_log_is_the_planted_one(self):
        self.assertEqual([json.loads(line) for line in read("examples", "council.jsonl").splitlines()], L.example_rows())
        self.assertEqual(json.loads(read("examples", "council_mandates.json")), L.EXAMPLE_MANDATES)

    def test_example_output_is_real(self):
        command = next(line for block in blocks(self.guide, "bash") for line in block.splitlines() if "examples/council.jsonl" in line)
        words = command.split()
        self.assertEqual(words[:3], ["python", "-m", "indras_net"])
        with inside(IMPL):
            code, out, err = self.run_cli(*words[4:])
        shown = blocks(self.section("example-output"), "text")[0]
        self.assertEqual((words[3], code, err), ("centres", 2, ""))
        self.assertEqual(out, shown)

    def test_the_lines_that_flatten_a_transcript(self):
        debates, rows = {}, L.council(40, lead="cedar", scope="law")
        for r in rows:
            rounds = debates.setdefault(r["item"], {"id": r["item"], "subject": "law", "rounds": [{}, {}]})["rounds"]
            rounds[r["round"]][r["agent"]] = r["says"]
        self.path(json.dumps(list(debates.values())), "debates.json")
        out = io.StringIO()
        with inside(self.dir), contextlib.redirect_stdout(out), warnings.catch_warnings():
            warnings.simplefilter("ignore", ResourceWarning)  # the short script leaves closing the file to the interpreter
            exec(compile(self.block("debates.json"), "CENTRES.md", "exec"), {})
        self.assertEqual([json.loads(line) for line in out.getvalue().splitlines()], rows)
        code, text, _ = self.run_cli(self.path(out.getvalue(), "flat.jsonl"), "--saw-earlier")
        self.assertEqual(code, 0)
        self.assertIn("\nlaw: cedar leads\n", text)

    def test_the_python_example(self):
        code, out = self.block("load_turns("), io.StringIO()
        with inside(IMPL), contextlib.redirect_stdout(out):
            exec(compile(code, "CENTRES.md", "exec"), {})
        remarks = [line.split("  # ")[1] for line in code.splitlines() if line.startswith("print(")]
        printed = out.getvalue().splitlines()
        self.assertEqual(len(printed), len(remarks))
        for said, remark in zip(printed, remarks):
            self.assertTrue(remark.startswith(said), (said, remark))

    def test_the_sketch_for_envelopes_uses_real_names(self):
        code = self.block("with_reads(")
        for name in re.search(r"from indras_net import (.+)", code).group(1).split(", "):
            self.assertIn(name, indras_net.__all__)
        given = {name: mock.MagicMock() for name in ("with_reads", "turns_from_envelopes", "read_centres", "file_report")}
        for name, stand_in in given.items():  # only the calls are checked here; what they do is in test_centres_io
            stand_in.side_effect = mock.create_autospec(getattr(indras_net, name), return_value=stand_in.return_value)
        rest = "\n".join(line for line in code.splitlines() if not line.startswith("from "))
        names = dict(given, envelope=object(), shown_envelopes=[], envelopes=[], ledger=object(), chitragupta=object())
        exec(compile(rest, "CENTRES.md", "exec"), names)
        self.assertTrue(all(stand_in.called for stand_in in given.values()))

    def test_json_examples_are_accepted(self):
        lines, given = [], None
        for block in blocks(self.guide, "json"):
            if '"mandates"' in block:
                given = self.path(block, "m.json")
            else:
                lines += block.splitlines()
        self.assertEqual(len(indras_net.load_mandates(given)), 3)
        for line in lines:
            log = indras_net.load_turns(self.path(line + "\n"), saw_earlier=True)
            self.assertEqual(log.turns[0].agent, json.loads(line)["agent"])

    def test_options_in_the_guide_exist(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), self.assertRaises(SystemExit):
            main(["centres", "--help"])
        real = set(re.findall(r"--[a-z]+(?:-[a-z]+)*", out.getvalue())) - {"--help"}
        used = set(re.findall(r"(?<![-\w])--[a-z]+(?:-[a-z]+)*", self.guide))
        self.assertEqual(real, {"--mandates", "--map", "--saw-earlier", "--disable", "--json"})
        self.assertEqual(used, real)

    def test_the_limits_are_said_plainly(self):
        text = " ".join(self.guide.split())
        self.assertRegex(text, r"software agents[^.]*\.[^.]*must not be used to judge people")
        self.assertRegex(text, r"(?i)simulat")
        self.assertRegex(text, r"(?i)not been tried on a log of a real group")


class TestCalibration(unittest.TestCase):
    """The script behind the guide's tables is run by hand; this only keeps it runnable and its rows in the guide."""

    def test_it_runs(self):
        for table, row in (("groups", "read only the lead"), ("scopes", "8 scopes of 12"), ("layouts", "same model")):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(K.main(["2", table, row]), 0)
            self.assertEqual(len(out.getvalue().splitlines()), 2, table)
        for wrong in (["0"], ["x"], ["2", "nothing"], ["2", "groups", "", ""]):
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(K.main(wrong), 2, wrong)

    def test_the_guide_has_a_line_for_every_row(self):
        text = read("CENTRES.md").split("\n## How often it is wrong")[1].split("\n## ")[0]
        rows = [line for line in text.splitlines() if re.match(r"\| .*[0-9]%", line)]
        self.assertEqual(len(rows), len(K.ROWS) + len(K.EVERYWHERE) + len(K.LAYOUTS))
        for name, _, _ in K.EVERYWHERE:
            self.assertIn("| %s |" % name, text)
        for name, _, led in K.LAYOUTS:
            self.assertIn("| %s%s |" % ("(one is followed most) " if led else "", name), text)


class TestRepository(unittest.TestCase):
    def test_the_other_documents_name_the_modules_and_the_guide(self):
        readme = read("README.md")
        for name in ("centres.py", "centres_io.py", "test_centres.py", "(CENTRES.md)", "(DERIVATION.md)"):
            self.assertIn(name, readme)
        self.assertIn("(reference/impl/CENTRES.md)", read("README.md", root=ROOT))
        self.assertIn("centres", read("README.ai.md", root=ROOT))
        count = len(demo.SCENARIOS)
        self.assertIn("demo_scenarios: %d," % count, read("README.ai.md", root=ROOT))
        for name in ("README.md", "OPERATOR.md"):
            self.assertEqual(re.findall(r"\b(\d+)-scenario demo", read(name, root=ROOT)), [str(count)], name)
        self.assertRegex(read("CHANGELOG.md", root=ROOT), r"(?m)^## \[0\.21\.0\] \u2014 2026-12-24 ")

    def test_the_file_maps_name_every_file(self):
        tree = read("README.md").split("\n## File map\n")[1].split("\n## ")[0]
        index = next(line for line in read("README.ai.md", root=ROOT).splitlines() if line.startswith("reference/impl/ "))
        for folder in ("indras_net", "tests"):
            files = sorted(name for name in os.listdir(os.path.join(IMPL, folder)) if name.endswith(".py"))
            mapped = tree.split("\u251c\u2500 indras_net/")[1].split("\u2514\u2500 tests/")[folder == "tests"]
            self.assertEqual(sorted(re.findall(r"\u2500 (\w+\.py) ", mapped)), files)
            if folder == "indras_net":
                words = re.findall(r"\w+", index)
                self.assertEqual([name for name in files if name[0] != "_" and name[:-3] not in words], [])

    def test_new_files_are_plain_ascii_with_unix_line_ends(self):
        for name in NEW:
            with open(os.path.join(IMPL, name), "rb") as fh:
                data = fh.read()
            self.assertIsNone(re.search(rb"[^\n -~]", data), name)
            self.assertTrue(data.endswith(b"\n"), name)

    def test_only_the_agreed_sentences_are_quoted_and_only_in_one_file(self):
        text = re.sub(r"\s+(?:> )?", " ", read("DERIVATION.md").split("\n## Quotations")[1])
        quoted = re.findall(r'"([A-Z][^"]*\.)"', text)
        self.assertTrue(quoted)
        self.assertEqual({hashlib.sha256(q.encode()).hexdigest()[:16] for q in quoted} - APPROVED, set())
        self.assertLessEqual(len(quoted), 12)
        self.assertIn("CC BY-NC-ND 4.0", text)
        for name in NEW + ("README.md",):
            if name != "DERIVATION.md":
                other = " ".join(read(*name.split("/")).split())
                for q in quoted:
                    self.assertNotIn(q, other, name)


if __name__ == "__main__":
    unittest.main()
