\
# nft_gui.py
# A desktop NFT generator with a clean GUI.
# Features:
# - Add/remove/reorder layers (bottom -> top)
# - Add images per layer (PNG/WebP), edit display name + rarity weight (%)
# - Live calculation of max unique combinations
# - Weighted sampling with uniqueness guarantee (no duplicate trait combos)
# - Generate PNGs and ERC-721 style metadata JSON
# - Save/Load project config (.json)
#
# Usage:
#   pip install PySide6 Pillow
#   python nft_gui.py
#
# Windows tip: Use "Python (64-bit)" from Microsoft Store or python.org installer.
# Assets should be transparent PNGs sized to your final canvas, or they'll be resized.

from __future__ import annotations
from dataclasses import dataclass, field, asdict
from typing import List, Tuple
from pathlib import Path
import json, os, random, hashlib

from PIL import Image

from PySide6.QtWidgets import (
    QApplication, QWidget, QVBoxLayout, QHBoxLayout, QListWidget, QListWidgetItem,
    QPushButton, QFileDialog, QLabel, QLineEdit, QTableWidget, QTableWidgetItem,
    QHeaderView, QMessageBox, QProgressBar, QSpinBox, QFormLayout, QSplitter,
    QAbstractItemView, QCheckBox
)
from PySide6.QtGui import QPixmap, QIcon
from PySide6.QtCore import Qt, QThread, Signal, QSize

@dataclass
class Item:
    path: str
    name: str
    weight: float = 1.0

@dataclass
class Layer:
    name: str
    items: List[Item] = field(default_factory=list)

@dataclass
class Project:
    width: int = 1024
    height: int = 1024
    enable_rarity: bool = True
    layers: List[Layer] = field(default_factory=list)

    def max_unique(self) -> int:
        total = 1
        for layer in self.layers:
            n = len(layer.items)
            if n == 0:
                return 0
            total *= n
        return total

    def counts(self) -> List[int]:
        return [len(layer.items) for layer in self.layers]

    def to_json(self) -> str:
        return json.dumps({
            "width": self.width,
            "height": self.height,
            "enable_rarity": self.enable_rarity,
            "layers": [
                {"name": l.name, "items": [asdict(i) for i in l.items]}
                for l in self.layers
            ],
        }, indent=2, ensure_ascii=False)

    @staticmethod
    def from_json(text: str) -> 'Project':
        data = json.loads(text)
        proj = Project(width=data.get("width", 1024),
                       height=data.get("height", 1024),
                       enable_rarity=data.get("enable_rarity", True))
        for l in data.get("layers", []):
            layer = Layer(name=l["name"])
            for it in l.get("items", []):
                layer.items.append(Item(path=it["path"], name=it.get("name") or Path(it["path"]).stem, weight=float(it.get("weight", 1))))
            proj.layers.append(layer)
        return proj

def choose_weighted(items: List[Item]) -> Item:
    total_weight = sum(max(0.0, it.weight) for it in items)
    if total_weight <= 0:
        return random.choice(items)
    r = random.random() * total_weight
    acc = 0.0
    for it in items:
        acc += max(0.0, it.weight)
        if r <= acc:
            return it
    return items[-1]

def composite_images(paths: List[str], size: Tuple[int, int]) -> Image.Image:
    base = Image.new("RGBA", size, (0, 0, 0, 0))
    for p in paths:
        layer_img = Image.open(p).convert("RGBA")
        if layer_img.size != size:
            layer_img = layer_img.resize(size, Image.LANCZOS)
        base.alpha_composite(layer_img)
    return base

class GeneratorThread(QThread):
    progress = Signal(int, int)  # current, total
    finished_ok = Signal(str)    # output_dir
    error = Signal(str)

    def __init__(self, project: Project, supply: int, out_dir: str, collection_name: str, description: str, base_external_url: str, parent=None):
        super().__init__(parent)
        self.project = project
        self.supply = supply
        self.out_dir = out_dir
        self.collection_name = collection_name
        self.description = description
        self.base_external_url = base_external_url

    def run(self):
        try:
            os.makedirs(os.path.join(self.out_dir, "images"), exist_ok=True)
            os.makedirs(os.path.join(self.out_dir, "metadata"), exist_ok=True)

            size = (self.project.width, self.project.height)
            seen = set()
            provenance = []

            max_possible = self.project.max_unique()
            target = min(self.supply, max_possible)

            retries_limit = target * 50 if target > 0 else 1000
            retries = 0
            generated = 0
            token_id = 1

            while generated < target and retries < retries_limit:
                picks: List[tuple[str, Item]] = []
                for layer in self.project.layers:
                    item = choose_weighted(layer.items) if self.project.enable_rarity else random.choice(layer.items)
                    picks.append((layer.name, item))

                traits_key = "|".join(f"{ln}:{it.name}" for ln, it in picks)
                traits_hash = hashlib.sha256(traits_key.encode("utf-8")).hexdigest()
                if traits_hash in seen:
                    retries += 1
                    continue
                seen.add(traits_hash)

                img_paths = [it.path for _, it in picks]
                img = composite_images(img_paths, size)
                img_path = os.path.join(self.out_dir, "images", f"{token_id}.png")
                img.save(img_path, "PNG")

                with open(img_path, "rb") as f:
                    image_hash = hashlib.sha256(f.read()).hexdigest()
                provenance.append({"tokenId": token_id, "imageHash": image_hash, "traitsHash": traits_hash})

                attributes = [{"trait_type": ln, "value": it.name} for ln, it in picks]
                metadata = {
                    "name": f"{self.collection_name} #{token_id}",
                    "description": self.description,
                    "image": f"ipfs://REPLACE_IMAGES_CID/{token_id}.png",
                    "external_url": f"{self.base_external_url}/nft/{token_id}".rstrip("/"),
                    "attributes": attributes
                }
                meta_path = os.path.join(self.out_dir, "metadata", f"{token_id}.json")
                with open(meta_path, "w", encoding="utf-8") as f:
                    json.dump(metadata, f, ensure_ascii=False, indent=2)

                generated += 1
                self.progress.emit(generated, target)
                token_id += 1

            prov_path = os.path.join(self.out_dir, "_provenance.json")
            with open(prov_path, "w", encoding="utf-8") as f:
                json.dump({"editionSize": generated, "provenance": provenance}, f, ensure_ascii=False, indent=2)

            if generated < target:
                self.error.emit(f"Stopped early after {generated} unique images (max combinations likely reached).")
            self.finished_ok.emit(self.out_dir)
        except Exception as e:
            self.error.emit(str(e))

class NFTGui(QWidget):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("NFT Generator — Saif Edition")
        self.resize(1200, 720)

        self.project = Project()

        main = QHBoxLayout(self)

        splitter = QSplitter(self)
        main.addWidget(splitter)

        # Left panel: Layers list + buttons
        left = QWidget()
        left_layout = QVBoxLayout(left)

        self.layers_list = QListWidget()
        self.layers_list.currentRowChanged.connect(self.on_layer_selected)
        left_layout.addWidget(QLabel("Layers (bottom ➜ top)"))
        left_layout.addWidget(self.layers_list)

        btns_layout = QHBoxLayout()
        btn_add_layer = QPushButton("Add Layer")
        btn_add_layer.clicked.connect(self.add_layer)
        btn_rename_layer = QPushButton("Rename")
        btn_rename_layer.clicked.connect(self.rename_layer)
        btn_del_layer = QPushButton("Delete")
        btn_del_layer.clicked.connect(self.delete_layer)
        btn_up = QPushButton("↑")
        btn_up.clicked.connect(lambda: self.move_layer(-1))
        btn_down = QPushButton("↓")
        btn_down.clicked.connect(lambda: self.move_layer(1))
        btns_layout.addWidget(btn_add_layer)
        btns_layout.addWidget(btn_rename_layer)
        btns_layout.addWidget(btn_del_layer)
        btns_layout.addWidget(btn_up)
        btns_layout.addWidget(btn_down)
        left_layout.addLayout(btns_layout)

        # Save/Load project
        io_layout = QHBoxLayout()
        btn_save = QPushButton("Save Project")
        btn_save.clicked.connect(self.save_project)
        btn_load = QPushButton("Load Project")
        btn_load.clicked.connect(self.load_project)
        io_layout.addWidget(btn_save)
        io_layout.addWidget(btn_load)
        left_layout.addLayout(io_layout)

        # Center/right: Items table + controls
        right = QWidget()
        right_layout = QVBoxLayout(right)

        self.layer_title = QLabel("Layer: —")
        right_layout.addWidget(self.layer_title)

        self.table = QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels(["Image", "Name", "Weight (%)"])
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        right_layout.addWidget(self.table)

        item_btns = QHBoxLayout()
        btn_add_items = QPushButton("Add Images")
        btn_add_items.clicked.connect(self.add_items_to_layer)
        btn_remove_item = QPushButton("Remove Selected")
        btn_remove_item.clicked.connect(self.remove_selected_items)
        item_btns.addWidget(btn_add_items)
        item_btns.addWidget(btn_remove_item)
        right_layout.addLayout(item_btns)

        # Config + Generate
        form = QFormLayout()
        self.width_spin = QSpinBox(); self.width_spin.setRange(128, 8192); self.width_spin.setValue(self.project.width)
        self.height_spin = QSpinBox(); self.height_spin.setRange(128, 8192); self.height_spin.setValue(self.project.height)
        self.enable_rarity = QCheckBox("Enable rarity weights"); self.enable_rarity.setChecked(True)
        self.collection_name = QLineEdit("Saif Collection")
        self.description = QLineEdit("Generative collection")
        self.external_url = QLineEdit("https://example.com")

        form.addRow("Width", self.width_spin)
        form.addRow("Height", self.height_spin)
        form.addRow("", self.enable_rarity)
        form.addRow("Collection Name", self.collection_name)
        form.addRow("Description", self.description)
        form.addRow("External URL", self.external_url)

        right_layout.addLayout(form)

        gen_layout = QHBoxLayout()
        self.supply_spin = QSpinBox(); self.supply_spin.setRange(1, 999999); self.supply_spin.setValue(50)
        self.max_label = QLabel("Max unique: 0")
        self.out_btn = QPushButton("Choose Output Folder")
        self.out_btn.clicked.connect(self.choose_out_folder)
        self.out_dir = QLineEdit(); self.out_dir.setPlaceholderText("Output folder...")
        self.generate_btn = QPushButton("Generate")
        self.generate_btn.clicked.connect(self.generate)
        gen_layout.addWidget(QLabel("Supply"))
        gen_layout.addWidget(self.supply_spin)
        gen_layout.addWidget(self.max_label)
        gen_layout.addWidget(self.out_btn)
        gen_layout.addWidget(self.out_dir, 1)
        gen_layout.addWidget(self.generate_btn)
        right_layout.addLayout(gen_layout)

        self.progress = QProgressBar(); self.progress.setValue(0)
        right_layout.addWidget(self.progress)

        splitter.addWidget(left)
        splitter.addWidget(right)
        splitter.setSizes([300, 900])

        self.refresh_layers()
        self.update_max_label()

    # ===== Layer operations =====
    def add_layer(self):
        # lightweight name input via file dialog name hack
        name, _ = QFileDialog.getSaveFileName(self, "Name your layer (type a name and Cancel)", "", "")
        layer_name = Path(name).name if name else f"Layer {len(self.project.layers)+1}"
        self.project.layers.append(Layer(layer_name))
        self.refresh_layers()

    def rename_layer(self):
        row = self.layers_list.currentRow()
        if row < 0: return
        name, _ = QFileDialog.getSaveFileName(self, "New layer name (type then Cancel)", "", "")
        if name:
            self.project.layers[row].name = Path(name).name
            self.refresh_layers()

    def delete_layer(self):
        row = self.layers_list.currentRow()
        if row < 0: return
        del self.project.layers[row]
        self.refresh_layers()

    def move_layer(self, delta: int):
        row = self.layers_list.currentRow()
        if row < 0: return
        new = row + delta
        if 0 <= new < len(self.project.layers):
            self.project.layers[row], self.project.layers[new] = self.project.layers[new], self.project.layers[row]
        self.refresh_layers()
        self.layers_list.setCurrentRow(new)

    def refresh_layers(self):
        self.layers_list.clear()
        for l in self.project.layers:
            self.layers_list.addItem(QListWidgetItem(l.name))
        if self.project.layers and self.layers_list.currentRow() < 0:
            self.layers_list.setCurrentRow(0)
        self.update_max_label()

    def on_layer_selected(self, row: int):
        self.populate_items_table()

    def populate_items_table(self):
        self.table.blockSignals(True)
        self.table.setRowCount(0)
        row = self.layers_list.currentRow()
        if row < 0 or row >= len(self.project.layers):
            self.layer_title.setText("Layer: —")
            self.table.blockSignals(False)
            return
        layer = self.project.layers[row]
        self.layer_title.setText(f"Layer: {layer.name}")
        self.table.setRowCount(len(layer.items))
        for i, it in enumerate(layer.items):
            icon_item = QTableWidgetItem()
            if os.path.exists(it.path):
                pix = QPixmap(it.path)
                if not pix.isNull():
                    icon_item.setIcon(QIcon(pix.scaled(QSize(64, 64), Qt.KeepAspectRatio, Qt.SmoothTransformation)))
            self.table.setItem(i, 0, icon_item)

            name_item = QTableWidgetItem(it.name)
            self.table.setItem(i, 1, name_item)

            weight_item = QTableWidgetItem(str(it.weight))
            self.table.setItem(i, 2, weight_item)
        self.table.blockSignals(False)
        self.table.itemChanged.connect(self.on_item_changed)
        self.update_max_label()

    def on_item_changed(self, item: QTableWidgetItem):
        row = self.layers_list.currentRow()
        if row < 0: return
        layer = self.project.layers[row]
        r = item.row(); c = item.column()
        if r < 0 or r >= len(layer.items): return
        if c == 1:
            layer.items[r].name = self.table.item(r, c).text()
        elif c == 2:
            try:
                layer.items[r].weight = float(self.table.item(r, c).text())
            except ValueError:
                layer.items[r].weight = 1.0
                self.table.item(r, c).setText("1.0")
        self.update_max_label()

    def add_items_to_layer(self):
        row = self.layers_list.currentRow()
        if row < 0: return
        files, _ = QFileDialog.getOpenFileNames(self, "Add images", "", "Images (*.png *.webp)")
        for f in files:
            self.project.layers[row].items.append(Item(path=f, name=Path(f).stem, weight=1.0))
        self.populate_items_table()

    def remove_selected_items(self):
        row = self.layers_list.currentRow()
        if row < 0: return
        layer = self.project.layers[row]
        selected = sorted({i.row() for i in self.table.selectedIndexes()}, reverse=True)
        for idx in selected:
            if 0 <= idx < len(layer.items):
                del layer.items[idx]
        self.populate_items_table()

    def save_project(self):
        self.sync_project_fields()
        path, _ = QFileDialog.getSaveFileName(self, "Save Project", "", "JSON (*.json)")
        if not path: return
        with open(path, "w", encoding="utf-8") as f:
            f.write(self.project.to_json())
        QMessageBox.information(self, "Saved", "Project saved.")

    def load_project(self):
        path, _ = QFileDialog.getOpenFileName(self, "Load Project", "", "JSON (*.json)")
        if not path: return
        with open(path, "r", encoding="utf-8") as f:
            self.project = Project.from_json(f.read())
        self.width_spin.setValue(self.project.width)
        self.height_spin.setValue(self.project.height)
        self.enable_rarity.setChecked(self.project.enable_rarity)
        self.refresh_layers()
        self.populate_items_table()
        QMessageBox.information(self, "Loaded", "Project loaded.")

    def sync_project_fields(self):
        self.project.width = self.width_spin.value()
        self.project.height = self.height_spin.value()
        self.project.enable_rarity = self.enable_rarity.isChecked()
        row = self.layers_list.currentRow()
        if 0 <= row < len(self.project.layers):
            layer = self.project.layers[row]
            for r in range(self.table.rowCount()):
                name_item = self.table.item(r, 1)
                weight_item = self.table.item(r, 2)
                if name_item: layer.items[r].name = name_item.text()
                if weight_item:
                    try: layer.items[r].weight = float(weight_item.text())
                    except ValueError: layer.items[r].weight = 1.0

    def update_max_label(self):
        counts = self.project.counts()
        max_unique = self.project.max_unique()
        if counts:
            expression = " × ".join(str(c) for c in counts)
            self.max_label.setText(f"Max unique: {max_unique:,}  ({expression})")
            self.max_label.setToolTip(
                "This is the total number of possible unique NFTs. "
                "It is calculated by multiplying the number of items in each layer: "
                f"{expression} = {max_unique:,}"
            )
        else:
            self.max_label.setText("Max unique: 0")
            self.max_label.setToolTip("")

    def choose_out_folder(self):
        d = QFileDialog.getExistingDirectory(self, "Select Output Folder")
        if d: self.out_dir.setText(d)

    def generate(self):
        self.sync_project_fields()
        if not self.project.layers or any(len(l.items)==0 for l in self.project.layers):
            QMessageBox.warning(self, "Missing data", "Add layers and images first.")
            return
        outdir = self.out_dir.text().strip()
        if not outdir:
            QMessageBox.warning(self, "Output", "Choose an output folder.")
            return
        supply = int(self.supply_spin.value())
        self.generate_btn.setEnabled(False)

        self.worker = GeneratorThread(
            project=self.project,
            supply=supply,
            out_dir=outdir,
            collection_name=self.collection_name.text(),
            description=self.description.text(),
            base_external_url=self.external_url.text(),
        )
        self.worker.progress.connect(self.on_progress)
        self.worker.finished_ok.connect(self.on_done)
        self.worker.error.connect(self.on_error)
        self.worker.start()

    def on_progress(self, current: int, total: int):
        self.progress.setMaximum(total if total > 0 else 1)
        self.progress.setValue(current)

    def on_done(self, out_dir: str):
        self.generate_btn.setEnabled(True)
        QMessageBox.information(self, "Done", f"Images and metadata saved in:\n{out_dir}")

    def on_error(self, msg: str):
        self.generate_btn.setEnabled(True)
        QMessageBox.warning(self, "Notice", msg)

def main():
    app = QApplication([])
    w = NFTGui()
    w.show()
    app.exec()

if __name__ == "__main__":
    main()
