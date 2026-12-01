"""Main window for the Server Roles manager."""
from __future__ import annotations

from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QThread, Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QComboBox, QFileDialog, QFormLayout, QHBoxLayout, QHeaderView,
    QLabel, QLineEdit, QMainWindow, QMessageBox, QProgressBar, QPushButton, QPlainTextEdit,
    QTableWidget, QTableWidgetItem, QTabWidget, QVBoxLayout, QWidget,
)

from . import backend
from .backend import Backup, BackendError, Comparison, Feature

STATUS_BOTH = "In both"
STATUS_CURRENT = "Only on this server"
STATUS_BACKUP = "Only in backup"
STATUS_COLORS = {STATUS_BOTH: "#2e7d32", STATUS_CURRENT: "#b26a00", STATUS_BACKUP: "#8e24aa"}


class Worker(QThread):
    """Runs a blocking call off the UI thread."""

    succeeded = Signal(object)
    failed = Signal(str)

    def __init__(self, fn, parent=None):
        super().__init__(parent)
        self._fn = fn

    def run(self):
        try:
            self.succeeded.emit(self._fn())
        except BackendError as e:
            self.failed.emit(str(e))
        except Exception as e:  # keep unexpected errors visible instead of killing the thread silently
            self.failed.emit(f"Unexpected error: {e}")


class FeatureTable(QTableWidget):
    """Read-only table of features with optional leading columns and text filtering."""

    def __init__(self, headers: list[str]):
        super().__init__(0, len(headers))
        self.setHorizontalHeaderLabels(headers)
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.setAlternatingRowColors(True)
        self.verticalHeader().setVisible(False)
        self.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.horizontalHeader().setStretchLastSection(True)
        self._text, self._status = "", None
        # Qt keeps hidden flags per row position, so re-filter after the rows are re-sorted.
        self.horizontalHeader().sortIndicatorChanged.connect(lambda *_: self.apply_filter(self._text, self._status))

    def set_rows(self, rows: list[list[str]], colors: list[str | None] | None = None):
        self.setSortingEnabled(False)
        self.setRowCount(len(rows))
        for r, row in enumerate(rows):
            for c, text in enumerate(row):
                item = QTableWidgetItem(text)
                if colors and colors[r] and c == 0:
                    item.setForeground(QColor(colors[r]))
                self.setItem(r, c, item)
        self.resizeColumnToContents(0)
        if self.columnCount() > 2:
            self.resizeColumnToContents(1)
        self.setSortingEnabled(True)

    def apply_filter(self, text: str, status: str | None = None):
        self._text, self._status = text, status
        text = text.strip().lower()
        for r in range(self.rowCount()):
            cells = [self.item(r, c).text() for c in range(self.columnCount())]
            visible = not text or any(text in cell.lower() for cell in cells)
            if status and cells[0] != status:
                visible = False
            self.setRowHidden(r, not visible)


def _filter_box(placeholder="Filter…") -> QLineEdit:
    box = QLineEdit()
    box.setPlaceholderText(placeholder)
    box.setClearButtonEnabled(True)
    return box


class MainWindow(QMainWindow):
    def __init__(self, backup_path: Path | None = None):
        super().__init__()
        self.setWindowTitle("Server Roles Manager")
        self.resize(980, 680)

        self.current: list[Feature] = []
        self.backup: Backup | None = None
        self._worker: Worker | None = None

        root = QWidget()
        self.setCentralWidget(root)
        layout = QVBoxLayout(root)
        layout.addLayout(self._build_header(backup_path or backend.default_backup_path()))

        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_current_tab(), "Current Server")
        self.tabs.addTab(self._build_backup_tab(), "Backup File")
        self.tabs.addTab(self._build_compare_tab(), "Compare")
        self.tabs.addTab(self._build_install_tab(), "Install")
        layout.addWidget(self.tabs, 1)

        self.progress = QProgressBar()
        self.progress.setRange(0, 0)
        self.progress.setMaximumWidth(160)
        self.progress.hide()
        self.statusBar().addPermanentWidget(self.progress)

        self._load_backup_file(silent=True)
        self.refresh_current()

    # --- UI construction ----------------------------------------------------

    def _build_header(self, path: Path) -> QVBoxLayout:
        box = QVBoxLayout()

        info = QHBoxLayout()
        self.server_label = QLabel(f"<b>Server:</b> {backend.computer_name()}")
        info.addWidget(self.server_label)
        info.addStretch()
        self.admin_label = QLabel()
        info.addWidget(self.admin_label)
        self.elevate_btn = QPushButton("Restart as administrator")
        self.elevate_btn.clicked.connect(self._elevate)
        info.addWidget(self.elevate_btn)
        box.addLayout(info)
        self._update_admin_state()

        row = QHBoxLayout()
        row.addWidget(QLabel("Backup file:"))
        self.path_edit = QLineEdit(str(path))
        self.path_edit.editingFinished.connect(lambda: self._load_backup_file(silent=True))
        row.addWidget(self.path_edit, 1)
        browse = QPushButton("Browse…")
        browse.clicked.connect(self._browse)
        row.addWidget(browse)
        import_csv = QPushButton("Import CSV…")
        import_csv.setToolTip("Load a role list CSV (e.g. from Export-Csv with a Name column) to compare and restore")
        import_csv.clicked.connect(self._import_csv)
        row.addWidget(import_csv)
        self.backup_btn = QPushButton("Backup now")
        self.backup_btn.setToolTip("Save this server's installed roles and features to the backup file")
        self.backup_btn.clicked.connect(lambda: self.backup_now(self._backup_path()))
        row.addWidget(self.backup_btn)
        export = QPushButton("Export to…")
        export.setToolTip("Save a fresh backup of this server to a different location")
        export.clicked.connect(self._export)
        row.addWidget(export)
        box.addLayout(row)

        self.file_status = QLabel()
        self.file_status.setStyleSheet("color: gray;")
        box.addWidget(self.file_status)
        return box

    def _build_current_tab(self) -> QWidget:
        w = QWidget()
        v = QVBoxLayout(w)
        top = QHBoxLayout()
        self.current_filter = _filter_box()
        top.addWidget(self.current_filter, 1)
        self.current_count = QLabel()
        top.addWidget(self.current_count)
        refresh = QPushButton("Refresh")
        refresh.clicked.connect(self.refresh_current)
        top.addWidget(refresh)
        v.addLayout(top)
        self.current_table = FeatureTable(["Display Name", "Feature Name"])
        self.current_filter.textChanged.connect(self.current_table.apply_filter)
        v.addWidget(self.current_table)
        return w

    def _build_backup_tab(self) -> QWidget:
        w = QWidget()
        v = QVBoxLayout(w)
        form = QFormLayout()
        self.b_source, self.b_date, self.b_ps, self.b_os, self.b_count = (QLabel("-") for _ in range(5))
        form.addRow("Source server:", self.b_source)
        form.addRow("Backup date:", self.b_date)
        form.addRow("PowerShell version:", self.b_ps)
        form.addRow("OS version:", self.b_os)
        form.addRow("Roles/features:", self.b_count)
        v.addLayout(form)
        self.backup_filter = _filter_box()
        v.addWidget(self.backup_filter)
        self.backup_table = FeatureTable(["Display Name", "Feature Name"])
        self.backup_filter.textChanged.connect(self.backup_table.apply_filter)
        v.addWidget(self.backup_table)
        return w

    def _build_compare_tab(self) -> QWidget:
        w = QWidget()
        v = QVBoxLayout(w)
        self.compare_summary = QLabel("Load a backup file to compare.")
        v.addWidget(self.compare_summary)
        top = QHBoxLayout()
        self.compare_filter = _filter_box()
        top.addWidget(self.compare_filter, 1)
        self.compare_status = QComboBox()
        self.compare_status.addItems(["All", STATUS_BOTH, STATUS_CURRENT, STATUS_BACKUP])
        top.addWidget(self.compare_status)
        v.addLayout(top)
        self.compare_table = FeatureTable(["Status", "Display Name", "Feature Name"])
        v.addWidget(self.compare_table)
        self.compare_filter.textChanged.connect(self._apply_compare_filter)
        self.compare_status.currentIndexChanged.connect(self._apply_compare_filter)
        return w

    def _build_install_tab(self) -> QWidget:
        w = QWidget()
        v = QVBoxLayout(w)
        self.install_summary = QLabel("Load a backup file to see which features are missing.")
        v.addWidget(self.install_summary)
        self.install_table = FeatureTable(["Display Name", "Feature Name"])
        self.install_table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        v.addWidget(self.install_table, 1)
        row = QHBoxLayout()
        self.install_hint = QLabel("Select the features to install (none selected = all listed).")
        self.install_hint.setStyleSheet("color: gray;")
        row.addWidget(self.install_hint, 1)
        select_all = QPushButton("Select all")
        select_all.clicked.connect(self.install_table.selectAll)
        row.addWidget(select_all)
        self.install_btn = QPushButton("Install…")
        self.install_btn.clicked.connect(self._install)
        row.addWidget(self.install_btn)
        v.addLayout(row)
        self.install_log = QPlainTextEdit()
        self.install_log.setReadOnly(True)
        self.install_log.setMaximumHeight(140)
        v.addWidget(self.install_log)
        self.missing: list[Feature] = []
        return w

    # --- Helpers --------------------------------------------------------------

    def _update_admin_state(self):
        admin = backend.is_admin()
        self.admin_label.setText("Administrator" if admin else "Not running as administrator")
        self.admin_label.setStyleSheet("color: #2e7d32;" if admin else "color: #c62828; font-weight: bold;")
        self.elevate_btn.setVisible(not admin)

    def _backup_path(self) -> Path:
        return Path(self.path_edit.text().strip() or str(backend.default_backup_path()))

    def _set_busy(self, text: str | None):
        busy = text is not None
        self.centralWidget().setEnabled(not busy)
        self.progress.setVisible(busy)
        self.statusBar().showMessage(text or "Ready")

    def _run(self, fn, on_done, text: str):
        if self._worker is not None:
            return
        self._set_busy(text)
        worker = Worker(fn, self)

        def finish():
            self._worker = None
            self._set_busy(None)
            worker.deleteLater()

        def ok(result):
            finish()
            on_done(result)

        def err(message):
            finish()
            QMessageBox.critical(self, "Error", message)

        worker.succeeded.connect(ok)
        worker.failed.connect(err)
        self._worker = worker
        worker.start()

    # --- Actions ----------------------------------------------------------------

    def _elevate(self):
        if backend.relaunch_as_admin():
            QApplication.quit()
        else:
            QMessageBox.warning(self, "Elevation", "Could not restart with administrator rights.")

    def _browse(self):
        path, _ = QFileDialog.getSaveFileName(
            self, "Select backup file", self.path_edit.text(),
            "Backup files (*.json *.csv);;JSON files (*.json);;CSV files (*.csv);;All files (*)",
            options=QFileDialog.Option.DontConfirmOverwrite,
        )
        if path:
            self.path_edit.setText(path)
            self._load_backup_file(silent=True)

    def _import_csv(self):
        start = str(self._backup_path().parent)
        path, _ = QFileDialog.getOpenFileName(self, "Import role list", start, "CSV files (*.csv);;All files (*)")
        if not path:
            return
        self.path_edit.setText(path)
        self._load_backup_file()
        if self.backup is not None:
            self.tabs.setCurrentIndex(3)

    def refresh_current(self):
        def done(features):
            self.current = features
            self.current_table.set_rows([[f.display_name, f.name] for f in features])
            self.current_table.apply_filter(self.current_filter.text())
            self.current_count.setText(f"{len(features)} installed")
            self._update_comparison()

        def work():
            backend.check_environment()
            return backend.get_installed_features()

        self._run(work, done, "Reading installed roles and features…")

    def backup_now(self, path: Path):
        if path.exists() and QMessageBox.question(
            self, "Overwrite backup?", f"{path}\n\nalready exists. Overwrite it?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No,
        ) != QMessageBox.StandardButton.Yes:
            return

        def work():
            backup = backend.make_backup(backend.get_installed_features())
            backend.save_backup(backup, path)
            return backup

        def done(backup: Backup):
            self.current = backup.features
            self.current_table.set_rows([[f.display_name, f.name] for f in backup.features])
            self.current_count.setText(f"{len(backup.features)} installed")
            if path == self._backup_path():
                self._show_backup(backup)
            self.statusBar().showMessage(f"Backed up {len(backup.features)} roles/features to {path}", 8000)

        self._run(work, done, "Backing up roles and features…")

    def _export(self):
        path, _ = QFileDialog.getSaveFileName(
            self, "Export backup", str(self._backup_path().parent / "ServerRoles-export.json"),
            "JSON files (*.json);;CSV files (*.csv)",
        )
        if path:
            self.backup_now(Path(path))

    def _load_backup_file(self, silent=False):
        path = self._backup_path()
        try:
            backup = backend.load_backup(path)
        except BackendError as e:
            self.backup = None
            self._show_backup(None)
            self.file_status.setText(str(e) if path.exists() else f"{path} does not exist yet — use “Backup now”.")
            if not silent:
                QMessageBox.warning(self, "Backup file", str(e))
            return
        self._show_backup(backup)

    def _show_backup(self, backup: Backup | None):
        self.backup = backup
        if backup is None:
            for label in (self.b_source, self.b_date, self.b_ps, self.b_os, self.b_count):
                label.setText("-")
            self.backup_table.set_rows([])
        else:
            self.b_source.setText(backup.source)
            self.b_date.setText(backup.date or "-")
            self.b_ps.setText(backup.powershell_version or "-")
            self.b_os.setText(backup.os_version or "-")
            self.b_count.setText(str(len(backup.features)))
            self.backup_table.set_rows([[f.display_name, f.name] for f in backup.features])
            self.backup_table.apply_filter(self.backup_filter.text())
            stamp = ""
            if backup.path and backup.path.exists():
                stamp = f" (modified {datetime.fromtimestamp(backup.path.stat().st_mtime):%Y-%m-%d %H:%M:%S})"
            self.file_status.setText(f"Loaded {backup.path}{stamp}")
        self._update_comparison()

    def _update_comparison(self):
        if self.backup is None:
            self.compare_summary.setText("Load a backup file to compare.")
            self.compare_table.set_rows([])
            self.missing = []
            self._update_install_tab()
            return
        result: Comparison = backend.compare(self.current, self.backup.features)
        rows, colors = [], []
        for status, features in ((STATUS_CURRENT, result.only_current), (STATUS_BACKUP, result.only_backup),
                                 (STATUS_BOTH, result.in_both)):
            for f in features:
                rows.append([status, f.display_name, f.name])
                colors.append(STATUS_COLORS[status])
        self.compare_table.set_rows(rows, colors)
        self._apply_compare_filter()
        self.compare_summary.setText(
            f"Backup from <b>{self.backup.source}</b> vs. <b>{backend.computer_name()}</b>:  "
            f"{len(result.in_both)} in both, {len(result.only_current)} only on this server, "
            f"{len(result.only_backup)} only in backup."
        )
        self.missing = result.only_backup
        self._update_install_tab()

    def _apply_compare_filter(self):
        status = self.compare_status.currentText()
        self.compare_table.apply_filter(self.compare_filter.text(), None if status == "All" else status)

    def _update_install_tab(self):
        self.install_table.set_rows([[f.display_name, f.name] for f in self.missing])
        if self.backup is None:
            self.install_summary.setText("Load a backup file to see which features are missing.")
        elif not self.missing:
            self.install_summary.setText("All roles and features from the backup are already installed.")
        else:
            self.install_summary.setText(f"{len(self.missing)} feature(s) from the backup are not installed on this server:")
        self.install_btn.setEnabled(bool(self.missing))

    def _install(self):
        by_name = {f.name: f for f in self.missing}
        selected = {self.install_table.item(i.row(), 1).text() for i in self.install_table.selectedIndexes()}
        to_install = [by_name[n] for n in sorted(selected)] if selected else list(self.missing)
        if not backend.is_admin():
            QMessageBox.warning(self, "Administrator required",
                                "Installing roles and features requires administrator rights.")
            return
        answer = QMessageBox.warning(
            self, "Confirm installation",
            f"This will install {len(to_install)} role(s)/feature(s) on {backend.computer_name()}.\n"
            "It may take a long time and may require a restart.\n\nProceed?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            self.install_log.appendPlainText("Installation cancelled.")
            return
        self.install_log.appendPlainText(f"Installing {len(to_install)} feature(s)… do not close this window.")

        def done(result: backend.InstallResult):
            self.install_log.appendPlainText(
                f"Finished. Success: {result.success}; installed: {result.installed_count}; "
                f"exit code: {result.exit_code}; restart needed: {result.restart_needed}"
            )
            for f in result.skipped:
                self.install_log.appendPlainText(f"SKIPPED (not available on this server): {f.name}")
            for f in result.failed:
                self.install_log.appendPlainText(f"FAILED: {f.display_name} ({f.name})")
            for name, message in result.errors:
                self.install_log.appendPlainText(f"FAILED: {name}: {message}")
            if result.restart_needed.lower() == "yes":
                QMessageBox.warning(self, "Restart required",
                                    "A restart is required to complete the installation.\nPlease restart the server manually.")
            self.refresh_current()

        self._run(lambda: backend.install_features(to_install), done, "Installing roles and features…")
