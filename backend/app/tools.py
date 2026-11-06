"""
tools.py — filesystem tools for saving generated reports to the laptop.

The report exporter (export_report node in agent.py) writes the markdown
report and its sources to the configured export directory.

SAFETY MODEL:
  - Writes are sandboxed to the export directory (settings.export_dir).
"""

from pathlib import Path

from app.config import settings

# Base directory used to resolve relative export paths (the backend/ folder).
_BASE_DIR = Path(__file__).resolve().parent.parent          # backend/


def reports_dir() -> Path:
    """
    Resolve the configured export directory from settings.export_dir.

    - Relative path ("reports") → resolved under the backend/ folder.
    - Absolute path ("C:/Users/You/Desktop/Reports") → used as-is.
    """
    p = Path(settings.export_dir)
    return p if p.is_absolute() else (_BASE_DIR / p)


def _safe_path(path: str) -> Path:
    """Resolve a path and ensure it stays inside the export directory."""
    base = reports_dir()
    target = (base / path).resolve()
    if not str(target).startswith(str(base.resolve())):
        raise ValueError(f"Path escapes the allowed directory: {path}")
    return target


def write_file(filename: str, content: str) -> dict:
    """Write text content to a file inside the export directory."""
    reports_dir().mkdir(parents=True, exist_ok=True)
    path = _safe_path(filename)
    path.write_text(content, encoding="utf-8")
    return {
        "ok": True,
        "path": str(path),
        "bytes": len(content.encode("utf-8")),
    }
