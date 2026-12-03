#!/usr/bin/env python3
"""state を読み取り、dispatch の停止条件を確認する。"""
import argparse
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import sys

# 仮の値。rules/guardrails.md
TICKET_LIMIT, STEP_LIMIT, RECENT_LIMIT, QUESTION_LIMIT = 15, 3, 20, 5
ROOT = Path(__file__).resolve().parents[1]
JST = timezone(timedelta(hours=9))


def timestamp(value):
    if not isinstance(value, str) or 'T' not in value and ' ' not in value:
        raise ValueError(f'ISO8601 日時が不正です: {value!r}')
    date = datetime.fromisoformat(value.replace('Z', '+00:00'))
    return date.replace(tzinfo=JST) if date.tzinfo is None else date.astimezone(JST)


def inspect(project, key=None, step=None):
    if project in ('', '.', '..') or '/' in project or (key is None) != (step is None):
        raise ValueError('project 名、または KEY と step の指定が不正です')
    directory = Path(os.environ.get('PDM_STATE_DIR', ROOT / 'state')) / project
    reasons, dispatches, advances = [], [], []
    ticket_dispatches, ticket_approvals = [], []
    stop = directory / 'STOP'
    if stop.exists():
        reasons.append('STOP により停止: ' + stop.read_text())
    epoch_file = directory / 'guard-epoch'
    epoch = timestamp(epoch_file.read_text().split('\n')[0]) if epoch_file.exists() else None
    for path in sorted((directory / 'tasks').glob('*.json')):
        if not re.fullmatch(r'[A-Z][A-Z0-9_]*-[0-9]+\.json', path.name):
            continue
        try:
            data = json.loads(path.read_text())
            if not isinstance(data, dict) or not isinstance(data.get('history', []), list):
                raise ValueError('task/history の形式が不正です')
            for event in data.get('history', []):
                if not isinstance(event, dict) or not isinstance(event.get('event'), str):
                    raise ValueError('history の event が不正です')
                if path.stem == key and event['event'] == 'ticket_loop_approved':
                    ticket_approvals.append(timestamp(event.get('time')))
                if event['event'] not in ('dispatch', 'jira_advanced'):
                    continue
                time = timestamp(event.get('time'))
                if path.stem == key and event['event'] == 'dispatch':
                    ticket_dispatches.append(time)
                if epoch is not None and time < epoch:
                    continue
                if event['event'] == 'dispatch':
                    dispatches.append((time, path.stem, event.get('step')))
                elif event['event'] == 'jira_advanced':
                    advances.append(time)
        except (ValueError, TypeError) as exc:
            raise ValueError(f'{path}: データが不正です: {exc}') from exc
    questions = list((directory / 'questions' / 'open').glob('*.json'))
    recent = sorted(dispatches, key=lambda entry: entry[0])[-RECENT_LIMIT:]
    latest_approval = max(ticket_approvals) if ticket_approvals else None
    counts = dict(today_dispatches=sum(t.date() == datetime.now(JST).date() for t, _, _ in dispatches),
                  ticket_dispatches=sum(latest_approval is None or t > latest_approval
                                        for t in ticket_dispatches),
                  same_step_dispatches=sum(k == key and s is not None and str(s) == str(step)
                                           for _, k, s in dispatches) if key else 0,
                  recent_dispatches=len(recent), open_questions=len(questions))
    if key is not None and counts['ticket_dispatches'] >= TICKET_LIMIT:
        reasons.append(f'{key} の dispatch が既に {TICKET_LIMIT} 回以上です（監査・修正の往復。人に確認する）')
    if key is not None and counts['same_step_dispatches'] >= STEP_LIMIT:
        reasons.append(f'{key} step {step} の dispatch が既に {STEP_LIMIT} 回以上です')
    if len(recent) == RECENT_LIMIT and not any(t >= recent[0][0] for t in advances):
        reasons.append(f'直近 {RECENT_LIMIT} 回の dispatch 以降にチケットの前進がありません')
    if len(questions) > QUESTION_LIMIT:
        reasons.append(f'未回答の質問が {QUESTION_LIMIT} 件を超えています')
    return dict(ok=not reasons, reasons=reasons, counts=counts)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('project')
    parser.add_argument('key', nargs='?')
    parser.add_argument('step', nargs='?')
    parser.add_argument('--json', action='store_true')
    args = parser.parse_args(argv)
    try:
        result = inspect(args.project, args.key, args.step)
    except (OSError, ValueError, TypeError) as exc:
        result = dict(ok=False, reasons=[f'読み取り・検証に失敗しました: {exc}'], counts={})
    print(json.dumps(result, ensure_ascii=False) if args.json else
          '\n'.join(['ok' if result['ok'] else '停止', *result['reasons'], str(result['counts'])]))
    return 0 if result['ok'] else 1


if __name__ == '__main__':
    sys.exit(main())
