"""Explicit unattended execution shared by tool commands."""
import os


def is_unattended() -> bool:
    """Return whether UNATTENDED is 1, true, yes or on (trimmed, case-insensitive)."""
    return os.environ.get('UNATTENDED', '').strip().lower() in {'1', 'true', 'yes', 'on'}
