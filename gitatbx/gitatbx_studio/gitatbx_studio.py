from __future__ import annotations

from datetime import datetime
from pathlib import Path
import sys
import traceback
from typing import Dict, List, Optional, Tuple

from PyQt5.QtCore import QPointF, Qt, QThread, QTimer, pyqtSignal
from PyQt5.QtGui import QBrush, QColor, QCloseEvent
from PyQt5.QtWidgets import (
    QApplication,
    QDialog,
    QFileDialog,
    QGraphicsScene,
    QLabel,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QSplitter,
    QStatusBar,
)

from git_integration import (
    GitAccountIssuesDialog,
    GitHealthMonitor,
    GitIssuesStore,
)
from graph_canvas import (
    GlowingNodePoint,
    GraphCanvasView,
    NodeHoverCard,
    TraceEdgeItem,
)
from hud_panels import (
    BaseConfigDialog,
    BottomCliHud,
    LeftNodeHud,
    NextflowInstallWizardDialog,
    RightLogsHud,
)
from nextflow_graph import (
    ConfigDocument,
    PipelineGraphDocument,
)
from studio_models import (
    NATIVE_PROCESS_TYPES,
    ParamValue,
    PipelineNodeData,
    STYLE_SHEET,
    StudioSettings,
    ensure_nextflow_in_path,
    find_git_repo_root,
    iter_files_safe,
    open_with_system_default,
    pair_pipeline_and_config,
)


class _ScanWorker(QThread):
    scan_done = pyqtSignal()

    def __init__(self, pipeline_doc: PipelineGraphDocument) -> None:
        super().__init__()
        self.pipeline_doc = pipeline_doc

    def run(self) -> None:
        try:
            self.pipeline_doc.scan_results_and_logs()
        except Exception:
            pass
        self.scan_done.emit()


class GitatbxStudioWindow(QMainWindow):
    TICK_MS: int = 33

    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("gitatbx_studio")
        self.resize(1480, 880)

        self.settings = StudioSettings(Path.cwd())
        self.config_doc: Optional[ConfigDocument] = None
        self.pipeline_doc: Optional[PipelineGraphDocument] = None
        self.node_items_by_id: Dict[str, GlowingNodePoint] = {}
        self.edge_items: List[TraceEdgeItem] = []
        self.selected_node_id: Optional[str] = None
        self._syncing_selection = False
        self._output_mtimes: Dict[Path, float] = {}
        self._scan_worker: Optional[_ScanWorker] = None

        initial_repo = find_git_repo_root(Path.cwd())
        self.git_monitor = GitHealthMonitor(initial_repo)
        self.issues_store = GitIssuesStore(initial_repo)
        self._ticker_messages: List[str] = ["GIT TICKER READY"]
        self._ticker_idx = 0

        self.scene = QGraphicsScene(self)
        self.scene.setBackgroundBrush(QBrush(QColor("#0f0f0f")))
        self.canvas = GraphCanvasView(
            self.scene, on_canvas_context_menu=self._show_canvas_context_menu
        )
        self.hover_card = NodeHoverCard(self)

        self.left_hud = LeftNodeHud(
            on_save_params_callback=self.save_and_resume_from_node,
            on_open_file_callback=self.open_file_with_default_app,
        )
        self.left_hud.setMinimumWidth(350)
        self.left_hud.setMaximumWidth(460)

        self.right_hud = RightLogsHud(on_refresh_logs_callback=self.refresh_logs_only)
        self.right_hud.setMinimumWidth(300)
        self.right_hud.setMaximumWidth(400)

        self.bottom_hud = BottomCliHud(
            get_paths_callback=self._current_paths,
            on_missing_nextflow_callback=self.open_nextflow_install_wizard,
        )
        self.bottom_hud.setMinimumHeight(140)

        top_splitter = QSplitter(Qt.Orientation.Horizontal)
        top_splitter.addWidget(self.left_hud)
        top_splitter.addWidget(self.canvas)
        top_splitter.addWidget(self.right_hud)
        top_splitter.setSizes([370, 760, 350])

        main_splitter = QSplitter(Qt.Orientation.Vertical)
        main_splitter.addWidget(top_splitter)
        main_splitter.addWidget(self.bottom_hud)
        main_splitter.setSizes([670, 210])

        self.setCentralWidget(main_splitter)
        self._build_menubar()
        self._build_git_ticker_statusbar()

        self.anim_timer = QTimer(self)
        self.anim_timer.timeout.connect(self._on_animation_tick)
        self.anim_timer.start(self.TICK_MS)

        self.watch_timer = QTimer(self)
        self.watch_timer.timeout.connect(self._poll_output_changes)
        self.watch_timer.start(2500)

        self.git_ticker_timer = QTimer(self)
        self.git_ticker_timer.timeout.connect(self._cycle_git_ticker)
        self.git_ticker_timer.start(2600)

        self.git_health_timer = QTimer(self)
        self.git_health_timer.timeout.connect(self._refresh_git_health_ticker)
        self.git_health_timer.start(12000)

        cwd = Path.cwd()
        nf_candidates = sorted(cwd.glob("*_pipeline.nf"))
        cfg_candidates = sorted(cwd.glob("*_parameters.config"))
        if nf_candidates:
            self.open_paired_from_path(nf_candidates[0])
        elif cfg_candidates:
            self.open_paired_from_path(cfg_candidates[0])

        QTimer.singleShot(50, self._refresh_git_health_ticker)

    def closeEvent(self, a0: Optional[QCloseEvent]) -> None:
        if (
            self.bottom_hud.is_running()
            and self.bottom_hud.keep_running_on_close_cb.isChecked()
        ):
            pid = self.bottom_hud.detach_running_process()
            if pid is not None:
                self.bottom_hud.append_line(
                    f"[detached] Nextflow (PID {pid}) continuing in background."
                )
        if a0 is not None:
            super().closeEvent(a0)

    def _report_validation_summary(self) -> None:
        if self.pipeline_doc is None:
            return
        issues = self.pipeline_doc.validation_issues
        if not issues:
            self._push_ticker_message("FLOW VALID: no dead ends or param mismatches")
            return
        err_cnt = sum(1 for i in issues if i.severity == "error")
        dead_ends = sum(1 for i in issues if i.code == "INTERMEDIATE_DEAD_END")
        summary = f"FLOW ISSUES ({len(issues)}: {err_cnt} err, {dead_ends} dead-end)"
        self._push_ticker_message(summary)
        for iss in issues[:6]:
            tag = "error" if iss.severity == "error" else "warn"
            self.bottom_hud.append_line(f"[validator:{tag}] {iss.message}")

    def _schedule_background_scan(self) -> None:
        if self.pipeline_doc is None:
            return
        if self._scan_worker is not None and self._scan_worker.isRunning():
            return
        worker = _ScanWorker(self.pipeline_doc)
        worker.scan_done.connect(self._on_background_scan_done)
        self._scan_worker = worker
        worker.start()

    def _on_background_scan_done(self) -> None:
        self._scan_worker = None
        if self.pipeline_doc is None:
            return
        self.pipeline_doc.validate_pipeline()
        for nid, pt in self.node_items_by_id.items():
            updated_node = next(
                (n for n in self.pipeline_doc.nodes if n.node_id == nid), None
            )
            if updated_node is not None:
                pt.node_data = updated_node
                pt.refresh_accessibility_metadata()
                pt.update(pt.boundingRect())
        self.right_hud.set_log_files(
            self.pipeline_doc.log_files,
            self.pipeline_doc.resolve_output_dir(),
            self.pipeline_doc.nf_path.parent,
        )
        if self.selected_node_id is not None:
            self.select_node_by_id(self.selected_node_id)

    def _build_git_ticker_statusbar(self) -> None:
        sb = QStatusBar(self)
        self.setStatusBar(sb)
        self.git_ticker_lbl = QLabel("GIT TICKER: initializing...")
        self.git_ticker_lbl.setStyleSheet("color: #ddb52f; font-weight: 600;")
        self.git_push_btn = QPushButton("git push")
        self.git_push_btn.setMaximumHeight(24)
        self.git_push_btn.clicked.connect(self._trigger_git_push)
        self.git_issues_btn = QPushButton(f"issues ({len(self.issues_store.issues)})")
        self.git_issues_btn.setMaximumHeight(24)
        self.git_issues_btn.clicked.connect(self.open_git_account_and_issues)
        self.git_clean_btn = QPushButton("clean locks")
        self.git_clean_btn.setMaximumHeight(24)
        self.git_clean_btn.clicked.connect(self._clean_git_locks_from_bar)
        sb.addWidget(self.git_ticker_lbl, stretch=1)
        sb.addPermanentWidget(self.git_push_btn)
        sb.addPermanentWidget(self.git_issues_btn)
        sb.addPermanentWidget(self.git_clean_btn)

    def _push_ticker_message(self, msg: str) -> None:
        clean = msg.strip()
        if not clean:
            return
        if clean not in self._ticker_messages:
            self._ticker_messages.insert(0, clean)
            self._ticker_messages = self._ticker_messages[:12]
        self._ticker_idx = 0
        self.git_ticker_lbl.setText(f"GIT TICKER ▸ {clean}")

    def _cycle_git_ticker(self) -> None:
        if not self._ticker_messages:
            return
        self._ticker_idx = (self._ticker_idx + 1) % len(self._ticker_messages)
        self.git_ticker_lbl.setText(f"GIT TICKER ▸ {self._ticker_messages[self._ticker_idx]}")
        self.git_issues_btn.setText(f"issues ({len(self.issues_store.issues)})")

    def _refresh_git_health_ticker(self) -> None:
        repo = find_git_repo_root(
            self.pipeline_doc.nf_path.parent if self.pipeline_doc is not None else Path.cwd()
        )
        if repo != self.git_monitor.repo_root:
            self.git_monitor.repo_root = repo
            self.issues_store = GitIssuesStore(repo)
        health = self.git_monitor.check_health(check_remote=False)
        status_msg = f"GIT HEALTH: {health['detail']}"
        if status_msg in self._ticker_messages:
            self._ticker_messages[self._ticker_messages.index(status_msg)] = status_msg
        else:
            self._ticker_messages.append(status_msg)
        self.git_issues_btn.setText(f"issues ({len(self.issues_store.issues)})")

    def _trigger_git_push(self) -> None:
        self.git_push_btn.setEnabled(False)

        def _on_done(_ok: bool, _msg: str) -> None:
            self.git_push_btn.setEnabled(True)
            self._refresh_git_health_ticker()

        self.git_monitor.run_push_with_progress(
            on_ticker=self._push_ticker_message,
            on_console=self.bottom_hud.append_line,
            on_done=_on_done,
        )

    def _clean_git_locks_from_bar(self) -> None:
        removed = self.git_monitor.cleanup_stale_locks()
        self._push_ticker_message(
            f"LOCK CLEANED: {', '.join(removed)}"
            if removed
            else "LOCK HEALTH OK: no stale git locks"
        )
        self._refresh_git_health_ticker()

    def open_git_account_and_issues(self) -> None:
        dlg = GitAccountIssuesDialog(
            git_monitor=self.git_monitor,
            issues_store=self.issues_store,
            on_ticker_event=self._push_ticker_message,
            parent=self,
        )
        dlg.exec_()
        self.git_issues_btn.setText(f"issues ({len(self.issues_store.issues)})")
        self._refresh_git_health_ticker()

    def _find_gitatbx_root(self) -> Optional[Path]:
        search_dirs: List[Path] = []
        if self.pipeline_doc is not None:
            cur: Optional[Path] = self.pipeline_doc.nf_path.parent.resolve()
            for _ in range(10):
                if cur is not None and cur not in search_dirs:
                    search_dirs.append(cur)
                cur = cur.parent if cur is not None else None

        cur_cwd: Optional[Path] = Path.cwd().resolve()
        for _ in range(8):
            if cur_cwd is not None and cur_cwd not in search_dirs:
                search_dirs.append(cur_cwd)
            cur_cwd = cur_cwd.parent if cur_cwd is not None else None

        for folder in search_dirs:
            if folder.name.lower() == "gitatbx":
                return folder
            if (folder / "gitatbx").is_dir():
                return folder / "gitatbx"
        for folder in search_dirs:
            if (folder / "nextflow.config").exists():
                return folder
        return None

    def _find_base_nextflow_config(self) -> Tuple[Optional[Path], Optional[Path]]:
        root = self._find_gitatbx_root()
        if root is None:
            return None, None
        cfg = root / "nextflow.config"
        return (cfg if cfg.exists() and cfg.is_file() else None), root

    def open_base_config_dialog(self) -> None:
        base_cfg, gitatbx_root = self._find_base_nextflow_config()
        dlg = BaseConfigDialog(base_cfg, gitatbx_root=gitatbx_root, parent=self)
        if dlg.exec_() == QDialog.Accepted and dlg.config_path is not None:
            self.bottom_hud.append_line(f"[base config] saved '{dlg.config_path}'")
            if self.config_doc is not None:
                self.config_doc.reload()
            if self.pipeline_doc is not None:
                self.pipeline_doc.reload()
                self.rebuild_scene()
                self._report_validation_summary()
                if self.selected_node_id:
                    self.select_node_by_id(self.selected_node_id)

    def open_nextflow_install_wizard(self) -> None:
        work_dir = self.pipeline_doc.nf_path.parent if self.pipeline_doc else Path.cwd()
        dlg = NextflowInstallWizardDialog(work_dir=work_dir, parent=self)
        dlg.exec_()
        nf_exe = ensure_nextflow_in_path()
        if nf_exe:
            self.bottom_hud.append_line(f"[nextflow ready] {nf_exe}")

    def _discover_available_scripts(self) -> List[Path]:
        roots: List[Path] = []
        if self.settings.default_script_dir and self.settings.default_script_dir.exists():
            roots.append(self.settings.default_script_dir)
        if self.pipeline_doc is not None:
            for sub in (
                self.pipeline_doc.nf_path.parent,
                self.pipeline_doc.nf_path.parent / "scripts",
                self.pipeline_doc.nf_path.parent / "bin",
            ):
                if sub.exists() and sub not in roots:
                    roots.append(sub)
        found: List[Path] = []
        for r in roots:
            for p in iter_files_safe(r, suffixes={".py"}, max_files=400):
                if p not in found:
                    found.append(p)
        return sorted(found)

    def _show_canvas_context_menu(self, global_pos: QPointF) -> None:
        if self.pipeline_doc is None:
            return
        menu = QMenu(self)
        mod_menu = menu.addMenu("add script module")
        if mod_menu is not None:
            for sp in self._discover_available_scripts()[:40]:
                act = mod_menu.addAction(f"{sp.name}  ({sp.parent.name})")
                if act is not None:
                    def _on_add_script(_checked: bool = False, target_path: Path = sp) -> None:
                        self._add_module_from_script(target_path)

                    act.triggered.connect(_on_add_script)
            browse_act = mod_menu.addAction("choose script file...")
            if browse_act is not None:
                browse_act.triggered.connect(self._choose_and_add_script)

        native_menu = menu.addMenu("add native node")
        if native_menu is not None:
            for ntype in NATIVE_PROCESS_TYPES:
                n_act = native_menu.addAction(ntype)
                if n_act is not None:
                    def _on_add_native(_checked: bool = False, proc_type: str = ntype) -> None:
                        self._add_native_node(proc_type)

                    n_act.triggered.connect(_on_add_native)

        menu.exec_(global_pos.toPoint())

    def _choose_and_add_script(self) -> None:
        start_dir = (
            str(self.settings.default_script_dir)
            if self.settings.default_script_dir
            else (
                str(self.pipeline_doc.nf_path.parent)
                if self.pipeline_doc
                else str(Path.cwd())
            )
        )
        chosen, _ = QFileDialog.getOpenFileName(
            self,
            "Select Script for New Module Node",
            start_dir,
            "Python Scripts (*.py);;All Files (*)",
        )
        if chosen:
            self._add_module_from_script(Path(chosen))

    def _add_module_from_script(self, script_path: Path) -> None:
        if self.pipeline_doc is None:
            return
        created_id = self.pipeline_doc.add_module_node_from_script(script_path)
        self.rebuild_scene()
        self._snapshot_output_mtimes()
        self._report_validation_summary()
        if created_id:
            self.select_node_by_id(created_id)
        self.bottom_hud.append_line(
            f"[module added] from '{script_path.name}' -> '{created_id}'"
        )

    def _add_native_node(self, native_proc: str) -> None:
        if self.pipeline_doc is None:
            return
        created_id = self.pipeline_doc.add_native_node(native_proc)
        self.rebuild_scene()
        self._snapshot_output_mtimes()
        self._report_validation_summary()
        if created_id:
            self.select_node_by_id(created_id)
        self.bottom_hud.append_line(f"[native added] {native_proc} -> '{created_id}'")

    def _show_node_context_menu(self, node_id: str, global_pos: QPointF) -> None:
        if self.pipeline_doc is None:
            return
        menu = QMenu(self)
        rerun_act = menu.addAction("run again from here")
        if rerun_act is not None:
            def _on_rerun(_checked: bool = False, nid: str = node_id) -> None:
                self.run_again_from_node(nid)

            rerun_act.triggered.connect(_on_rerun)

        connect_menu = menu.addMenu("connect to target node")
        if connect_menu is not None:
            for target in self.pipeline_doc.nodes:
                if target.node_id != node_id:
                    c_act = connect_menu.addAction(f"-> {target.alias}")
                    if c_act is not None:
                        def _on_connect(
                            _checked: bool = False, src: str = node_id, dst: str = target.node_id
                        ) -> None:
                            self._connect_nodes(src, dst)

                        c_act.triggered.connect(_on_connect)
        menu.exec_(global_pos.toPoint())

    def _connect_nodes(self, src_id: str, dst_id: str) -> None:
        if self.pipeline_doc is None:
            return
        self.pipeline_doc.add_directed_edge(src_id, dst_id)
        self.rebuild_scene()
        self._report_validation_summary()
        self.select_node_by_id(dst_id)
        self.bottom_hud.append_line(f"[edge] {src_id} -> {dst_id}")

    def run_again_from_node(self, node_id: str) -> None:
        if self.pipeline_doc is None:
            return
        self.select_node_by_id(node_id)
        removed = self.pipeline_doc.step_back_and_clean_outputs(node_id)
        self.bottom_hud.append_line(
            f"[run again from here] '{node_id}' ({len(removed)} downstream file(s) cleared)"
        )
        self.bottom_hud.start_nextflow(force_resume=True)
        QTimer.singleShot(200, self._schedule_background_scan)

    def _snapshot_output_mtimes(self) -> None:
        self._output_mtimes.clear()
        if self.pipeline_doc is None:
            return
        for out_dir in self.pipeline_doc.resolve_output_dirs():
            if not out_dir.exists():
                continue
            for f in iter_files_safe(out_dir, max_files=1000, max_age_sec=3.0):
                try:
                    self._output_mtimes[f] = f.stat().st_mtime
                except OSError:
                    pass

    def _poll_output_changes(self) -> None:
        if self.pipeline_doc is None or self.bottom_hud.is_running():
            return
        out_dirs = self.pipeline_doc.resolve_output_dirs()
        if not out_dirs:
            return
        changed_files: List[Path] = []
        for out_dir in out_dirs:
            if not out_dir.exists():
                continue
            for f in iter_files_safe(out_dir, max_files=1000, max_age_sec=2.0):
                try:
                    mt = f.stat().st_mtime
                except OSError:
                    continue
                prev = self._output_mtimes.get(f)
                if prev is not None and mt > prev + 0.05:
                    changed_files.append(f)
                self._output_mtimes[f] = mt

        if changed_files:
            trigger_node_id: Optional[str] = None
            for cf in changed_files:
                low_c = cf.name.lower()
                for n in self.pipeline_doc.nodes:
                    if n.alias.lower() in low_c or n.process.lower() in low_c:
                        trigger_node_id = n.node_id
                        break
                if trigger_node_id:
                    break
            if trigger_node_id is None and self.selected_node_id:
                trigger_node_id = self.selected_node_id
            if trigger_node_id:
                self.bottom_hud.append_line(
                    f"[auto-run] output edited '{changed_files[0].name}' -> running from '{trigger_node_id}'"
                )
                self.run_again_from_node(trigger_node_id)

    def choose_default_script_folder(self) -> None:
        start_dir = (
            str(self.settings.default_script_dir)
            if self.settings.default_script_dir
            else (
                str(self.pipeline_doc.nf_path.parent)
                if self.pipeline_doc
                else str(Path.cwd())
            )
        )
        chosen_dir = QFileDialog.getExistingDirectory(
            self, "Select Default Script Folder", start_dir
        )
        if chosen_dir:
            self.settings.default_script_dir = Path(chosen_dir)
            self.settings.save()
            self.bottom_hud.append_line(f"[script dir] set default to '{chosen_dir}'")

    def open_file_with_default_app(self, file_path: Path) -> None:
        if not file_path.exists():
            QMessageBox.warning(
                self, "File Not Found", f"File does not exist on disk:\n{file_path}"
            )
            return
        try:
            open_with_system_default(file_path)
            self.bottom_hud.append_line(f"[open] {file_path}")
        except OSError as exc:
            QMessageBox.warning(
                self, "Launch Failed", f"Could not open '{file_path}': {exc}"
            )

    def _on_animation_tick(self) -> None:
        if not self.bottom_hud.is_running():
            return
        dt = self.TICK_MS / 1000.0
        for edge in self.edge_items:
            edge.step_pulses(0.008)
        for node_item in self.node_items_by_id.values():
            node_item.tick_glow(dt)

    def _show_node_hover(self, node: PipelineNodeData, screen_pos: QPointF) -> None:
        self.hover_card.show_for_node(node, screen_pos)

    def _hide_node_hover(self) -> None:
        self.hover_card.hide()

    def _current_paths(self) -> Tuple[Optional[Path], Optional[Path]]:
        return (
            self.pipeline_doc.nf_path if self.pipeline_doc is not None else None,
            self.config_doc.path if self.config_doc is not None else None,
        )

    def _build_menubar(self) -> None:
        menu_bar = self.menuBar()
        if menu_bar is None:
            return
        file_menu = menu_bar.addMenu("file")
        if file_menu is not None:
            open_pair_act = file_menu.addAction("open pipeline or parameters...")
            if open_pair_act is not None:
                open_pair_act.setShortcut("Ctrl+O")
                open_pair_act.triggered.connect(self.choose_paired_file)

            base_cfg_act = file_menu.addAction("base config (gitatbx/nextflow.config)...")
            if base_cfg_act is not None:
                base_cfg_act.triggered.connect(self.open_base_config_dialog)

            nf_wizard_act = file_menu.addAction("nextflow install wizard...")
            if nf_wizard_act is not None:
                nf_wizard_act.triggered.connect(self.open_nextflow_install_wizard)

            script_dir_act = file_menu.addAction("set default script folder...")
            if script_dir_act is not None:
                script_dir_act.triggered.connect(self.choose_default_script_folder)

            reload_act = file_menu.addAction("reload pair && logs")
            if reload_act is not None:
                reload_act.setShortcut("F5")
                reload_act.triggered.connect(self.reload_all)

            file_menu.addSeparator()

            quit_act = file_menu.addAction("quit")
            if quit_act is not None:
                quit_act.setShortcut("Ctrl+Q")

                def _on_quit() -> None:
                    self.close()

                quit_act.triggered.connect(_on_quit)

        git_menu = menu_bar.addMenu("git")
        if git_menu is not None:
            acct_issues_act = git_menu.addAction("account, connection & issues...")
            if acct_issues_act is not None:
                acct_issues_act.triggered.connect(self.open_git_account_and_issues)

            push_act = git_menu.addAction("git push (stage, rebase & push)")
            if push_act is not None:
                push_act.triggered.connect(self._trigger_git_push)

            clean_locks_act = git_menu.addAction("clean stale git locks")
            if clean_locks_act is not None:
                clean_locks_act.triggered.connect(self._clean_git_locks_from_bar)

            refresh_git_act = git_menu.addAction("refresh git health ticker")
            if refresh_git_act is not None:
                refresh_git_act.triggered.connect(self._refresh_git_health_ticker)

    def choose_paired_file(self) -> None:
        start_dir = (
            str(self.pipeline_doc.nf_path.parent)
            if self.pipeline_doc is not None
            else str(Path.cwd())
        )
        chosen, _ = QFileDialog.getOpenFileName(
            self,
            "Open Nextflow Pipeline or Parameters File",
            start_dir,
            "Nextflow & Config (*.nf *.config);;All Files (*)",
        )
        if chosen:
            self.open_paired_from_path(Path(chosen))

    def open_paired_from_path(self, selected: Path) -> None:
        try:
            nf_path, cfg_path = pair_pipeline_and_config(selected)
            if nf_path is None or not nf_path.exists():
                QMessageBox.warning(
                    self,
                    "Pipeline Not Found",
                    f"Could not find a matching *_pipeline.nf next to '{selected.name}'.",
                )
                return

            self.config_doc = (
                ConfigDocument(cfg_path)
                if cfg_path is not None and cfg_path.exists()
                else None
            )
            self.pipeline_doc = PipelineGraphDocument(nf_path, self.config_doc)
            self._snapshot_output_mtimes()
            self.bottom_hud.attach_to_pipeline_context(nf_path)

            repo = find_git_repo_root(nf_path.parent)
            if repo is not None:
                self.git_monitor.repo_root = repo
                self.issues_store = GitIssuesStore(repo)
                self._refresh_git_health_ticker()

            cfg_name = cfg_path.name if cfg_path is not None else "(none)"
            self.setWindowTitle(f"gitatbx_studio — {nf_path.name} + {cfg_name}")
            self.bottom_hud.append_line(
                f"[paired] {nf_path.name} + {cfg_name} ({len(self.pipeline_doc.nodes)} nodes)"
            )

            self.rebuild_scene()
            self._report_validation_summary()
            self.right_hud.set_log_files(
                self.pipeline_doc.log_files,
                self.pipeline_doc.resolve_output_dir(),
                self.pipeline_doc.nf_path.parent,
            )

            if self.pipeline_doc.nodes:
                self.select_node_by_id(self.pipeline_doc.nodes[0].node_id)
        except Exception as exc:
            print(traceback.format_exc(), file=sys.stderr)
            self.bottom_hud.append_line(
                f"[error] Failed to open '{selected.name}': {exc}"
            )
            QMessageBox.warning(
                self, "Error Opening Pipeline", f"Could not load '{selected.name}':\n{exc}"
            )

    def reload_all(self) -> None:
        if self.pipeline_doc is not None:
            self.open_paired_from_path(self.pipeline_doc.nf_path)

    def refresh_logs_only(self) -> None:
        if self.pipeline_doc is None:
            return
        self._schedule_background_scan()

    def _clear_scene_items_safely(self) -> None:
        self._hide_node_hover()
        for edge in self.edge_items:
            for pulse in edge.pulses:
                pulse.setParentItem(None)
                if pulse.scene() is not None:
                    self.scene.removeItem(pulse)
            if edge.scene() is not None:
                self.scene.removeItem(edge)
        for point in self.node_items_by_id.values():
            if point.scene() is not None:
                self.scene.removeItem(point)
        self.edge_items.clear()
        self.node_items_by_id.clear()

    def rebuild_scene(self) -> None:
        self._clear_scene_items_safely()
        if self.pipeline_doc is None:
            return

        for node in self.pipeline_doc.nodes:
            point = GlowingNodePoint(
                node_data=node,
                on_click=self.select_node_by_id,
                on_hover_enter=self._show_node_hover,
                on_hover_leave=self._hide_node_hover,
                on_context_menu=self._show_node_context_menu,
            )
            self.scene.addItem(point)
            self.node_items_by_id[node.node_id] = point

        for idx, (src_id, dst_id) in enumerate(self.pipeline_doc.edges):
            src_item = self.node_items_by_id.get(src_id)
            dst_item = self.node_items_by_id.get(dst_id)
            if src_item is not None and dst_item is not None:
                edge = TraceEdgeItem(
                    src_item, dst_item, phase_base=(idx * 0.17) % 1.0
                )
                self.scene.addItem(edge)
                src_item.edges.append(edge)
                dst_item.edges.append(edge)
                self.edge_items.append(edge)

        items_rect = self.scene.itemsBoundingRect()
        if not items_rect.isNull():
            self.scene.setSceneRect(
                items_rect.adjusted(-120.0, -100.0, 140.0, 120.0)
            )

    def select_node_by_id(self, node_id: str) -> None:
        if self.pipeline_doc is None or self._syncing_selection:
            return
        node = next((n for n in self.pipeline_doc.nodes if n.node_id == node_id), None)
        if node is None:
            return

        self._syncing_selection = True
        try:
            self.selected_node_id = node_id
            for nid, point in self.node_items_by_id.items():
                point.setSelected(nid == node_id)
                point.update(point.boundingRect())

            probe_lines = self.pipeline_doc.collect_node_probe_summary(node)
            self.left_hud.bind_node(
                node,
                self.config_doc,
                self.pipeline_doc.resolve_output_dir(),
                probe_lines=probe_lines,
            )
            self.right_hud.highlight_for_node(node)
        finally:
            self._syncing_selection = False

    def save_and_resume_from_node(
        self, updates: Dict[str, ParamValue], step_back_and_resume: bool
    ) -> None:
        if self.config_doc is None or self.pipeline_doc is None:
            return

        for key, val in updates.items():
            self.config_doc.set_param(key, val)
        self.config_doc.sync_args_string_variables()
        self.config_doc.save()
        self.pipeline_doc.validate_pipeline()
        self._report_validation_summary()

        self.bottom_hud.append_line(
            f"[saved] {len(updates)} param(s) & synced args strings -> {self.config_doc.path.name}"
        )

        if step_back_and_resume and self.selected_node_id is not None:
            removed = self.pipeline_doc.step_back_and_clean_outputs(self.selected_node_id)
            self.bottom_hud.append_line(
                f"[step-back] from '{self.selected_node_id}' ({len(removed)} stale output file(s) cleared)"
            )
            self.bottom_hud.start_nextflow(force_resume=True)

        QTimer.singleShot(200, self._schedule_background_scan)


def _install_crash_hook() -> Path:
    crash_path = Path.home() / ".gitatbx_studio" / "crash.log"

    def _handle_exception(
        exc_type: type[BaseException], exc_value: BaseException, exc_tb: object
    ) -> None:
        tb_text = "".join(traceback.format_exception(exc_type, exc_value, exc_tb))  # type: ignore[arg-type]
        print(tb_text, file=sys.stderr)
        try:
            crash_path.parent.mkdir(parents=True, exist_ok=True)
            with crash_path.open("a", encoding="utf-8") as fh:
                fh.write(f"\n=== {datetime.now().isoformat()} ===\n{tb_text}\n")
        except OSError:
            pass
        if QApplication.instance() is not None:
            try:
                QMessageBox.critical(
                    None,
                    "Unexpected Error",
                    f"{exc_type.__name__}: {exc_value}\n\nDetails saved to:\n{crash_path}",
                )
            except Exception:
                pass

    sys.excepthook = _handle_exception
    return crash_path


def main() -> None:
    _install_crash_hook()
    ensure_nextflow_in_path()
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    app.setStyleSheet(STYLE_SHEET)
    window = GitatbxStudioWindow()
    window.show()
    sys.exit(app.exec_())


if __name__ == "__main__":
    main()