from __future__ import annotations

import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
from typing import Callable, Dict, List, Optional, Tuple

from PyQt5.QtCore import QProcess, Qt, QTimer
from PyQt5.QtGui import QColor, QFont, QTextCharFormat, QTextCursor
from PyQt5.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from nextflow_graph import ConfigDocument
from studio_models import ParamValue, PipelineNodeData, SKIP_DIRS, ensure_nextflow_in_path


def _set_collapsed(widget: QWidget, collapsed: bool, expanded_max_h: int = 16777215) -> None:
    widget.setMinimumHeight(0)
    widget.setMaximumHeight(0 if collapsed else expanded_max_h)


_PROCESS_ERROR_NAMES: Dict[int, str] = {
    int(QProcess.ProcessError.FailedToStart): "FailedToStart",
    int(QProcess.ProcessError.Crashed): "Crashed",
    int(QProcess.ProcessError.Timedout): "Timedout",
    int(QProcess.ProcessError.WriteError): "WriteError",
    int(QProcess.ProcessError.ReadError): "ReadError",
    int(QProcess.ProcessError.UnknownError): "UnknownError",
}


def _process_error_label(err: QProcess.ProcessError) -> str:
    code = int(err)
    return _PROCESS_ERROR_NAMES.get(code, f"ProcessError({code})")


def find_running_nextflow_pids(work_dir: Path, nf_path: Optional[Path] = None) -> List[int]:
    """Find running Nextflow PIDs associated with work_dir or nf_path."""
    pids: List[int] = []
    target_dir = str(work_dir.resolve())
    target_nf = str(nf_path.resolve()) if nf_path is not None else ""

    proc_root = Path("/proc")
    if proc_root.is_dir():
        for entry in proc_root.iterdir():
            if not entry.name.isdigit():
                continue
            pid = int(entry.name)
            try:
                cmdline_raw = (entry / "cmdline").read_bytes()
                if not cmdline_raw:
                    continue
                cmd_str = cmdline_raw.replace(b"\x00", b" ").decode("utf-8", errors="replace")
                if "nextflow" not in cmd_str:
                    continue
                cwd_str = ""
                try:
                    cwd_str = str((entry / "cwd").resolve())
                except OSError:
                    pass
                matches_dir = target_dir in cmd_str or cwd_str == target_dir
                matches_nf = bool(target_nf) and (target_nf in cmd_str or nf_path.name in cmd_str)  # type: ignore[union-attr]
                if matches_dir or matches_nf:
                    pids.append(pid)
            except (OSError, ValueError):
                continue
        return sorted(set(pids))

    if shutil.which("ps"):
        try:
            res = subprocess.run(
                ["ps", "-eo", "pid=,args="],
                capture_output=True,
                text=True,
                check=False,
                timeout=2.0,
            )
            for line in res.stdout.splitlines():
                parts = line.strip().split(None, 1)
                if len(parts) != 2 or not parts[0].isdigit():
                    continue
                pid = int(parts[0])
                args_str = parts[1]
                if "nextflow" in args_str and (
                    target_dir in args_str or (target_nf and target_nf in args_str)
                ):
                    pids.append(pid)
        except OSError:
            pass
    return sorted(set(pids))


class NextflowInstallWizardDialog(QDialog):
    def __init__(self, work_dir: Path, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.work_dir = work_dir
        self.setWindowTitle("gitatbx_studio — Nextflow Install Wizard")
        self.setAccessibleName("Nextflow Install Wizard")
        self.setAccessibleDescription(
            "Checks Nextflow and Java availability and installs Nextflow into ~/.local/bin."
        )
        self.resize(560, 260)

        self._install_proc = QProcess(self)
        self._install_proc.finished.connect(self._on_install_finished)
        self._install_proc.errorOccurred.connect(self._on_install_error)

        layout = QVBoxLayout(self)
        nf_found = ensure_nextflow_in_path()
        java_found = shutil.which("java")

        self.status_lbl = QLabel(
            f"Nextflow executable : {nf_found or 'NOT FOUND'}\n"
            f"Java runtime        : {java_found or 'NOT FOUND (required for Nextflow)'}"
        )
        self.status_lbl.setAccessibleName("Runtime Environment Status")
        layout.addWidget(self.status_lbl)

        cmd_box = QPlainTextEdit()
        cmd_box.setReadOnly(True)
        cmd_box.setAccessibleName("Nextflow Install Commands")
        cmd_box.setPlainText(
            "Install Nextflow locally:\n"
            "  curl -s https://get.nextflow.io | bash\n"
            "  mkdir -p ~/.local/bin && mv nextflow ~/.local/bin/nextflow"
        )
        layout.addWidget(cmd_box)

        btn_row = QHBoxLayout()
        self.install_btn = QPushButton("run get.nextflow.io installer")
        self.install_btn.setAccessibleDescription("Download and install Nextflow to ~/.local/bin")
        self.install_btn.clicked.connect(self._run_installer)
        close_btn = QPushButton("close")
        close_btn.clicked.connect(self.accept)
        btn_row.addWidget(self.install_btn)
        btn_row.addStretch()
        btn_row.addWidget(close_btn)
        layout.addLayout(btn_row)

    def _run_installer(self) -> None:
        if self._install_proc.state() != QProcess.ProcessState.NotRunning:
            return
        target_dir = Path.home() / ".local" / "bin"
        target_dir.mkdir(parents=True, exist_ok=True)
        script = (
            f"cd '{target_dir}' && curl -sL https://get.nextflow.io | bash "
            f"&& chmod +x nextflow"
        )
        self.install_btn.setEnabled(False)
        self._install_proc.start("bash", ["-c", script])

    def _refresh_status_label(self) -> None:
        nf_found = ensure_nextflow_in_path()
        java_found = shutil.which("java")
        self.status_lbl.setText(
            f"Nextflow executable : {nf_found or 'NOT FOUND'}\n"
            f"Java runtime        : {java_found or 'NOT FOUND (required for Nextflow)'}"
        )

    def _on_install_finished(self, exit_code: int, _exit_status: QProcess.ExitStatus) -> None:
        self.install_btn.setEnabled(True)
        self._refresh_status_label()
        QMessageBox.information(
            self,
            "Installer Finished",
            f"Exit code {exit_code}. Checked ~/.local/bin/nextflow: {ensure_nextflow_in_path() or 'still not in PATH'}",
        )

    def _on_install_error(self, err: QProcess.ProcessError) -> None:
        self.install_btn.setEnabled(True)
        self._refresh_status_label()
        QMessageBox.warning(
            self,
            "Installer Error",
            f"{_process_error_label(err)}: {self._install_proc.errorString()}",
        )


class BaseConfigDialog(QDialog):
    QUICK_KEYS: List[Tuple[str, str]] = [
        ("workDir", "str"),
        ("resume", "bool"),
        ("executor.name", "str"),
        ("executor.queueSize", "int"),
    ]

    def __init__(
        self,
        config_path: Optional[Path],
        gitatbx_root: Optional[Path] = None,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.config_path = config_path
        self.gitatbx_root = gitatbx_root
        self.setWindowTitle("gitatbx_studio — Base nextflow.config")
        self.setAccessibleName("Base Nextflow Configuration Dialog")
        self.setAccessibleDescription(
            "Edit common Nextflow settings or the raw nextflow.config file."
        )
        self.resize(740, 560)

        layout = QVBoxLayout(self)

        top_row = QHBoxLayout()
        self.path_lbl = QLabel(
            str(config_path) if config_path else "(no nextflow.config selected)"
        )
        self.path_lbl.setAccessibleName("Selected nextflow.config Path")
        browse_btn = QPushButton("browse...")
        browse_btn.setAccessibleName("Browse nextflow.config")
        browse_btn.clicked.connect(self._browse_file)
        top_row.addWidget(self.path_lbl, stretch=1)
        top_row.addWidget(browse_btn)
        layout.addLayout(top_row)

        self.framework_lbl = QLabel(self._describe_framework_subdirs())
        self.framework_lbl.setStyleSheet("color: #b8b8b8; font-size: 10px;")
        self.framework_lbl.setAccessibleName("Framework Directory Summary")
        layout.addWidget(self.framework_lbl)

        quick_form = QFormLayout()
        self._quick_editors: Dict[str, QWidget] = {}
        for key, kind in self.QUICK_KEYS:
            if kind == "bool":
                w: QWidget = QCheckBox()
            elif kind == "int":
                sp = QSpinBox()
                sp.setRange(0, 100000)
                w = sp
            else:
                w = QLineEdit()
            w.setAccessibleName(f"Base config {key}")
            self._quick_editors[key] = w
            key_lbl = QLabel(key)
            key_lbl.setBuddy(w)
            quick_form.addRow(key_lbl, w)
        layout.addLayout(quick_form)

        raw_lbl = QLabel("raw nextflow.config")
        raw_lbl.setStyleSheet("color: #ddb52f; font-weight: 600;")
        layout.addWidget(raw_lbl)

        self.raw_editor = QPlainTextEdit()
        self.raw_editor.setAccessibleName("Raw nextflow.config Editor")
        self.raw_editor.setStyleSheet("background-color: #0a0a0a; color: #f0f0f0;")
        raw_lbl.setBuddy(self.raw_editor)
        layout.addWidget(self.raw_editor, stretch=1)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save  # type: ignore[arg-type]
            | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self._save_and_accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

        if self.config_path is not None and self.config_path.exists():
            self._load_from_disk(self.config_path)

    def _describe_framework_subdirs(self) -> str:
        root = self.gitatbx_root or (
            self.config_path.parent if self.config_path else None
        )
        if root is None or not root.exists():
            return "gitatbx framework: not detected (Python scripts configured separately)"
        subdirs = sorted(
            [
                d.name
                for d in root.iterdir()
                if d.is_dir() and d.name not in SKIP_DIRS and not d.name.startswith(".")
            ]
        )
        preview = ", ".join(subdirs[:8]) if subdirs else "none"
        return f"gitatbx root: {root} | framework subdirs: {preview}"

    def _browse_file(self) -> None:
        start_dir = (
            str(self.gitatbx_root)
            if self.gitatbx_root
            else (str(self.config_path.parent) if self.config_path else str(Path.cwd()))
        )
        chosen, _ = QFileDialog.getOpenFileName(
            self,
            "Select gitatbx Root nextflow.config",
            start_dir,
            "Nextflow Config (*.config);;All Files (*)",
        )
        if chosen:
            p = Path(chosen)
            self.config_path = p
            self.gitatbx_root = p.parent
            self.path_lbl.setText(str(p))
            self.framework_lbl.setText(self._describe_framework_subdirs())
            self._load_from_disk(p)

    def _load_from_disk(self, path: Path) -> None:
        text = path.read_text(encoding="utf-8", errors="replace")
        self.raw_editor.setPlainText(text)
        self._populate_quick_fields(text)

    @staticmethod
    def _extract_value(text: str, dotted_key: str) -> Optional[str]:
        parts = dotted_key.split(".")
        if len(parts) == 2:
            block_name, field_name = parts
            block_re = re.compile(
                rf"\b{re.escape(block_name)}\s*\{{(.*?)\n\}}", flags=re.DOTALL
            )
            for m in block_re.finditer(text):
                line_re = re.compile(
                    rf"^\s*{re.escape(field_name)}\s*=\s*([^\n/]+)", flags=re.MULTILINE
                )
                lm = line_re.search(m.group(1))
                if lm:
                    return lm.group(1).strip().strip("'\"")
            top_re = re.compile(
                rf"^\s*{re.escape(block_name)}\.{re.escape(field_name)}\s*=\s*([^\n/]+)",
                flags=re.MULTILINE,
            )
            tm = top_re.search(text)
            if tm:
                return tm.group(1).strip().strip("'\"")
            return None

        top_single = re.compile(
            rf"^\s*{re.escape(dotted_key)}\s*=\s*([^\n/]+)", flags=re.MULTILINE
        )
        sm = top_single.search(text)
        return sm.group(1).strip().strip("'\"") if sm else None

    def _populate_quick_fields(self, text: str) -> None:
        for key, kind in self.QUICK_KEYS:
            editor = self._quick_editors[key]
            raw_val = self._extract_value(text, key)
            if kind == "bool" and isinstance(editor, QCheckBox):
                editor.setChecked((raw_val or "").strip().lower() == "true")
            elif kind == "int" and isinstance(editor, QSpinBox):
                try:
                    (
                        editor.setValue(int(float(raw_val)))
                        if raw_val is not None
                        else editor.setValue(0)
                    )
                except ValueError:
                    editor.setValue(0)
            elif isinstance(editor, QLineEdit):
                editor.setText(raw_val or "")

    @staticmethod
    def _format_quick_literal(val: str, kind: str) -> str:
        if kind == "bool":
            return "true" if val.lower() == "true" else "false"
        if kind == "int":
            return str(int(float(val)))
        if re.fullmatch(
            r"\d+(\.\d+)?\s*(GB|MB|KB|TB)", val.strip(), flags=re.IGNORECASE
        ):
            return val.strip()
        escaped = val.replace("'", "\\'")
        return f"'{escaped}'"

    def _apply_quick_edits_to_text(self, text: str) -> str:
        updated = text
        for key, kind in self.QUICK_KEYS:
            editor = self._quick_editors[key]
            if kind == "bool" and isinstance(editor, QCheckBox):
                formatted = "true" if editor.isChecked() else "false"
            elif kind == "int" and isinstance(editor, QSpinBox):
                formatted = str(editor.value())
            elif isinstance(editor, QLineEdit):
                txt = editor.text().strip()
                if not txt:
                    continue
                formatted = self._format_quick_literal(txt, kind)
            else:
                continue

            parts = key.split(".")
            if len(parts) == 2:
                block_name, field_name = parts
                block_re = re.compile(
                    rf"(\b{re.escape(block_name)}\s*\{{)(.*?)(\n\}})", flags=re.DOTALL
                )
                replaced_in_block = False

                def _block_sub(m: re.Match[str]) -> str:
                    nonlocal replaced_in_block
                    body = m.group(2)
                    line_re = re.compile(
                        rf"(^\s*{re.escape(field_name)}\s*=\s*)([^\n/]+?)(\s*(?://.*)?$)",
                        flags=re.MULTILINE,
                    )
                    if line_re.search(body):
                        replaced_in_block = True
                        body = line_re.sub(rf"\g<1>{formatted}\g<3>", body, count=1)
                    return f"{m.group(1)}{body}{m.group(3)}"

                updated = block_re.sub(_block_sub, updated, count=1)
                if not replaced_in_block:
                    top_re = re.compile(
                        rf"(^\s*{re.escape(block_name)}\.{re.escape(field_name)}\s*=\s*)([^\n/]+?)(\s*(?://.*)?$)",
                        flags=re.MULTILINE,
                    )
                    if top_re.search(updated):
                        updated = top_re.sub(rf"\g<1>{formatted}\g<3>", updated, count=1)
                    else:
                        updated = (
                            f"{updated.rstrip()}\n{block_name}.{field_name} = {formatted}\n"
                        )
            else:
                single_re = re.compile(
                    rf"(^\s*{re.escape(key)}\s*=\s*)([^\n/]+?)(\s*(?://.*)?$)",
                    flags=re.MULTILINE,
                )
                if single_re.search(updated):
                    updated = single_re.sub(rf"\g<1>{formatted}\g<3>", updated, count=1)
                else:
                    updated = f"{updated.rstrip()}\n{key} = {formatted}\n"
        return updated

    def _save_and_accept(self) -> None:
        if self.config_path is None:
            self._browse_file()
            if self.config_path is None:
                return
        merged_text = self._apply_quick_edits_to_text(self.raw_editor.toPlainText())
        self.config_path.write_text(merged_text, encoding="utf-8")
        self.accept()


class LeftNodeHud(QWidget):
    RED_EDITOR_STYLE = (
        "background-color: #261010; color: #ff8a8a; "
        "border: 1.5px solid #ff4444; border-radius: 4px;"
    )
    RED_LABEL_STYLE = "color: #ff5c5c; font-weight: 700;"

    def __init__(
        self,
        on_save_params_callback: Callable[[Dict[str, ParamValue], bool], None],
        on_open_file_callback: Callable[[Path], None],
    ) -> None:
        super().__init__()
        self.on_save_params_callback = on_save_params_callback
        self.on_open_file_callback = on_open_file_callback
        self.current_node: Optional[PipelineNodeData] = None
        self._active_script_path: Optional[Path] = None
        self.editors: Dict[str, QWidget] = {}

        self.setAccessibleName("Selected Node Inspector")
        self.setAccessibleDescription(
            "Open the node script, edit node parameters, and inspect input and output files."
        )

        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(6)

        header = QLabel("node hud")
        header.setStyleSheet("color: #ddb52f; font-weight: 600;")
        layout.addWidget(header)

        title_row = QHBoxLayout()
        self.node_title = QLabel("no node selected")
        self.node_title.setStyleSheet(
            "color: #f0f0f0; font-size: 14px; font-weight: 600;"
        )
        self.node_title.setAccessibleName("Selected Node Title")
        self.open_script_btn = QPushButton("open script")
        self.open_script_btn.setAccessibleName("Open Node Script")
        _set_collapsed(self.open_script_btn, True, expanded_max_h=36)
        self.open_script_btn.clicked.connect(self._open_node_script)
        title_row.addWidget(self.node_title)
        title_row.addStretch()
        title_row.addWidget(self.open_script_btn)
        layout.addLayout(title_row)

        self.role_banner = QLabel("")
        self.role_banner.setStyleSheet("color: #ffdf6b; font-size: 11px;")
        self.role_banner.setAccessibleName("Node Role Description")
        layout.addWidget(self.role_banner)

        self.issues_banner = QLabel("")
        self.issues_banner.setWordWrap(True)
        self.issues_banner.setStyleSheet(
            "background-color: #241010; color: #ff6b6b; border: 1px solid #ff4444; "
            "border-radius: 4px; padding: 5px; font-size: 10px;"
        )
        self.issues_banner.setVisible(False)
        self.issues_banner.setAccessibleName("Node Consistency and Flow Issues")
        layout.addWidget(self.issues_banner)

        self.params_lbl = QLabel("parameters")
        self.params_lbl.setStyleSheet("color: #c8c8c8; font-weight: 600;")
        layout.addWidget(self.params_lbl)

        self.params_scroll = QScrollArea()
        self.params_scroll.setWidgetResizable(True)
        self.params_scroll.setAccessibleName("Node Parameters Form")
        self.form_host = QWidget()
        self.form_layout = QFormLayout(self.form_host)
        self.params_scroll.setWidget(self.form_host)
        layout.addWidget(self.params_scroll, stretch=3)

        self.probe_box = QPlainTextEdit()
        self.probe_box.setReadOnly(True)
        self.probe_box.setMaximumHeight(0)
        self.probe_box.setMinimumHeight(0)
        self.probe_box.setVisible(False)
        self.probe_box.setAccessibleName("Node Execution Probe")

        in_hdr = QHBoxLayout()
        in_lbl = QLabel("input files")
        in_lbl.setStyleSheet("color: #c8c8c8; font-weight: 600;")
        self.open_in_btn = QPushButton("open")
        self.open_in_btn.setMaximumWidth(68)
        self.open_in_btn.setAccessibleName("Open Selected Input File")
        self.open_in_btn.clicked.connect(self._open_selected_input)
        in_hdr.addWidget(in_lbl)
        in_hdr.addStretch()
        in_hdr.addWidget(self.open_in_btn)
        layout.addLayout(in_hdr)

        self.inputs_list = QListWidget()
        self.inputs_list.setMaximumHeight(82)
        self.inputs_list.setAccessibleName("Node Input Files")
        in_lbl.setBuddy(self.inputs_list)
        self.inputs_list.itemDoubleClicked.connect(lambda _item: self._open_selected_input())
        layout.addWidget(self.inputs_list, stretch=1)

        out_hdr = QHBoxLayout()
        out_lbl = QLabel("output files")
        out_lbl.setStyleSheet("color: #c8c8c8; font-weight: 600;")
        self.open_out_btn = QPushButton("open")
        self.open_out_btn.setMaximumWidth(68)
        self.open_out_btn.setAccessibleName("Open Selected Output File")
        self.open_out_btn.clicked.connect(self._open_selected_output)
        out_hdr.addWidget(out_lbl)
        out_hdr.addStretch()
        out_hdr.addWidget(self.open_out_btn)
        layout.addLayout(out_hdr)

        self.files_list = QListWidget()
        self.files_list.setMaximumHeight(88)
        self.files_list.setAccessibleName("Node Output Files")
        out_lbl.setBuddy(self.files_list)
        self.files_list.itemDoubleClicked.connect(lambda _item: self._open_selected_output())
        layout.addWidget(self.files_list, stretch=1)

        self.step_back_cb = QCheckBox("step back to this step & resume")
        self.step_back_cb.setChecked(True)
        layout.addWidget(self.step_back_cb)

        self.write_btn = QPushButton("save & resume from step")
        self.write_btn.clicked.connect(self._emit_save)
        layout.addWidget(self.write_btn)

    def _open_node_script(self) -> None:
        if self._active_script_path is not None:
            self.on_open_file_callback(self._active_script_path)

    def _open_selected_input(self) -> None:
        item = self.inputs_list.currentItem()
        if item is not None:
            raw_path = item.data(Qt.ItemDataRole.UserRole)
            if isinstance(raw_path, str) and raw_path:
                self.on_open_file_callback(Path(raw_path))

    def _open_selected_output(self) -> None:
        item = self.files_list.currentItem()
        if item is not None:
            raw_path = item.data(Qt.ItemDataRole.UserRole)
            if isinstance(raw_path, str) and raw_path:
                self.on_open_file_callback(Path(raw_path))

    def bind_node(
        self,
        node: PipelineNodeData,
        config_doc: Optional[ConfigDocument],
        base_out_dir: Optional[Path] = None,
        probe_lines: Optional[List[str]] = None,
    ) -> None:
        del probe_lines
        self.current_node = node
        has_err = any(i.severity == "error" for i in node.issues)
        self.node_title.setStyleSheet(
            f"color: {'#ff6b6b' if has_err else '#f0f0f0'}; font-size: 14px; font-weight: 600;"
        )
        self.node_title.setText(f"{node.alias} [{node.node_kind}]")

        script_candidates = list(node.script_paths)
        for p in node.input_files:
            if p.suffix.lower() == ".py" and p not in script_candidates:
                script_candidates.append(p)
        self._active_script_path = script_candidates[0] if script_candidates else None

        if self._active_script_path is not None:
            _set_collapsed(self.open_script_btn, False, expanded_max_h=36)
            self.open_script_btn.setEnabled(True)
            self.open_script_btn.setToolTip(str(self._active_script_path))
        else:
            _set_collapsed(self.open_script_btn, True, expanded_max_h=36)
            self.open_script_btn.setEnabled(False)

        kind_hints: Dict[str, str] = {
            "DISCOVERY": "Discovery Module: parameters & participant I/O",
            "MODULE": "Script Module: script file, editable parameters & I/O",
            "CHANNEL_L1": "L1 Channel Module: channel parameters & I/O",
            "CHANNEL_L2": "L2 Cohort Channel Module: cohort parameters & I/O",
            "CONCAT": "Concat Module: concat parameters & I/O",
            "JOIN": "Join Module: join parameters & I/O",
            "SPLIT": "Split Module: split parameters & I/O",
            "FINALIZE": "Finalize Module: finalize parameters & I/O",
        }
        self.role_banner.setText(kind_hints.get(node.node_kind, node.node_kind))

        if node.issues:
            issue_lines = "\n".join(f"• {i.message}" for i in node.issues)
            self.issues_banner.setText(issue_lines)
            self.issues_banner.setVisible(True)
        else:
            self.issues_banner.setText("")
            self.issues_banner.setVisible(False)

        param_msgs: Dict[str, List[str]] = {}
        for iss in node.issues:
            for pk in iss.param_keys:
                param_msgs.setdefault(pk, []).append(iss.message)

        while self.form_layout.count():
            item = self.form_layout.takeAt(0)
            if item is not None:
                child_widget = item.widget()
                if child_widget is not None:
                    child_widget.deleteLater()
        self.editors.clear()

        self.params_lbl.setText("parameters")
        _set_collapsed(self.params_scroll, False)

        editable_keys = [
            k for k in node.bound_params if k not in node.args_container_keys
        ]
        if editable_keys:
            for key in editable_keys:
                val: ParamValue = (
                    config_doc.params.get(
                        key, ConfigDocument.infer_default_for_key(key)
                    )
                    if config_doc is not None
                    else ConfigDocument.infer_default_for_key(key)
                )
                editor = self._create_widget(val)
                editor.setAccessibleName(f"Parameter {key}")
                param_label = QLabel(f"params.{key}")
                if key in node.invalid_params:
                    editor.setStyleSheet(self.RED_EDITOR_STYLE)
                    param_label.setStyleSheet(self.RED_LABEL_STYLE)
                    reason = "; ".join(param_msgs.get(key, ["Inconsistent parameter"]))
                    editor.setToolTip(reason)
                    param_label.setToolTip(reason)
                self.editors[key] = editor
                param_label.setBuddy(editor)
                self.form_layout.addRow(param_label, editor)
        else:
            self.form_layout.addRow(
                QLabel("info"), QLabel("no parameter fields bound to this node")
            )

        self.inputs_list.clear()
        if node.input_files:
            for in_path in node.input_files:
                item = QListWidgetItem(in_path.name)
                item.setToolTip(str(in_path))
                item.setData(Qt.ItemDataRole.UserRole, str(in_path))
                self.inputs_list.addItem(item)
            self.inputs_list.setCurrentRow(0)
        else:
            self.inputs_list.addItem(QListWidgetItem("no resolved input files"))

        self.files_list.clear()
        if node.matched_files:
            for out_path in node.matched_files:
                display = (
                    str(out_path.relative_to(base_out_dir))
                    if base_out_dir is not None and out_path.is_relative_to(base_out_dir)
                    else out_path.name
                )
                item = QListWidgetItem(display)
                item.setToolTip(str(out_path))
                item.setData(Qt.ItemDataRole.UserRole, str(out_path))
                self.files_list.addItem(item)
            self.files_list.setCurrentRow(0)
        else:
            self.files_list.addItem(QListWidgetItem("no matching output files yet"))

    @staticmethod
    def _create_widget(val: ParamValue) -> QWidget:
        if isinstance(val, bool):
            cb = QCheckBox()
            cb.setChecked(val)
            return cb
        if isinstance(val, int):
            sp = QSpinBox()
            sp.setRange(-10**9, 10**9)
            sp.setValue(val)
            return sp
        if isinstance(val, float):
            dsp = QDoubleSpinBox()
            dsp.setRange(-1e12, 1e12)
            dsp.setDecimals(4)
            dsp.setValue(val)
            return dsp
        return QLineEdit(str(val))

    @staticmethod
    def _read_widget(widget: QWidget) -> ParamValue:
        if isinstance(widget, QCheckBox):
            return widget.isChecked()
        if isinstance(widget, QSpinBox):
            return widget.value()
        if isinstance(widget, QDoubleSpinBox):
            return widget.value()
        if isinstance(widget, QLineEdit):
            txt = widget.text().strip()
            if re.fullmatch(r"-?\d+", txt):
                return int(txt)
            if re.fullmatch(r"-?\d+\.\d+", txt):
                return float(txt)
            return widget.text()
        return ""

    def _emit_save(self) -> None:
        updates = {key: self._read_widget(w) for key, w in self.editors.items()}
        self.on_save_params_callback(updates, self.step_back_cb.isChecked())


class RightLogsHud(QWidget):
    def __init__(self, on_refresh_logs_callback: Callable[[], None]) -> None:
        super().__init__()
        self.on_refresh_logs_callback = on_refresh_logs_callback
        self._log_paths: List[Path] = []
        self._raw_log_text = ""
        self._highlight_terms: List[str] = []

        self.setAccessibleName("Pipeline Logs Viewer")
        self.setAccessibleDescription(
            "Select and view pipeline and output log files with lines matching the selected node highlighted."
        )

        outer = QVBoxLayout(self)
        outer.setContentsMargins(8, 8, 8, 8)
        outer.setSpacing(6)

        title_lbl = QLabel("logs (selected node highlighted)")
        title_lbl.setStyleSheet("color: #ddb52f; font-weight: 600;")
        outer.addWidget(title_lbl)

        picker_row = QHBoxLayout()
        self.log_combo = QComboBox()
        self.log_combo.setAccessibleName("Log File Selector")
        self.log_combo.currentIndexChanged.connect(self._load_log_index)
        self.refresh_btn = QPushButton("refresh")
        self.refresh_btn.setMaximumWidth(84)
        self.refresh_btn.setAccessibleName("Refresh Logs")
        self.refresh_btn.clicked.connect(self.on_refresh_logs_callback)
        picker_row.addWidget(self.log_combo)
        picker_row.addWidget(self.refresh_btn)
        outer.addLayout(picker_row)

        self.highlight_status = QLabel("highlight: none")
        self.highlight_status.setStyleSheet("color: #c8c8c8; font-size: 11px;")
        self.highlight_status.setAccessibleName("Log Highlight Status")
        outer.addWidget(self.highlight_status)

        self.log_viewer = QPlainTextEdit()
        self.log_viewer.setReadOnly(True)
        self.log_viewer.setAccessibleName("Log Output Text")
        title_lbl.setBuddy(self.log_viewer)
        self.log_viewer.setStyleSheet("background-color: #0a0a0a; color: #dcdcdc;")
        outer.addWidget(self.log_viewer)

    def highlight_for_node(self, node: Optional[PipelineNodeData]) -> None:
        if node is None:
            self._highlight_terms = []
            self.highlight_status.setText("highlight: none")
        else:
            terms = [
                node.alias.lower(),
                node.process.lower(),
                node.node_kind.lower(),
            ] + ([node.out_var.lower()] if node.out_var else [])
            self._highlight_terms = [t for t in terms if len(t) >= 3]
            self.highlight_status.setText(f"highlighted: {node.alias}")
        self._apply_highlights()

    def _apply_highlights(self) -> None:
        doc = self.log_viewer.document()
        if doc is None:
            return
        cursor = QTextCursor(doc)
        cursor.select(QTextCursor.SelectionType.Document)
        base_fmt = QTextCharFormat()
        base_fmt.setForeground(QColor("#dcdcdc"))
        base_fmt.setBackground(QColor("#0a0a0a"))
        cursor.setCharFormat(base_fmt)

        if not self._highlight_terms or not self._raw_log_text:
            return

        line_fmt = QTextCharFormat()
        line_fmt.setForeground(QColor("#fff3bf"))
        line_fmt.setBackground(QColor(201, 162, 39, 75))
        line_fmt.setFontWeight(QFont.Weight.Bold)

        first_match: Optional[QTextCursor] = None
        block = doc.begin()
        while block.isValid():
            if any(term in block.text().lower() for term in self._highlight_terms):
                c = QTextCursor(block)
                c.select(QTextCursor.SelectionType.LineUnderCursor)
                c.setCharFormat(line_fmt)
                if first_match is None:
                    first_match = QTextCursor(block)
            block = block.next()

        if first_match is not None:
            self.log_viewer.setTextCursor(first_match)
            self.log_viewer.centerCursor()

    def set_log_files(
        self,
        log_files: List[Path],
        base_out_dir: Optional[Path],
        base_work_dir: Optional[Path] = None,
    ) -> None:
        prev_selected = (
            self._log_paths[self.log_combo.currentIndex()]
            if 0 <= self.log_combo.currentIndex() < len(self._log_paths)
            else None
        )
        self._log_paths = log_files
        self.log_combo.blockSignals(True)
        self.log_combo.clear()

        if not log_files:
            self.log_combo.addItem("no .log files found")
            self._raw_log_text = "No pipeline, .nextflow.log, or project .log files found."
            self.log_viewer.setPlainText(self._raw_log_text)
            self.log_combo.blockSignals(False)
            return

        for log_path in log_files:
            if base_work_dir is not None and log_path.parent == base_work_dir:
                display = f"[pipeline] {log_path.name}"
            elif base_out_dir is not None and log_path.is_relative_to(base_out_dir):
                display = f"[results] {log_path.relative_to(base_out_dir)}"
            else:
                display = f"{log_path.name} ({log_path.parent.name})"
            self.log_combo.addItem(display)

        target_idx = log_files.index(prev_selected) if prev_selected in log_files else 0
        self.log_combo.blockSignals(False)
        self.log_combo.setCurrentIndex(target_idx)
        self._load_log_index(target_idx)

    def _load_log_index(self, index: int) -> None:
        if 0 <= index < len(self._log_paths):
            log_path = self._log_paths[index]
            try:
                self._raw_log_text = log_path.read_text(
                    encoding="utf-8", errors="replace"
                )
            except OSError as exc:
                self._raw_log_text = f"Failed to read log: {exc}"
            self.log_viewer.setPlainText(self._raw_log_text)
            self._apply_highlights()


class BottomCliHud(QWidget):
    def __init__(
        self,
        get_paths_callback: Callable[[], Tuple[Optional[Path], Optional[Path]]],
        on_missing_nextflow_callback: Optional[Callable[[], None]] = None,
    ) -> None:
        super().__init__()
        self.get_paths_callback = get_paths_callback
        self.on_missing_nextflow_callback = on_missing_nextflow_callback
        self.keep_running_on_close_cb = QCheckBox("keep running on studio close")
        self.keep_running_on_close_cb.setChecked(True)
        self.keep_running_on_close_cb.setAccessibleDescription(
            "Allow Nextflow to continue running in the background when closing gitatbx_studio"
        )

        self.follow_log_cb = QCheckBox("tail .nextflow.log")
        self.follow_log_cb.setChecked(True)
        self.follow_log_cb.setAccessibleDescription(
            "Stream new lines from .nextflow.log into the console when a run is active"
        )

        self._external_pids: List[int] = []
        self._tailed_log_path: Optional[Path] = None
        self._tailed_log_offset: int = 0

        self.process = QProcess(self)
        self._detached_processes: List[QProcess] = []
        self._connect_process_signals(self.process)

        self._probe_timer = QTimer(self)
        self._probe_timer.timeout.connect(self._poll_active_instance_and_log)
        self._probe_timer.start(1000)

        self.setAccessibleName("Nextflow CLI Console")
        self.setAccessibleDescription(
            "Run, attach to, stop, and probe Nextflow pipeline execution output."
        )

        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 6, 8, 8)
        layout.setSpacing(6)

        ctrl_row = QHBoxLayout()
        lbl = QLabel("nextflow cli")
        lbl.setStyleSheet("color: #ddb52f; font-weight: 600;")
        ctrl_row.addWidget(lbl)

        self.instance_status_lbl = QLabel("instance: idle")
        self.instance_status_lbl.setStyleSheet("color: #b8b8b8; font-size: 11px;")
        ctrl_row.addWidget(self.instance_status_lbl)

        self.resume_cb = QCheckBox("-resume")
        self.resume_cb.setChecked(True)
        self.resume_cb.setAccessibleDescription("Pass -resume to Nextflow when running")
        ctrl_row.addWidget(self.resume_cb)

        ctrl_row.addWidget(self.follow_log_cb)
        ctrl_row.addWidget(self.keep_running_on_close_cb)

        self.run_btn = QPushButton("run")
        self.run_btn.setAccessibleName("Run Nextflow")
        self.run_btn.clicked.connect(lambda: self.start_nextflow(force_resume=None))
        ctrl_row.addWidget(self.run_btn)

        self.stop_btn = QPushButton("stop")
        self.stop_btn.setEnabled(False)
        self.stop_btn.setAccessibleName("Stop Nextflow")
        self.stop_btn.clicked.connect(self.stop_nextflow)
        ctrl_row.addWidget(self.stop_btn)

        clear_btn = QPushButton("clear")
        clear_btn.setAccessibleName("Clear CLI Console")
        clear_btn.clicked.connect(self.clear_console)
        ctrl_row.addWidget(clear_btn)

        ctrl_row.addStretch()
        layout.addLayout(ctrl_row)

        self.console = QPlainTextEdit()
        self.console.setReadOnly(True)
        self.console.setAccessibleName("Nextflow Console Output")
        lbl.setBuddy(self.console)
        self.console.setStyleSheet("background-color: #0a0a0a; color: #f0f0f0;")
        layout.addWidget(self.console)

    def _connect_process_signals(self, proc: QProcess) -> None:
        proc.readyReadStandardOutput.connect(self._on_stdout)
        proc.readyReadStandardError.connect(self._on_stderr)
        proc.finished.connect(self._on_finished)
        proc.errorOccurred.connect(self._on_process_error)

    def attach_to_pipeline_context(self, nf_path: Optional[Path]) -> None:
        """Reset log tail cursor for a newly opened pipeline and probe active PIDs."""
        self._external_pids = []
        if nf_path is not None:
            log_file = nf_path.parent / ".nextflow.log"
            self._tailed_log_path = log_file if log_file.exists() else None
            try:
                self._tailed_log_offset = (
                    self._tailed_log_path.stat().st_size
                    if self._tailed_log_path is not None and self._tailed_log_path.exists()
                    else 0
                )
            except OSError:
                self._tailed_log_offset = 0
        else:
            self._tailed_log_path = None
            self._tailed_log_offset = 0
        self._poll_active_instance_and_log()

    def _poll_active_instance_and_log(self) -> None:
        nf_path, _ = self.get_paths_callback()
        if nf_path is None:
            self.instance_status_lbl.setText("instance: no pipeline")
            self.stop_btn.setEnabled(self.process.state() != QProcess.ProcessState.NotRunning)
            return

        prev_pids = list(self._external_pids)
        pids = find_running_nextflow_pids(nf_path.parent, nf_path)
        self._external_pids = pids

        child_running = self.process.state() != QProcess.ProcessState.NotRunning
        if child_running:
            self.instance_status_lbl.setText(f"instance: studio PID {self.process.processId()}")
            self.stop_btn.setEnabled(True)
        elif pids:
            if pids != prev_pids:
                self.append_line(
                    f"[probe] detected running Nextflow PID(s) {pids} for '{nf_path.name}'"
                )
            self.instance_status_lbl.setText(
                f"instance: active PID {', '.join(str(p) for p in pids)}"
            )
            self.stop_btn.setEnabled(True)
        else:
            if prev_pids:
                self.append_line("[probe] active Nextflow process finished.")
            self.instance_status_lbl.setText("instance: idle")
            self.stop_btn.setEnabled(False)

        if self.follow_log_cb.isChecked():
            self._tail_nextflow_log(nf_path.parent / ".nextflow.log")

    def _tail_nextflow_log(self, log_path: Path) -> None:
        if not log_path.exists():
            return
        try:
            size = log_path.stat().st_size
        except OSError:
            return
        if self._tailed_log_path != log_path or size < self._tailed_log_offset:
            self._tailed_log_path = log_path
            self._tailed_log_offset = 0
        if size <= self._tailed_log_offset:
            return
        try:
            with log_path.open("r", encoding="utf-8", errors="replace") as fh:
                fh.seek(self._tailed_log_offset)
                chunk = fh.read()
                self._tailed_log_offset = fh.tell()
            for line in chunk.splitlines():
                if line.strip():
                    self.append_line(f"[nf.log] {line}")
        except OSError:
            pass

    def detach_running_process(self) -> Optional[int]:
        """Detach active Nextflow process so closing the studio leaves it running."""
        if self.process.state() == QProcess.ProcessState.NotRunning:
            return None
        pid = int(self.process.processId())
        old_proc = self.process
        try:
            old_proc.readyReadStandardOutput.disconnect(self._on_stdout)
            old_proc.readyReadStandardError.disconnect(self._on_stderr)
            old_proc.finished.disconnect(self._on_finished)
            old_proc.errorOccurred.disconnect(self._on_process_error)
        except TypeError:
            pass
        old_proc.setParent(None)
        self._detached_processes.append(old_proc)

        replacement = QProcess(self)
        self._connect_process_signals(replacement)
        self.process = replacement
        self.run_btn.setEnabled(True)
        self.stop_btn.setEnabled(bool(self._external_pids))
        return pid

    def is_running(self) -> bool:
        return self.process.state() == QProcess.ProcessState.Running or bool(self._external_pids)

    def append_line(self, text: str) -> None:
        self.console.appendPlainText(text)

    def clear_console(self) -> None:
        self.console.clear()

    def start_nextflow(self, force_resume: Optional[bool] = None) -> None:
        if self.process.state() == QProcess.ProcessState.Running:
            self.append_line("[info] Nextflow process is already running.")
            return
        if self.process.state() == QProcess.ProcessState.Starting:
            self.append_line("[info] Nextflow process is already starting.")
            return

        nf_path, cfg_path = self.get_paths_callback()
        if nf_path is None or not nf_path.exists():
            QMessageBox.warning(
                self,
                "Missing Pipeline",
                "Open a pipeline or parameter file from the menu bar first.",
            )
            return

        if self._external_pids and force_resume is not True:
            reply = QMessageBox.question(
                self,
                "Pipeline Already Running",
                f"Detected active Nextflow PID(s) {self._external_pids} for '{nf_path.name}'.\n"
                "Start another instance anyway, or keep probing the active run?",
                QMessageBox.StandardButton.Yes,
                QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                self.follow_log_cb.setChecked(True)
                self._poll_active_instance_and_log()
                return

        nf_exe = ensure_nextflow_in_path()
        if nf_exe is None:
            self.append_line(
                "[missing] Nextflow not found on system; opening install wizard."
            )
            if self.on_missing_nextflow_callback is not None:
                self.on_missing_nextflow_callback()
            nf_exe = ensure_nextflow_in_path()
            if nf_exe is None:
                return

        use_resume = (
            self.resume_cb.isChecked() if force_resume is None else force_resume
        )
        nf_args = ["run", str(nf_path)]
        if cfg_path is not None and cfg_path.exists():
            nf_args.extend(["-c", str(cfg_path)])
        if use_resume:
            nf_args.append("-resume")

        log_file = nf_path.parent / ".nextflow.log"
        try:
            self._tailed_log_path = log_file
            self._tailed_log_offset = log_file.stat().st_size if log_file.exists() else 0
        except OSError:
            self._tailed_log_offset = 0

        self.append_line(f"$ {nf_exe} {' '.join(nf_args)}")
        self.run_btn.setEnabled(False)
        self.stop_btn.setEnabled(True)
        self.process.setWorkingDirectory(str(nf_path.parent))

        if self.keep_running_on_close_cb.isChecked() and shutil.which("setsid"):
            quoted_cmd = " ".join(
                f"'{a.replace(chr(39), chr(39) + chr(92) + chr(39) + chr(39))}'"
                for a in [nf_exe, *nf_args]
            )
            self.process.start("setsid", ["-f", "bash", "-c", f"exec {quoted_cmd}"])
        else:
            self.process.start(nf_exe, nf_args)

    def stop_nextflow(self) -> None:
        if self.process.state() != QProcess.ProcessState.NotRunning:
            self.process.kill()
        for pid in list(self._external_pids):
            try:
                os.kill(pid, signal.SIGTERM)
                self.append_line(f"[stop] sent SIGTERM to Nextflow PID {pid}")
            except ProcessLookupError:
                pass
            except PermissionError as exc:
                self.append_line(f"[stop] permission denied for PID {pid}: {exc}")
        QTimer.singleShot(400, self._poll_active_instance_and_log)

    def _on_stdout(self) -> None:
        out_dev = self.process.readAllStandardOutput()
        for line in (
            out_dev.data().decode("utf-8", errors="replace").splitlines()
        ):
            self.append_line(line)

    def _on_stderr(self) -> None:
        err_dev = self.process.readAllStandardError()
        for line in (
            err_dev.data().decode("utf-8", errors="replace").splitlines()
        ):
            self.append_line(f"[stderr] {line}")

    def _on_process_error(self, err: QProcess.ProcessError) -> None:
        self.append_line(
            f"[process error: {_process_error_label(err)}] {self.process.errorString()}"
        )
        self.run_btn.setEnabled(True)
        self.stop_btn.setEnabled(bool(self._external_pids))

    def _on_finished(
        self, exit_code: int, _exit_status: QProcess.ExitStatus
    ) -> None:
        self.append_line(f"--- exited ({exit_code}) ---")
        self.run_btn.setEnabled(True)
        self.stop_btn.setEnabled(bool(self._external_pids))