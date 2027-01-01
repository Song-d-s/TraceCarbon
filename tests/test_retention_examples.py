"""Keep the opt-in scheduled-retention examples aligned with the prune CLI."""

from __future__ import annotations

import configparser
import shlex
from datetime import timedelta
from pathlib import Path

from tracecarbon.cli import build_parser
from tracecarbon.retention import parse_duration

ROOT = Path(__file__).resolve().parents[1]
DEPLOY = ROOT / "deploy" / "retention"


def _ini(path: Path) -> configparser.ConfigParser:
    parser = configparser.ConfigParser(interpolation=None)
    parser.read(path, encoding="utf-8")
    return parser


def test_systemd_prune_templates_are_safe_and_opt_in():
    service = _ini(DEPLOY / "tracecarbon-prune.service")["Service"]
    timer = _ini(DEPLOY / "tracecarbon-prune.timer")["Timer"]
    assert service["Type"] == "oneshot"
    assert service["EnvironmentFile"] == "/etc/tracecarbon/retention.env"
    assert "--older-than ${TRACECARBON_RETENTION}" in service["ExecStart"]
    assert "--db ${TRACECARBON_DB}" in service["ExecStart"]
    assert "--vacuum" not in service["ExecStart"]
    assert timer["Persistent"] == "true"
    assert timer["Unit"] == "tracecarbon-prune.service"

    env = {}
    for line in (DEPLOY / "retention.env.example").read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        key, value = stripped.split("=", 1)
        env[key] = value
    assert env == {
        "TRACECARBON_DB": "/var/lib/tracecarbon/tracecarbon.db",
        "TRACECARBON_RETENTION": "30d",
    }
    assert parse_duration(env["TRACECARBON_RETENTION"]) == timedelta(days=30)


def test_cron_example_uses_only_flags_the_cli_parser_accepts():
    lines = [
        line.strip()
        for line in (DEPLOY / "crontab.example").read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    assert len(lines) == 1
    fields = lines[0].split(None, 5)
    assert len(fields) == 6
    schedule, command = fields[:5], fields[5]
    assert len(schedule) == 5
    command, redirect = command.split(" >> ", 1)
    assert redirect == "/var/log/tracecarbon-prune.log 2>&1"
    tokens = shlex.split(command)
    assert tokens[0].endswith("/tracecarbon")
    args = tokens[1:]
    assert "--dry-run" in args
    assert "--vacuum" not in args
    parsed = build_parser().parse_args(args)
    assert parsed.func.__name__ == "cmd_prune"
    assert parsed.older_than == "30d"
    assert parsed.dry_run is True


def test_retention_docs_state_the_limits_and_link_the_templates():
    text = (ROOT / "docs" / "RETENTION.md").read_text(encoding="utf-8")
    assert "no built-in scheduler, no HTTP delete route" in text
    assert "strictly older" in text
    assert "sci_reports" in text and "allocation_history" in text
    assert "--vacuum" in text
    assert "deploy/retention/" in text
    assert "crontab.example" in text
    assert "tracecarbon-prune.timer" in text
