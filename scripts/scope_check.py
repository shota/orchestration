#!/usr/bin/env python3
"""読み取り専用の差分集計。予算の判定はしない。"""
import argparse
import fnmatch
import json
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]


def project_yaml(project):
    if not project or project in ('.', '..') or '/' in project:
        raise ValueError('project 名が不正です')
    return (ROOT / 'projects' / project / 'project.yaml').read_text()


def base_branch(project):
    for line in project_yaml(project).splitlines():
        if line.startswith('base_branch:'):
            value = line.split(':', 1)[1].split(' #', 1)[0].strip().strip('\"\'')
            if value and value != 'null':
                return value
    return 'main'


def test_paths(project):
    patterns, scope, paths, child_indent = [], False, None, None
    for line in project_yaml(project).splitlines():
        text = line.strip()
        if not text or text.startswith('#'):
            continue
        indent = len(line) - len(line.lstrip())
        if indent == 0:
            scope, paths, child_indent = text == 'scope:', None, None
        elif scope:
            if child_indent is None:
                child_indent = indent
            if paths is not None and indent >= paths and text.startswith('- '):
                patterns.append(text[2:].split(' #', 1)[0].strip().strip('\"\''))
            else:
                paths = indent if indent == child_indent and text == 'test_paths:' else None
    return patterns


def category(path, patterns):
    parts = path.split('/')
    if (any(p in ('tests', 'test', '__tests__', 'fixtures', 'e2e') for p in parts[:-1])
            or any(p in parts[-1] for p in ('test_', '_test.', '.test.', '.spec.'))
            or any(fnmatch.fnmatchcase(path, p) or (p.endswith('/') and path.startswith(p))
                   for p in patterns)):
        return 'test'
    if parts[0] in ('.github', 'scripts', 'tools', 'docs') or path.endswith(('.md', '.yml', '.yaml', '.json')):
        return 'other'
    return 'product'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('worktree')
    parser.add_argument('base', nargs='?', help='省略時は origin/<project.yaml の base_branch>（project が無ければ origin/main）')
    parser.add_argument('--project', help='省略時は環境変数 PDM_PROJECT')
    args = parser.parse_args()
    try:
        # PdM のワークスペースでは PDM_PROJECT が入っているので、--project の付け忘れで
        # scope.test_paths（例: autotest/）が製品コードに数えられないようにする。
        project = args.project if args.project is not None else (os.environ.get('PDM_PROJECT') or None)
        patterns = test_paths(project) if project is not None else []
        if args.base is None:
            args.base = 'origin/' + (base_branch(project) if project is not None else 'main')
        def git(*argv):
            return subprocess.run(['git', '--no-optional-locks', '-C', args.worktree, *argv], check=True, capture_output=True).stdout
        records = iter(git('diff', '--numstat', '-z', '--no-ext-diff', '--no-textconv', args.base + '...HEAD', '--').split(b'\0'))
        result = {'base': args.base, 'project': project, **{k: dict(files=0, added=0, deleted=0) for k in ('product', 'test', 'other')}}
        for record in records:
            if not record:
                continue
            added, deleted, name = record.split(b'\t', 2)
            if not name:  # -z のリネームは旧パスと新パスが別のレコード。
                next(records)
                name = next(records)
            count = result[category(os.fsdecode(name), patterns)]
            count['files'] += 1
            count['added'] += 0 if added == b'-' else int(added)
            count['deleted'] += 0 if deleted == b'-' else int(deleted)
        result['uncommitted'] = len(git('status', '--porcelain').split(b'\n')) - 1
        print(json.dumps(result, ensure_ascii=False))
        return 0
    except (OSError, ValueError, StopIteration, subprocess.SubprocessError) as exc:
        print(f'集計に失敗しました: {exc}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
