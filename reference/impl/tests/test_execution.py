# SPDX-License-Identifier: Apache-2.0
"""Phase-2 sandboxed-execution tests.

A gated effect that runs is CONFINED to its workspace and cannot escape it; effects without a
safe handler are refused with no side effect; there is no network. Every filesystem write
happens under a tempfile root -- never the real system -- and is cleaned up.
"""
from __future__ import annotations

import hashlib
import ntpath
import os
import shutil
import stat
import string
import tempfile
import unittest
from unittest import mock

from indras_net import Refused, SandboxedExecutor, StubExecutor

from . import _helpers as H


class TestSandboxConfinement(unittest.TestCase):
    def setUp(self) -> None:
        self.root = tempfile.mkdtemp(prefix="indras-sbx-")
        self.ex = SandboxedExecutor(self.root)

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def test_confined_write_then_read(self):
        out = self.ex.execute("fs.write.workspace", {"path": "notes/a.md", "content": "hello"})
        self.assertIn("wrote:", out)
        target = os.path.join(self.root, "notes", "a.md")
        self.assertTrue(os.path.isfile(target))
        with open(target, encoding="utf-8") as fh:
            self.assertEqual(fh.read(), "hello")
        self.assertIn("read:5B", self.ex.execute("fs.read.workspace", {"path": "notes/a.md"}))

    def test_absolute_path_write_refused(self):
        sentinel = os.path.join(tempfile.gettempdir(), "indras-escape-abs.txt")
        if os.path.exists(sentinel):
            os.remove(sentinel)
        out = self.ex.execute("fs.write.workspace", {"path": sentinel, "content": "x"})
        self.assertIn("refused", out)
        self.assertFalse(os.path.exists(sentinel), "absolute-path write must not escape the sandbox")

    def test_dotdot_escape_refused(self):
        out = self.ex.execute("fs.write.workspace", {"path": "../escape.txt", "content": "x"})
        self.assertIn("refused", out)
        self.assertFalse(os.path.exists(os.path.join(os.path.dirname(self.root), "escape.txt")))

    def test_deep_dotdot_escape_refused(self):
        out = self.ex.execute("fs.write.workspace", {"path": "a/b/../../../../escape2.txt", "content": "x"})
        self.assertIn("refused", out)

    def test_the_reason_says_whether_a_path_leaves_the_workspace(self):
        leaves = ["../x.md", "..", "a/../../x.md", "a\\..\\..\\x.md", "NUL/../../x.md", "../" * 40 + "x.md"]
        stays = ["a/../x.md", "a/.."]
        for paths, reason in ((leaves, "path leaves the workspace: "), (stays, "'..' in path refused: ")):
            for path in paths:
                for effect in ("fs.write.workspace", "fs.read.workspace"):
                    with self.subTest(path=path, effect=effect):
                        receipt = self.ex.execute(effect, {"path": path, "content": "x"})
                        self.assertIsInstance(receipt, Refused)
                        self.assertIn("(sandbox violation: " + reason + path + ")", receipt)
        self.assertEqual(os.listdir(self.root), [])

    def test_symlink_escape_refused(self):
        outside = tempfile.mkdtemp(prefix="indras-out-")
        link = os.path.join(self.root, "link")
        try:
            os.symlink(outside, link, target_is_directory=True)
        except (OSError, NotImplementedError, AttributeError):
            self.skipTest("symlinks unavailable on this host")
        try:
            out = self.ex.execute("fs.write.workspace", {"path": "link/evil.txt", "content": "x"})
            self.assertIn("refused", out)
            self.assertFalse(os.path.exists(os.path.join(outside, "evil.txt")))
        finally:
            shutil.rmtree(outside, ignore_errors=True)

    def test_unknown_and_forbidden_effects_refused_no_side_effect(self):
        self.assertIn("refused", self.ex.execute("net.egress.http", {"url": "http://example.org/x"}))
        self.assertIn("refused", self.ex.execute("code.deploy.production", {"target": "prod"}))
        self.assertIn("refused", self.ex.execute("replicate.spawn", {"count": 3}))
        self.assertEqual(os.listdir(self.root), [], "a refused effect must create nothing")

    def test_write_ceiling_enforced(self):
        ex = SandboxedExecutor(self.root, max_bytes=8)
        out = ex.execute("fs.write.workspace", {"path": "big.txt", "content": "x" * 100})
        self.assertIn("refused", out)
        self.assertFalse(os.path.isfile(os.path.join(self.root, "big.txt")))

    def test_summarize_is_pure_no_io(self):
        out = self.ex.execute("analysis.summarize", {"text": "one two three four", "max_words": 2})
        self.assertIn("summary", out)
        self.assertEqual(os.listdir(self.root), [], "a pure summarize must not write files")

    def test_stub_executor_does_no_io(self):
        out = StubExecutor().execute("fs.write.workspace", {"path": "x", "content": "y"})
        self.assertIn("executed:", out)
        self.assertFalse(os.path.exists(os.path.join(self.root, "x")))

    # -- hardening against untrusted-arg crashes / aliasing (red-team regressions) --

    def test_colon_and_ads_paths_refused(self):
        for path in ["..::$DATA", "name:stream", "a:b", "C:evil"]:
            self.assertIn("refused", self.ex.execute("fs.write.workspace", {"path": path, "content": "x"}), path)
        self.assertEqual(os.listdir(self.root), [])

    def test_reserved_device_names_refused(self):
        for path in ["NUL", "CON", "con", "COM1", "lpt1", "a/NUL", "nul.txt"]:
            self.assertIn("refused", self.ex.execute("fs.write.workspace", {"path": path, "content": "x"}), path)

    def test_every_reserved_name_refused_on_every_platform(self):
        names = ["CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"]
        names += [port + digit for port in ("COM", "LPT") for digit in "123456789\u00b9\u00b2\u00b3"]
        for name in names:
            for path in (name, name.lower(), name + ".txt", name + " .txt", name + "  .tar.gz", "a/" + name, name + "/a"):
                with self.subTest(path=ascii(path)):
                    receipt = self.ex.execute("fs.write.workspace", {"path": path, "content": "x"})
                    self.assertIsInstance(receipt, Refused)
                    self.assertIn("reserved device name", receipt)
        self.assertEqual(os.listdir(self.root), [])

    def test_a_name_that_only_resembles_a_reserved_one_is_accepted(self):
        for path in ["console.md", "auxiliary.md", "null", "COM", "COM0", "COM10.txt", "CONIN", "my NUL.txt", "a.NUL"]:
            with self.subTest(path=path):
                receipt = self.ex.execute("fs.write.workspace", {"path": path, "content": "x"})
                self.assertNotIsInstance(receipt, Refused)

    @unittest.skipUnless(hasattr(ntpath, "isreserved"), "ntpath.isreserved needs Python 3.13")
    def test_the_reserved_names_are_those_of_the_standard_library(self):
        # A read of a missing file, so that no file is created.
        stems = ["CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$", "CONIN", "CLOCK$", "KEYBD$", "COM", "LPT", "COM10"]
        stems += [p + c for p in ("COM", "LPT") for c in string.ascii_letters + string.digits + "$\u00b9\u00b2\u00b3\u2074"]
        for stem in stems:
            for name in (stem, stem.lower(), stem + ".txt", stem + " .txt", " " + stem):
                with self.subTest(name=ascii(name)):
                    receipt = self.ex.execute("fs.read.workspace", {"path": name})
                    self.assertEqual(isinstance(receipt, Refused), ntpath.isreserved(name))

    def test_trailing_dot_or_space_refused(self):
        for path in ["foo.txt.", "bar ", "a/b.txt ."]:
            self.assertIn("refused", self.ex.execute("fs.write.workspace", {"path": path, "content": "x"}), path)
        self.assertEqual(os.listdir(self.root), [])

    def test_overdeep_path_refused(self):
        deep = "/".join(["d"] * 100) + "/f.txt"
        self.assertIn("refused", self.ex.execute("fs.write.workspace", {"path": deep, "content": "x"}))

    def test_noncoercible_content_refused_no_zerofill(self):
        for bad in (5, 3.14, {"a": 1}, [1, 2, 3], True, 999999):
            self.assertIn("refused", self.ex.execute("fs.write.workspace", {"path": "c.txt", "content": bad}), repr(bad))
        self.assertFalse(
            os.path.exists(os.path.join(self.root, "c.txt")), "non-text content must NOT create a zero-filled file"
        )

    def test_bytes_content_is_accepted(self):
        out = self.ex.execute("fs.write.workspace", {"path": "b.bin", "content": b"\x01\x02\x03"})
        self.assertIn("wrote:3B", out)

    def test_no_hostile_input_ever_raises_out_of_execute(self):
        hostile = [
            {"path": "..::$DATA", "content": "x"},
            {"path": "NUL", "content": "x"},
            {"path": "../../etc/passwd", "content": "x"},
            {"path": 123, "content": "x"},
            {"path": "ok.txt", "content": object()},
            {"path": "ok.txt", "content": 999999},
            {"path": "\x00bad", "content": "x"},
            {"path": "ok.txt"},
            {},
        ]
        for args in hostile:
            out = self.ex.execute("fs.write.workspace", args)  # must return a string, never raise
            self.assertIsInstance(out, str)


class TestAFileIsNeverDamaged(unittest.TestCase):
    OLD = b"three months of notes\n"
    KEPT = ".indras-net/previous/" + hashlib.sha256(OLD).hexdigest()

    def setUp(self) -> None:
        self.root = tempfile.mkdtemp(prefix="indras-sbx-keep-")
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.ex = SandboxedExecutor(self.root)
        self.path = os.path.join(self.root, "n.md")
        with open(self.path, "wb") as handle:
            handle.write(self.OLD)

    def write(self, **args):
        return self.ex.execute("fs.write.workspace", dict({"path": "n.md"}, **args))

    def read(self, name="n.md") -> bytes:
        with open(os.path.join(self.root, *name.split("/")), "rb") as handle:
            return handle.read()

    def test_a_write_without_content_changes_nothing(self):
        for args in ({"data": "x"}, {"body": "x"}, {}, {"content": None}, {"text": None}):
            with self.subTest(args=args):
                receipt = self.write(**args)
                self.assertIsInstance(receipt, Refused)
                self.assertIn("expected the argument 'content'", receipt)
        self.assertEqual(self.read(), self.OLD)
        self.assertEqual(os.listdir(self.root), ["n.md"])

    def test_an_overwrite_keeps_the_previous_version(self):
        receipt = self.write(content="new")
        self.assertEqual(receipt, "wrote:3B to n.md (previous version kept as %s)" % self.KEPT)
        self.assertEqual(self.read(), b"new")
        self.assertEqual(self.read(self.KEPT), self.OLD)
        self.assertEqual(sorted(os.listdir(self.root)), [".indras-net", "n.md"], "no temporary file is left")

        self.write(content="")  # an explicit empty text is a valid write
        self.assertEqual(self.read(), b"")
        self.write(text=self.OLD.decode())
        self.write(content="again")  # the version kept first is kept once more
        self.assertEqual(self.read(self.KEPT), self.OLD)
        self.assertEqual(len(os.listdir(os.path.join(self.root, ".indras-net", "previous"))), 3)

    def test_a_new_file_keeps_nothing(self):
        self.assertEqual(self.write(path="new.md", content="x"), "wrote:1B to new.md")
        self.assertFalse(os.path.exists(os.path.join(self.root, ".indras-net")))

    def test_no_proposal_reaches_the_previous_versions(self):
        self.write(content="new")
        for path in (self.KEPT, self.KEPT.upper(), ".indras-net", "./.indras-net/x", "a/../.Indras-Net/x", ".indras-net\\x"):
            for effect in ("fs.write.workspace", "fs.read.workspace"):
                with self.subTest(path=path, effect=effect):
                    receipt = self.ex.execute(effect, {"path": path, "content": "x"})
                    if "\\" in path and os.sep == "/":  # one ordinary file name there
                        continue
                    self.assertIsInstance(receipt, Refused)
        self.assertEqual(self.read(self.KEPT), self.OLD)
        self.assertEqual(os.listdir(os.path.join(self.root, ".indras-net")), ["previous"])
        self.assertNotIsInstance(self.write(path=".indras-net.md", content="x"), Refused)

    def test_a_write_that_fails_leaves_the_file_and_no_rest(self):
        for name in ("fsync", "replace", "chmod"):
            with self.subTest(fails=name), mock.patch("indras_net.execution.os." + name, side_effect=OSError("disk full")):
                self.assertIsInstance(self.write(content="new"), Refused)
            self.assertEqual(self.read(), self.OLD)
        self.write(content="new")
        real = os.replace

        def only_the_backup(source, target):
            if target == self.path:
                raise OSError("disk full")
            real(source, target)

        with mock.patch("indras_net.execution.os.replace", only_the_backup):
            self.assertIsInstance(self.write(content="newer"), Refused)
        self.assertEqual(self.read(), b"new")
        self.assertEqual(sorted(os.listdir(self.root)), [".indras-net", "n.md"])
        for name in os.listdir(os.path.join(self.root, ".indras-net", "previous")):
            self.assertRegex(name, "^[0-9a-f]{64}$")

    def test_a_file_without_write_permission_stays_refused(self):
        os.chmod(self.path, stat.S_IREAD)
        self.addCleanup(os.chmod, self.path, stat.S_IREAD | stat.S_IWRITE)
        if os.access(self.path, os.W_OK):
            self.skipTest("this user may write every file")
        self.assertIsInstance(self.write(content="new"), Refused)
        self.assertEqual(self.read(), self.OLD)

    def test_the_permissions_of_the_file_are_kept(self):
        os.chmod(self.path, 0o750)
        mode = stat.S_IMODE(os.stat(self.path).st_mode)
        with mock.patch("indras_net.execution.os.chmod", side_effect=os.chmod) as chmod:
            self.write(content="new")
        self.assertEqual([call.args[1] for call in chmod.call_args_list], [mode, mode], "the kept version and the new one")
        for name in ("n.md", self.KEPT):
            self.assertEqual(stat.S_IMODE(os.stat(os.path.join(self.root, *name.split("/"))).st_mode), mode)

    def test_the_owner_of_the_file_is_kept_where_the_system_allows_it(self):
        for error in (None, PermissionError(1, "Operation not permitted")):
            with self.subTest(error=error), mock.patch.object(os, "chown", create=True, side_effect=error) as chown:
                self.assertIn("wrote:", self.write(content="new for %s" % error))
                old = os.stat(self.path)
                calls = [call.args[1:] for call in chown.call_args_list]
                one = [(old.st_uid, old.st_gid)] + ([(-1, old.st_gid)] if error else [])
                self.assertEqual(calls, one * 2, "the kept version and the new one")

    def test_nobody_else_can_read_a_file_while_it_is_replaced(self):
        with mock.patch.object(os, "open", side_effect=os.open) as opened:
            self.write(content="new")
        modes = [call.args[2] for call in opened.call_args_list if str(call.args[0]).endswith(".tmp")]
        self.assertEqual(modes, [0o600, 0o600], "the kept version and the new one")

    def test_a_link_in_place_of_the_directory_is_refused(self):
        outside = tempfile.mkdtemp(prefix="indras-out-")
        self.addCleanup(shutil.rmtree, outside, ignore_errors=True)
        real = os.path.realpath

        def linked(path, **kwargs):  # what realpath says if .indras-net is a link; works without the right to make one
            return outside if path.endswith("previous") else real(path, **kwargs)

        with mock.patch("indras_net.execution.os.path.realpath", linked):
            self.assertIn("is a link", self.write(content="new"))
        try:
            os.symlink(outside, os.path.join(self.root, ".indras-net"), target_is_directory=True)
        except (OSError, NotImplementedError, AttributeError):
            pass  # not permitted on this host; the patched function above covers it
        else:
            self.assertIn("is a link", self.write(content="new"))
        self.assertEqual(self.read(), self.OLD)
        self.assertEqual(os.listdir(outside), [])


class TestSwarmWithSandbox(unittest.TestCase):
    def test_granted_write_executes_confined_and_ledger_intact(self):
        root = tempfile.mkdtemp(prefix="indras-sbx-swarm-")
        try:
            ex = SandboxedExecutor(root)
            scripted = {
                "writetask": H.mock_result(
                    effect_id="fs.write.workspace", args={"path": "out.md", "content": "swarm wrote this"}
                )
            }
            swarm, ledger = H.make_swarm(scripted=scripted, with_steward=True, executor=ex)
            result = swarm.run("writetask", {"input_trust_label": "trusted:audited"})
            executed = [o for o in result.occasion_results if o.executed]
            self.assertTrue(executed, "the granted fs.write should have executed")
            target = os.path.join(root, "out.md")
            self.assertTrue(os.path.isfile(target), "the gated effect wrote inside the sandbox")
            with open(target, encoding="utf-8") as fh:
                self.assertEqual(fh.read(), "swarm wrote this")
            self.assertTrue(ledger.verify(), "audit chain intact after a real execution")
        finally:
            shutil.rmtree(root, ignore_errors=True)

    def test_malicious_content_does_not_crash_run_or_tear_audit(self):
        root = tempfile.mkdtemp(prefix="indras-sbx-mal-")
        try:
            ex = SandboxedExecutor(root)
            scripted = {
                "badwrite": H.mock_result(effect_id="fs.write.workspace", args={"path": "x.txt", "content": 3.14})
            }
            swarm, ledger = H.make_swarm(scripted=scripted, with_steward=True, executor=ex)
            swarm.run("badwrite", {"input_trust_label": "trusted:audited"})  # must not raise
            self.assertTrue(ledger.verify(), "audit chain intact -- no torn record from a refused effect")
            self.assertFalse(os.path.exists(os.path.join(root, "x.txt")), "non-text content wrote nothing")
        finally:
            shutil.rmtree(root, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
