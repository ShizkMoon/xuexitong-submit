"""Synthetic listening pages and mocked local transcription; no platform writes."""
from __future__ import annotations

import builtins
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from xuexitong_submit import audio
from xuexitong_submit.models import Answer
from xuexitong_submit.pages import describe, parse_dowork


CHILD_A = "11111111-1111-4111-8111-111111111111"
CHILD_B = "22222222-2222-4222-8222-222222222222"
OBJECT_ID = "a" * 32
PAGE_URL = "https://mooc1.chaoxing.com/mooc-ans/mooc2/work/dowork"
PAGE = f"""<html><title>Synthetic listening</title>
<input type="hidden" id="answertype99" value="19">
<form id="submitForm" action="/mooc-ans/work/addStudentWorkNewWeb">
<input type="hidden" name="answertype99" value="19">
<div id="question99" typeName="听力题">
<h3 class="mark_name"><p>{"Full listening instructions. " * 15}</p></h3>
<iframe class="ans-insertaudio-module audio" data="{OBJECT_ID}"
 filename="../sample.mp3"></iframe>
<div class="reading_answer extra" itemId="{CHILD_A}" qtype="0">
 <div class="reader_answer_tit"><p>First <strong>&amp;</strong> question?</p>
 <div>Nested title line</div></div>
 <div class="answer"><span class="num_option">A</span>
 <div class="answer_p"><p>alpha</p><p>next line</p></div></div>
 <div class="answer"><span class="num_option">B</span>
 <div class="answer_p"><p>beta</p></div></div>
</div>
<div class='reading_answer' itemId='{CHILD_B}' qtype='1'>
 <div class='reader_answer_tit'>Second question?</div>
 <ul class="mark_letter"><li>A. <p>red</p></li><li>B. <p>blue</p></li></ul>
</div>
</div>
<div id="question100" typeName="单选题">
 <h3 class="mark_name">Separate question</h3>
 <ul class="mark_letter"><li>A. <p>separate</p></li></ul>
</div></form></html>"""


class ListeningPageTests(unittest.TestCase):
    def test_children_and_media_are_native_without_parent_option_leak(self):
        page = parse_dowork(PAGE, PAGE_URL)
        parent = page.question("99")
        self.assertEqual(len(page.questions), 2)
        self.assertEqual(parent.options, [])
        self.assertEqual([q.qid for q in parent.children], [CHILD_A, CHILD_B])
        self.assertEqual([q.answer_type for q in parent.children], ["0", "1"])
        self.assertEqual(parent.children[0].options,
                         [("A", "alpha next line"), ("B", "beta")])
        self.assertIn("Nested title line", parent.children[0].stem_text)
        self.assertIsNone(page.question(CHILD_A))
        self.assertEqual(parent.audio, [{"objectid": OBJECT_ID, "filename": "../sample.mp3"}])
        self.assertEqual(page.question("100").options, [("A", "separate")])

    def test_description_preserves_full_stems_children_and_audio(self):
        result = describe(parse_dowork(PAGE, PAGE_URL))["questions"][0]
        self.assertGreater(len(result["stem"]), 200)
        self.assertEqual(result["children"][0]["qid"], CHILD_A)
        self.assertEqual(result["audio"][0]["objectid"], OBJECT_ID)

    def test_planned_attachments_are_nonempty_and_defaults_are_independent(self):
        first = Answer("99", planned_attachments=["report.pdf"])
        self.assertFalse(first.is_empty())
        self.assertTrue(Answer("99").is_empty())


class FakeResponse:
    def __init__(self, data=None, chunks=(), content_type="audio/mpeg", url=""):
        self.data = data
        self.chunks = chunks
        self.headers = {"Content-Type": content_type}
        self.url = url
        self.closed = False

    def raise_for_status(self):
        pass

    def json(self):
        return self.data

    def iter_content(self, chunk_size):
        yield from self.chunks

    def close(self):
        self.closed = True


class DownloadTests(unittest.TestCase):
    def test_external_redirect_is_rejected_before_following(self):
        response = FakeResponse({"http": "https://s1.ananas.chaoxing.com/test.mp3"})
        redirect = FakeResponse()
        redirect.status_code = 302
        redirect.headers["Location"] = "https://untrusted.example/audio.mp3"
        sess = SimpleNamespace(get=Mock(side_effect=[response, redirect]))
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(ValueError):
                audio.download_audio(sess, parse_dowork(PAGE, PAGE_URL), directory)
            self.assertEqual(list(Path(directory).iterdir()), [])
        self.assertEqual(sess.get.call_count, 2)
        self.assertTrue(redirect.closed)

    def test_get_only_official_metadata_stream_and_safe_filename(self):
        page = parse_dowork(PAGE, PAGE_URL)
        # Duplicate references in nested children should download once.
        page.questions[0].children[0].audio = page.questions[0].audio[:]
        metadata = FakeResponse({"http": "https://s1.ananas.chaoxing.com/audio/test.mp3"})
        response = FakeResponse(chunks=[b"ID3", b"synthetic mp3 bytes"])
        session = SimpleNamespace(get=Mock(side_effect=[metadata, response]))
        with tempfile.TemporaryDirectory() as directory:
            rows = audio.download_audio(session, page, directory)
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["filename"], "sample.mp3")
            self.assertEqual(Path(rows[0]["path"]).parent, Path(directory).resolve())
            self.assertEqual(Path(rows[0]["path"]).read_bytes(), b"ID3synthetic mp3 bytes")
            self.assertFalse(list(Path(directory).glob("*.part")))
        self.assertEqual(session.get.call_count, 2)
        self.assertTrue(session.get.call_args.kwargs["stream"])
        self.assertTrue(metadata.closed and response.closed)

    def test_nonofficial_media_and_bad_response_fail_without_partial_files(self):
        for url, chunks, ctype in [
                ("https://untrusted.example/audio.mp3", [b"ID3ok"], "audio/mpeg"),
                ("https://s1.ananas.chaoxing.com/a.mp3", [b"<html>login"], "audio/mpeg"),
                ("https://s1.ananas.chaoxing.com/a.mp3", [b"error"], "application/json")]:
            with self.subTest(url=url, content_type=ctype), tempfile.TemporaryDirectory() as directory:
                session = SimpleNamespace(get=Mock(side_effect=[
                    FakeResponse({"http": url}), FakeResponse(chunks=chunks, content_type=ctype)]))
                with self.assertRaises(ValueError):
                    audio.download_audio(session, parse_dowork(PAGE, PAGE_URL), directory)
                self.assertEqual(list(Path(directory).iterdir()), [])

    def test_stream_failure_cleans_temporary_file(self):
        def chunks():
            yield b"ID3partial"
            raise OSError("connection lost")
        response = FakeResponse(chunks=chunks())
        session = SimpleNamespace(get=Mock(side_effect=[
            FakeResponse({"http": "https://s1.ananas.chaoxing.com/test.mp3"}), response]))
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(OSError):
                audio.download_audio(session, parse_dowork(PAGE, PAGE_URL), directory)
            self.assertEqual(list(Path(directory).iterdir()), [])
        self.assertTrue(response.closed)


class TranscriptionTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.source = self.root / "one.mp3"
        self.source.write_bytes(b"ID3synthetic")
        self.manifest = self.root / "manifest.json"
        self.manifest.write_text(json.dumps({"audio": [{
            "number": 1, "filename": "one.mp3", "path": "one.mp3",
            "bytes": self.source.stat().st_size}]}), "utf-8")
        self.model_factory = Mock(return_value=Mock())
        self.whisper_module = SimpleNamespace(WhisperModel=self.model_factory)
        self.transcript = {"duration": 1.0, "segments": [
            {"start": 0.0, "end": 1.0, "text": "Synthetic."}], "text": "Synthetic."}

    def run_transcription(self, **kwargs):
        with patch.dict(sys.modules, {"faster_whisper": self.whisper_module}), \
                patch.object(audio, "_transcribe_one", return_value=self.transcript):
            return audio.transcribe_manifest(self.manifest, cache_dir=self.root, **kwargs)

    def test_cached_or_empty_selection_never_imports_heavy_dependencies(self):
        initial = self.run_transcription()
        self.assertEqual(initial["processed"], 1)
        original_import = builtins.__import__

        def guard(name, *args, **kwargs):
            if name.split(".")[0] in {"numpy", "faster_whisper"}:
                self.fail("Heavy import on a cache hit or empty selection: " + name)
            return original_import(name, *args, **kwargs)

        with patch("builtins.__import__", side_effect=guard):
            cached = audio.transcribe_manifest(self.manifest, cache_dir=self.root)
            empty = audio.transcribe_manifest(self.manifest, only=[], cache_dir=self.root)
        self.assertEqual(cached["cached"], 1)
        self.assertEqual(cached["processed"], 0)
        self.assertEqual(empty["results"], [])
        json.dumps(cached, allow_nan=False)

    def test_hash_settings_and_corrupt_result_invalidate_cache(self):
        self.run_transcription()
        self.source.write_bytes(b"ID3changed contents")
        changed = self.run_transcription()
        self.assertEqual(changed["processed"], 1)
        accurate = self.run_transcription(profile="accurate")
        self.assertEqual(accurate["processed"], 1)
        self.assertEqual(accurate["settings"]["model"], "small.en")
        path = Path(accurate["results"][0]["path"])
        path.write_text("{partial", "utf-8")
        self.assertEqual(self.run_transcription(profile="accurate")["processed"], 1)

    def test_profiles_model_threads_and_local_cache_only(self):
        result = self.run_transcription(profile="accurate", model="base.en", threads=2, beam_size=3)
        self.assertEqual(result["settings"]["model"], "base.en")
        self.model_factory.assert_called_once_with(
            "base.en", device="cpu", compute_type="int8", cpu_threads=2, num_workers=1,
            download_root=str(self.root / "whisper-models"), local_files_only=True)
        self.assertEqual(result["settings"]["beamSize"], 3)
        with self.assertRaises(ValueError):
            audio.transcribe_manifest(self.manifest, threads=0)

    def test_silence_is_completed_cache_and_forced_run_reprocesses(self):
        self.transcript = {"duration": 1.0, "segments": [], "text": ""}
        self.run_transcription()
        self.assertEqual(self.run_transcription()["cached"], 1)
        self.assertEqual(self.run_transcription(force=True)["processed"], 1)

    def test_atomic_failure_does_not_leave_partial_transcript(self):
        with patch.dict(sys.modules, {"faster_whisper": self.whisper_module}), \
                patch.object(audio, "_transcribe_one", side_effect=RuntimeError("decode failed")):
            with self.assertRaises(RuntimeError):
                audio.transcribe_manifest(self.manifest, cache_dir=self.root)
        self.assertFalse(list(self.root.glob("listening-transcript-*")))
        self.assertFalse(list(self.root.glob("*.part")))

    def test_decode_closes_generator_and_memmap_on_success_or_failure(self):
        for fail in (False, True):
            with self.subTest(fail=fail):
                mapped = SimpleNamespace(_mmap=Mock())
                numpy = SimpleNamespace(memmap=Mock(return_value=mapped), float32="float32")
                closed = []

                def segments():
                    try:
                        yield SimpleNamespace(start=0, end=1, text=" synthetic ")
                        if fail:
                            raise RuntimeError("inference interrupted")
                    finally:
                        closed.append(True)

                model = Mock()
                model.transcribe.return_value = (segments(), SimpleNamespace(duration=1.0))
                pcm_paths = []

                def decode(command, **kwargs):
                    pcm = Path(command[-1])
                    pcm.write_bytes(b"\0" * 16)
                    pcm_paths.append(pcm)

                with patch.dict(sys.modules, {"numpy": numpy}), \
                        patch.object(audio.shutil, "which", return_value="ffmpeg"), \
                        patch.object(audio.subprocess, "run", side_effect=decode):
                    if fail:
                        with self.assertRaises(RuntimeError):
                            audio._transcribe_one(model, {"path": str(self.source)},
                                                  audio._settings("low-memory", None, None, 5),
                                                  self.root)
                    else:
                        result = audio._transcribe_one(model, {"path": str(self.source)},
                                                       audio._settings("low-memory", None, None, 5),
                                                       self.root)
                        self.assertEqual(result["text"], "synthetic")
                mapped._mmap.close.assert_called_once()
                self.assertEqual(closed, [True])
                self.assertTrue(all(not path.exists() for path in pcm_paths))
                self.assertEqual(list((self.root / "xuexitong-listening/tmp").iterdir()), [])

    def test_failed_ffmpeg_removes_decode_directory(self):
        numpy = SimpleNamespace(memmap=Mock(), float32="float32")
        with patch.dict(sys.modules, {"numpy": numpy}), \
                patch.object(audio.shutil, "which", return_value="ffmpeg"), \
                patch.object(audio.subprocess, "run", side_effect=subprocess.CalledProcessError(1, "ffmpeg")):
            with self.assertRaises(subprocess.CalledProcessError):
                audio._transcribe_one(Mock(), {"path": str(self.source)},
                                      audio._settings("low-memory", None, None, 5), self.root)
        numpy.memmap.assert_not_called()
        self.assertEqual(list((self.root / "xuexitong-listening/tmp").iterdir()), [])


if __name__ == "__main__":
    unittest.main()
