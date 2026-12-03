#!/usr/bin/env python3
"""プロジェクトのやることキューを操作する。"""
import argparse
import fcntl
import json
import os
import re
import sys
import tempfile
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STATES = ("ready", "waiting_human", "waiting_external", "scheduled", "done", "dropped")
FIELDS = ("state", "priority", "next_action", "waiting_on", "due", "not_before", "title", "ticket")


class Parser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(1, f"引数が正しくありません。{self.prog} --help を確認してください。\n")


def arguments():
    parser = Parser(description=__doc__, allow_abbrev=False)
    parser.add_argument("project")
    commands = parser.add_subparsers(dest="command", required=True)
    add = commands.add_parser("add", allow_abbrev=False)
    add.add_argument("--title", required=True)
    add.add_argument("--next", dest="next_action", required=True)
    add.add_argument("--priority", default="3")
    add.add_argument("--state", default="ready")
    for option in ("ticket", "due", "not-before", "waiting-on"):
        add.add_argument("--" + option)
    edit = commands.add_parser("set")
    edit.add_argument("id")
    edit.add_argument("changes", nargs="+")
    commands.add_parser("done").add_argument("id")
    drop = commands.add_parser("drop", allow_abbrev=False)
    drop.add_argument("id")
    drop.add_argument("--reason", required=True)
    listing = commands.add_parser("list", allow_abbrev=False)
    listing.add_argument("--all", action="store_true")
    listing.add_argument("--json", action="store_true")
    commands.add_parser("next")
    commands.add_parser("nudge", allow_abbrev=False).add_argument("--dry-run", action="store_true")
    argv = sys.argv[1:]
    # コマンド直前のプロジェクト名は、先頭がハイフンでも位置引数として渡す。
    if len(argv) >= 2 and argv[0].startswith("-") and argv[1] in commands.choices:
        argv = ["--", *argv]
    return parser.parse_args(argv)


def instant(value):
    try:
        date = datetime.fromisoformat(value[:-1] + "+00:00" if value.endswith("Z") else value)
        if date.utcoffset() is None or not re.match(r"^\d{4}-\d\d-\d\d[Tt ]\d\d", value):
            raise ValueError
        return date
    except ValueError:
        raise ValueError("日時は時間帯付きの ISO 8601 で指定してください。") from None


def field(name, value):
    if name not in FIELDS:
        raise ValueError(f"変更できない項目です（{name}）。")
    if name == "priority":
        try:
            return int(value)
        except ValueError:
            raise ValueError("優先順位は整数で指定してください。") from None
    if name == "state" and value not in STATES:
        raise ValueError("状態の指定が正しくありません。")
    if name in ("title", "next_action") and not value.strip():
        raise ValueError("題名と次の一手を入力してください。")
    if name in ("due", "not_before") and value:
        instant(value)
    return value or None


def save(path, queue):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=".queue-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(queue, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


def update(args, queue, now):
    items = queue["items"]
    if args.command == "add":
        item = {key: field(key, getattr(args, key)) for key in FIELDS}
        queue["seq"] += 1
        item.update(id=f'Q{queue["seq"]}', created=now, nudges=[])
        items.append(item)
    else:
        item = next((row for row in items if row["id"] == args.id), None)
        if item is None:
            raise ValueError(f"項目が見つかりません（{args.id}）。")
        if args.command == "set":
            for change in args.changes:
                key, separator, value = change.partition("=")
                if not separator:
                    raise ValueError("変更は 項目名=値 で指定してください。")
                item[key] = field(key, value)
        elif args.command == "drop":
            if not args.reason.strip():
                raise ValueError("中止の理由を入力してください。")
            item.update(state="dropped", drop_reason=args.reason)
        else:
            item["state"] = "done"
    if item["state"] == "scheduled" and not item["not_before"]:
        raise ValueError("日時待ちには not_before が必要です。")
    item["updated"] = now
    return item


def ordered(items):
    # 元の配列は追加順。優先順位と期限が同じなら安定ソートで追加順を保つ。
    last = datetime.max.replace(tzinfo=timezone.utc)
    return sorted(items, key=lambda i: (i["priority"], i["due"] is None,
                                       instant(i["due"]) if i["due"] else last))


def ready(items, now):
    return [i for i in ordered(items) if i["state"] == "ready" or
            (i["state"] == "scheduled" and i["not_before"] and instant(i["not_before"]) <= now)]


def clear_running(directory):
    try:
        value = (directory / "checks/pdm-clear.lock").read_text().strip()
    except FileNotFoundError:
        return False
    if not re.fullmatch(r"[1-9][0-9]*", value):
        return False
    try:
        os.kill(int(value), 0)
    except (ProcessLookupError, OverflowError):
        return False
    except PermissionError:
        pass
    return True


def enabled(config):
    return re.search(r"^queue_nudge:[ \t]+true(?:[ \t]+#.*|[ \t]*)$", config, re.MULTILINE)


def pause_reason(directory):
    if (directory / "STOP").exists():
        return "STOP があります。"
    if clear_running(directory):
        return "pdm-clear が実行中です。"
    return ""


def nudge_time(entry):
    return instant(entry["time"] if isinstance(entry, dict) else entry)


def hour_full(items, watch, now):
    cutoff = now - timedelta(hours=1)
    # 見張りは項目数にかかわらず1通。結果だけの送信も batches に含む。
    stops = sum(nudge_time(entry) > cutoff for item in items for entry in item["nudges"]
                if not isinstance(entry, dict) or entry.get("source") != "watch")
    return stops + sum(instant(t) > cutoff for t in watch.get("batches", [])) >= 4


def item_limit(item, now):
    history = item["nudges"]
    if len(history) >= 3:
        return f'{item["id"]} は既に3回声をかけました。'
    if any(nudge_time(t) >= now - timedelta(minutes=20) for t in history):
        return f'{item["id"]} は20分以内に声をかけました。'
    return ""


def choose_nudge(config, directory, items, watch, now):
    if not enabled(config):
        return None, "queue_nudge が無効です。"
    reason = pause_reason(directory)
    if reason:
        return None, reason
    candidates = ready(items, now)
    if not candidates:
        return None, "すぐできる項目がありません。"
    if hour_full(items, watch, now):
        return None, "直近1時間で既に4回声をかけました。"
    reasons = []
    for item in candidates:
        reason = item_limit(item, now)
        if reason:
            reasons.append(reason)
        else:
            return item, ""
    return None, " ".join(reasons)


def load_watch(directory):
    try:
        return json.loads((directory / "checks/queue-watch.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}


def load_queue(path, watch, repair=False):
    try:
        queue = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        queue = {"seq": 0, "items": []}
    if (not isinstance(queue, dict) or queue.keys() != {"seq", "items"}
            or type(queue["seq"]) is not int or queue["seq"] < 0
            or not isinstance(queue["items"], list)):
        raise ValueError("キューの形式が正しくありません。")
    # 見張りの送信記録を先に保存する。queue.json の置換前に中断しても復元できる。
    latest = watch.get("latest_items", {})
    recovered = False
    for item in queue["items"]:
        entry = latest.get(item["id"])
        if entry and entry not in item["nudges"]:
            item["nudges"].append(entry)
            recovered = True
    if repair and recovered:
        save(path, queue)
    return queue


def run(args, config, path):
    watch = load_watch(path.parent)
    queue = load_queue(path, watch)
    items = queue["items"]
    now = datetime.now(timezone.utc)
    if args.command == "nudge":
        try:
            settings = config.read_text(encoding="utf-8")
        except FileNotFoundError:
            settings = ""
        item, reason = choose_nudge(settings, path.parent, items, watch, now)
        if item is None:
            if not args.dry_run:
                log = path.parent / "checks/queue-nudge.log"
                log.parent.mkdir(parents=True, exist_ok=True)
                with log.open("a", encoding="utf-8") as stream:
                    print(now.isoformat(), reason, file=stream)
            return
        if not args.dry_run:
            item["nudges"].append(now.isoformat())
            save(path, queue)
        print(f'【やることキュー】次のすぐできる項目を進めてください: {item["id"]} {item["title"]}'
              f'（次の一手: {item["next_action"]}）。進められないなら scripts/pdm-queue.py で状態を直してください。')
        return
    if args.command == "list":
        rows = ordered(i for i in items if args.all or i["state"] not in ("done", "dropped"))
        if args.json:
            print(json.dumps(rows, ensure_ascii=False))
            return
    elif args.command == "next":
        rows = ready(items, now)[:1]
    else:
        rows = [update(args, queue, now.isoformat())]
        save(path, queue)
    for row in rows:
        print(f'{row["id"]}\t{row["state"]}\t{row["priority"]}\t{row["title"]}\t{row["next_action"]}')


def main():
    args = arguments()
    project = ROOT / "projects" / args.project
    config = project / "project.yaml"
    if not re.fullmatch(r"[a-zA-Z0-9_-]+", args.project) or not project.is_dir():
        raise ValueError("プロジェクトの指定が正しくありません。")
    with project_lock(project):
        run(args, config, ROOT / "state" / args.project / "queue.json")


@contextmanager
def project_lock(project):
    # 置換されないプロジェクトディレクトリで排他し、試行時にもファイルを作らない。
    fd = os.open(project, os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, KeyError, TypeError) as error:
        sys.exit(f"キューの操作を拒否しました。{error}")
