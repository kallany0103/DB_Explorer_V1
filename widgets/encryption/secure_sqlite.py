"""Deprecated SQLite encryption module.

`enable_transparent_encryption()` is deprecated and disabled per AGENTS.md.
"""


def enable_transparent_encryption(password: str) -> None:
    """Deprecated and removed. Raises RuntimeError if called."""
    raise RuntimeError(
        "enable_transparent_encryption() is deprecated and has been removed."
    )
