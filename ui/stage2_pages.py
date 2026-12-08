"""Stage 2 Advanced File Management pages & cancellable workers for Homing 0.5.0."""

from __future__ import annotations

from pathlib import Path
import threading

from PySide6.QtCore import QSize, Qt, QThread, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSpinBox,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from core.duplicate_finder import (
    DuplicateGroup,
    DuplicateScanReport,
    find_duplicates,
    revalidate_duplicate_group,
)
from core.folder_analyzer import FolderAnalysisReport, analyze_empty_folders
from core.large_file_finder import (
    SIZE_PRESETS_BYTES,
    LargeFileReport,
    filter_large_files,
    find_large_files,
)
from core.rules_engine import (
    load_rules,
    preview_rules,
    remove_rule,
    save_rule,
    toggle_rule,
)
from core.scanner import format_size
from ui.components import EmptyStateWidget, SectionHeader


class _CancellableScanWorker(QThread):
    """Run read-only Stage 2 inspection scans in the background with cancellation."""

    progress = Signal(int, int, str)
    succeeded = Signal(object)
    failed = Signal(str)

    def __init__(self, fn, *args, **kwargs):
        super().__init__()
        self._fn = fn
        self._args = args
        self._kwargs = kwargs
        self._cancel_event = threading.Event()

    def request_cancel(self) -> None:
        self._cancel_event.set()

    def is_cancelled(self) -> bool:
        return self._cancel_event.is_set()

    def run(self) -> None:
        try:
            result = self._fn(
                *self._args,
                progress_callback=self._emit_progress,
                cancel_check=self._cancel_event.is_set,
                **self._kwargs,
            )
            self.succeeded.emit(result)
        except Exception as error:
            self.failed.emit(str(error))

    def _emit_progress(self, current: int, total: int, label: str) -> None:
        self.progress.emit(current, total, label)


class Stage2PagesMixin:
    """UI pages and interaction handlers for Duplicates, Large Files, Empty Folders & Rules."""

    def _init_stage2_state(self) -> None:
        self.duplicate_report: DuplicateScanReport | None = None
        self.large_file_report: LargeFileReport | None = None
        self.folder_analysis_report: FolderAnalysisReport | None = None
        self._stage2_worker: _CancellableScanWorker | None = None
        self._duplicate_hash_cache: dict[str, tuple[int, int, str]] = {}
        self._marked_duplicate_paths: set[str] = set()
        self._displayed_dup_groups: list[DuplicateGroup] = []
        self._rule_rows: list = []

    def _resolve_folder_choice(self, combo: QComboBox, folder_override: str | None = None) -> Path:
        if folder_override:
            return Path(folder_override)
        name = combo.currentText()
        home = Path.home()
        return home / "Downloads" if name == "Downloads" else home / "Desktop"

    def _stage2_scan_running(self) -> bool:
        return self._stage2_worker is not None and self._stage2_worker.isRunning()

    def cancel_stage2_scan(self) -> None:
        if self._stage2_scan_running():
            self._stage2_worker.request_cancel()
            for lbl_name in ("dup_status_label", "large_status_label", "empty_status_label"):
                lbl = getattr(self, lbl_name, None)
                if lbl is not None:
                    lbl.setText("Cancelling scan cleanly...")

    def _set_stage2_busy(self, busy: bool, kind: str = "") -> None:
        for btn_name in ("dup_scan_btn", "large_scan_btn", "empty_scan_btn"):
            btn = getattr(self, btn_name, None)
            if btn is not None:
                btn.setEnabled(not busy)

        cancel_map = {
            "duplicates": ("dup_cancel_btn", "dup_progress"),
            "large": ("large_cancel_btn", "large_progress"),
            "empty": ("empty_cancel_btn", "empty_progress"),
        }
        for key, (c_name, p_name) in cancel_map.items():
            c_btn = getattr(self, c_name, None)
            p_bar = getattr(self, p_name, None)
            active = busy and key == kind
            if c_btn is not None:
                c_btn.setVisible(active)
                c_btn.setEnabled(active)
            if p_bar is not None:
                p_bar.setVisible(active)
                if active:
                    p_bar.setRange(0, 0)

    def _clear_stage2_worker(self) -> None:
        self._stage2_worker = None

    # ==================================================
    # DUPLICATE FINDER PAGE
    # ==================================================

    def build_duplicates_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(32, 24, 32, 22)
        layout.setSpacing(14)

        header = SectionHeader(
            "Duplicate Finder",
            "Find exact byte-for-byte duplicate files using size pre-filtering and SHA-256 verification.",
        )

        self.dup_folder_combo = QComboBox()
        self.dup_folder_combo.addItems(["Downloads", "Desktop"])
        self.dup_folder_combo.setCurrentText(self.theme_manager.get_default_folder())

        self.dup_subfolders_cb = QCheckBox("Include subfolders")
        self.dup_subfolders_cb.setChecked(True)

        self.dup_scan_btn = QPushButton("Scan Duplicates")
        self.dup_scan_btn.setObjectName("primary")
        self.dup_scan_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.dup_scan_btn.clicked.connect(lambda: self.scan_duplicates())

        self.dup_cancel_btn = QPushButton("Cancel")
        self.dup_cancel_btn.setObjectName("secondary")
        self.dup_cancel_btn.setVisible(False)
        self.dup_cancel_btn.clicked.connect(self.cancel_stage2_scan)

        header.actions_layout.addWidget(self.dup_folder_combo)
        header.actions_layout.addWidget(self.dup_subfolders_cb)
        header.actions_layout.addWidget(self.dup_scan_btn)
        header.actions_layout.addWidget(self.dup_cancel_btn)
        layout.addWidget(header)

        # Metrics row
        metrics_row = QHBoxLayout()
        metrics_row.setSpacing(12)
        self.dup_groups_card = self.make_card(
            "Duplicate Groups", "—", "Unique files with copies", "duplicates", "accent"
        )
        self.dup_copies_card = self.make_card(
            "Extra Copies", "—", "Excluding 1 keeper per group", "files", "warning"
        )
        self.dup_savings_card = self.make_card(
            "Potential Savings", "—", "Read-only estimate (marked: 0 B)", "storage", "success"
        )
        for card in (self.dup_groups_card, self.dup_copies_card, self.dup_savings_card):
            metrics_row.addWidget(card)
        layout.addLayout(metrics_row)

        # Progress & read-only notice
        self.dup_progress = QProgressBar()
        self.dup_progress.setFixedHeight(6)
        self.dup_progress.setTextVisible(False)
        self.dup_progress.setVisible(False)
        layout.addWidget(self.dup_progress)

        filter_row = QHBoxLayout()
        filter_row.setSpacing(10)
        self.dup_search_input = QLineEdit()
        self.dup_search_input.setPlaceholderText("Filter duplicate groups by file name or folder...")
        self.dup_search_input.setClearButtonEnabled(True)
        self.dup_search_input.textChanged.connect(self._populate_duplicate_groups_table)

        self.dup_sort_combo = QComboBox()
        self.dup_sort_combo.addItems([
            "Potential Savings (Highest)",
            "File Size (Largest)",
            "Copy Count (Most)",
            "Name (A–Z)",
        ])
        self.dup_sort_combo.currentTextChanged.connect(self._populate_duplicate_groups_table)

        self.dup_reverify_btn = QPushButton("Re-verify Selected Group")
        self.dup_reverify_btn.setObjectName("secondary")
        self.dup_reverify_btn.setEnabled(False)
        self.dup_reverify_btn.clicked.connect(self._revalidate_selected_duplicate_group)

        filter_row.addWidget(self.dup_search_input, 2)
        filter_row.addWidget(self.dup_sort_combo, 1)
        filter_row.addWidget(self.dup_reverify_btn)
        layout.addLayout(filter_row)

        self.dup_empty_state = EmptyStateWidget(
            "No duplicate scan run yet",
            "Choose Downloads or Desktop and click Scan Duplicates. Nothing is ever modified or deleted automatically.",
            icon_name="duplicates",
            action_text="Scan Duplicates Now",
        )
        self._empty_states.append(self.dup_empty_state)
        self.dup_empty_state.action_button.clicked.connect(lambda: self.scan_duplicates())
        layout.addWidget(self.dup_empty_state)

        self.dup_splitter = QSplitter(Qt.Orientation.Vertical)
        self.dup_splitter.setVisible(False)

        self.dup_groups_table = QTableWidget(0, 5)
        self.dup_groups_table.setHorizontalHeaderLabels([
            "File Name",
            "Copies",
            "File Size",
            "Potential Savings",
            "SHA-256 Digest",
        ])
        self.configure_table(self.dup_groups_table)
        g_hdr = self.dup_groups_table.horizontalHeader()
        g_hdr.setStretchLastSection(False)
        g_hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        g_hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        g_hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        g_hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        g_hdr.setSectionResizeMode(4, QHeaderView.ResizeMode.Interactive)
        self.dup_groups_table.setColumnWidth(4, 180)
        self.dup_groups_table.itemSelectionChanged.connect(self._on_duplicate_group_selected)

        self.dup_copies_table = QTableWidget(0, 5)
        self.dup_copies_table.setHorizontalHeaderLabels([
            "Mark Copy",
            "File Name",
            "Folder",
            "Modified",
            "Review Status",
        ])
        self.configure_table(self.dup_copies_table)
        self._attach_status_delegate(self.dup_copies_table, 4)
        c_hdr = self.dup_copies_table.horizontalHeader()
        c_hdr.setStretchLastSection(False)
        c_hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        c_hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Interactive)
        c_hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        c_hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        c_hdr.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        self.dup_copies_table.setColumnWidth(1, 210)
        self.dup_copies_table.itemChanged.connect(self._on_duplicate_copy_changed)

        self.dup_splitter.addWidget(self.dup_groups_table)
        self.dup_splitter.addWidget(self.dup_copies_table)
        self.dup_splitter.setStretchFactor(0, 3)
        self.dup_splitter.setStretchFactor(1, 2)
        layout.addWidget(self.dup_splitter, 1)

        self.dup_status_label = QLabel(
            "Read-only safety: marking copies only previews review savings. Files stay untouched on disk."
        )
        self.dup_status_label.setObjectName("muted_small")
        self.dup_status_label.setWordWrap(True)
        layout.addWidget(self.dup_status_label)

        return page

    def scan_duplicates(self, folder_override: str | None = None) -> None:
        if self._stage2_scan_running():
            return
        folder = self._resolve_folder_choice(self.dup_folder_combo, folder_override)
        include_sub = self.dup_subfolders_cb.isChecked()
        self._set_stage2_busy(True, "duplicates")
        self.dup_status_label.setText(f"Scanning {folder} for exact SHA-256 duplicates...")

        worker = _CancellableScanWorker(
            find_duplicates,
            str(folder),
            include_subfolders=include_sub,
            hash_cache=self._duplicate_hash_cache,
        )
        worker.progress.connect(self._on_dup_progress)
        worker.succeeded.connect(self._on_duplicates_finished)
        worker.failed.connect(self._on_dup_failed)
        worker.finished.connect(self._clear_stage2_worker)
        worker.finished.connect(worker.deleteLater)
        self._stage2_worker = worker
        worker.start()

    def _on_dup_progress(self, current: int, total: int, label: str) -> None:
        if total > 0:
            self.dup_progress.setRange(0, total)
            self.dup_progress.setValue(current)
        self.dup_status_label.setText(f"Checking ({current}/{total}): {label}")

    def _on_dup_failed(self, msg: str) -> None:
        self._set_stage2_busy(False, "duplicates")
        self.dup_status_label.setText(f"Duplicate scan failed: {msg}")

    def _on_duplicates_finished(self, report: DuplicateScanReport) -> None:
        self._set_stage2_busy(False, "duplicates")
        self.duplicate_report = report
        self._duplicate_hash_cache.update(report.hash_cache)
        self._marked_duplicate_paths.clear()

        self.dup_groups_card.value_label.setText(str(len(report.duplicate_groups)))
        self.dup_copies_card.value_label.setText(str(report.extra_copies_count))
        self.dup_savings_card.value_label.setText(format_size(report.potential_savings))
        self._update_dup_marked_summary()

        self._populate_duplicate_groups_table()
        if hasattr(self, "refresh_storage_insights"):
            self.refresh_storage_insights()

        if report.cancelled:
            self.dup_status_label.setText("Duplicate scan cancelled by user. Partial results not applied.")
        elif report.duplicate_groups:
            self.dup_status_label.setText(
                f"Examined {report.total_files_examined} file(s): found {len(report.duplicate_groups)} "
                f"duplicate group(s) ({report.extra_copies_count} extra copies, "
                f"{format_size(report.potential_savings)} potential savings). Read-only — nothing moved or deleted."
            )
        else:
            self.dup_status_label.setText(
                f"Examined {report.total_files_examined} file(s): no duplicate files found."
            )

    def _populate_duplicate_groups_table(self, *args) -> None:
        report = self.duplicate_report
        if report is None or not report.duplicate_groups:
            self.dup_splitter.setVisible(False)
            self.dup_empty_state.setVisible(True)
            self.dup_reverify_btn.setEnabled(False)
            if report is not None and not report.duplicate_groups:
                self.dup_empty_state.title_label.setText("No duplicate files detected")
                self.dup_empty_state.message_label.setText(
                    f"Scanned {report.total_files_examined} files in {report.folder} with zero duplicates."
                )
            return

        query = self.dup_search_input.text().strip().lower()
        sort_mode = self.dup_sort_combo.currentText()

        groups = [
            g for g in report.duplicate_groups
            if not query
            or any(query in f.name.lower() or query in f.folder.lower() for f in g.files)
        ]

        if sort_mode.startswith("File Size"):
            groups.sort(key=lambda g: (g.size, g.potential_savings), reverse=True)
        elif sort_mode.startswith("Copy Count"):
            groups.sort(key=lambda g: (g.file_count, g.potential_savings), reverse=True)
        elif sort_mode.startswith("Name"):
            groups.sort(key=lambda g: (g.files[0].name.lower() if g.files else ""))
        else:
            groups.sort(key=lambda g: (g.potential_savings, g.size), reverse=True)

        self._displayed_dup_groups = groups
        self.dup_groups_table.setRowCount(len(groups))
        for row, grp in enumerate(groups):
            rep = grp.files[0].name if grp.files else "—"
            name_item = QTableWidgetItem(rep)
            name_item.setToolTip("\n".join(f.path for f in grp.files))
            self.dup_groups_table.setItem(row, 0, name_item)
            self.dup_groups_table.setItem(row, 1, QTableWidgetItem(str(grp.file_count)))
            self.dup_groups_table.setItem(row, 2, QTableWidgetItem(format_size(grp.size)))
            self.dup_groups_table.setItem(row, 3, QTableWidgetItem(format_size(grp.potential_savings)))
            self.dup_groups_table.setItem(row, 4, QTableWidgetItem(grp.sha256[:16] + "..."))

        has_groups = len(groups) > 0
        self.dup_splitter.setVisible(has_groups)
        self.dup_empty_state.setVisible(not has_groups)
        self.dup_reverify_btn.setEnabled(has_groups)
        if has_groups:
            self.dup_groups_table.selectRow(0)
        else:
            self.dup_copies_table.setRowCount(0)

    def _on_duplicate_group_selected(self) -> None:
        row = self.dup_groups_table.currentRow()
        if row < 0 or row >= len(self._displayed_dup_groups):
            self.dup_copies_table.setRowCount(0)
            self.dup_reverify_btn.setEnabled(False)
            return

        self.dup_reverify_btn.setEnabled(True)
        group = self._displayed_dup_groups[row]
        self.dup_copies_table.blockSignals(True)
        self.dup_copies_table.setRowCount(len(group.files))
        for idx, df in enumerate(group.files):
            chk = QTableWidgetItem()
            chk.setData(Qt.ItemDataRole.UserRole, (df.path, group.size, idx))
            if idx == 0:
                chk.setFlags(Qt.ItemFlag.NoItemFlags)
                status_text = "Keeper"
                status_role = "COMPLETED"
            else:
                chk.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsUserCheckable)
                is_marked = df.path in self._marked_duplicate_paths
                chk.setCheckState(
                    Qt.CheckState.Checked if is_marked else Qt.CheckState.Unchecked
                )
                status_text = "Marked for review" if is_marked else "Extra copy"
                status_role = "PENDING" if is_marked else "READY FOR REVIEW"

            self.dup_copies_table.setItem(idx, 0, chk)
            f_item = QTableWidgetItem(df.name)
            f_item.setToolTip(df.path)
            self.dup_copies_table.setItem(idx, 1, f_item)
            self.dup_copies_table.setItem(idx, 2, QTableWidgetItem(df.folder))
            self.dup_copies_table.setItem(idx, 3, QTableWidgetItem(df.modified))
            s_item = QTableWidgetItem(status_text)
            s_item.setData(Qt.ItemDataRole.UserRole, status_role)
            self.dup_copies_table.setItem(idx, 4, s_item)
        self.dup_copies_table.blockSignals(False)

    def _on_duplicate_copy_changed(self, item: QTableWidgetItem) -> None:
        if item.column() != 0:
            return
        payload = item.data(Qt.ItemDataRole.UserRole)
        if not payload:
            return
        file_path, _, _ = payload
        checked = item.checkState() == Qt.CheckState.Checked
        if checked:
            self._marked_duplicate_paths.add(file_path)
        else:
            self._marked_duplicate_paths.discard(file_path)

        status_item = self.dup_copies_table.item(item.row(), 4)
        if status_item is not None:
            status_item.setText("Marked for review" if checked else "Extra copy")
            status_item.setData(
                Qt.ItemDataRole.UserRole, "PENDING" if checked else "READY FOR REVIEW"
            )
        self._update_dup_marked_summary()

    def _update_dup_marked_summary(self) -> None:
        report = self.duplicate_report
        if report is None:
            return
        size_by_path = {
            df.path: grp.size
            for grp in report.duplicate_groups
            for df in grp.files
        }
        marked_bytes = sum(size_by_path.get(p, 0) for p in self._marked_duplicate_paths)
        self.dup_savings_card.description_label.setText(
            f"Read-only estimate (marked: {format_size(marked_bytes)})"
        )

    def _revalidate_selected_duplicate_group(self) -> None:
        row = self.dup_groups_table.currentRow()
        if row < 0 or row >= len(self._displayed_dup_groups):
            return
        group = self._displayed_dup_groups[row]
        verified = revalidate_duplicate_group(group)
        self.dup_status_label.setText(
            f"Re-verified SHA-256 for '{group.files[0].name}': "
            f"{len(verified)}/{len(group.files)} files still match digest {group.sha256[:12]}..."
        )

    # ==================================================
    # LARGE FILES PAGE
    # ==================================================

    def build_large_files_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(32, 24, 32, 22)
        layout.setSpacing(14)

        header = SectionHeader(
            "Large File Finder",
            "Identify oversized files consuming disk space without touching or deleting anything.",
        )

        self.large_folder_combo = QComboBox()
        self.large_folder_combo.addItems(["Downloads", "Desktop"])
        self.large_folder_combo.setCurrentText(self.theme_manager.get_default_folder())

        self.large_threshold_combo = QComboBox()
        self.large_threshold_combo.addItems([
            *SIZE_PRESETS_BYTES.keys(),
            "Custom (MB)",
        ])
        self.large_threshold_combo.currentTextChanged.connect(self._on_large_threshold_changed)

        self.large_custom_mb = QSpinBox()
        self.large_custom_mb.setRange(1, 500000)
        self.large_custom_mb.setValue(50)
        self.large_custom_mb.setSuffix(" MB")
        self.large_custom_mb.setVisible(False)

        self.large_subfolders_cb = QCheckBox("Subfolders")
        self.large_subfolders_cb.setChecked(True)

        self.large_scan_btn = QPushButton("Find Large Files")
        self.large_scan_btn.setObjectName("primary")
        self.large_scan_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.large_scan_btn.clicked.connect(lambda: self.scan_large_files())

        self.large_cancel_btn = QPushButton("Cancel")
        self.large_cancel_btn.setObjectName("secondary")
        self.large_cancel_btn.setVisible(False)
        self.large_cancel_btn.clicked.connect(self.cancel_stage2_scan)

        for w in (
            self.large_folder_combo,
            self.large_threshold_combo,
            self.large_custom_mb,
            self.large_subfolders_cb,
            self.large_scan_btn,
            self.large_cancel_btn,
        ):
            header.actions_layout.addWidget(w)
        layout.addWidget(header)

        metrics_row = QHBoxLayout()
        metrics_row.setSpacing(12)
        self.large_count_card = self.make_card(
            "Large Files Found", "—", "Matching active threshold", "files", "accent"
        )
        self.large_size_card = self.make_card(
            "Combined Large Size", "—", "Total footprint of matches", "storage", "warning"
        )
        self.large_scanned_card = self.make_card(
            "Files Examined", "—", "Total regular files checked", "dashboard", "success"
        )
        for card in (self.large_count_card, self.large_size_card, self.large_scanned_card):
            metrics_row.addWidget(card)
        layout.addLayout(metrics_row)

        self.large_progress = QProgressBar()
        self.large_progress.setFixedHeight(6)
        self.large_progress.setTextVisible(False)
        self.large_progress.setVisible(False)
        layout.addWidget(self.large_progress)

        filter_row = QHBoxLayout()
        filter_row.setSpacing(10)
        self.large_search_input = QLineEdit()
        self.large_search_input.setPlaceholderText("Search large files by name or folder...")
        self.large_search_input.setClearButtonEnabled(True)
        self.large_search_input.textChanged.connect(self._refresh_large_files_table)

        self.large_category_combo = QComboBox()
        self.large_category_combo.addItem("All categories")
        self.large_category_combo.currentTextChanged.connect(self._refresh_large_files_table)

        self.large_sort_combo = QComboBox()
        self.large_sort_combo.addItems([
            "Size (Largest)",
            "Size (Smallest)",
            "Name (A–Z)",
            "Name (Z–A)",
            "Modified (Newest)",
            "Modified (Oldest)",
        ])
        self.large_sort_combo.currentTextChanged.connect(self._refresh_large_files_table)

        filter_row.addWidget(self.large_search_input, 2)
        filter_row.addWidget(self.large_category_combo, 1)
        filter_row.addWidget(self.large_sort_combo, 1)
        layout.addLayout(filter_row)

        self.large_empty_state = EmptyStateWidget(
            "No large-file scan run yet",
            "Pick a threshold (such as > 100 MB or Custom MB) and click Find Large Files.",
            icon_name="storage",
            action_text="Scan Large Files",
        )
        self._empty_states.append(self.large_empty_state)
        self.large_empty_state.action_button.clicked.connect(lambda: self.scan_large_files())
        layout.addWidget(self.large_empty_state)

        self.large_table = QTableWidget(0, 5)
        self.large_table.setHorizontalHeaderLabels([
            "File Name",
            "Category",
            "Size",
            "Modified",
            "Folder Location",
        ])
        self.configure_table(self.large_table)
        l_hdr = self.large_table.horizontalHeader()
        l_hdr.setStretchLastSection(False)
        l_hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        l_hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        l_hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        l_hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        l_hdr.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        self.large_table.setColumnWidth(0, 240)
        self.large_table.setVisible(False)
        layout.addWidget(self.large_table, 1)

        self.large_status_label = QLabel(
            "Read-only space audit: all files remain untouched in their current locations."
        )
        self.large_status_label.setObjectName("muted_small")
        layout.addWidget(self.large_status_label)

        return page

    def _on_large_threshold_changed(self, text: str) -> None:
        self.large_custom_mb.setVisible(text == "Custom (MB)")

    def _current_large_threshold_bytes(self) -> int:
        preset = self.large_threshold_combo.currentText()
        if preset in SIZE_PRESETS_BYTES:
            return SIZE_PRESETS_BYTES[preset]
        return int(self.large_custom_mb.value()) * 1024 * 1024

    def scan_large_files(
        self,
        folder_override: str | None = None,
        min_size_override: int | None = None,
    ) -> None:
        if self._stage2_scan_running():
            return
        folder = self._resolve_folder_choice(self.large_folder_combo, folder_override)
        threshold = (
            min_size_override
            if min_size_override is not None
            else self._current_large_threshold_bytes()
        )
        include_sub = self.large_subfolders_cb.isChecked()
        self._set_stage2_busy(True, "large")
        self.large_status_label.setText(
            f"Scanning {folder} for files >= {format_size(threshold)}..."
        )

        worker = _CancellableScanWorker(
            find_large_files,
            str(folder),
            min_size_bytes=threshold,
            include_subfolders=include_sub,
        )
        worker.progress.connect(self._on_large_progress)
        worker.succeeded.connect(self._on_large_files_finished)
        worker.failed.connect(self._on_large_failed)
        worker.finished.connect(self._clear_stage2_worker)
        worker.finished.connect(worker.deleteLater)
        self._stage2_worker = worker
        worker.start()

    def _on_large_progress(self, current: int, total: int, label: str) -> None:
        self.large_status_label.setText(f"Scanned {current} files... ({label})")

    def _on_large_failed(self, msg: str) -> None:
        self._set_stage2_busy(False, "large")
        self.large_status_label.setText(f"Large file scan failed: {msg}")

    def _on_large_files_finished(self, report: LargeFileReport) -> None:
        self._set_stage2_busy(False, "large")
        self.large_file_report = report

        self.large_count_card.value_label.setText(str(len(report.files)))
        self.large_size_card.value_label.setText(format_size(report.total_large_size))
        self.large_scanned_card.value_label.setText(str(report.total_files_scanned))

        cats = sorted({f.category for f in report.files})
        self.large_category_combo.blockSignals(True)
        self.large_category_combo.clear()
        self.large_category_combo.addItem("All categories")
        self.large_category_combo.addItems(cats)
        self.large_category_combo.blockSignals(False)

        self._refresh_large_files_table()
        if hasattr(self, "refresh_storage_insights"):
            self.refresh_storage_insights()

        if report.cancelled:
            self.large_status_label.setText("Large file scan cancelled cleanly.")
        else:
            self.large_status_label.setText(
                f"Found {len(report.files)} file(s) >= {format_size(report.min_size_bytes)} "
                f"totalling {format_size(report.total_large_size)}."
            )

    def _refresh_large_files_table(self, *args) -> None:
        report = self.large_file_report
        if report is None or not report.files:
            self.large_table.setVisible(False)
            self.large_empty_state.setVisible(True)
            if report is not None and not report.files:
                self.large_empty_state.title_label.setText("No oversized files matched")
                self.large_empty_state.message_label.setText(
                    f"No files >= {format_size(report.min_size_bytes)} were found in {report.folder}."
                )
            return

        sort_map = {
            "Size (Largest)": "size_desc",
            "Size (Smallest)": "size_asc",
            "Name (A–Z)": "name_asc",
            "Name (Z–A)": "name_desc",
            "Modified (Newest)": "date_desc",
            "Modified (Oldest)": "date_asc",
        }
        filtered = filter_large_files(
            report.files,
            category=self.large_category_combo.currentText(),
            query=self.large_search_input.text(),
            sort_by=sort_map.get(self.large_sort_combo.currentText(), "size_desc"),
        )

        self.large_table.setRowCount(len(filtered))
        for row, entry in enumerate(filtered):
            name_item = QTableWidgetItem(entry.name)
            name_item.setToolTip(entry.path)
            self.large_table.setItem(row, 0, name_item)
            self.large_table.setItem(row, 1, QTableWidgetItem(entry.category))
            self.large_table.setItem(row, 2, QTableWidgetItem(format_size(entry.size)))
            self.large_table.setItem(row, 3, QTableWidgetItem(entry.modified))
            self.large_table.setItem(row, 4, QTableWidgetItem(entry.folder))

        has_rows = len(filtered) > 0
        self.large_table.setVisible(has_rows)
        self.large_empty_state.setVisible(not has_rows)

    # ==================================================
    # EMPTY FOLDERS PAGE
    # ==================================================

    def build_empty_folders_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(32, 24, 32, 22)
        layout.setSpacing(14)

        header = SectionHeader(
            "Empty Folder Analyzer",
            "Detect empty folders and nested empty directory trees safely (review only).",
        )

        self.empty_folder_combo = QComboBox()
        self.empty_folder_combo.addItems(["Downloads", "Desktop"])
        self.empty_folder_combo.setCurrentText(self.theme_manager.get_default_folder())

        self.empty_scan_btn = QPushButton("Analyze Folders")
        self.empty_scan_btn.setObjectName("primary")
        self.empty_scan_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.empty_scan_btn.clicked.connect(lambda: self.scan_empty_folders())

        self.empty_cancel_btn = QPushButton("Cancel")
        self.empty_cancel_btn.setObjectName("secondary")
        self.empty_cancel_btn.setVisible(False)
        self.empty_cancel_btn.clicked.connect(self.cancel_stage2_scan)

        header.actions_layout.addWidget(self.empty_folder_combo)
        header.actions_layout.addWidget(self.empty_scan_btn)
        header.actions_layout.addWidget(self.empty_cancel_btn)
        layout.addWidget(header)

        safety_banner = QFrame()
        safety_banner.setObjectName("banner_warning")
        sb_layout = QHBoxLayout(safety_banner)
        sb_layout.setContentsMargins(14, 10, 14, 10)
        sb_text = QLabel(
            "Safety First: Empty folder inspection is strictly read-only. "
            "No automatic deletion occurs, and protected, system, hidden-junction, or inaccessible folders are skipped."
        )
        sb_text.setWordWrap(True)
        sb_layout.addWidget(sb_text)
        layout.addWidget(safety_banner)

        metrics_row = QHBoxLayout()
        metrics_row.setSpacing(12)
        self.empty_total_scanned_card = self.make_card(
            "Folders Scanned", "—", "Directories inspected", "dashboard", "accent"
        )
        self.empty_direct_card = self.make_card(
            "Completely Empty", "—", "Zero files or subfolders", "folder_empty", "warning"
        )
        self.empty_nested_card = self.make_card(
            "Nested Empty Only", "—", "Contain only empty subfolders", "files", "accent"
        )
        for card in (
            self.empty_total_scanned_card,
            self.empty_direct_card,
            self.empty_nested_card,
        ):
            metrics_row.addWidget(card)
        layout.addLayout(metrics_row)

        self.empty_progress = QProgressBar()
        self.empty_progress.setFixedHeight(6)
        self.empty_progress.setTextVisible(False)
        self.empty_progress.setVisible(False)
        layout.addWidget(self.empty_progress)

        self.empty_empty_state = EmptyStateWidget(
            "No folder analysis run yet",
            "Choose a folder and click Analyze Folders to inspect empty and nested-empty trees.",
            icon_name="folder_empty",
            action_text="Analyze Folders Now",
        )
        self._empty_states.append(self.empty_empty_state)
        self.empty_empty_state.action_button.clicked.connect(lambda: self.scan_empty_folders())
        layout.addWidget(self.empty_empty_state)

        self.empty_table = QTableWidget(0, 5)
        self.empty_table.setHorizontalHeaderLabels([
            "Folder Name",
            "Classification",
            "Depth",
            "Child Folders",
            "Full Path",
        ])
        self.configure_table(self.empty_table)
        e_hdr = self.empty_table.horizontalHeader()
        e_hdr.setStretchLastSection(False)
        e_hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        e_hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        e_hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        e_hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        e_hdr.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        self.empty_table.setColumnWidth(0, 210)
        self.empty_table.setVisible(False)
        layout.addWidget(self.empty_table, 1)

        self.empty_status_label = QLabel("Read-only mode: folder removal requires future explicit confirmation.")
        self.empty_status_label.setObjectName("muted_small")
        layout.addWidget(self.empty_status_label)

        return page

    def scan_empty_folders(self, folder_override: str | None = None) -> None:
        if self._stage2_scan_running():
            return
        folder = self._resolve_folder_choice(self.empty_folder_combo, folder_override)
        self._set_stage2_busy(True, "empty")
        self.empty_status_label.setText(f"Analyzing directory structure of {folder}...")

        worker = _CancellableScanWorker(analyze_empty_folders, str(folder))
        worker.progress.connect(self._on_empty_progress)
        worker.succeeded.connect(self._on_empty_folders_finished)
        worker.failed.connect(self._on_empty_failed)
        worker.finished.connect(self._clear_stage2_worker)
        worker.finished.connect(worker.deleteLater)
        self._stage2_worker = worker
        worker.start()

    def _on_empty_progress(self, current: int, total: int, label: str) -> None:
        self.empty_status_label.setText(f"Checked {current} folder(s)... ({label})")

    def _on_empty_failed(self, msg: str) -> None:
        self._set_stage2_busy(False, "empty")
        self.empty_status_label.setText(f"Folder analysis failed: {msg}")

    def _on_empty_folders_finished(self, report: FolderAnalysisReport) -> None:
        self._set_stage2_busy(False, "empty")
        self.folder_analysis_report = report

        self.empty_total_scanned_card.value_label.setText(str(report.total_folders_scanned))
        self.empty_direct_card.value_label.setText(str(report.completely_empty_count))
        self.empty_nested_card.value_label.setText(str(report.nested_empty_count))

        self._refresh_empty_folders_table()
        if hasattr(self, "refresh_storage_insights"):
            self.refresh_storage_insights()

        if report.cancelled:
            self.empty_status_label.setText("Folder analysis cancelled cleanly.")
        else:
            self.empty_status_label.setText(
                f"Analyzed {report.total_folders_scanned} folder(s): "
                f"{report.completely_empty_count} empty, {report.nested_empty_count} nested-empty only."
            )

    def _refresh_empty_folders_table(self) -> None:
        report = self.folder_analysis_report
        if report is None or not report.empty_folders:
            self.empty_table.setVisible(False)
            self.empty_empty_state.setVisible(True)
            if report is not None and not report.empty_folders:
                self.empty_empty_state.title_label.setText("No empty folders found")
                self.empty_empty_state.message_label.setText(
                    f"All {report.total_folders_scanned} checked folders in {report.folder} contain files or are protected."
                )
            return

        self.empty_table.setRowCount(len(report.empty_folders))
        for row, entry in enumerate(report.empty_folders):
            self.empty_table.setItem(row, 0, QTableWidgetItem(entry.name))
            self.empty_table.setItem(row, 1, QTableWidgetItem(entry.kind))
            self.empty_table.setItem(row, 2, QTableWidgetItem(str(entry.depth)))
            self.empty_table.setItem(row, 3, QTableWidgetItem(str(entry.child_folders)))
            self.empty_table.setItem(row, 4, QTableWidgetItem(entry.path))

        self.empty_table.setVisible(True)
        self.empty_empty_state.setVisible(False)

    # ==================================================
    # CUSTOM RULES PAGE
    # ==================================================

    def build_rules_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(32, 24, 32, 22)
        layout.setSpacing(14)

        header = SectionHeader(
            "Custom Organisation Rules",
            "Define priority-based custom folder rules and preview matches before any move is planned.",
        )

        self.rules_preview_btn = QPushButton("Preview Against Current Scan")
        self.rules_preview_btn.setObjectName("primary")
        self.rules_preview_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.rules_preview_btn.clicked.connect(self.preview_custom_rules)

        self.rules_refresh_btn = QPushButton("Refresh")
        self.rules_refresh_btn.setObjectName("secondary")
        self.rules_refresh_btn.setIconSize(QSize(15, 15))
        self.rules_refresh_btn.clicked.connect(self.refresh_rules_view)

        header.actions_layout.addWidget(self.rules_refresh_btn)
        header.actions_layout.addWidget(self.rules_preview_btn)
        layout.addWidget(header)

        # Rule Builder Card
        builder_card = QFrame()
        builder_card.setObjectName("card")
        b_layout = QVBoxLayout(builder_card)
        b_layout.setContentsMargins(16, 14, 16, 14)
        b_layout.setSpacing(10)

        b_title = QLabel("Create a rule (lower priority number wins first)")
        b_title.setObjectName("section_heading")
        b_layout.addWidget(b_title)

        row1 = QHBoxLayout()
        row1.setSpacing(10)
        self.rule_name_input = QLineEdit()
        self.rule_name_input.setPlaceholderText("Rule name (e.g. PDF Invoices)")
        self.rule_target_input = QLineEdit()
        self.rule_target_input.setPlaceholderText("Target category/folder (e.g. Documents/Invoices)")
        self.rule_priority_spin = QSpinBox()
        self.rule_priority_spin.setRange(1, 999)
        self.rule_priority_spin.setValue(20)
        self.rule_priority_spin.setPrefix("Priority ")

        row1.addWidget(self.rule_name_input, 2)
        row1.addWidget(self.rule_target_input, 2)
        row1.addWidget(self.rule_priority_spin, 1)
        b_layout.addLayout(row1)

        row2 = QHBoxLayout()
        row2.setSpacing(10)
        self.rule_ext_input = QLineEdit()
        self.rule_ext_input.setPlaceholderText("Extensions (e.g. .pdf, .docx)")
        self.rule_pattern_input = QLineEdit()
        self.rule_pattern_input.setPlaceholderText("Filename contains / glob (e.g. invoice)")
        self.rule_min_kb_spin = QSpinBox()
        self.rule_min_kb_spin.setRange(0, 10000000)
        self.rule_min_kb_spin.setValue(0)
        self.rule_min_kb_spin.setSpecialValueText("Any min KB")
        self.rule_min_kb_spin.setSuffix(" KB")

        self.rule_source_cat_combo = QComboBox()
        self.rule_source_cat_combo.addItems([
            "Any base category",
            "Documents",
            "Images",
            "Videos",
            "Audio",
            "Archives",
            "Installers",
            "Code",
            "Others",
        ])

        self.rule_add_btn = QPushButton("Add Rule")
        self.rule_add_btn.setObjectName("primary")
        self.rule_add_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.rule_add_btn.clicked.connect(self._add_custom_rule)

        row2.addWidget(self.rule_ext_input, 2)
        row2.addWidget(self.rule_pattern_input, 2)
        row2.addWidget(self.rule_min_kb_spin, 1)
        row2.addWidget(self.rule_source_cat_combo, 1)
        row2.addWidget(self.rule_add_btn)
        b_layout.addLayout(row2)
        layout.addWidget(builder_card)

        # Split: Saved Rules (top) + Live Rule Preview & Conflicts (bottom)
        splitter = QSplitter(Qt.Orientation.Vertical)

        top_box = QWidget()
        top_layout = QVBoxLayout(top_box)
        top_layout.setContentsMargins(0, 0, 0, 0)
        top_layout.setSpacing(8)

        rule_actions = QHBoxLayout()
        rules_lbl = QLabel("Configured rules")
        rules_lbl.setObjectName("section_heading")
        self.rule_toggle_btn = QPushButton("Enable / Disable Selected")
        self.rule_toggle_btn.setObjectName("secondary")
        self.rule_toggle_btn.clicked.connect(self._toggle_selected_rule)
        self.rule_delete_btn = QPushButton("Delete Selected")
        self.rule_delete_btn.setObjectName("secondary")
        self.rule_delete_btn.clicked.connect(self._delete_selected_rule)
        rule_actions.addWidget(rules_lbl)
        rule_actions.addStretch()
        rule_actions.addWidget(self.rule_toggle_btn)
        rule_actions.addWidget(self.rule_delete_btn)
        top_layout.addLayout(rule_actions)

        self.rules_table = QTableWidget(0, 5)
        self.rules_table.setHorizontalHeaderLabels([
            "Priority",
            "Rule Name",
            "Match Criteria",
            "Target Category",
            "State",
        ])
        self.configure_table(self.rules_table)
        self._attach_status_delegate(self.rules_table, 4)
        r_hdr = self.rules_table.horizontalHeader()
        r_hdr.setStretchLastSection(False)
        r_hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        r_hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Interactive)
        r_hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        r_hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.Interactive)
        r_hdr.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        self.rules_table.setColumnWidth(1, 180)
        self.rules_table.setColumnWidth(3, 180)
        top_layout.addWidget(self.rules_table, 1)

        bottom_box = QWidget()
        bottom_layout = QVBoxLayout(bottom_box)
        bottom_layout.setContentsMargins(0, 6, 0, 0)
        bottom_layout.setSpacing(8)

        prev_lbl = QLabel("Rule match preview & conflict resolution (read-only)")
        prev_lbl.setObjectName("section_heading")
        bottom_layout.addWidget(prev_lbl)

        self.rules_preview_table = QTableWidget(0, 5)
        self.rules_preview_table.setHorizontalHeaderLabels([
            "File Name",
            "Winning Rule",
            "Target Category",
            "Explanation / Conflicts",
            "Status",
        ])
        self.configure_table(self.rules_preview_table)
        self._attach_status_delegate(self.rules_preview_table, 4)
        rp_hdr = self.rules_preview_table.horizontalHeader()
        rp_hdr.setStretchLastSection(False)
        rp_hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        rp_hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        rp_hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        rp_hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        rp_hdr.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        self.rules_preview_table.setColumnWidth(0, 200)
        bottom_layout.addWidget(self.rules_preview_table, 1)

        splitter.addWidget(top_box)
        splitter.addWidget(bottom_box)
        splitter.setStretchFactor(0, 1)
        splitter.setStretchFactor(1, 1)
        layout.addWidget(splitter, 1)

        self.rules_status_label = QLabel(
            "Enabled rules automatically apply to future Organisation Previews and require explicit approval before any move."
        )
        self.rules_status_label.setObjectName("muted_small")
        layout.addWidget(self.rules_status_label)

        return page

    def _add_custom_rule(self) -> None:
        name = self.rule_name_input.text().strip()
        target = self.rule_target_input.text().strip()
        priority = int(self.rule_priority_spin.value())
        ext = self.rule_ext_input.text().strip() or None
        pattern = self.rule_pattern_input.text().strip() or None
        min_kb = int(self.rule_min_kb_spin.value())
        min_bytes = min_kb * 1024 if min_kb > 0 else None
        src_cat = self.rule_source_cat_combo.currentText()
        if src_cat == "Any base category":
            src_cat = None

        try:
            save_rule(
                name,
                target,
                priority=priority,
                enabled=True,
                extension=ext,
                name_pattern=pattern,
                min_size_bytes=min_bytes,
                source_category=src_cat,
                db_path=getattr(self, "_db_path", None),
            )
        except ValueError as exc:
            QMessageBox.warning(self, "Invalid rule", str(exc))
            return

        self.rule_name_input.clear()
        self.rule_target_input.clear()
        self.rule_ext_input.clear()
        self.rule_pattern_input.clear()
        self.rule_min_kb_spin.setValue(0)
        self.refresh_rules_view()
        if hasattr(self, "_recompute_plan_from_scan") and self.report is not None:
            self._recompute_plan_from_scan()
        self.rules_status_label.setText(f"Rule '{name}' saved. Preview updated without moving any files.")

    def refresh_rules_view(self) -> None:
        db_path = getattr(self, "_db_path", None)
        try:
            self._rule_rows = load_rules(enabled_only=False, db_path=db_path)
        except Exception:
            self._rule_rows = []

        self.rules_table.setRowCount(len(self._rule_rows))
        for row, r in enumerate(self._rule_rows):
            conds = []
            if r.extension:
                conds.append(f"ext={r.extension}")
            if r.name_pattern:
                conds.append(f"name~'{r.name_pattern}'")
            if r.min_size_bytes is not None:
                conds.append(f"size>={format_size(r.min_size_bytes)}")
            if r.source_category:
                conds.append(f"category={r.source_category}")

            p_item = QTableWidgetItem(str(r.priority))
            p_item.setData(Qt.ItemDataRole.UserRole, r.id)
            self.rules_table.setItem(row, 0, p_item)
            self.rules_table.setItem(row, 1, QTableWidgetItem(r.name))
            self.rules_table.setItem(row, 2, QTableWidgetItem(" AND ".join(conds) or "—"))
            self.rules_table.setItem(row, 3, QTableWidgetItem(r.target_category))

            state_text = "Enabled" if r.enabled else "Disabled"
            state_role = "COMPLETED" if r.enabled else "SKIPPED"
            s_item = QTableWidgetItem(state_text)
            s_item.setData(Qt.ItemDataRole.UserRole, state_role)
            self.rules_table.setItem(row, 4, s_item)

        if self.report is not None:
            self.preview_custom_rules()

    def _selected_rule(self):
        row = self.rules_table.currentRow()
        if row < 0 or row >= len(self._rule_rows):
            return None
        return self._rule_rows[row]

    def _toggle_selected_rule(self) -> None:
        rule = self._selected_rule()
        if rule is None or rule.id is None:
            return
        toggle_rule(rule.id, not rule.enabled, db_path=getattr(self, "_db_path", None))
        self.refresh_rules_view()
        if hasattr(self, "_recompute_plan_from_scan") and self.report is not None:
            self._recompute_plan_from_scan()

    def _delete_selected_rule(self) -> None:
        rule = self._selected_rule()
        if rule is None or rule.id is None:
            return
        remove_rule(rule.id, db_path=getattr(self, "_db_path", None))
        self.refresh_rules_view()
        if hasattr(self, "_recompute_plan_from_scan") and self.report is not None:
            self._recompute_plan_from_scan()

    def preview_custom_rules(self) -> None:
        if self.report is None:
            self.rules_preview_table.setRowCount(0)
            self.rules_status_label.setText(
                "Scan a folder on the Dashboard first to preview custom rule matches."
            )
            return

        db_path = getattr(self, "_db_path", None)
        report = preview_rules(self.report, db_path=db_path)
        self.rules_preview_table.setRowCount(len(report.items))
        for row, item in enumerate(report.items):
            self.rules_preview_table.setItem(row, 0, QTableWidgetItem(item.filename))
            self.rules_preview_table.setItem(row, 1, QTableWidgetItem(item.matched_rule))
            self.rules_preview_table.setItem(row, 2, QTableWidgetItem(item.target_category))
            r_item = QTableWidgetItem(item.reason)
            r_item.setToolTip(item.reason)
            self.rules_preview_table.setItem(row, 3, r_item)
            s_item = QTableWidgetItem(item.status)
            role = (
                "WARNING"
                if item.status == "Rule conflict resolved"
                else "COMPLETED"
                if item.status == "Already in target"
                else "READY FOR REVIEW"
            )
            s_item.setData(Qt.ItemDataRole.UserRole, role)
            self.rules_preview_table.setItem(row, 4, s_item)

        self.rules_status_label.setText(
            f"Rule preview across {report.total_files} file(s): {len(report.items)} matched, "
            f"{report.conflicts_count} conflict(s) resolved by priority, {len(report.skipped)} protected/skipped."
        )
