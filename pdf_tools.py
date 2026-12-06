"""PDF Tools - a small desktop app to organize, merge, compress and rename PDFs.

Drag PDF files (or folders) from Explorer into any tab.
Requires: PySide6, PyMuPDF
"""
import os
import re
import shutil
import subprocess
import sys
import tempfile

try:
    import pymupdf as fitz  # PyMuPDF
except ImportError:  # older versions
    import fitz
from PySide6.QtCore import QRectF, QSize, Qt, Signal
from PySide6.QtGui import (QColor, QFont, QIcon, QImage, QKeySequence, QPainter,
                           QPen, QPixmap, QShortcut, QTransform)
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QCheckBox,
                               QComboBox, QDialog, QFileDialog, QFormLayout,
                               QGroupBox, QHBoxLayout, QHeaderView, QInputDialog,
                               QLabel, QLineEdit, QListView, QListWidget,
                               QListWidgetItem, QMainWindow, QMessageBox,
                               QPushButton, QScrollArea, QSpinBox, QSplitter,
                               QTableWidget, QTableWidgetItem, QTabWidget,
                               QVBoxLayout, QWidget)

APP_NAME = "PDF Tools"
FILE_COLORS = ["#4F7CFF", "#FF7A45", "#2BB673", "#B455E0", "#D9A400",
               "#00A3C4", "#E0457B", "#6B7A90"]

# label -> None (plain save) or (dpi_threshold, dpi_target, jpeg_quality); "lossless" = cleanup only
COMPRESSION = {
    "No compression": None,
    "Light (lossless cleanup)": "lossless",
    "Medium (150 dpi images)": (200, 150, 75),
    "Strong (96 dpi images, smallest)": (120, 96, 55),
}

CARD_W, CARD_H, CARD_LABEL = 150, 196, 26


# ----------------------------------------------------------------- helpers
def human_size(n):
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024


def collect_pdfs(paths):
    """Expand folders and keep only .pdf files, preserving order."""
    out = []
    for p in paths:
        if os.path.isdir(p):
            for name in sorted(os.listdir(p), key=str.lower):
                if name.lower().endswith(".pdf"):
                    out.append(os.path.join(p, name))
        elif p.lower().endswith(".pdf") and os.path.isfile(p):
            out.append(p)
    return [os.path.normpath(p) for p in out]


def paths_from_mime(mime):
    return collect_pdfs([u.toLocalFile() for u in mime.urls() if u.isLocalFile()])


def open_pdf(path, parent=None):
    """Open a PDF from memory (so the file on disk is never locked)."""
    try:
        with open(path, "rb") as fh:
            doc = fitz.open(stream=fh.read(), filetype="pdf")
    except Exception as exc:  # noqa: BLE001
        QMessageBox.warning(parent, APP_NAME, f"Could not open:\n{path}\n\n{exc}")
        return None
    if doc.needs_pass:
        pw, ok = QInputDialog.getText(
            parent, "Password required",
            f"{os.path.basename(path)} is password-protected.\nPassword:",
            QLineEdit.Password)
        if not ok or not doc.authenticate(pw):
            if ok:
                QMessageBox.warning(parent, APP_NAME, "Wrong password - file skipped.")
            return None
    return doc


def save_pdf(doc, dest, level=None):
    """Save `doc` to `dest`, optionally compressing it."""
    if isinstance(level, tuple):
        thr, target, quality = level
        try:
            doc.rewrite_images(dpi_threshold=thr, dpi_target=target, quality=quality)
        except Exception:  # older PyMuPDF or unsupported image types
            pass
    if level is not None:
        try:
            doc.subset_fonts()
        except Exception:
            pass
    kwargs = dict(garbage=4 if level else 3, deflate=True, clean=bool(level))
    if level:
        kwargs.update(deflate_images=True, deflate_fonts=True)
    tmp = dest + ".tmp"
    try:
        doc.save(tmp, use_objstms=1 if level else 0, **kwargs)
    except TypeError:  # very old PyMuPDF without use_objstms
        doc.save(tmp, **kwargs)
    os.replace(tmp, dest)


def show_in_folder(path):
    subprocess.Popen(["explorer", "/select,", os.path.normpath(path)])


def finished_dialog(parent, path, text):
    box = QMessageBox(parent)
    box.setWindowTitle(APP_NAME)
    box.setIcon(QMessageBox.Information)
    box.setText(text)
    open_btn = box.addButton("Open PDF", QMessageBox.AcceptRole)
    folder_btn = box.addButton("Show in folder", QMessageBox.ActionRole)
    box.addButton("Close", QMessageBox.RejectRole)
    box.exec()
    if box.clickedButton() is open_btn:
        os.startfile(path)
    elif box.clickedButton() is folder_btn:
        show_in_folder(path)


def ask_save_path(parent, suggested):
    path, _ = QFileDialog.getSaveFileName(parent, "Save PDF", suggested, "PDF files (*.pdf)")
    if path and not path.lower().endswith(".pdf"):
        path += ".pdf"
    return path


def make_app_icon():
    pm = QPixmap(256, 256)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    p.setBrush(QColor("#E5484D"))
    p.setPen(Qt.NoPen)
    p.drawRoundedRect(QRectF(28, 12, 200, 232), 28, 28)
    p.setBrush(QColor(255, 255, 255, 70))
    p.drawRoundedRect(QRectF(58, 52, 140, 16), 8, 8)
    p.drawRoundedRect(QRectF(58, 82, 110, 16), 8, 8)
    p.setPen(QColor("white"))
    f = QFont("Segoe UI", 54)
    f.setBold(True)
    p.setFont(f)
    p.drawText(QRectF(28, 110, 200, 110), Qt.AlignCenter, "PDF")
    p.end()
    return QIcon(pm)


def busy(on=True):
    if on:
        QApplication.setOverrideCursor(Qt.WaitCursor)
    else:
        QApplication.restoreOverrideCursor()
    QApplication.processEvents()


# ------------------------------------------------------------ drop widgets
def paint_placeholder(view, text):
    p = QPainter(view.viewport())
    p.setPen(QColor("#8A93A6"))
    f = p.font()
    f.setPointSize(12)
    p.setFont(f)
    p.drawText(view.viewport().rect(), Qt.AlignCenter, text)
    p.end()


class DropList(QListWidget):
    """List that reorders internally and accepts PDF files dropped from Explorer."""
    filesDropped = Signal(list)

    def __init__(self, placeholder=""):
        super().__init__()
        self.placeholder = placeholder
        self.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.setDragDropMode(QAbstractItemView.InternalMove)
        self.setDefaultDropAction(Qt.MoveAction)
        self.setDropIndicatorShown(True)

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()
        else:
            super().dragEnterEvent(e)

    def dragMoveEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()
        else:
            super().dragMoveEvent(e)

    def dropEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()
            paths = paths_from_mime(e.mimeData())
            if paths:
                self.filesDropped.emit(paths)
        else:
            super().dropEvent(e)

    def paintEvent(self, e):
        super().paintEvent(e)
        if self.count() == 0 and self.placeholder:
            paint_placeholder(self, self.placeholder)


class DropTable(QTableWidget):
    filesDropped = Signal(list)

    def __init__(self, headers, placeholder=""):
        super().__init__(0, len(headers))
        self.placeholder = placeholder
        self.setHorizontalHeaderLabels(headers)
        self.setAcceptDrops(True)
        self.viewport().setAcceptDrops(True)
        self.setDragDropMode(QAbstractItemView.DropOnly)
        self.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.verticalHeader().setVisible(False)
        self.setAlternatingRowColors(True)

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dragMoveEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dropEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()
            paths = paths_from_mime(e.mimeData())
            if paths:
                self.filesDropped.emit(paths)

    def paintEvent(self, e):
        super().paintEvent(e)
        if self.rowCount() == 0 and self.placeholder:
            paint_placeholder(self, self.placeholder)

    def selected_rows(self):
        return sorted({i.row() for i in self.selectedIndexes()})


def button(text, slot, tip=None, primary=False):
    b = QPushButton(text)
    b.clicked.connect(slot)
    if tip:
        b.setToolTip(tip)
    if primary:
        b.setObjectName("primary")
    return b


# ===================================================== Tab 1: page organizer
ROLE_PATH, ROLE_PAGE, ROLE_ROT = Qt.UserRole, Qt.UserRole + 1, Qt.UserRole + 2


def make_card(img, rot, label, color):
    if rot:
        img = img.transformed(QTransform().rotate(rot), Qt.SmoothTransformation)
    pm = QPixmap(CARD_W, CARD_H + CARD_LABEL)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    p.setRenderHint(QPainter.SmoothPixmapTransform)
    sc = img.scaled(CARD_W - 14, CARD_H - 14, Qt.KeepAspectRatio, Qt.SmoothTransformation)
    x, y = (CARD_W - sc.width()) // 2, (CARD_H - sc.height()) // 2
    p.fillRect(x + 3, y + 3, sc.width(), sc.height(), QColor(0, 0, 0, 45))
    p.drawImage(x, y, sc)
    p.setPen(QPen(QColor(color), 3))
    p.setBrush(Qt.NoBrush)
    p.drawRect(x, y, sc.width(), sc.height())
    r = QRectF(4, CARD_H + 2, CARD_W - 8, CARD_LABEL - 4)
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(color))
    p.drawRoundedRect(r, 7, 7)
    p.setPen(QColor("white"))
    f = QFont("Segoe UI", 8)
    f.setBold(True)
    p.setFont(f)
    p.drawText(r, Qt.AlignCenter, p.fontMetrics().elidedText(label, Qt.ElideMiddle, CARD_W - 18))
    p.end()
    return pm


def render_page(doc, index, longest=270, extra_rot=0):
    page = doc[index]
    zoom = longest / max(page.rect.width, page.rect.height)
    pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), alpha=False)
    img = QImage(pix.samples, pix.width, pix.height, pix.stride, QImage.Format_RGB888).copy()
    if extra_rot:
        img = img.transformed(QTransform().rotate(extra_rot), Qt.SmoothTransformation)
    return img


class PageGrid(DropList):
    def __init__(self):
        super().__init__("Drop PDF files here\n\nThen drag pages to reorder them, "
                         "and save as one PDF")
        self.setViewMode(QListView.ListMode)
        self.setFlow(QListView.LeftToRight)
        self.setWrapping(True)
        self.setResizeMode(QListView.Adjust)
        self.setDragDropMode(QAbstractItemView.InternalMove)
        self.setDragEnabled(True)
        self.setIconSize(QSize(CARD_W, CARD_H + CARD_LABEL))
        self.setSpacing(8)
        self.setUniformItemSizes(True)
        self.setObjectName("pageGrid")


class PreviewDialog(QDialog):
    def __init__(self, parent, img, title):
        super().__init__(parent)
        self.setWindowTitle(title)
        lbl = QLabel()
        lbl.setAlignment(Qt.AlignCenter)
        lbl.setPixmap(QPixmap.fromImage(img))
        area = QScrollArea()
        area.setWidget(lbl)
        area.setWidgetResizable(True)
        lay = QVBoxLayout(self)
        lay.addWidget(area)
        self.resize(min(img.width() + 60, 1100), min(img.height() + 60, 900))


class OrganizeTab(QWidget):
    def __init__(self):
        super().__init__()
        self.docs = {}      # path -> fitz.Document
        self.colors = {}    # path -> color
        self.thumbs = {}    # (path, page) -> QImage

        # left: loaded files
        self.file_list = DropList("Drop PDFs here")
        self.file_list.setDragDropMode(QAbstractItemView.DropOnly)
        self.file_list.filesDropped.connect(self.add_files)
        self.file_list.itemDoubleClicked.connect(lambda it: self.append_pages(it.data(ROLE_PATH)))
        left = QWidget()
        ll = QVBoxLayout(left)
        ll.setContentsMargins(0, 0, 0, 0)
        ll.addWidget(QLabel("<b>Files</b>  <span style='color:#8A93A6'>(double-click = add its pages again)</span>"))
        ll.addWidget(self.file_list)
        row = QHBoxLayout()
        row.addWidget(button("Add PDFs…", self.browse))
        row.addWidget(button("Remove file", self.remove_file, "Remove the selected file and all its pages"))
        ll.addLayout(row)

        # right: page grid
        self.grid = PageGrid()
        self.grid.filesDropped.connect(self.add_files)
        self.grid.itemDoubleClicked.connect(self.preview)
        self.grid.model().rowsInserted.connect(self.update_status)
        self.grid.model().rowsRemoved.connect(self.update_status)

        tools = QHBoxLayout()
        tools.addWidget(button("⟲ Rotate left", lambda: self.rotate(-90)))
        tools.addWidget(button("⟳ Rotate right", lambda: self.rotate(90)))
        tools.addWidget(button("Duplicate", self.duplicate))
        tools.addWidget(button("Delete", self.delete_pages, "Delete selected pages (Del)"))
        tools.addWidget(button("Move to start", lambda: self.move_selected(True)))
        tools.addWidget(button("Move to end", lambda: self.move_selected(False)))
        tools.addWidget(button("Reverse", self.reverse))
        tools.addWidget(button("Clear all", self.clear_all))
        tools.addStretch()

        save_row = QHBoxLayout()
        self.status = QLabel()
        save_row.addWidget(self.status)
        save_row.addStretch()
        save_row.addWidget(QLabel("Compression:"))
        self.level = QComboBox()
        self.level.addItems(COMPRESSION.keys())
        save_row.addWidget(self.level)
        save_row.addWidget(button("Save as PDF…", self.save, primary=True))

        right = QWidget()
        rl = QVBoxLayout(right)
        rl.setContentsMargins(0, 0, 0, 0)
        rl.addLayout(tools)
        rl.addWidget(self.grid, 1)
        rl.addLayout(save_row)

        split = QSplitter()
        split.addWidget(left)
        split.addWidget(right)
        split.setSizes([240, 900])
        lay = QVBoxLayout(self)
        lay.addWidget(QLabel("Drop PDFs, drag pages into the order you want (Ctrl/Shift-click to select "
                             "several), then save. Double-click a page to preview it."))
        lay.addWidget(split, 1)

        QShortcut(QKeySequence.Delete, self.grid, self.delete_pages)
        QShortcut(QKeySequence.SelectAll, self.grid, self.grid.selectAll)
        self.update_status()

    # ---- files
    def browse(self):
        paths, _ = QFileDialog.getOpenFileNames(self, "Add PDFs", "", "PDF files (*.pdf)")
        if paths:
            self.add_files(paths)

    def add_files(self, paths):
        busy(True)
        try:
            for path in collect_pdfs(paths):
                if path not in self.docs:
                    doc = open_pdf(path, self)
                    if doc is None:
                        continue
                    self.docs[path] = doc
                    self.colors[path] = FILE_COLORS[len(self.colors) % len(FILE_COLORS)]
                    self.add_file_entry(path)
                self.append_pages(path)
        finally:
            busy(False)

    def add_file_entry(self, path):
        doc = self.docs[path]
        sw = QPixmap(14, 14)
        sw.fill(QColor(self.colors[path]))
        it = QListWidgetItem(QIcon(sw), f"{os.path.basename(path)}  ({doc.page_count} p)")
        it.setData(ROLE_PATH, path)
        it.setToolTip(path)
        self.file_list.addItem(it)

    def append_pages(self, path):
        doc = self.docs[path]
        for i in range(doc.page_count):
            self.grid.addItem(self.make_item(path, i, 0))
            if i % 10 == 0:
                QApplication.processEvents()

    def make_item(self, path, page, rot):
        key = (path, page)
        if key not in self.thumbs:
            self.thumbs[key] = render_page(self.docs[path], page)
        name = os.path.splitext(os.path.basename(path))[0]
        it = QListWidgetItem()
        it.setIcon(QIcon(make_card(self.thumbs[key], rot, f"{name} · p{page + 1}", self.colors[path])))
        it.setData(ROLE_PATH, path)
        it.setData(ROLE_PAGE, page)
        it.setData(ROLE_ROT, rot)
        it.setToolTip(f"{os.path.basename(path)} — page {page + 1}" + (f" (rotated {rot}°)" if rot else ""))
        it.setSizeHint(QSize(CARD_W + 8, CARD_H + CARD_LABEL + 8))
        return it

    def remove_file(self):
        for it in self.file_list.selectedItems():
            path = it.data(ROLE_PATH)
            for i in reversed(range(self.grid.count())):
                if self.grid.item(i).data(ROLE_PATH) == path:
                    self.grid.takeItem(i)
            self.file_list.takeItem(self.file_list.row(it))
            self.docs.pop(path).close()
            self.colors.pop(path, None)
            for k in [k for k in self.thumbs if k[0] == path]:
                del self.thumbs[k]

    # ---- page tools
    def selected_rows(self):
        return sorted(self.grid.row(it) for it in self.grid.selectedItems())

    def rotate(self, delta):
        for r in self.selected_rows():
            old = self.grid.item(r)
            new = self.make_item(old.data(ROLE_PATH), old.data(ROLE_PAGE), (old.data(ROLE_ROT) + delta) % 360)
            self.grid.takeItem(r)
            self.grid.insertItem(r, new)
            new.setSelected(True)

    def duplicate(self):
        rows = self.selected_rows()
        for offset, r in enumerate(rows):
            src = self.grid.item(r + offset)
            self.grid.insertItem(r + offset + 1, self.make_item(
                src.data(ROLE_PATH), src.data(ROLE_PAGE), src.data(ROLE_ROT)))

    def delete_pages(self):
        for r in reversed(self.selected_rows()):
            self.grid.takeItem(r)

    def move_selected(self, to_start):
        rows = self.selected_rows()
        items = [self.grid.takeItem(r) for r in reversed(rows)][::-1]
        for n, it in enumerate(items):
            self.grid.insertItem(n if to_start else self.grid.count(), it)
            it.setSelected(True)

    def reverse(self):
        items = [self.grid.takeItem(0) for _ in range(self.grid.count())]
        for it in reversed(items):
            self.grid.addItem(it)

    def clear_all(self):
        if self.grid.count() and QMessageBox.question(self, APP_NAME, "Remove all pages and files?") != QMessageBox.Yes:
            return
        self.grid.clear()
        self.file_list.clear()
        for d in self.docs.values():
            d.close()
        self.docs.clear()
        self.colors.clear()
        self.thumbs.clear()

    def preview(self, it):
        path, page, rot = it.data(ROLE_PATH), it.data(ROLE_PAGE), it.data(ROLE_ROT)
        img = render_page(self.docs[path], page, longest=1200, extra_rot=rot)
        PreviewDialog(self, img, f"{os.path.basename(path)} — page {page + 1}").exec()

    def update_status(self, *_):
        n = self.grid.count()
        self.status.setText(f"<b>{n}</b> page{'s' if n != 1 else ''} from <b>{len(self.docs)}</b> file(s)")

    # ---- save
    def save(self):
        if not self.grid.count():
            QMessageBox.information(self, APP_NAME, "Add some PDF pages first.")
            return
        first = self.grid.item(0).data(ROLE_PATH)
        suggested = os.path.join(os.path.dirname(first), "Organized.pdf")
        dest = ask_save_path(self, suggested)
        if not dest:
            return
        busy(True)
        try:
            out = fitz.open()
            for i in range(self.grid.count()):
                it = self.grid.item(i)
                out.insert_pdf(self.docs[it.data(ROLE_PATH)],
                               from_page=it.data(ROLE_PAGE), to_page=it.data(ROLE_PAGE))
                rot = it.data(ROLE_ROT)
                if rot:
                    pg = out[-1]
                    pg.set_rotation((pg.rotation + rot) % 360)
            save_pdf(out, dest, COMPRESSION[self.level.currentText()])
            out.close()
        except Exception as exc:  # noqa: BLE001
            busy(False)
            QMessageBox.critical(self, APP_NAME, f"Saving failed:\n{exc}")
            return
        busy(False)
        finished_dialog(self, dest, f"Saved {self.grid.count()} pages to\n{dest}\n({human_size(os.path.getsize(dest))})")


# ====================================================== Tab 2: merge files
class MergeTab(QWidget):
    def __init__(self, organizer, tabs):
        super().__init__()
        self.organizer, self.tabs = organizer, tabs
        self.list = DropList("Drop PDF files here\n\nDrag them into order, then click Merge")
        self.list.filesDropped.connect(self.add_files)
        self.list.setIconSize(QSize(18, 18))

        side = QVBoxLayout()
        side.addWidget(button("Add PDFs…", self.browse))
        side.addWidget(button("▲ Up", lambda: self.shift(-1)))
        side.addWidget(button("▼ Down", lambda: self.shift(1)))
        side.addWidget(button("Sort A → Z", self.sort))
        side.addWidget(button("Remove", self.remove))
        side.addWidget(button("Clear", self.list.clear))
        side.addSpacing(16)
        side.addWidget(button("Edit pages →", self.to_organizer,
                              "Open these files in the page organizer to reorder/delete/rotate single pages"))
        side.addStretch()

        body = QHBoxLayout()
        body.addWidget(self.list, 1)
        body.addLayout(side)

        bottom = QHBoxLayout()
        self.status = QLabel()
        bottom.addWidget(self.status)
        bottom.addStretch()
        bottom.addWidget(QLabel("Compression:"))
        self.level = QComboBox()
        self.level.addItems(COMPRESSION.keys())
        bottom.addWidget(self.level)
        bottom.addWidget(button("Merge && Save…", self.merge, primary=True))

        lay = QVBoxLayout(self)
        lay.addWidget(QLabel("Combine whole PDF files, top to bottom. Drag rows to change the order."))
        lay.addLayout(body, 1)
        lay.addLayout(bottom)
        self.list.model().rowsInserted.connect(self.update_status)
        self.list.model().rowsRemoved.connect(self.update_status)
        QShortcut(QKeySequence.Delete, self.list, self.remove)
        self.update_status()

    def browse(self):
        paths, _ = QFileDialog.getOpenFileNames(self, "Add PDFs", "", "PDF files (*.pdf)")
        if paths:
            self.add_files(paths)

    def add_files(self, paths):
        icon = self.style().standardIcon(self.style().StandardPixmap.SP_FileIcon)
        for p in collect_pdfs(paths):
            try:
                with fitz.open(p) as d:
                    pages = d.page_count
            except Exception:  # noqa: BLE001
                pages = "?"
            it = QListWidgetItem(icon, f"{os.path.basename(p)}     —  {pages} pages, {human_size(os.path.getsize(p))}")
            it.setData(ROLE_PATH, p)
            it.setData(ROLE_PAGE, pages if isinstance(pages, int) else 0)
            it.setToolTip(p)
            self.list.addItem(it)

    def paths(self):
        return [self.list.item(i).data(ROLE_PATH) for i in range(self.list.count())]

    def shift(self, d):
        rows = sorted(self.list.row(i) for i in self.list.selectedItems())
        if not rows:
            return
        if d > 0:
            rows.reverse()
        for r in rows:
            t = r + d
            if 0 <= t < self.list.count():
                it = self.list.takeItem(r)
                self.list.insertItem(t, it)
                it.setSelected(True)

    def sort(self):
        self.list.sortItems()

    def remove(self):
        for it in self.list.selectedItems():
            self.list.takeItem(self.list.row(it))

    def update_status(self, *_):
        total = sum(self.list.item(i).data(ROLE_PAGE) or 0 for i in range(self.list.count()))
        self.status.setText(f"<b>{self.list.count()}</b> file(s), <b>{total}</b> pages")

    def to_organizer(self):
        if self.list.count():
            self.organizer.add_files(self.paths())
            self.tabs.setCurrentWidget(self.organizer)

    def merge(self):
        paths = self.paths()
        if len(paths) < 2:
            QMessageBox.information(self, APP_NAME, "Add at least two PDF files to merge.")
            return
        dest = ask_save_path(self, os.path.join(os.path.dirname(paths[0]), "Merged.pdf"))
        if not dest:
            return
        busy(True)
        try:
            out = fitz.open()
            for p in paths:
                src = open_pdf(p, self)
                if src is None:
                    continue
                out.insert_pdf(src)
                src.close()
            n = out.page_count
            save_pdf(out, dest, COMPRESSION[self.level.currentText()])
            out.close()
        except Exception as exc:  # noqa: BLE001
            busy(False)
            QMessageBox.critical(self, APP_NAME, f"Merging failed:\n{exc}")
            return
        busy(False)
        finished_dialog(self, dest, f"Merged {len(paths)} files ({n} pages) into\n{dest}\n"
                                    f"({human_size(os.path.getsize(dest))})")


# ===================================================== Tab 3: compress
class CompressTab(QWidget):
    COLS = ["File", "Pages", "Original", "Compressed", "Saved", "Folder"]

    def __init__(self):
        super().__init__()
        self.files = []
        self.table = DropTable(self.COLS, "Drop PDF files here to compress them")
        self.table.filesDropped.connect(self.add_files)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.Stretch)
        for c in range(1, 5):
            hh.setSectionResizeMode(c, QHeaderView.ResizeToContents)
        hh.setSectionResizeMode(5, QHeaderView.Interactive)

        opts = QGroupBox("Options")
        form = QFormLayout(opts)
        self.level = QComboBox()
        self.level.addItems(list(COMPRESSION.keys())[1:])
        self.level.setCurrentIndex(1)
        form.addRow("Level:", self.level)
        self.suffix = QLineEdit("_compressed")
        form.addRow("Add to file name:", self.suffix)
        out_row = QHBoxLayout()
        self.out_dir = QLineEdit()
        self.out_dir.setPlaceholderText("Same folder as each original")
        out_row.addWidget(self.out_dir)
        out_row.addWidget(button("Browse…", self.pick_dir))
        form.addRow("Save to:", out_row)
        self.overwrite = QCheckBox("Replace the original files (no copy is kept)")
        form.addRow("", self.overwrite)

        row = QHBoxLayout()
        row.addWidget(button("Add PDFs…", self.browse))
        row.addWidget(button("Remove", self.remove))
        row.addWidget(button("Clear", self.clear))
        row.addStretch()
        self.summary = QLabel()
        row.addWidget(self.summary)
        row.addWidget(button("Compress all", self.run, primary=True))

        lay = QVBoxLayout(self)
        lay.addWidget(QLabel("Make PDFs smaller. <i>Medium</i> is a good default; <i>Strong</i> lowers "
                             "image quality further. Text stays sharp in every level."))
        lay.addWidget(self.table, 1)
        lay.addWidget(opts)
        lay.addLayout(row)

    def pick_dir(self):
        d = QFileDialog.getExistingDirectory(self, "Output folder")
        if d:
            self.out_dir.setText(d)

    def browse(self):
        paths, _ = QFileDialog.getOpenFileNames(self, "Add PDFs", "", "PDF files (*.pdf)")
        if paths:
            self.add_files(paths)

    def add_files(self, paths):
        for p in collect_pdfs(paths):
            if p in self.files:
                continue
            try:
                with fitz.open(p) as d:
                    pages = str(d.page_count)
            except Exception:  # noqa: BLE001
                pages = "?"
            self.files.append(p)
            r = self.table.rowCount()
            self.table.insertRow(r)
            vals = [os.path.basename(p), pages, human_size(os.path.getsize(p)), "", "", os.path.dirname(p)]
            for c, v in enumerate(vals):
                self.table.setItem(r, c, QTableWidgetItem(v))
            self.table.item(r, 0).setToolTip(p)

    def remove(self):
        for r in reversed(self.table.selected_rows()):
            self.table.removeRow(r)
            del self.files[r]

    def clear(self):
        self.table.setRowCount(0)
        self.files.clear()
        self.summary.clear()

    def run(self):
        if not self.files:
            QMessageBox.information(self, APP_NAME, "Add some PDF files first.")
            return
        if self.overwrite.isChecked() and QMessageBox.question(
                self, APP_NAME, "Replace the original files with the compressed versions?") != QMessageBox.Yes:
            return
        level = COMPRESSION[self.level.currentText()]
        before_total = after_total = 0
        last_out = None
        busy(True)
        for r, src in enumerate(self.files):
            self.table.item(r, 3).setText("working…")
            QApplication.processEvents()
            try:
                before = os.path.getsize(src)
                if self.overwrite.isChecked():
                    dest = src
                else:
                    folder = self.out_dir.text().strip() or os.path.dirname(src)
                    stem = os.path.splitext(os.path.basename(src))[0]
                    dest = os.path.join(folder, f"{stem}{self.suffix.text()}.pdf")
                doc = open_pdf(src, self)
                if doc is None:
                    self.table.item(r, 3).setText("skipped")
                    continue
                fd, tmp = tempfile.mkstemp(suffix=".pdf")
                os.close(fd)
                save_pdf(doc, tmp, level)
                doc.close()
                after = os.path.getsize(tmp)
                if after >= before:  # no gain - keep original bytes
                    os.remove(tmp)
                    if dest != src:
                        shutil.copyfile(src, dest)
                    after = before
                    note = "no gain"
                else:
                    shutil.move(tmp, dest)
                    note = f"{100 * (before - after) / before:.0f}%"
                before_total += before
                after_total += after
                last_out = dest
                self.table.item(r, 3).setText(human_size(after))
                self.table.item(r, 4).setText(note)
                self.table.item(r, 3).setToolTip(dest)
            except Exception as exc:  # noqa: BLE001
                self.table.item(r, 3).setText("error")
                self.table.item(r, 3).setToolTip(str(exc))
        busy(False)
        if before_total:
            saved = before_total - after_total
            self.summary.setText(f"Total: {human_size(before_total)} → <b>{human_size(after_total)}</b> "
                                 f"(saved {100 * saved / before_total:.0f}%)")
        if last_out:
            box = QMessageBox.question(self, APP_NAME, "Compression finished. Open the output folder?")
            if box == QMessageBox.Yes:
                show_in_folder(last_out)


# ======================================================= Tab 4: rename
INVALID = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


class RenameTab(QWidget):
    COLS = ["Current name", "New name (editable)", "Folder", "Status"]

    def __init__(self):
        super().__init__()
        self.paths = []
        self.table = DropTable(self.COLS, "Drop PDF files here to rename them")
        self.table.filesDropped.connect(self.add_files)
        self.table.setEditTriggers(QAbstractItemView.DoubleClicked | QAbstractItemView.EditKeyPressed
                                   | QAbstractItemView.AnyKeyPressed)
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.Stretch)
        hh.setSectionResizeMode(1, QHeaderView.Stretch)
        hh.setSectionResizeMode(2, QHeaderView.Interactive)
        hh.setSectionResizeMode(3, QHeaderView.ResizeToContents)
        self.table.setColumnWidth(2, 260)

        batch = QGroupBox("Batch rename (live preview — you can still edit names by hand afterwards)")
        g = QFormLayout(batch)
        self.find = QLineEdit()
        self.replace = QLineEdit()
        fr = QHBoxLayout()
        fr.addWidget(self.find)
        fr.addWidget(QLabel("replace with"))
        fr.addWidget(self.replace)
        g.addRow("Find:", fr)
        self.prefix = QLineEdit()
        self.suffix = QLineEdit()
        ps = QHBoxLayout()
        ps.addWidget(self.prefix)
        ps.addWidget(QLabel("Suffix:"))
        ps.addWidget(self.suffix)
        g.addRow("Prefix:", ps)
        nr = QHBoxLayout()
        self.number = QCheckBox("Add numbers")
        self.start = QSpinBox()
        self.start.setRange(0, 99999)
        self.start.setValue(1)
        self.digits = QSpinBox()
        self.digits.setRange(1, 6)
        self.digits.setValue(2)
        self.num_pos = QComboBox()
        self.num_pos.addItems(["before name", "after name", "replace name"])
        for w in (self.number, QLabel("start"), self.start, QLabel("digits"), self.digits, self.num_pos):
            nr.addWidget(w)
        self.case = QComboBox()
        self.case.addItems(["case unchanged", "lowercase", "UPPERCASE", "Title Case"])
        nr.addWidget(self.case)
        self.spaces = QCheckBox("spaces → _")
        nr.addWidget(self.spaces)
        nr.addStretch()
        g.addRow("Numbering:", nr)

        for w in (self.find, self.replace, self.prefix, self.suffix):
            w.textChanged.connect(self.preview)
        for w in (self.start, self.digits):
            w.valueChanged.connect(self.preview)
        for w in (self.num_pos, self.case):
            w.currentIndexChanged.connect(self.preview)
        for w in (self.number, self.spaces):
            w.toggled.connect(self.preview)

        row = QHBoxLayout()
        row.addWidget(button("Add PDFs…", self.browse))
        row.addWidget(button("▲ Up", lambda: self.shift(-1)))
        row.addWidget(button("▼ Down", lambda: self.shift(1)))
        row.addWidget(button("Remove", self.remove))
        row.addWidget(button("Clear", self.clear))
        row.addWidget(button("Reset names", self.reset))
        row.addStretch()
        row.addWidget(button("Rename files", self.apply, primary=True))

        lay = QVBoxLayout(self)
        lay.addWidget(QLabel("Double-click a name in the <b>New name</b> column to type it, "
                             "or use the batch options below. The .pdf extension is kept automatically."))
        lay.addWidget(self.table, 1)
        lay.addWidget(batch)
        lay.addLayout(row)

    def browse(self):
        paths, _ = QFileDialog.getOpenFileNames(self, "Add PDFs", "", "PDF files (*.pdf)")
        if paths:
            self.add_files(paths)

    def set_row(self, r, path, new_stem=None):
        stem = os.path.splitext(os.path.basename(path))[0]
        cur = QTableWidgetItem(os.path.basename(path))
        cur.setFlags(cur.flags() & ~Qt.ItemIsEditable)
        cur.setToolTip(path)
        folder = QTableWidgetItem(os.path.dirname(path))
        folder.setFlags(folder.flags() & ~Qt.ItemIsEditable)
        status = QTableWidgetItem("")
        status.setFlags(status.flags() & ~Qt.ItemIsEditable)
        self.table.setItem(r, 0, cur)
        self.table.setItem(r, 1, QTableWidgetItem(new_stem if new_stem is not None else stem))
        self.table.setItem(r, 2, folder)
        self.table.setItem(r, 3, status)

    def add_files(self, paths):
        for p in collect_pdfs(paths):
            if p in self.paths:
                continue
            self.paths.append(p)
            r = self.table.rowCount()
            self.table.insertRow(r)
            self.set_row(r, p)
        self.preview()

    def batch_active(self):
        return any([self.find.text(), self.prefix.text(), self.suffix.text(), self.number.isChecked(),
                    self.case.currentIndex(), self.spaces.isChecked()])

    def preview(self, *_):
        if not self.batch_active():
            return
        for r, p in enumerate(self.paths):
            stem = os.path.splitext(os.path.basename(p))[0]
            if self.find.text():
                stem = stem.replace(self.find.text(), self.replace.text())
            case = self.case.currentIndex()
            stem = [stem, stem.lower(), stem.upper(), stem.title()][case]
            stem = f"{self.prefix.text()}{stem}{self.suffix.text()}"
            if self.number.isChecked():
                num = str(self.start.value() + r).zfill(self.digits.value())
                pos = self.num_pos.currentIndex()
                stem = [f"{num} {stem}", f"{stem} {num}", f"{self.prefix.text()}{num}{self.suffix.text()}"][pos]
            if self.spaces.isChecked():
                stem = stem.replace(" ", "_")
            self.table.item(r, 1).setText(stem)

    def reset(self):
        for w in (self.find, self.replace, self.prefix, self.suffix):
            w.blockSignals(True)
            w.clear()
            w.blockSignals(False)
        self.number.setChecked(False)
        self.spaces.setChecked(False)
        self.case.setCurrentIndex(0)
        for r, p in enumerate(self.paths):
            self.table.item(r, 1).setText(os.path.splitext(os.path.basename(p))[0])
            self.table.item(r, 3).setText("")

    def shift(self, d):
        rows = self.table.selected_rows()
        if len(rows) != 1:
            return
        r, t = rows[0], rows[0] + d
        if not 0 <= t < len(self.paths):
            return
        new_names = [self.table.item(i, 1).text() for i in range(len(self.paths))]
        self.paths[r], self.paths[t] = self.paths[t], self.paths[r]
        new_names[r], new_names[t] = new_names[t], new_names[r]
        for i in (r, t):
            self.set_row(i, self.paths[i], new_names[i])
        self.preview()
        self.table.selectRow(t)

    def remove(self):
        for r in reversed(self.table.selected_rows()):
            self.table.removeRow(r)
            del self.paths[r]
        self.preview()

    def clear(self):
        self.table.setRowCount(0)
        self.paths.clear()

    def apply(self):
        if not self.paths:
            QMessageBox.information(self, APP_NAME, "Add some PDF files first.")
            return
        plan, errors = [], []
        targets = set()
        for r, src in enumerate(self.paths):
            stem = self.table.item(r, 1).text().strip()
            if stem.lower().endswith(".pdf"):
                stem = stem[:-4]
            if not stem or INVALID.search(stem) or stem.endswith("."):
                errors.append(f"Row {r + 1}: '{stem}' is not a valid file name")
                continue
            dest = os.path.join(os.path.dirname(src), stem + ".pdf")
            if os.path.normcase(dest) in targets:
                errors.append(f"Row {r + 1}: two files would be named '{stem}.pdf'")
                continue
            targets.add(os.path.normcase(dest))
            if dest != src:
                plan.append((r, src, dest))
        if errors:
            QMessageBox.warning(self, APP_NAME, "Please fix these first:\n\n" + "\n".join(errors))
            return
        for r, src, dest in plan:
            same_file = os.path.normcase(src) == os.path.normcase(dest)
            if os.path.exists(dest) and not same_file and os.path.normcase(dest) not in \
                    {os.path.normcase(s) for _, s, _ in plan}:
                errors.append(f"'{os.path.basename(dest)}' already exists")
        if errors:
            QMessageBox.warning(self, APP_NAME, "Can't rename:\n\n" + "\n".join(errors))
            return
        if not plan:
            QMessageBox.information(self, APP_NAME, "Nothing to rename — the names are unchanged.")
            return
        # two-phase rename so swaps (a->b, b->a) work
        staged = []
        done = 0
        for r, src, dest in plan:
            tmp = src + f".renaming{r}"
            try:
                os.rename(src, tmp)
                staged.append((r, src, tmp, dest))
            except OSError as exc:
                self.table.item(r, 3).setText(f"✗ {exc.strerror}")
        for r, src, tmp, dest in staged:
            try:
                os.rename(tmp, dest)
                self.paths[r] = dest
                done += 1
                new_stem = self.table.item(r, 1).text()
                self.set_row(r, dest, new_stem)
                self.table.item(r, 3).setText("✓ renamed")
            except OSError as exc:
                os.rename(tmp, src)
                self.table.item(r, 3).setText(f"✗ {exc.strerror}")
        QMessageBox.information(self, APP_NAME, f"Renamed {done} of {len(plan)} file(s).")


# ============================================================ main window
STYLE = """
QWidget { font-family: 'Segoe UI'; font-size: 10pt; }
QMainWindow, QTabWidget::pane { background: #F5F7FB; }
QTabWidget::pane { border: none; }
QTabBar::tab { padding: 10px 22px; margin-right: 2px; background: #E4E8F0; color: #44506A;
               border-top-left-radius: 8px; border-top-right-radius: 8px; font-weight: 600; }
QTabBar::tab:selected { background: #FFFFFF; color: #1B2333; }
QListWidget, QTableWidget { background: #FFFFFF; border: 1px solid #DDE2EC; border-radius: 8px; }
QListWidget#pageGrid { background: #EEF1F7; }
QListWidget#pageGrid::item { border-radius: 8px; }
QListWidget#pageGrid::item:selected { background: #C9D8FF; }
QListWidget::item { padding: 4px; }
QPushButton { padding: 6px 12px; border: 1px solid #CDD3DF; border-radius: 6px; background: #FFFFFF; }
QPushButton:hover { background: #EEF2FF; border-color: #4F7CFF; }
QPushButton#primary { background: #4F7CFF; color: white; border: none; font-weight: 600; padding: 8px 18px; }
QPushButton#primary:hover { background: #3A66E8; }
QGroupBox { border: 1px solid #DDE2EC; border-radius: 8px; margin-top: 12px; padding-top: 10px; background: #FFFFFF; }
QGroupBox::title { subcontrol-origin: margin; left: 10px; padding: 0 4px; color: #44506A; font-weight: 600; }
QLineEdit, QComboBox, QSpinBox { padding: 4px 6px; border: 1px solid #CDD3DF; border-radius: 5px; background: white; }
"""


class MainWindow(QMainWindow):
    def __init__(self, files):
        super().__init__()
        self.setWindowTitle(APP_NAME)
        self.setWindowIcon(make_app_icon())
        self.resize(1250, 820)
        tabs = QTabWidget()
        self.organize = OrganizeTab()
        tabs.addTab(self.organize, "  Organize pages  ")
        tabs.addTab(MergeTab(self.organize, tabs), "  Merge files  ")
        tabs.addTab(CompressTab(), "  Compress  ")
        tabs.addTab(RenameTab(), "  Rename  ")
        for w in (tabs, self):
            w.setContentsMargins(6, 6, 6, 6)
        self.setCentralWidget(tabs)
        if files:
            self.organize.add_files(files)


def main():
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setStyle("Fusion")
    app.setStyleSheet(STYLE)
    app.setWindowIcon(make_app_icon())
    win = MainWindow(sys.argv[1:])
    win.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    if "--make-icon" in sys.argv:
        _app = QApplication(sys.argv)
        make_app_icon().pixmap(256, 256).save(sys.argv[-1], "ICO")
        sys.exit(0)
    main()
