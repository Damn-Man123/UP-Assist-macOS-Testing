"""Source revision shown in safe diagnostics. Never contains credentials."""
import os
from pathlib import Path
import sys


SOURCE_REVISION = "v1.4.0-macos-testing-2026-12-20"


def source_revision():
    value = os.environ.get("UP_ASSIST_SOURCE_REVISION", "").strip()
    if value:
        return value[:120]
    if not getattr(sys, "frozen", False):
        path = Path(__file__).resolve().parent.parent / "SOURCE-REVISION.txt"
        try:
            for line in path.read_text(encoding="utf-8").splitlines():
                label, separator, revision = line.partition(":")
                if separator and label.strip().lower() == "source revision":
                    revision = revision.strip()
                    if revision:
                        return revision[:120]
        except OSError:
            pass
    return SOURCE_REVISION
