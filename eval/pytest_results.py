#!/usr/bin/env python3
"""Structured pytest result collector plugin and runner helper (#9, P1-5)."""
from __future__ import annotations

import json
import os
from pathlib import Path
import time
from typing import Any


class _ReinsPytestCollector:
    """Minimal pytest plugin writing structured node-level results (exception types only, never raw messages)."""

    def __init__(self, report_path: Path):
        self.report_path = report_path
        self.started_at = time.monotonic()
        self.collected_nodeids: list[str] = []
        self.executed_nodeids: list[str] = []
        self.passed = 0
        self.failed = 0
        self.errors = 0
        self.skipped = 0
        self.xfail = 0
        self.xpass = 0
        self.failed_nodes: list[dict[str, Any]] = []
        self.node_outcomes: dict[str, str] = {}

    def pytest_collection_modifyitems(self, items):
        self.collected_nodeids = [getattr(item, 'nodeid', '') for item in items]

    def pytest_runtest_logreport(self, report):
        nodeid = getattr(report, 'nodeid', '')
        when = getattr(report, 'when', '')
        outcome = getattr(report, 'outcome', '')
        wasxfail = hasattr(report, 'wasxfail')

        if when == 'call' and nodeid not in self.executed_nodeids:
            self.executed_nodeids.append(nodeid)

        if outcome == 'failed':
            exc_type = 'AssertionError'
            longrepr = getattr(report, 'longrepr', None)
            reprcrash = getattr(longrepr, 'reprcrash', None)
            if reprcrash is not None:
                msg = getattr(reprcrash, 'message', '')
                # Keep ONLY the exception class/type token (never leak raw exception message text)
                token = msg.split(':', 1)[0].strip().split()[0] if msg and msg.strip() else 'Error'
                exc_type = token[:64] if token.isidentifier() or '.' in token else 'Error'
            self.failed_nodes.append({
                'nodeid': nodeid,
                'phase': when,
                'outcome': outcome,
                'exception_type': exc_type,
            })
            if when == 'call':
                self.failed += 1
                self.node_outcomes[nodeid] = 'failed'
            else:
                self.errors += 1
                self.node_outcomes[nodeid] = 'error'
        elif outcome == 'passed' and when == 'call':
            if wasxfail:
                self.xpass += 1
                self.node_outcomes[nodeid] = 'xpass'
            else:
                self.passed += 1
                self.node_outcomes[nodeid] = 'passed'
        elif outcome == 'skipped' and when in ('setup', 'call'):
            if wasxfail:
                self.xfail += 1
                self.node_outcomes[nodeid] = 'xfail'
            else:
                self.skipped += 1
                self.node_outcomes[nodeid] = 'skipped'

    def pytest_sessionfinish(self, session, exitstatus):
        payload = {
            'exit_code': int(exitstatus),
            'collected': len(self.collected_nodeids),
            'collected_nodeids': self.collected_nodeids,
            'executed': len(self.executed_nodeids),
            'executed_nodeids': self.executed_nodeids,
            'passed': self.passed,
            'failed': self.failed,
            'errors': self.errors,
            'skipped': self.skipped,
            'xfail': self.xfail,
            'xpass': self.xpass,
            'node_outcomes': self.node_outcomes,
            'failed_nodes': self.failed_nodes,
            'duration_seconds': round(max(0.0, time.monotonic() - self.started_at), 3),
        }
        self.report_path.parent.mkdir(parents=True, exist_ok=True)
        self.report_path.write_text(json.dumps(payload, sort_keys=True), encoding='utf-8')


def pytest_configure(config):
    target = os.environ.get('REINS_PYTEST_REPORT_JSON')
    if target:
        config.pluginmanager.register(_ReinsPytestCollector(Path(target)), 'reins_pytest_collector')


def read_pytest_report(path: Path, *, planned: int) -> dict[str, Any]:
    """Read structured pytest report JSON, returning report_present=False if missing/corrupt."""
    if not path.is_file():
        return {
            'planned': planned,
            'collected': 0,
            'collected_nodeids': [],
            'executed': 0,
            'executed_nodeids': [],
            'passed': 0,
            'failed': 0,
            'errors': 0,
            'skipped': 0,
            'xfail': 0,
            'xpass': 0,
            'failed_nodes': [],
            'duration_seconds': None,
            'report_present': False,
        }
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
        data['planned'] = planned
        data['report_present'] = True
        return data
    except (OSError, ValueError):
        return {
            'planned': planned,
            'collected': 0,
            'collected_nodeids': [],
            'executed': 0,
            'executed_nodeids': [],
            'passed': 0,
            'failed': 0,
            'errors': 0,
            'skipped': 0,
            'xfail': 0,
            'xpass': 0,
            'failed_nodes': [],
            'duration_seconds': None,
            'report_present': False,
        }
