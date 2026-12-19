"""Static packaging checks — no heavy scientific stack required."""
from pathlib import Path
import tomllib

ROOT = Path(__file__).resolve().parents[1]


def load_pyproject():
    with open(ROOT / "pyproject.toml", "rb") as fh:
        return tomllib.load(fh)


def test_gui_dependency_declared():
    """gitatbx_studio imports PyQt5, so it must be a declared extra."""
    data = load_pyproject()
    extras = data["project"].get("optional-dependencies", {})
    gui = " ".join(extras.get("gui", [])).lower()
    assert "pyqt5" in gui


def test_repository_url_points_to_actual_repo():
    data = load_pyproject()
    url = data["project"]["urls"]["Repository"]
    assert "CGutt-hub/AnalysisToolbox" in url


def test_container_definitions_exist():
    assert (ROOT / "container" / "Dockerfile").is_file()
    assert (ROOT / "container" / "atbx.def").is_file()
    assert (ROOT / "environment.yml").is_file()


def test_nextflow_profiles_exist():
    profiles = ROOT / "gitatbx" / ".bin" / "conf" / "profiles.config"
    text = profiles.read_text(encoding="utf-8")
    for name in ("local", "docker", "apptainer"):
        assert name in text
