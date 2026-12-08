"""Interactive exemption picker shown when a new region cuts existing objects."""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QDialog, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
                               QListWidget, QListWidgetItem, QDialogButtonBox)


class ExemptObjectsDialog(QDialog):
    def __init__(self, parent, cut_uids, enclosed_uids, objects, profile):
        super().__init__(parent)
        self.setWindowTitle('将跨界对象设为豁免')
        self.resize(420, 320)
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel('以下对象被框边穿过。勾选要豁免的对象（保留在原父层、作为只读避让上下文），未勾选的对象将阻止创建操作区。'))
        self.list = QListWidget()
        self.list.setSelectionMode(self.list.SelectionMode.NoSelection)
        layout.addWidget(self.list)
        self._rows = []
        for uid in cut_uids:
            obj = objects.get(uid)
            name = obj.attributes.get('name', uid) if obj else uid
            kind = obj.kind if obj else 'object'
            item = QListWidgetItem(f'{name} · {kind}')
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked)
            self.list.addItem(item)
            self._rows.append((uid, item, True))
        for uid in enclosed_uids:
            if uid in cut_uids:
                continue
            obj = objects.get(uid)
            name = obj.attributes.get('name', uid) if obj else uid
            kind = obj.kind if obj else 'object'
            item = QListWidgetItem(f'{name} · {kind}（完全包含）')
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Unchecked)
            self.list.addItem(item)
            self._rows.append((uid, item, False))
        buttons = QHBoxLayout()
        self.check_cut = QPushButton('全选跨界项')
        self.check_all = QPushButton('全选')
        self.check_none = QPushButton('清空')
        buttons.addWidget(self.check_cut)
        buttons.addWidget(self.check_all)
        buttons.addWidget(self.check_none)
        layout.addLayout(buttons)
        self.check_cut.clicked.connect(self._check_cut)
        self.check_all.clicked.connect(self._check_all)
        self.check_none.clicked.connect(self._check_none)
        box = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        box.accepted.connect(self.accept)
        box.rejected.connect(self.reject)
        layout.addWidget(box)

    def _check_cut(self):
        for _, item, is_cut in self._rows:
            if is_cut:
                item.setCheckState(Qt.CheckState.Checked)

    def _check_all(self):
        for _, item, _ in self._rows:
            item.setCheckState(Qt.CheckState.Checked)

    def _check_none(self):
        for _, item, _ in self._rows:
            item.setCheckState(Qt.CheckState.Unchecked)

    def checked_uids(self):
        return [uid for uid, item, _ in self._rows if item.checkState() == Qt.CheckState.Checked]
