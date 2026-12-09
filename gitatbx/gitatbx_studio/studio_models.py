from __future__ import annotations

from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import time
from typing import Dict, List, Optional, Set, Tuple, Union

ParamValue = Union[bool, int, float, str]

SKIP_DIRS: Set[str] = {
    ".git",
    ".nextflow",
    "work",
    "__pycache__",
    ".pytest_cache",
    "node_modules",
}

NATIVE_PROCESS_TYPES: List[str] = [
    "NATIVE_CHANNEL_L1",
    "NATIVE_CHANNEL_L2",
    "NATIVE_CONCAT",
    "NATIVE_JOIN",
    "NATIVE_SPLIT",
    "FINALIZE",
]

STYLE_SHEET: str = """
QMainWindow, QWidget {
    background-color: #121212;
    color: #e8e8e8;
    font-family: "JetBrains Mono", "DejaVu Sans Mono", monospace;
    font-size: 11px;
}
QPushButton {
    background-color: #1d1d1d;
    color: #ddb52f;
    border: 1px solid #3a3216;
    border-radius: 4px;
    padding: 4px 10px;
}
QPushButton:hover {
    background-color: #282414;
    border-color: #c9a227;
}
QPushButton:disabled {
    color: #666666;
    border-color: #262626;
}
QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox, QListWidget, QPlainTextEdit, QScrollArea {
    background-color: #0e0e0e;
    color: #e8e8e8;
    border: 1px solid #2b2b2b;
    border-radius: 4px;
}
QStatusBar {
    background-color: #161616;
    border-top: 1px solid #2b2b2b;
}
"""


@dataclass
class PipelineIssue:
    code: str
    message: str
    severity: str = "error"  # "error" | "warning"
    node_id: Optional[str] = None
    param_keys: List[str] = field(default_factory=list)


@dataclass
class ResolvedArgBinding:
    arg_expr: str
    param_keys: List[str] = field(default_factory=list)
    resolved_value: str = ""
    resolved_paths: List[Path] = field(default_factory=list)


@dataclass
class PipelineNodeData:
    node_id: str
    alias: str
    process: str
    node_kind: str
    level: str
    args_raw: str
    out_var: Optional[str] = None
    arg_bindings: List[ResolvedArgBinding] = field(default_factory=list)
    script_paths: List[Path] = field(default_factory=list)
    input_files: List[Path] = field(default_factory=list)
    bound_params: List[str] = field(default_factory=list)
    args_container_keys: List[str] = field(default_factory=list)
    matched_files: List[Path] = field(default_factory=list)
    issues: List[PipelineIssue] = field(default_factory=list)
    invalid_params: Set[str] = field(default_factory=set)
    pos: Tuple[float, float] = (140.0, 120.0)


class StudioSettings:
    def __init__(self, base_dir: Path) -> None:
        self.path = base_dir / ".gitatbx_studio.json"
        self.default_script_dir: Optional[Path] = None
        self.load()

    def load(self) -> None:
        if not self.path.exists():
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            raw_dir = data.get("default_script_dir")
            if isinstance(raw_dir, str) and raw_dir.strip():
                self.default_script_dir = Path(raw_dir)
        except Exception:
            pass

    def save(self) -> None:
        try:
            payload = {
                "default_script_dir": (
                    str(self.default_script_dir) if self.default_script_dir else None
                )
            }
            self.path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        except Exception:
            pass


_WALK_CACHE: Dict[Tuple[str, Optional[Tuple[str, ...]], int], Tuple[float, List[Path]]] = {}


def iter_files_safe(
    root: Path,
    suffixes: Optional[Set[str]] = None,
    max_files: int = 1000,
    max_age_sec: float = 1.5,
) -> List[Path]:
    found: List[Path] = []
    if not root.exists() or not root.is_dir():
        return found

    suffix_key = tuple(sorted(s.lower() for s in suffixes)) if suffixes is not None else None
    cache_key = (str(root.resolve()), suffix_key, max_files)
    now = time.monotonic()
    cached = _WALK_CACHE.get(cache_key)
    if cached is not None and (now - cached[0]) <= max_age_sec:
        return list(cached[1])

    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS and not d.startswith(".")]
        for fname in sorted(filenames):
            fpath = Path(dirpath) / fname
            if suffixes is None or fpath.suffix.lower() in suffixes:
                found.append(fpath)
                if len(found) >= max_files:
                    _WALK_CACHE[cache_key] = (now, list(found))
                    return found

    _WALK_CACHE[cache_key] = (now, list(found))
    return found


def find_git_repo_root(start_path: Optional[Path]) -> Optional[Path]:
    if start_path is None:
        return None
    cur: Optional[Path] = (
        start_path.resolve() if start_path.exists() else start_path.parent.resolve()
    )
    while cur is not None and str(cur) != cur.anchor:
        if (cur / ".git").exists():
            return cur
        cur = cur.parent
    return None


def open_with_system_default(file_path: Path) -> None:
    system = platform.system().lower()
    if system == "darwin":
        subprocess.Popen(["open", str(file_path)])
    elif system == "windows":
        os.startfile(str(file_path))  # type: ignore[attr-defined]
    else:
        subprocess.Popen(["xdg-open", str(file_path)])


def ensure_nextflow_in_path() -> Optional[str]:
    found = shutil.which("nextflow")
    if found:
        return found
    home_nf = Path.home() / ".local" / "bin" / "nextflow"
    if home_nf.exists() and os.access(home_nf, os.X_OK):
        os.environ["PATH"] = f"{home_nf.parent}:{os.environ.get('PATH', '')}"
        return str(home_nf)
    return None


def pair_pipeline_and_config(selected_path: Path) -> Tuple[Optional[Path], Optional[Path]]:
    folder = selected_path.parent
    name = selected_path.name

    if name.endswith(".nf"):
        nf_path = selected_path
        stem = name[:-3]
        prefix = stem[:-9] if stem.endswith("_pipeline") else stem
        candidates: List[Path] = [folder / f"{prefix}_parameters.config"]
        candidates.extend(sorted(folder.glob("*_parameters.config")))
        candidates.extend(sorted(folder.glob("*.config")))
        cfg_path = next((c for c in candidates if c.exists() and c.is_file()), None)
        return nf_path, cfg_path

    if name.endswith(".config"):
        cfg_path = selected_path
        stem = name[:-7]
        prefix = stem[:-11] if stem.endswith("_parameters") else stem
        nf_candidates: List[Path] = [folder / f"{prefix}_pipeline.nf"]
        nf_candidates.extend(sorted(folder.glob("*_pipeline.nf")))
        nf_candidates.extend(sorted(folder.glob("*.nf")))
        nf_path = next((n for n in nf_candidates if n.exists() and n.is_file()), None)
        return nf_path, cfg_path

    return None, None