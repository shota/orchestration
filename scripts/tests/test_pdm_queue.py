#!/usr/bin/env python3
"""実運用のキューに触れず、コマンドラインから動作を確認する。"""
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "pdm-queue.py"
MESSAGE = ("【やることキュー】次のすぐできる項目を進めてください: Q1 題名（次の一手: 確認）。"
           "進められないなら scripts/pdm-queue.py で状態を直してください。\n")


class QueueTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.script = self.root / "scripts/pdm-queue.py"
        self.script.parent.mkdir()
        shutil.copy2(SCRIPT, self.script)
        self.project = "Test_1-a"
        self.config = self.root / "projects" / self.project / "project.yaml"
        self.config.parent.mkdir(parents=True)
        self.config.write_text("queue_nudge: true # 有効\n")
        self.directory = self.root / "state" / self.project
        self.path = self.directory / "queue.json"
        self.log = self.directory / "checks/queue-nudge.log"

    def cli(self, *args, project=None, ok=True):
        proc = subprocess.run([str(self.script), project or self.project, *args],
                              capture_output=True, text=True, timeout=15)
        if ok:
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(proc.stderr, "")
        else:
            self.assertEqual(proc.returncode, 1, proc.stderr)
            self.assertRegex(proc.stderr, "[ぁ-んァ-ヶ一-龯]")
            self.assertEqual(proc.stdout, "")
        return proc.stdout

    def add(self, *args):
        return self.cli("add", "--title", "題名", "--next", "確認", *args)

    def rows(self):
        return json.loads(self.cli("list", "--all", "--json"))

    def skip_reason(self, reason):
        before = self.log.read_text().splitlines() if self.log.exists() else []
        self.assertEqual(self.cli("nudge"), "")
        after = self.log.read_text().splitlines()
        self.assertEqual(after[:-1], before)
        self.assertIn(reason, after[-1])

    def history(self, index, minutes):
        queue = json.loads(self.path.read_text())
        now = datetime.now(timezone.utc)
        queue["items"][index]["nudges"] = [(now - timedelta(minutes=m)).isoformat() for m in minutes]
        self.path.write_text(json.dumps(queue))

    def test_persisted_sequence(self):
        self.add()
        self.assertEqual(json.loads(self.path.read_text()), {"seq": 1, "items": self.rows()})
        self.path.write_text(json.dumps({"seq": 40, "items": self.rows()}))
        self.cli("nudge")
        self.cli("done", "Q1")
        self.assertTrue(self.add().startswith("Q41\t"))
        self.assertEqual(json.loads(self.path.read_text()), {"seq": 41, "items": self.rows()})
        visible = json.loads(self.cli("list", "--json"))
        self.assertEqual([row["id"] for row in visible], ["Q41"])

    def test_project_without_config(self):
        self.config.unlink()
        self.add()
        self.assertTrue(self.cli("next").startswith("Q1\t"))
        before = self.path.read_bytes()
        self.assertEqual(self.cli("nudge", "--dry-run"), "")
        self.assertFalse(self.log.exists())
        self.skip_reason("無効")
        self.assertEqual(self.path.read_bytes(), before)

    def test_hyphenated_project(self):
        for project in ("-test", "--help", "-", "--"):
            with self.subTest(project=project):
                (self.root / "projects" / project).mkdir()
                self.cli("add", "--title", "題名", "--next", "確認", project=project)
                row, = json.loads(self.cli("list", "--json", project=project))
                self.assertEqual(row["id"], "Q1")

    def test_commands(self):
        self.assertEqual(self.cli("next"), "")
        self.assertEqual(self.rows(), [])
        self.add("--ticket", "T-1", "--waiting-on", "回答")
        old, = self.rows()
        self.assertEqual((old["priority"], old["ticket"], old["state"]), (3, "T-1", "ready"))
        self.assertIsNone(old["due"])
        self.cli("set", "Q1", "priority=-2", "state=scheduled", "title=新題名", "ticket=T-2",
                 "next_action=確認=完了", "waiting_on=", "not_before=2000-01-01T00:00:00Z",
                 "due=2030-02-03T01:02+09:00")
        row, = self.rows()
        self.assertEqual([row[k] for k in ("priority", "title", "ticket", "next_action",
                                          "waiting_on", "due", "created")],
                         [-2, "新題名", "T-2", "確認=完了", None, "2030-02-03T01:02+09:00", old["created"]])
        self.assertGreater(row["updated"], old["updated"])
        self.assertIn("Q1", self.cli("next"))
        self.cli("set", "Q1", "state=waiting_external", "not_before=", "due=")
        self.assertEqual(self.cli("next"), "")
        self.assertIsNone(self.rows()[0]["not_before"])
        self.assertIsNone(self.rows()[0]["due"])
        self.cli("done", "Q1")
        self.add()
        self.cli("drop", "Q2", "--reason", "対応済み")
        self.assertEqual(self.cli("list"), "")
        self.assertEqual(self.cli("next"), "")
        done, dropped = self.rows()
        self.assertEqual(done["state"], "done")
        self.assertEqual((dropped["state"], dropped["drop_reason"]), ("dropped", "対応済み"))

    def test_order(self):
        self.add()
        self.add("--due", "2030-01-01T00:00:00Z")
        self.add("--due", "2030-01-01T08:00:00+09:00")
        self.add("--priority", "1", "--state", "waiting_human")
        self.add("--due", "2030-01-01T09:00:00+09:00")
        self.assertEqual([row["id"] for row in self.rows()], ["Q4", "Q3", "Q2", "Q5", "Q1"])
        self.assertTrue(self.cli("next").startswith("Q3\t"))

    def test_invalid(self):
        for project in ("../projects/" + self.project, "不正", "unknown"):
            self.cli("list", project=project, ok=False)
        self.add()
        before = self.path.read_bytes()
        for args in [
            ("set", "Q1", "title=途中", "id=Q7"), ("set", "Q1", "nudges="),
            ("set", "Q1", "updated="), ("set", "Q1", "unknown"), ("set", "Q1", "priority=大"),
            ("set", "Q1", "state=other"), ("set", "Q1", "state=scheduled"),
            ("set", "Q1", "due=2030-01-01T12:00"), ("set", "Q1", "not_before=不正"),
            ("set", "Q1", "next_action="), ("done", "Q8"), ("drop", "Q1"),
            ("drop", "Q1", "--reason", " "), ("add", "--title", "題名"),
        ]:
            with self.subTest(args=args):
                self.cli(*args, ok=False)
                self.assertEqual(self.path.read_bytes(), before)

    def test_project_switches(self):
        self.assertEqual(self.cli("nudge", "--dry-run"), "")
        self.assertFalse(self.directory.exists())
        self.skip_reason("すぐできる項目がありません")
        self.add()
        for config in ("queue_nudge: false", "# queue_nudge: true", "queue_nudge: trueish",
                       "queue_nudge: true#文字列", "other:\n  queue_nudge: true"):
            self.config.write_text(config)
            self.skip_reason("無効")
        self.config.write_text("queue_nudge: true\n")
        stop = self.directory / "STOP"
        stop.touch()
        self.skip_reason("STOP")
        stop.unlink()
        lock = self.log.parent / "pdm-clear.lock"
        lock.write_text(str(os.getpid()))
        self.skip_reason("pdm-clear")
        lock.write_text("999999999")
        self.assertEqual(self.cli("nudge", "--dry-run"), MESSAGE)

    def test_scheduled_and_dry_run(self):
        self.add("--state", "scheduled", "--not-before", "2099-01-01T00:00:00Z")
        self.skip_reason("すぐできる項目がありません")
        self.cli("set", "Q1", "not_before=2000-01-01T00:00:00Z")
        before = self.path.read_bytes()
        log = self.log.read_bytes()
        self.assertEqual(self.cli("nudge", "--dry-run"), MESSAGE)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(self.cli("nudge"), MESSAGE)
        stamp, = self.rows()[0]["nudges"]
        self.assertIsNotNone(datetime.fromisoformat(stamp).utcoffset())
        after = self.path.read_bytes()
        self.assertEqual(self.cli("nudge", "--dry-run"), "")
        self.assertEqual(self.log.read_bytes(), log)
        self.assertEqual(self.path.read_bytes(), after)

    def test_item_limits_and_fallback(self):
        self.add()
        self.history(0, [19])
        self.skip_reason("20分以内")
        self.history(0, [21])
        self.assertEqual(self.cli("nudge"), MESSAGE)
        self.history(0, [150, 100, 65])
        self.skip_reason("3回")
        self.add()
        self.assertIn("Q2 題名", self.cli("nudge"))
        self.cli("done", "Q1")
        self.cli("set", "Q2", "state=waiting_human")
        self.skip_reason("すぐできる項目がありません")

    def test_project_hour_includes_closed_items(self):
        self.add()
        self.add()
        self.add()
        self.cli("done", "Q2")
        self.cli("drop", "Q3", "--reason", "中止")
        self.history(1, [55, 32])
        self.history(2, [59, 8])
        self.skip_reason("直近1時間")
        self.history(2, [61, 8])
        self.assertEqual(self.cli("nudge"), MESSAGE)

    def test_concurrent_updates(self):
        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(lambda _: self.add(), range(10)))
            self.assertEqual([row["id"] for row in self.rows()], [f"Q{i}" for i in range(1, 11)])
            messages = list(pool.map(lambda _: self.cli("nudge"), range(8)))
        self.assertEqual(len({message for message in messages if message}), 4)
        self.assertEqual(messages.count(""), 4)
        self.assertEqual(sum(len(row["nudges"]) for row in self.rows()), 4)

    def test_corrupt_file_is_preserved(self):
        self.directory.mkdir(parents=True)
        self.path.write_text("{")
        self.cli("add", "--title", "題名", "--next", "確認", ok=False)
        self.assertEqual(self.path.read_text(), "{")


if __name__ == "__main__":
    unittest.main()
