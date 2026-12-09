from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import time
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib import error as url_error
from urllib import parse as url_parse
from urllib import request as url_request

from PyQt5.QtCore import Qt, QThread, pyqtSignal
from PyQt5.QtWidgets import (
    QComboBox,
    QDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)


@dataclass
class GitAccountConfig:
    username: str = ""
    email: str = ""
    remote_name: str = "origin"
    branch: str = ""
    auth_method: str = "ssh/credential-helper"  # "ssh/credential-helper" | "token"
    token_env_var: str = "GITHUB_TOKEN"
    token: str = ""
    provider_api_base: str = ""


@dataclass
class GitIssueItem:
    issue_id: str
    title: str
    state: str = "open"  # "open" | "closed"
    severity: str = "normal"  # "low" | "normal" | "high" | "blocker"
    notes: str = ""
    author: str = ""
    created_at: str = field(
        default_factory=lambda: datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    )
    remote_number: Optional[int] = None
    remote_url: Optional[str] = None


class GitIssuesStore:
    """Persists git issues under <git_root>/.gitatbx/issues.json (or ~/.gitatbx_studio/issues.json)."""

    def __init__(self, repo_root: Optional[Path]) -> None:
        self.repo_root: Optional[Path] = repo_root
        self.issues: List[GitIssueItem] = []
        self.load()

    @property
    def storage_path(self) -> Path:
        if self.repo_root is not None:
            return self.repo_root / ".gitatbx" / "issues.json"
        return Path.home() / ".gitatbx_studio" / "issues.json"

    def load(self) -> None:
        self.issues = []
        p = self.storage_path
        if not p.exists():
            return
        try:
            raw = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(raw, list):
                for entry in raw:
                    if isinstance(entry, dict) and entry.get("title"):
                        self.issues.append(
                            GitIssueItem(
                                issue_id=str(
                                    entry.get("issue_id") or f"ISS-{len(self.issues)+1:03d}"
                                ),
                                title=str(entry["title"]),
                                state=str(entry.get("state") or "open"),
                                severity=str(entry.get("severity") or "normal"),
                                notes=str(entry.get("notes") or ""),
                                author=str(entry.get("author") or ""),
                                created_at=str(entry.get("created_at") or ""),
                                remote_number=entry.get("remote_number"),
                                remote_url=entry.get("remote_url"),
                            )
                        )
        except Exception:
            pass

    def save(self) -> None:
        p = self.storage_path
        p.parent.mkdir(parents=True, exist_ok=True)
        payload = [asdict(item) for item in self.issues]
        p.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")

    def add_issue(
        self,
        title: str,
        severity: str = "normal",
        notes: str = "",
        author: str = "",
    ) -> GitIssueItem:
        next_num = len(self.issues) + 1
        existing_ids = {i.issue_id for i in self.issues}
        issue_id = f"ISS-{next_num:03d}"
        while issue_id in existing_ids:
            next_num += 1
            issue_id = f"ISS-{next_num:03d}"

        item = GitIssueItem(
            issue_id=issue_id,
            title=title.strip(),
            state="open",
            severity=severity,
            notes=notes.strip(),
            author=author.strip(),
        )
        self.issues.insert(0, item)
        self.save()
        return item

    def toggle_state(self, issue_id: str) -> Optional[GitIssueItem]:
        for item in self.issues:
            if item.issue_id == issue_id:
                item.state = "closed" if item.state == "open" else "open"
                self.save()
                return item
        return None


class GitHealthMonitor:
    """Checks repository, auth/account, lock files (matching BaseGitUtils), and remote reachability."""

    ACCOUNT_FILE = Path.home() / ".gitatbx_studio" / "git_account.json"

    def __init__(self, repo_root: Optional[Path]) -> None:
        self.repo_root: Optional[Path] = repo_root
        self.account: GitAccountConfig = GitAccountConfig()
        self.load_account()

    def load_account(self) -> None:
        if self.ACCOUNT_FILE.exists():
            try:
                data = json.loads(self.ACCOUNT_FILE.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    self.account = GitAccountConfig(
                        username=str(data.get("username") or ""),
                        email=str(data.get("email") or ""),
                        remote_name=str(data.get("remote_name") or "origin"),
                        branch=str(data.get("branch") or ""),
                        auth_method=str(data.get("auth_method") or "ssh/credential-helper"),
                        token_env_var=str(data.get("token_env_var") or "GITHUB_TOKEN"),
                        token=str(data.get("token") or ""),
                        provider_api_base=str(data.get("provider_api_base") or ""),
                    )
            except Exception:
                pass

        if self.repo_root is not None and (self.repo_root / ".git").exists():
            if not self.account.username:
                out = self._run_git(["config", "--get", "user.name"])
                if out[0] == 0 and out[1].strip():
                    self.account.username = out[1].strip()
            if not self.account.email:
                out = self._run_git(["config", "--get", "user.email"])
                if out[0] == 0 and out[1].strip():
                    self.account.email = out[1].strip()
            if not self.account.branch:
                out = self._run_git(["rev-parse", "--abbrev-ref", "HEAD"])
                if out[0] == 0 and out[1].strip():
                    self.account.branch = out[1].strip()

    def save_account(self, apply_to_local_git: bool = True) -> None:
        self.ACCOUNT_FILE.parent.mkdir(parents=True, exist_ok=True)
        self.ACCOUNT_FILE.write_text(
            json.dumps(asdict(self.account), indent=2) + "\n", encoding="utf-8"
        )
        if apply_to_local_git and self.repo_root is not None:
            if self.account.username.strip():
                self._run_git(["config", "user.name", self.account.username.strip()])
            if self.account.email.strip():
                self._run_git(["config", "user.email", self.account.email.strip()])

    def resolve_token(self) -> str:
        if self.account.token.strip():
            return self.account.token.strip()
        if self.account.token_env_var.strip():
            return os.environ.get(self.account.token_env_var.strip(), "").strip()
        return ""

    def _git_env(self) -> Dict[str, str]:
        env = dict(os.environ)
        env["GIT_TERMINAL_PROMPT"] = "0"
        token = self.resolve_token()
        if token and not env.get("GIT_ASKPASS"):
            env.setdefault("GITHUB_TOKEN", token)
        return env

    def _run_git(self, args: List[str], timeout: float = 8.0) -> Tuple[int, str]:
        if self.repo_root is None or not (self.repo_root / ".git").exists():
            return (1, "not a git repository")
        try:
            proc = subprocess.run(
                ["git", *args],
                cwd=str(self.repo_root),
                env=self._git_env(),
                capture_output=True,
                text=True,
                timeout=timeout,
            )
            combined = (proc.stdout + "\n" + proc.stderr).strip()
            return (proc.returncode, combined)
        except subprocess.TimeoutExpired:
            return (124, f"git {' '.join(args)} timed out")
        except OSError as exc:
            return (1, f"git error: {exc}")

    def stale_lock_paths(self) -> List[Path]:
        if self.repo_root is None:
            return []
        git_dir = self.repo_root / ".git"
        candidates = [
            git_dir / "index.lock",
            git_dir / "nextflow_git_sync.lock",
            git_dir / "rebase-merge",
            git_dir / "rebase-apply",
        ]
        now = time.time()
        stale: List[Path] = []
        for p in candidates:
            if p.exists():
                try:
                    age = now - p.stat().st_mtime
                    if p.is_dir() or age > 30.0:
                        stale.append(p)
                except OSError:
                    stale.append(p)
        return stale

    def cleanup_stale_locks(self) -> List[str]:
        removed: List[str] = []
        for p in self.stale_lock_paths():
            try:
                if p.is_dir():
                    shutil.rmtree(p, ignore_errors=True)
                else:
                    p.unlink(missing_ok=True)
                removed.append(p.name)
            except OSError:
                pass
        return removed

    def get_remote_url(self) -> str:
        remote = self.account.remote_name.strip() or "origin"
        code, out = self._run_git(["remote", "get-url", remote])
        return out.splitlines()[0].strip() if code == 0 and out.strip() else ""

    def check_health(self, check_remote: bool = False) -> Dict[str, Any]:
        if self.repo_root is None or not (self.repo_root / ".git").exists():
            return {
                "ok": False,
                "status": "NO_REPO",
                "detail": "no .git repo detected",
                "remote_url": "",
                "branch": "",
                "ahead_behind": "",
                "dirty_count": 0,
                "locks": [],
            }

        locks = [p.name for p in self.stale_lock_paths()]
        b_code, b_out = self._run_git(["rev-parse", "--abbrev-ref", "HEAD"])
        branch = b_out.splitlines()[0].strip() if b_code == 0 else "detached"

        s_code, s_out = self._run_git(["status", "--porcelain"])
        dirty_lines = [ln for ln in s_out.splitlines() if ln.strip()] if s_code == 0 else []
        dirty_count = len(dirty_lines)

        remote_url = self.get_remote_url()
        ahead_behind = ""
        if remote_url:
            ab_code, ab_out = self._run_git(
                [
                    "rev-list",
                    "--left-right",
                    "--count",
                    f"HEAD...{self.account.remote_name or 'origin'}/{branch}",
                ]
            )
            if ab_code == 0 and ab_out.strip():
                parts = ab_out.strip().split()
                if len(parts) == 2:
                    ahead_behind = f"↑{parts[0]} ↓{parts[1]}"

        remote_ok = True
        remote_msg = "no remote" if not remote_url else "remote configured"
        if check_remote and remote_url:
            ls_code, ls_out = self._run_git(
                ["ls-remote", "--heads", self.account.remote_name or "origin"], timeout=10.0
            )
            if ls_code == 0:
                remote_ok = True
                remote_msg = "remote reachable"
            else:
                remote_ok = False
                first_err = ls_out.splitlines()[-1].strip() if ls_out.strip() else "auth/network error"
                remote_msg = f"remote issue: {first_err[:70]}"

        acct_label = self.account.username or self.account.email or "unassociated"
        pieces = [f"{branch}", f"user:{acct_label}"]
        if ahead_behind:
            pieces.append(ahead_behind)
        if dirty_count:
            pieces.append(f"dirty:{dirty_count}")
        if locks:
            pieces.append(f"stale-locks:{','.join(locks)}")
        if check_remote:
            pieces.append(remote_msg)

        ok = (b_code == 0) and (not locks) and remote_ok
        return {
            "ok": ok,
            "status": "HEALTHY" if ok else "DEGRADED",
            "detail": " | ".join(pieces),
            "remote_url": remote_url,
            "branch": branch,
            "ahead_behind": ahead_behind,
            "dirty_count": dirty_count,
            "locks": locks,
        }

    def run_push_with_progress(
        self,
        on_ticker: Callable[[str], None],
        on_console: Callable[[str], None],
        on_done: Optional[Callable[[bool, str], None]] = None,
    ) -> None:
        """Runs stage/commit/pull-rebase/push on a background thread and updates the ticker."""
        worker = _GitPushWorker(self, on_ticker, on_console, on_done)
        worker.start()
        self._active_worker = worker  # type: ignore[attr-defined]


class _GitPushWorker(QThread):
    ticker_sig = pyqtSignal(str)
    console_sig = pyqtSignal(str)
    done_sig = pyqtSignal(bool, str)

    def __init__(
        self,
        monitor: GitHealthMonitor,
        on_ticker: Callable[[str], None],
        on_console: Callable[[str], None],
        on_done: Optional[Callable[[bool, str], None]],
    ) -> None:
        super().__init__()
        self.monitor = monitor
        self.ticker_sig.connect(on_ticker)
        self.console_sig.connect(on_console)
        if on_done is not None:
            self.done_sig.connect(on_done)

    def run(self) -> None:
        self.ticker_sig.emit("PUSH PROCESS: checking repo & locks...")
        self.console_sig.emit("[git push] starting health & lock check...")
        stale = self.monitor.cleanup_stale_locks()
        if stale:
            self.console_sig.emit(f"[git push] cleaned stale locks: {', '.join(stale)}")

        code, st_out = self.monitor._run_git(["status", "--porcelain"])
        if code != 0:
            msg = f"PUSH FAILED: {st_out}"
            self.ticker_sig.emit(msg)
            self.console_sig.emit(f"[git push error] {st_out}")
            self.done_sig.emit(False, msg)
            return

        if st_out.strip():
            self.ticker_sig.emit("PUSH PROCESS: staging & committing changes...")
            self.monitor._run_git(["add", "-A"])
            ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            c_code, c_out = self.monitor._run_git(
                ["commit", "-m", f"gitatbx_studio sync ({ts})"]
            )
            if c_code != 0:
                msg = f"COMMIT FAILED: {c_out.splitlines()[-1] if c_out else 'error'}"
                self.ticker_sig.emit(msg)
                self.console_sig.emit(f"[git commit error] {c_out}")
                self.done_sig.emit(False, msg)
                return

        remote = self.monitor.account.remote_name.strip() or "origin"
        branch = self.monitor.account.branch.strip()
        if not branch:
            b_code, b_out = self.monitor._run_git(["rev-parse", "--abbrev-ref", "HEAD"])
            branch = b_out.strip() if b_code == 0 else "main"

        self.ticker_sig.emit(f"PUSH PROCESS: rebasing onto {remote}/{branch}...")
        self.console_sig.emit(f"[git push] pull --rebase {remote} {branch}")
        p_code, p_out = self.monitor._run_git(
            ["pull", "--rebase", remote, branch], timeout=20.0
        )
        if p_code != 0:
            self.monitor._run_git(["rebase", "--abort"])
            self.monitor.cleanup_stale_locks()
            err_line = p_out.splitlines()[-1] if p_out else "rebase failed"
            msg = f"PUSH PROBLEM (rebase): {err_line[:75]}"
            self.ticker_sig.emit(msg)
            self.console_sig.emit(f"[git rebase error] {p_out}")
            self.done_sig.emit(False, msg)
            return

        self.ticker_sig.emit(f"PUSH PROCESS: pushing to {remote}/{branch}...")
        self.console_sig.emit(f"[git push] pushing {remote} {branch}")
        u_code, u_out = self.monitor._run_git(["push", remote, branch], timeout=25.0)
        if u_code != 0:
            err_line = u_out.splitlines()[-1] if u_out else "push rejected/failed"
            msg = f"PUSH PROBLEM: {err_line[:75]}"
            self.ticker_sig.emit(msg)
            self.console_sig.emit(f"[git push error] {u_out}")
            self.done_sig.emit(False, msg)
            return

        ok_msg = f"PUSH COMPLETE: synced to {remote}/{branch}"
        self.ticker_sig.emit(ok_msg)
        self.console_sig.emit(f"[git push] {ok_msg}")
        self.done_sig.emit(True, ok_msg)


def parse_github_or_gitlab_repo(
    remote_url: str, explicit_api_base: str = ""
) -> Optional[Tuple[str, str, str]]:
    """Returns (provider, api_base, 'owner/repo') if recognizable."""
    if not remote_url:
        return None
    cleaned = remote_url.strip()
    m = re.match(r"^git@([^:]+):(.+?)(?:\.git)?$", cleaned)
    if m:
        host, slug = m.group(1), m.group(2)
    else:
        parsed = url_parse.urlparse(cleaned)
        host = parsed.hostname or ""
        slug = parsed.path.lstrip("/")
        if slug.endswith(".git"):
            slug = slug[:-4]
    if not host or "/" not in slug:
        return None

    if "github" in host.lower():
        api = explicit_api_base.strip().rstrip("/") or (
            "https://api.github.com"
            if host.lower() == "github.com"
            else f"https://{host}/api/v3"
        )
        return ("github", api, slug)
    if "gitlab" in host.lower():
        api = explicit_api_base.strip().rstrip("/") or f"https://{host}/api/v4"
        return ("gitlab", api, slug)
    return None


class GitAccountIssuesDialog(QDialog):
    """Account login/association, connection health, and Git issues manager (issues tab first)."""

    def __init__(
        self,
        git_monitor: GitHealthMonitor,
        issues_store: GitIssuesStore,
        on_ticker_event: Optional[Callable[[str], None]] = None,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.git_monitor = git_monitor
        self.issues_store = issues_store
        self.on_ticker_event = on_ticker_event

        self.setWindowTitle("gitatbx_studio — Git Issues, Account & Connection")
        self.resize(720, 520)

        root_layout = QVBoxLayout(self)
        self.tabs = QTabWidget()
        root_layout.addWidget(self.tabs)

        self._build_issues_tab()
        self._build_account_tab()
        self._build_health_tab()

        close_row = QHBoxLayout()
        close_row.addStretch()
        close_btn = QPushButton("close")
        close_btn.clicked.connect(self.accept)
        close_row.addWidget(close_btn)
        root_layout.addLayout(close_row)

        self._refresh_issues_list()
        self._populate_account_fields()
        self._refresh_health_view(check_remote=False)

    def _emit_ticker(self, msg: str) -> None:
        if self.on_ticker_event is not None:
            self.on_ticker_event(msg)

    def _build_issues_tab(self) -> None:
        tab = QWidget()
        layout = QVBoxLayout(tab)

        create_box = QGroupBox("new git issue")
        form = QFormLayout(create_box)
        self.issue_title_edit = QLineEdit()
        self.issue_title_edit.setPlaceholderText("e.g. Raw channel L1 missing participant S03")
        self.issue_sev_combo = QComboBox()
        self.issue_sev_combo.addItems(["normal", "low", "high", "blocker"])
        self.issue_notes_edit = QLineEdit()
        self.issue_notes_edit.setPlaceholderText("optional context, process name, or log excerpt")
        add_btn = QPushButton("add issue")
        add_btn.clicked.connect(self._on_add_issue)

        form.addRow("title", self.issue_title_edit)
        form.addRow("severity", self.issue_sev_combo)
        form.addRow("notes", self.issue_notes_edit)
        form.addRow("", add_btn)
        layout.addWidget(create_box)

        self.issues_list = QListWidget()
        self.issues_list.currentItemChanged.connect(lambda _c, _p: self._sync_issue_detail())
        layout.addWidget(self.issues_list, stretch=1)

        self.issue_detail_view = QPlainTextEdit()
        self.issue_detail_view.setReadOnly(True)
        self.issue_detail_view.setMaximumHeight(95)
        layout.addWidget(self.issue_detail_view)

        btn_row = QHBoxLayout()
        toggle_btn = QPushButton("toggle open / closed")
        toggle_btn.clicked.connect(self._on_toggle_issue)
        push_remote_btn = QPushButton("create on github/gitlab remote")
        push_remote_btn.clicked.connect(self._on_create_remote_issue)
        btn_row.addWidget(toggle_btn)
        btn_row.addWidget(push_remote_btn)
        btn_row.addStretch()
        layout.addLayout(btn_row)

        self.tabs.addTab(tab, "git issues")

    def _refresh_issues_list(self) -> None:
        self.issues_list.clear()
        for it in self.issues_store.issues:
            marker = "[OPEN]" if it.state == "open" else "[CLOSED]"
            label = f"{marker} {it.issue_id} ({it.severity}): {it.title}"
            item = QListWidgetItem(label)
            item.setData(Qt.ItemDataRole.UserRole, it.issue_id)
            self.issues_list.addItem(item)
        if self.issues_store.issues:
            self.issues_list.setCurrentRow(0)
        else:
            self.issue_detail_view.setPlainText("No git issues recorded yet.")

    def _selected_issue(self) -> Optional[GitIssueItem]:
        cur = self.issues_list.currentItem()
        if cur is None:
            return None
        iid = cur.data(Qt.ItemDataRole.UserRole)
        return next((x for x in self.issues_store.issues if x.issue_id == iid), None)

    def _sync_issue_detail(self) -> None:
        it = self._selected_issue()
        if it is None:
            self.issue_detail_view.setPlainText("")
            return
        lines = [
            f"ID: {it.issue_id} | State: {it.state} | Severity: {it.severity}",
            f"Author: {it.author or '(none)'} | Created: {it.created_at}",
        ]
        if it.remote_url:
            lines.append(f"Remote Issue #{it.remote_number}: {it.remote_url}")
        if it.notes:
            lines.append(f"Notes: {it.notes}")
        self.issue_detail_view.setPlainText("\n".join(lines))

    def _on_add_issue(self) -> None:
        title = self.issue_title_edit.text().strip()
        if not title:
            QMessageBox.warning(self, "Missing Title", "Enter an issue title first.")
            return
        author = self.git_monitor.account.username or self.git_monitor.account.email or ""
        created = self.issues_store.add_issue(
            title=title,
            severity=self.issue_sev_combo.currentText(),
            notes=self.issue_notes_edit.text(),
            author=author,
        )
        self.issue_title_edit.clear()
        self.issue_notes_edit.clear()
        self._refresh_issues_list()
        self._emit_ticker(f"ISSUE ADDED: {created.issue_id} - {created.title}")

    def _on_toggle_issue(self) -> None:
        it = self._selected_issue()
        if it is None:
            return
        updated = self.issues_store.toggle_state(it.issue_id)
        if updated:
            self._refresh_issues_list()
            self._emit_ticker(f"ISSUE {updated.state.upper()}: {updated.issue_id}")

    def _on_create_remote_issue(self) -> None:
        it = self._selected_issue()
        if it is None:
            return
        token = self.git_monitor.resolve_token()
        remote_url = self.git_monitor.get_remote_url()
        parsed = parse_github_or_gitlab_repo(
            remote_url, self.git_monitor.account.provider_api_base
        )
        if not token or not parsed:
            QMessageBox.information(
                self,
                "Remote API Not Configured",
                "Set an access token/env var in the Account tab and ensure origin points to a GitHub or GitLab repository.",
            )
            return

        provider, api_base, slug = parsed
        try:
            if provider == "github":
                endpoint = f"{api_base}/repos/{slug}/issues"
                body = json.dumps(
                    {"title": f"[{it.issue_id}] {it.title}", "body": it.notes or it.title}
                ).encode("utf-8")
                headers = {
                    "Authorization": f"Bearer {token}",
                    "Accept": "application/vnd.github+json",
                    "Content-Type": "application/json",
                }
            else:
                encoded_slug = url_parse.quote(slug, safe="")
                endpoint = f"{api_base}/projects/{encoded_slug}/issues"
                body = json.dumps(
                    {"title": f"[{it.issue_id}] {it.title}", "description": it.notes or it.title}
                ).encode("utf-8")
                headers = {"PRIVATE-TOKEN": token, "Content-Type": "application/json"}

            req = url_request.Request(endpoint, data=body, headers=headers, method="POST")
            with url_request.urlopen(req, timeout=10.0) as resp:
                resp_data = json.loads(resp.read().decode("utf-8"))
                it.remote_number = resp_data.get("number") or resp_data.get("iid")
                it.remote_url = resp_data.get("html_url") or resp_data.get("web_url")
                self.issues_store.save()
                self._sync_issue_detail()
                self._emit_ticker(f"REMOTE ISSUE #{it.remote_number} CREATED")
                QMessageBox.information(
                    self, "Remote Issue Created", f"Created issue #{it.remote_number}."
                )
        except (url_error.URLError, Exception) as exc:
            self._emit_ticker(f"REMOTE ISSUE FAILED: {str(exc)[:60]}")
            QMessageBox.warning(
                self, "Remote Issue Failed", f"Could not create remote issue:\n{exc}"
            )

    def _build_account_tab(self) -> None:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        form = QFormLayout()

        self.acct_user_edit = QLineEdit()
        self.acct_email_edit = QLineEdit()
        self.acct_remote_edit = QLineEdit()
        self.acct_branch_edit = QLineEdit()
        self.acct_auth_combo = QComboBox()
        self.acct_auth_combo.addItems(["ssh/credential-helper", "token"])
        self.acct_token_env_edit = QLineEdit()
        self.acct_token_edit = QLineEdit()
        self.acct_token_edit.setEchoMode(QLineEdit.Password)
        self.acct_api_edit = QLineEdit()
        self.acct_api_edit.setPlaceholderText("optional, e.g. https://api.github.com")

        form.addRow("git user.name", self.acct_user_edit)
        form.addRow("git user.email", self.acct_email_edit)
        form.addRow("remote name", self.acct_remote_edit)
        form.addRow("target branch", self.acct_branch_edit)
        form.addRow("auth method", self.acct_auth_combo)
        form.addRow("token env var", self.acct_token_env_edit)
        form.addRow("access token", self.acct_token_edit)
        form.addRow("api base url", self.acct_api_edit)
        layout.addLayout(form)

        row = QHBoxLayout()
        save_btn = QPushButton("save & associate account")
        save_btn.clicked.connect(self._on_save_account)
        test_btn = QPushButton("test remote connection")
        test_btn.clicked.connect(lambda: self._refresh_health_view(check_remote=True))
        row.addWidget(save_btn)
        row.addWidget(test_btn)
        row.addStretch()
        layout.addLayout(row)
        layout.addStretch()

        self.tabs.addTab(tab, "account & auth")

    def _populate_account_fields(self) -> None:
        a = self.git_monitor.account
        self.acct_user_edit.setText(a.username)
        self.acct_email_edit.setText(a.email)
        self.acct_remote_edit.setText(a.remote_name or "origin")
        self.acct_branch_edit.setText(a.branch)
        idx = self.acct_auth_combo.findText(a.auth_method)
        if idx >= 0:
            self.acct_auth_combo.setCurrentIndex(idx)
        self.acct_token_env_edit.setText(a.token_env_var or "GITHUB_TOKEN")
        self.acct_token_edit.setText(a.token)
        self.acct_api_edit.setText(a.provider_api_base)

    def _on_save_account(self) -> None:
        a = self.git_monitor.account
        a.username = self.acct_user_edit.text().strip()
        a.email = self.acct_email_edit.text().strip()
        a.remote_name = self.acct_remote_edit.text().strip() or "origin"
        a.branch = self.acct_branch_edit.text().strip()
        a.auth_method = self.acct_auth_combo.currentText()
        a.token_env_var = self.acct_token_env_edit.text().strip() or "GITHUB_TOKEN"
        a.token = self.acct_token_edit.text().strip()
        a.provider_api_base = self.acct_api_edit.text().strip()
        self.git_monitor.save_account(apply_to_local_git=True)
        self._emit_ticker(f"ACCOUNT ASSOCIATED: {a.username or a.email or 'configured'}")
        self._refresh_health_view(check_remote=False)
        QMessageBox.information(self, "Account Saved", "Git account settings saved and applied.")

    def _build_health_tab(self) -> None:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        self.health_box = QPlainTextEdit()
        self.health_box.setReadOnly(True)
        layout.addWidget(self.health_box, stretch=1)

        row = QHBoxLayout()
        probe_btn = QPushButton("probe remote now")
        probe_btn.clicked.connect(lambda: self._refresh_health_view(check_remote=True))
        clean_btn = QPushButton("clean stale locks")
        clean_btn.clicked.connect(self._on_clean_locks)
        row.addWidget(probe_btn)
        row.addWidget(clean_btn)
        row.addStretch()
        layout.addLayout(row)

        self.tabs.addTab(tab, "connection health")

    def _refresh_health_view(self, check_remote: bool) -> None:
        h = self.git_monitor.check_health(check_remote=check_remote)
        lines = [
            f"Repo Root    : {self.git_monitor.repo_root or '(none)'}",
            f"Status       : {h['status']}",
            f"Branch       : {h['branch'] or '(n/a)'}",
            f"Remote URL   : {h['remote_url'] or '(none)'}",
            f"Ahead/Behind : {h['ahead_behind'] or '(n/a)'}",
            f"Dirty Files  : {h['dirty_count']}",
            f"Stale Locks  : {', '.join(h['locks']) if h['locks'] else 'none'}",
            f"Summary      : {h['detail']}",
        ]
        self.health_box.setPlainText("\n".join(lines))
        self._emit_ticker(f"GIT {h['status']}: {h['detail']}")

    def _on_clean_locks(self) -> None:
        removed = self.git_monitor.cleanup_stale_locks()
        msg = f"LOCKS CLEANED: {', '.join(removed)}" if removed else "NO STALE LOCKS"
        self._emit_ticker(msg)
        self._refresh_health_view(check_remote=False)