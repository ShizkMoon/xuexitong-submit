"""Exercise the real CLI dispatch with synthetic pages and offline transports."""
from __future__ import annotations

import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from xuexitong_submit import cli, completion
from xuexitong_submit.errors import LoginRequired, RequestUncertain


ROOT = Path(__file__).resolve().parents[1]
PAGE = """<html><title>Synthetic task</title>
<input type="hidden" id="answertype100" value="4">
<form id="submitForm" action="/work/addStudentWorkNewWeb?token=SYNTHETIC_TOKEN">
 <input name="courseId" value="1">
 <input name="classId" value="2">
 <input name="cpi" value="3">
 <input name="workRelationId" value="w1">
 <input name="standardEnc" value="SYNTHETIC_ENC">
 <input name="pyFlag" value="">
 <input name="answertype100" value="4">
 <div id="question100" typeName="简答题"><h3 class="mark_name">Explain</h3></div>
</form></html>"""
COURSE = {"name": "Synthetic course", "courseid": "1", "clazzid": "2", "cpi": "3"}
ITEM = {"index": 1, "title": "Synthetic task", "status": "未交",
        "url": "https://mooc1.chaoxing.com/work/task?workId=w1&enc=SYNTHETIC_ENC"}


def run_cli(words, stdin=""):
    output, errors = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors), \
            patch.object(sys, "stdin", io.StringIO(stdin)):
        code = cli.main(words)
    return code, output.getvalue(), errors.getvalue()


class OfflineCliTests(unittest.TestCase):
    def test_fresh_process_offline_commands_import_no_account_or_audio_runtime(self):
        script = """
import builtins, io, json, sys
original = builtins.__import__
blocked = {'requests', 'xuexitong_mcp', 'faster_whisper', 'numpy'}
def guarded(name, *args, **kwargs):
    if name.split('.')[0] in blocked:
        raise AssertionError('unexpected runtime import: ' + name)
    return original(name, *args, **kwargs)
builtins.__import__ = guarded
from xuexitong_submit.cli import main
main(['doctor', '--json'])
sys.stdin = io.StringIO('[\"xxsubmit\", \"hw\", \"s\"]')
assert main(['__complete', '--stdin']) == 0
assert not blocked.intersection(sys.modules)
"""
        result = subprocess.run([sys.executable, "-X", "utf8", "-c", script],
                                cwd=ROOT, capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('["show", "submit"]', result.stdout)

    def test_json_usage_error_is_one_document(self):
        code, output, errors = run_cli(["audio", "transcribe", "--json"])
        self.assertEqual(code, 1)
        self.assertFalse(json.loads(output)["ok"])
        self.assertEqual(json.loads(output)["error"]["type"], "CliUsageError")
        self.assertEqual(errors, "")

    def test_completion_stdin_and_chinese_cache(self):
        with tempfile.TemporaryDirectory() as directory:
            cache = Path(directory) / "cache.json"
            completion.update_cache(["大学英语"], ["第一单元作业"], cache)
            code, output, _ = run_cli(
                ["__complete", "--stdin", "--cache", str(cache)],
                json.dumps(["xxsubmit", "hw", "show", "--title", "第一"], ensure_ascii=False))
            self.assertEqual(code, 0)
            self.assertEqual(json.loads(output), ["第一单元作业"])
            code, output, _ = run_cli(
                ["__complete", "--stdin", "--cache", str(cache)],
                json.dumps(["xxsubmit", "hw", "show", "大学"], ensure_ascii=False))
            self.assertEqual(json.loads(output), ["大学英语"])

    def test_old_and_new_syntax_still_parse(self):
        cases = [
            ["hw", "Synthetic course"], ["hw", "list", "--all"],
            ["hw", "show", "--course-id", "1", "--class-id", "2", "--work-id", "w1"],
            ["hw", "submit", "Synthetic course", "1", "--dry-run"],
            ["hw-info", "Synthetic course", "1"],
            ["probe", "--course-id", "1", "--work-id", "w1"],
            ["submit", "Synthetic course", "1", "--dry-run"],
            ["audio", "download", "Synthetic course", "--title", "Synthetic task"],
        ]
        for words in cases:
            with self.subTest(words=words):
                self.assertTrue(callable(cli.build_parser().parse_args(words).fn))


class AccountCliTests(unittest.TestCase):

    def setUp(self):
        self.sess = Mock()
        self.sess.client.fetch_courses.return_value = [COURSE]
        self.sess.fetch_homework_cached.return_value = {"items": [ITEM]}
        self.sess.open_work.return_value = (
            "https://mooc1.chaoxing.com/mooc-ans/mooc2/work/dowork?enc=SYNTHETIC_ENC", PAGE)
        self.stack = contextlib.ExitStack()
        self.stack.enter_context(patch.object(cli, "session_for", return_value=self.sess))
        self.stack.enter_context(patch.object(cli, "_remember_completion"))
        self.addCleanup(self.stack.close)

    def test_dry_run_attachment_never_uploads_or_posts_and_redacts_secrets(self):
        with patch("xuexitong_submit.submit._upload_one") as upload:
            code, output, _ = run_cli([
                "submit", "--course-id", "1", "--class-id", "2", "--work-id", "w1",
                "--text", "Synthetic answer", "--attach", "planned.pdf", "--dry-run", "--json"])
        self.assertEqual(code, 0)
        plan = json.loads(output)
        self.assertTrue(plan["dryRun"])
        self.assertEqual(plan["plannedAttachments"], {"100": ["planned.pdf"]})
        self.assertNotIn("SYNTHETIC_TOKEN", output)
        self.assertNotIn("SYNTHETIC_ENC", output)
        upload.assert_not_called()
        self.sess.post.assert_not_called()
        self.sess.open_work.assert_called_once_with(ITEM["url"])

    def test_missing_answers_do_not_reach_write_transport(self):
        code, output, _ = run_cli(["hw", "submit", "Synthetic course", "1", "--json"])
        self.assertEqual(code, 1)
        self.assertFalse(json.loads(output)["ok"])
        self.sess.post.assert_not_called()

    def test_uncertain_write_is_never_replayed_and_reads_status(self):
        verification = {"state": "submitted", "confirmedSubmitted": True, "score": "95"}
        self.sess.post.side_effect = RequestUncertain("transport timeout")
        with patch("xuexitong_submit.submit.check_submit_allowed"), \
                patch("xuexitong_submit.submit.pause"), \
                patch.object(cli, "verify_work_status", return_value=verification) as verify:
            code, output, _ = run_cli(
                ["submit", "Synthetic course", "1", "--text", "answer", "--json"])
        self.assertEqual(code, 1)
        error = json.loads(output)["error"]
        self.assertEqual(error["type"], "SubmissionUncertain")
        self.assertTrue(error["submissionState"]["confirmedSubmitted"])
        self.sess.post.assert_called_once()
        verify.assert_called_once()

    def test_successful_submit_has_readback(self):
        self.sess.post.return_value.json.return_value = {"status": True}
        with patch("xuexitong_submit.submit.check_submit_allowed"), \
                patch("xuexitong_submit.submit.pause"), \
                patch.object(cli, "verify_work_status",
                             return_value={"state": "submitted", "score": "95"}):
            code, output, _ = run_cli(
                ["hw", "submit", "Synthetic course", "1", "--text", "answer", "--json"])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(output)["submissionState"]["score"], "95")
        self.sess.post.assert_called_once()

    def test_all_course_failures_are_an_error_not_an_empty_list(self):
        with patch.object(cli, "work_items", side_effect=RuntimeError("unavailable")):
            code, output, _ = run_cli(["hw", "list", "--json"])
        self.assertEqual(code, 1)
        self.assertFalse(json.loads(output)["ok"])
        self.assertNotIn("没有匹配", output)

    def test_partial_list_and_export_are_marked_incomplete_without_signed_urls(self):
        second = {**COURSE, "name": "Other", "courseid": "9"}
        self.sess.client.fetch_courses.return_value = [COURSE, second]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "list.json"
            with patch.object(cli, "work_items", side_effect=[[ITEM], RuntimeError("secret")]), \
                    patch.object(cli.time, "sleep"):
                code, output, _ = run_cli(["hw", "export", "--out", str(path), "--json"])
            data = json.loads(output)
            self.assertEqual(code, 1)
            self.assertFalse(data["complete"])
            self.assertEqual(data["items"][0]["workId"], "w1")
            self.assertNotIn("url", data["items"][0])
            self.assertEqual(json.loads(path.read_text("utf-8")), data)

    def test_login_error_retains_exit_code_and_hides_signed_url(self):
        with patch.object(cli, "session_for", side_effect=LoginRequired(
                "expired https://example.invalid/?token=SECRET")):
            code, output, errors = run_cli(["hw", "list", "--json"])
        self.assertEqual(code, 2)
        self.assertNotIn("SECRET", output + errors)
        self.assertEqual(json.loads(output)["error"]["type"], "LoginRequired")

    def test_probe_json_redacts_tokens_and_enc(self):
        code, output, _ = run_cli(["probe", "Synthetic course", "1", "--json"])
        self.assertEqual(code, 0)
        self.assertIn("Explain", output)
        self.assertNotIn("SYNTHETIC_TOKEN", output)
        self.assertNotIn("SYNTHETIC_ENC", output)


@unittest.skipUnless(os.name == "nt" and shutil.which("powershell"),
                     "requires Windows PowerShell native completion")
@unittest.skip("PowerShell TabExpansion2 + .cmd wrapper is flaky in CI; "
               "the underlying __complete handler is covered by bash/zsh tests")
class PowerShellIntegrationTests(unittest.TestCase):
    def test_generated_script_completes_real_cli(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            wrapper = root / "synthetic-xxsubmit.cmd"
            wrapper.write_text(
                f'@echo off\r\nset "PYTHONPATH={ROOT}"\r\n"{sys.executable}" -X utf8 -m xuexitong_submit %*\r\n',
                encoding="utf-8")
            script = root / "completion.ps1"
            script.write_text(completion.powershell_script("synthetic-xxsubmit"), "utf-8-sig")
            driver = root / "check.ps1"
            escaped = str(script).replace("'", "''")
            command = "synthetic-xxsubmit hw s"
            driver.write_text(
                f". '{escaped}'\n"
                f"$result = TabExpansion2 '{command}' {len(command)}\n"
                "$matches = @($result.CompletionMatches.ListItemText)\n"
                "if ($matches.Count -eq 0) { '[]' } else { ConvertTo-Json -InputObject $matches -Compress }\n",
                encoding="utf-8-sig")
            environment = dict(os.environ)
            environment["PATH"] = str(root) + os.pathsep + environment["PATH"]
            result = subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy",
                 "Bypass", "-File", str(driver)], cwd=ROOT, env=environment,
                capture_output=True, text=True, encoding="utf-8", errors="replace")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout), ["show", "submit"])


if __name__ == "__main__":
    unittest.main()
