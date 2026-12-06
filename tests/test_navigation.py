# -*- coding: utf-8 -*-
"""Offline target selection and submission readback tests."""

from __future__ import annotations

import unittest
from unittest.mock import Mock, patch

import requests

from xuexitong_submit.nav import (
    resolve_course, resolve_work, verify_work_status, work_id_of, work_item,
)


def response(status=200, body=""):
    result = requests.Response()
    result.status_code = status
    result.url = "https://example.invalid/work"
    result._content = body.encode("utf-8")
    return result


def course(name="Course", course_id="1", class_id="11"):
    return {"name": name, "courseid": course_id, "clazzid": class_id, "cpi": "100"}


def item(work_id="w1", title="Task", status="未交"):
    return {"title": title, "status": status,
            "url": f"https://example.invalid/work/task?workId={work_id}&enc=secret"}


class CourseSelectionTests(unittest.TestCase):
    def test_duplicate_name_requires_class_id(self):
        sess = Mock()
        sess.client.fetch_courses.return_value = [course(), course(class_id="12")]
        with self.assertRaises(ValueError):
            resolve_course(sess, "Course")
        self.assertEqual(resolve_course(sess, "Course", class_id="12")["clazzid"], "12")

    def test_exact_name_priority_and_conflicting_identifiers(self):
        sess = Mock()
        sess.client.fetch_courses.return_value = [
            course("Course extended"), course("Course", "2", "22")]
        self.assertEqual(resolve_course(sess, "Course")["courseid"], "2")
        with self.assertRaises(ValueError):
            resolve_course(sess, "Course", course_id="1", class_id="22")

    def test_empty_course_never_chooses_first(self):
        with self.assertRaises(ValueError):
            resolve_course(Mock())


class WorkSelectionTests(unittest.TestCase):
    def setUp(self):
        self.course = course()
        self.sess = Mock()
        self.items = [item("w2", "Task extended"), item("w1", "Task")]
        self.sess.fetch_homework_cached.return_value = {"items": self.items}

    def test_ids_from_explicit_fields_or_url(self):
        self.assertEqual(work_id_of({"workId": "explicit", "url": "?workId=url"}), "explicit")
        self.assertEqual(work_id_of({"work_id": 123}), "123")
        self.assertEqual(work_id_of({"url": "/task?workRelationId=relation"}), "relation")
        self.assertEqual(work_id_of({"url": "/task?workid=lower"}), "lower")

    def test_stable_id_survives_list_reorder(self):
        selected = work_item(self.sess, self.course, work_id="w1")
        self.assertEqual(selected["index"], 2)
        self.assertEqual(work_id_of(selected), "w1")
        self.assertEqual(work_item(self.sess, self.course, 1)["title"], "Task extended")

    def test_conflicting_index_title_or_id_rejected(self):
        for kwargs in ({"index": 1, "work_id": "w1"},
                       {"index": 1, "title": "Task"},
                       {"work_id": "w2", "title": "Task"}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                work_item(self.sess, self.course, **kwargs)

    def test_duplicate_titles_rejected(self):
        self.items.append(item("w3", "Task"))
        with self.assertRaises(ValueError):
            work_item(self.sess, self.course, title="Task")

    def test_resolve_across_courses_rejects_duplicates_and_incomplete_queries(self):
        courses = [course(), course("Other", "2", "22")]
        self.sess.client.fetch_courses.return_value = courses
        with patch("xuexitong_submit.nav.work_items", return_value=[item()]):
            with self.assertRaises(ValueError):
                resolve_work(self.sess, work_id="w1")
        with patch("xuexitong_submit.nav.work_items",
                   side_effect=[[item()], RuntimeError("enc=secret")]):
            with self.assertRaises(RuntimeError) as caught:
                resolve_work(self.sess, work_id="w1")
        self.assertNotIn("secret", str(caught.exception))

    def test_unique_cross_course_result(self):
        self.sess.client.fetch_courses.return_value = [
            course(), course("Other", "2", "22")]
        with patch("xuexitong_submit.nav.work_items", side_effect=[
                [item("w2")], [item("w1")]]):
            selected_course, selected_item = resolve_work(self.sess, work_id="w1")
        self.assertEqual(selected_course["courseid"], "2")
        self.assertEqual(work_id_of(selected_item), "w1")


class VerificationTests(unittest.TestCase):
    def setUp(self):
        self.sess = Mock()
        self.course = course()
        self.sess._hw_result_cache = {("1", "11"): "stale"}
        self.sess.client._hw_cache = {("1", "11"): "stale"}
        self.sess.get.return_value = response(200, "<html>read-only preview</html>")

    def verify(self, status, body=None):
        self.sess.fetch_homework_cached.return_value = {"items": [
            item("other", status="已提交"), item(status=status)]}
        if body is not None:
            self.sess.get.return_value = response(200, body)
        return verify_work_status(self.sess, course=self.course, work_id="w1")

    def test_refreshed_submitted_list_is_evidence_and_caches_invalidated(self):
        result = self.verify("已交")
        self.assertTrue(result["confirmedSubmitted"])
        self.assertEqual(result["state"], "submitted")
        self.assertEqual(self.sess._hw_result_cache, {})
        self.assertEqual(self.sess.client._hw_cache, {})
        self.assertNotIn("secret", str(result))
        self.sess.post.assert_not_called()

    def test_pending_stays_pending_despite_200_preview(self):
        result = self.verify("未交")
        self.assertEqual(result["state"], "pending")
        self.assertFalse(result["confirmedSubmitted"])

    def test_unknown_preview_200_and_status_true_not_evidence(self):
        result = self.verify("已截止", '{"status":true}')
        self.assertEqual(result["state"], "unknown")
        self.assertFalse(result["confirmedSubmitted"])

    def test_score_visible_in_detail_is_reported(self):
        result = self.verify("已批阅", "<p>作业详情 Task 题量: 1 满分: 100 得分: 87 分</p>")
        self.assertEqual(result["score"], "87")
        self.assertTrue(result["confirmedSubmitted"])

    def test_conflicting_fresh_evidence_is_unknown(self):
        result = self.verify("未交", "<p>提交状态：已提交</p>")
        self.assertEqual(result["state"], "unknown")
        self.assertFalse(result["confirmedSubmitted"])

    def test_get_failure_keeps_status_unknown_without_secret_error(self):
        self.sess.fetch_homework_cached.return_value = {"items": []}
        self.sess.get.side_effect = RuntimeError("url?enc=secret")
        result = verify_work_status(self.sess, course=self.course, work_id="w1",
                                   work_url=item()["url"])
        self.assertEqual(result["state"], "unknown")
        self.assertNotIn("secret", str(result))
        self.sess.post.assert_not_called()


if __name__ == "__main__":
    unittest.main()
