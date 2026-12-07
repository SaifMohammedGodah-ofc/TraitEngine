# TraitEngine — Generative NFT Studio
# A desktop NFT generator with a modern GUI.
# Features:
# - Add/remove/reorder layers (bottom -> top), import a whole folder as a layer
# - Per-trait display name + rarity weight
# - Live, animated count of max unique combinations
# - Live preview (shuffle a random combo) and live view of each NFT while generating
# - Weighted sampling with uniqueness guarantee (no duplicate trait combos)
# - Generate PNGs + ERC-721 style metadata JSON + provenance file
# - Save/Load project config (.json)
#
# Usage:
#   pip install PySide6 Pillow
#   python nft_gui_updated_math.py

from __future__ import annotations
from dataclasses import dataclass, field, asdict
from typing import List, Tuple
from pathlib import Path
import io, json, os, random, hashlib, subprocess, sys, time

from PIL import Image

from PySide6.QtWidgets import (
    QApplication, QWidget, QVBoxLayout, QHBoxLayout, QListWidget, QListWidgetItem,
    QPushButton, QFileDialog, QLabel, QLineEdit, QTableWidget, QTableWidgetItem,
    QHeaderView, QMessageBox, QProgressBar, QSpinBox, QGridLayout, QFrame,
    QAbstractItemView, QCheckBox, QInputDialog, QScrollArea, QSizePolicy
)
from PySide6.QtGui import QPixmap, QIcon, QFont
from PySide6.QtCore import Qt, QThread, Signal, QSize, QVariantAnimation, QEasingCurve, QTimer

IMG_EXT = (".png", ".webp")

# ---------------------------------------------------------------- data model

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
        return total if self.layers else 0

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
                layer.items.append(Item(path=it["path"], name=it.get("name") or Path(it["path"]).stem,
                                        weight=float(it.get("weight", 1))))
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

def pick_traits(project: Project) -> List[tuple]:
    picks = []
    for layer in project.layers:
        item = choose_weighted(layer.items) if project.enable_rarity else random.choice(layer.items)
        picks.append((layer.name, item))
    return picks

def composite_images(paths: List[str], size: Tuple[int, int]) -> Image.Image:
    base = Image.new("RGBA", size, (0, 0, 0, 0))
    for p in paths:
        layer_img = Image.open(p).convert("RGBA")
        if layer_img.size != size:
            layer_img = layer_img.resize(size, Image.LANCZOS)
        base.alpha_composite(layer_img)
    return base

def pil_to_pixmap(img: Image.Image) -> QPixmap:
    buf = io.BytesIO()
    img.save(buf, "PNG")
    pm = QPixmap()
    pm.loadFromData(buf.getvalue())
    return pm

def open_in_explorer(path: str):
    if sys.platform.startswith("win"):
        os.startfile(path)  # type: ignore[attr-defined]
    elif sys.platform == "darwin":
        subprocess.Popen(["open", path])
    else:
        subprocess.Popen(["xdg-open", path])

# ---------------------------------------------------------------- worker

class GeneratorThread(QThread):
    progress = Signal(int, int, str)   # current, total, image path
    finished_ok = Signal(str, int)     # output_dir, generated
    error = Signal(str)

    def __init__(self, project: Project, supply: int, out_dir: str, collection_name: str,
                 description: str, base_external_url: str, parent=None):
        super().__init__(parent)
        self.project = project
        self.supply = supply
        self.out_dir = out_dir
        self.collection_name = collection_name
        self.description = description
        self.base_external_url = base_external_url
        self._stop = False

    def stop(self):
        self._stop = True

    def run(self):
        try:
            os.makedirs(os.path.join(self.out_dir, "images"), exist_ok=True)
            os.makedirs(os.path.join(self.out_dir, "metadata"), exist_ok=True)

            size = (self.project.width, self.project.height)
            seen = set()
            provenance = []

            target = min(self.supply, self.project.max_unique())
            retries_limit = target * 50 if target > 0 else 1000
            retries = 0
            generated = 0
            token_id = 1

            while generated < target and retries < retries_limit and not self._stop:
                picks = pick_traits(self.project)
                traits_key = "|".join(f"{ln}:{it.name}" for ln, it in picks)
                traits_hash = hashlib.sha256(traits_key.encode("utf-8")).hexdigest()
                if traits_hash in seen:
                    retries += 1
                    continue
                seen.add(traits_hash)

                img = composite_images([it.path for _, it in picks], size)
                img_path = os.path.join(self.out_dir, "images", f"{token_id}.png")
                img.save(img_path, "PNG")

                with open(img_path, "rb") as f:
                    image_hash = hashlib.sha256(f.read()).hexdigest()
                provenance.append({"tokenId": token_id, "imageHash": image_hash, "traitsHash": traits_hash})

                metadata = {
                    "name": f"{self.collection_name} #{token_id}",
                    "description": self.description,
                    "image": f"ipfs://REPLACE_IMAGES_CID/{token_id}.png",
                    "external_url": f"{self.base_external_url.rstrip('/')}/nft/{token_id}",
                    "attributes": [{"trait_type": ln, "value": it.name} for ln, it in picks],
                }
                with open(os.path.join(self.out_dir, "metadata", f"{token_id}.json"), "w", encoding="utf-8") as f:
                    json.dump(metadata, f, ensure_ascii=False, indent=2)

                generated += 1
                self.progress.emit(generated, target, img_path)
                token_id += 1

            with open(os.path.join(self.out_dir, "_provenance.json"), "w", encoding="utf-8") as f:
                json.dump({"editionSize": generated, "provenance": provenance}, f, ensure_ascii=False, indent=2)

            if generated < target and not self._stop:
                self.error.emit(f"Stopped after {generated} unique images (max combinations likely reached).")
            self.finished_ok.emit(self.out_dir, generated)
        except Exception as e:
            self.error.emit(str(e))

# ---------------------------------------------------------------- styling

CYAN = "#00E5FF"
MAGENTA = "#FF2BD6"
BG = "#090B10"
CARD = "#10131A"
LINE = "#1E2431"
TEXT = "#E6E9EF"
MUTED = "#7C8597"

QSS = f"""
* {{ font-family: "Segoe UI", "Inter", "Helvetica Neue", sans-serif; font-size: 13px; color: {TEXT}; }}
QWidget#root {{ background: {BG}; }}
QScrollArea, QScrollArea > QWidget > QWidget {{ background: transparent; border: none; }}
QFrame[card="true"] {{ background: {CARD}; border: 1px solid {LINE}; border-radius: 16px; }}
QLabel {{ background: transparent; }}
QLabel[role="h"] {{ font-size: 11px; font-weight: 700; letter-spacing: 2px; color: {MUTED}; }}
QLabel[role="title"] {{ font-size: 20px; font-weight: 700; }}
QLabel[role="muted"] {{ color: {MUTED}; }}
QLabel[role="badge"] {{ background: #1A2030; color: {CYAN}; border-radius: 9px; padding: 2px 9px;
                        font-size: 11px; font-weight: 700; }}
QLabel[role="stat"] {{ font-family: "Cascadia Mono", "Consolas", monospace; font-size: 30px; font-weight: 800; color: {CYAN}; }}
QLabel[role="chip"] {{ background: #161B26; border: 1px solid {LINE}; border-radius: 10px; padding: 3px 9px;
                       font-size: 11px; color: #C9D1E0; }}

QPushButton {{ background: #171C27; border: 1px solid #262D3D; border-radius: 10px; padding: 8px 14px; font-weight: 600; }}
QPushButton:hover {{ border-color: {CYAN}; background: #1B2230; }}
QPushButton:pressed {{ background: #0F141D; }}
QPushButton:disabled {{ color: #4B5263; border-color: #1C212C; }}
QPushButton[ghost="true"] {{ background: transparent; border: 1px solid transparent; color: {MUTED}; padding: 6px 10px; }}
QPushButton[ghost="true"]:hover {{ color: {TEXT}; border-color: #262D3D; background: #141925; }}
QPushButton#primary {{
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 {CYAN}, stop:1 {MAGENTA});
    color: #05060A; border: none; border-radius: 12px; padding: 12px; font-size: 15px; font-weight: 800; letter-spacing: 1px;
}}
QPushButton#primary:hover {{ background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #5CF0FF, stop:1 #FF6BE3); }}
QPushButton#primary:disabled {{ background: #1D2330; color: {MUTED}; }}

QLineEdit, QSpinBox {{ background: #0B0E14; border: 1px solid #232A38; border-radius: 9px; padding: 8px 10px;
                       selection-background-color: {CYAN}; selection-color: #000; }}
QLineEdit:focus, QSpinBox:focus {{ border-color: {CYAN}; }}
QSpinBox::up-button, QSpinBox::down-button {{ width: 0; border: none; }}

QCheckBox {{ spacing: 10px; }}
QCheckBox::indicator {{ width: 36px; height: 20px; border-radius: 10px; background: #232A38; }}
QCheckBox::indicator:checked {{ background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 {CYAN}, stop:1 {MAGENTA}); }}

QListWidget {{ background: transparent; border: none; outline: none; }}
QListWidget::item {{ border-radius: 10px; margin: 2px 0; }}
QListWidget::item:hover {{ background: #151A25; }}
QListWidget::item:selected {{ background: rgba(0, 229, 255, 0.10); border: 1px solid rgba(0, 229, 255, 0.45); }}

QTableWidget {{ background: transparent; border: none; gridline-color: transparent; outline: none;
                alternate-background-color: #0D1017; selection-background-color: rgba(0, 229, 255, 0.12); }}
QTableWidget::item {{ padding: 6px; border: none; }}
QTableWidget::item:selected {{ color: {TEXT}; }}
QHeaderView {{ background: {CARD}; border: none; }}
QHeaderView::section {{ background: {CARD}; color: {MUTED}; border: none; border-bottom: 1px solid {LINE};
                        padding: 8px 6px; font-size: 11px; font-weight: 700; letter-spacing: 1px; }}
QTableCornerButton::section {{ background: {CARD}; border: none; }}

QProgressBar {{ background: #161B26; border: none; border-radius: 6px; height: 12px; text-align: center; color: transparent; }}
QProgressBar::chunk {{ border-radius: 6px;
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 {CYAN}, stop:1 {MAGENTA}); }}

QScrollBar:vertical {{ background: transparent; width: 8px; margin: 4px; }}
QScrollBar::handle:vertical {{ background: #2A3142; border-radius: 4px; min-height: 30px; }}
QScrollBar::handle:vertical:hover {{ background: {CYAN}; }}
QScrollBar::add-line, QScrollBar::sub-line, QScrollBar::add-page, QScrollBar::sub-page {{ height: 0; background: none; }}
QScrollBar:horizontal {{ height: 0; }}
QToolTip {{ background: {CARD}; color: {TEXT}; border: 1px solid {CYAN}; padding: 6px; border-radius: 6px; }}
QMessageBox, QInputDialog {{ background: {CARD}; }}
"""

def card() -> QFrame:
    f = QFrame()
    f.setProperty("card", True)
    return f

def label(text: str, role: str = "") -> QLabel:
    l = QLabel(text)
    if role:
        l.setProperty("role", role)
    return l

def ghost(text: str, tip: str = "") -> QPushButton:
    b = QPushButton(text)
    b.setProperty("ghost", True)
    b.setCursor(Qt.PointingHandCursor)
    if tip:
        b.setToolTip(tip)
    return b

# ---------------------------------------------------------------- main window

class NFTGui(QWidget):
    def __init__(self):
        super().__init__()
        self.setObjectName("root")
        self.setWindowTitle("TraitEngine — Generative NFT Studio")
        self.resize(1440, 880)
        self.project = Project()
        self.worker: GeneratorThread | None = None
        self.icon_cache: dict[str, QIcon] = {}
        self.shown_max = 0
        self.gen_started = 0.0
        self.last_out = ""

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 12, 18, 14)
        root.setSpacing(12)
        root.addLayout(self._build_header())

        body = QHBoxLayout()
        body.setSpacing(14)
        body.addWidget(self._build_layers_panel(), 0)
        center = QVBoxLayout(); center.setSpacing(16)
        center.addWidget(self._build_traits_panel(), 1)
        center.addWidget(self._build_collection_card(), 0)
        body.addLayout(center, 1)
        body.addWidget(self._build_side_panel(), 0)
        root.addLayout(body, 1)

        self.count_anim = QVariantAnimation(self)
        self.count_anim.setDuration(1400)
        self.count_anim.setEasingCurve(QEasingCurve.OutCubic)
        self.count_anim.valueChanged.connect(lambda v: self.stat_value.setText(f"{int(v):,}"))

        self.refresh_layers()
        self.update_stats()

    # ---------- header
    def _build_header(self):
        h = QHBoxLayout()
        logo = QLabel(f'<span style="font-size:24px;font-weight:800;letter-spacing:3px;color:{TEXT}">TRAIT</span>'
                      f'<span style="font-size:24px;font-weight:800;letter-spacing:3px;color:{CYAN}">ENGINE</span>')
        sub = label("Generative NFT studio  ·  100% offline  ·  no limits", "muted")
        col = QVBoxLayout(); col.setSpacing(0)
        col.addWidget(logo); col.addWidget(sub)
        h.addLayout(col)
        h.addStretch(1)
        self.toast = label("", "muted")
        h.addWidget(self.toast)
        h.addSpacing(12)
        btn_load = QPushButton("Load Project"); btn_load.clicked.connect(self.load_project)
        btn_save = QPushButton("Save Project"); btn_save.clicked.connect(self.save_project)
        for b in (btn_load, btn_save):
            b.setCursor(Qt.PointingHandCursor)
            h.addWidget(b)
        return h

    # ---------- left: layers
    def _build_layers_panel(self):
        c = card(); c.setFixedWidth(290)
        v = QVBoxLayout(c); v.setContentsMargins(16, 16, 16, 16); v.setSpacing(10)
        top = QHBoxLayout()
        top.addWidget(label("LAYERS", "h"))
        top.addStretch(1)
        top.addWidget(label("bottom → top", "muted"))
        v.addLayout(top)

        self.layers_list = QListWidget()
        self.layers_list.currentRowChanged.connect(self.on_layer_selected)
        v.addWidget(self.layers_list, 1)

        row1 = QHBoxLayout(); row1.setSpacing(8)
        b_add = QPushButton("+ Layer"); b_add.clicked.connect(self.add_layer)
        b_folder = QPushButton("+ From Folder"); b_folder.clicked.connect(self.add_layer_from_folder)
        b_folder.setToolTip("Create a layer from every PNG/WebP in a folder")
        row1.addWidget(b_add); row1.addWidget(b_folder)
        v.addLayout(row1)

        row2 = QHBoxLayout(); row2.setSpacing(2)
        b_ren = ghost("Rename"); b_ren.clicked.connect(self.rename_layer)
        b_del = ghost("Delete"); b_del.clicked.connect(self.delete_layer)
        b_up = ghost("▲", "Move layer up the stack"); b_up.clicked.connect(lambda: self.move_layer(-1))
        b_dn = ghost("▼", "Move layer down the stack"); b_dn.clicked.connect(lambda: self.move_layer(1))
        for b in (b_ren, b_del): row2.addWidget(b)
        row2.addStretch(1)
        row2.addWidget(b_up); row2.addWidget(b_dn)
        v.addLayout(row2)
        return c

    # ---------- center: traits
    def _build_traits_panel(self):
        c = card()
        v = QVBoxLayout(c); v.setContentsMargins(18, 16, 18, 16); v.setSpacing(10)
        top = QHBoxLayout()
        col = QVBoxLayout(); col.setSpacing(2)
        col.addWidget(label("TRAITS", "h"))
        self.layer_title = label("Select a layer", "title")
        col.addWidget(self.layer_title)
        top.addLayout(col)
        top.addStretch(1)
        b_add = QPushButton("+ Add Images"); b_add.clicked.connect(self.add_items_to_layer)
        b_rm = ghost("Remove Selected"); b_rm.clicked.connect(self.remove_selected_items)
        top.addWidget(b_rm); top.addWidget(b_add)
        v.addLayout(top)

        self.table = QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels(["TRAIT", "NAME", "WEIGHT"])
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.Fixed); self.table.setColumnWidth(0, 96)
        hh.setSectionResizeMode(1, QHeaderView.Stretch)
        hh.setSectionResizeMode(2, QHeaderView.Fixed); self.table.setColumnWidth(2, 110)
        hh.setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(76)
        self.table.setIconSize(QSize(72, 72))
        self.table.setShowGrid(False)
        self.table.setAlternatingRowColors(True)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.table.itemChanged.connect(self.on_item_changed)
        v.addWidget(self.table, 1)
        self.empty_hint = label("Add a layer, then drop in transparent PNGs — or Load Project.", "muted")
        self.empty_hint.setAlignment(Qt.AlignCenter)
        v.addWidget(self.empty_hint)
        return c

    def _build_collection_card(self):
        cc = card(); g = QGridLayout(cc); g.setContentsMargins(18, 14, 18, 14); g.setHorizontalSpacing(12); g.setVerticalSpacing(8)
        g.addWidget(label("COLLECTION", "h"), 0, 0, 1, 4)
        self.collection_name = QLineEdit("TraitEngine Genesis")
        self.description = QLineEdit("Generative collection")
        self.external_url = QLineEdit("https://example.com")
        self.width_spin = QSpinBox(); self.width_spin.setRange(128, 8192); self.width_spin.setValue(1024)
        self.height_spin = QSpinBox(); self.height_spin.setRange(128, 8192); self.height_spin.setValue(1024)
        self.enable_rarity = QCheckBox("Rarity weights"); self.enable_rarity.setChecked(True)
        self.enable_rarity.setCursor(Qt.PointingHandCursor)
        g.addWidget(label("Name", "muted"), 1, 0); g.addWidget(self.collection_name, 1, 1)
        g.addWidget(label("Description", "muted"), 1, 2); g.addWidget(self.description, 1, 3)
        g.addWidget(label("URL", "muted"), 2, 0); g.addWidget(self.external_url, 2, 1)
        sz = QHBoxLayout(); sz.setSpacing(6)
        sz.addWidget(self.width_spin); sz.addWidget(label("×", "muted")); sz.addWidget(self.height_spin)
        sz.addSpacing(14); sz.addWidget(self.enable_rarity); sz.addStretch(1)
        g.addWidget(label("Size", "muted"), 2, 2); g.addLayout(sz, 2, 3)
        out_row = QHBoxLayout(); out_row.setSpacing(8)
        self.out_dir = QLineEdit(); self.out_dir.setPlaceholderText("Where the NFTs go…")
        b_out = QPushButton("Browse"); b_out.clicked.connect(self.choose_out_folder)
        out_row.addWidget(self.out_dir, 1); out_row.addWidget(b_out)
        g.addWidget(label("Output", "muted"), 3, 0); g.addLayout(out_row, 3, 1, 1, 3)
        g.setColumnStretch(1, 1); g.setColumnStretch(3, 1)
        
        return cc

    # ---------- right: preview, stats, generate
    def _build_side_panel(self):
        scroll = QScrollArea(); scroll.setWidgetResizable(True); scroll.setFixedWidth(372)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        inner = QWidget(); scroll.setWidget(inner)
        v = QVBoxLayout(inner); v.setContentsMargins(0, 0, 0, 0); v.setSpacing(12)

        # preview
        pc = card(); pv = QVBoxLayout(pc); pv.setContentsMargins(16, 12, 16, 12); pv.setSpacing(8)
        ph = QHBoxLayout()
        self.preview_caption = label("PREVIEW", "h")
        ph.addWidget(self.preview_caption); ph.addStretch(1)
        self.shuffle_btn = QPushButton("⟳ Shuffle"); self.shuffle_btn.clicked.connect(self.shuffle_preview)
        self.shuffle_btn.setCursor(Qt.PointingHandCursor)
        ph.addWidget(self.shuffle_btn)
        pv.addLayout(ph)
        self.preview = QLabel(); self.preview.setFixedSize(250, 250); self.preview.setAlignment(Qt.AlignCenter)
        self.preview.setStyleSheet(f"background:#0B0E14; border:1px solid {LINE}; border-radius:12px; color:{MUTED};")
        self.preview.setText("No layers yet")
        pv.addWidget(self.preview, 0, Qt.AlignHCenter)
        self.preview_traits = label("", "muted"); self.preview_traits.setWordWrap(True)
        self.preview_traits.setStyleSheet("font-size:11px;")
        pv.addWidget(self.preview_traits)
        v.addWidget(pc)

        # stats
        sc = card(); sv = QVBoxLayout(sc); sv.setContentsMargins(18, 12, 18, 12); sv.setSpacing(2)
        sv.addWidget(label("POSSIBLE UNIQUE NFTs", "h"))
        self.stat_value = label("0", "stat")
        sv.addWidget(self.stat_value)
        self.stat_formula = label("", "muted"); self.stat_formula.setWordWrap(True)
        sv.addWidget(self.stat_formula)
        v.addWidget(sc)

        # generate
        gc = card(); gv = QVBoxLayout(gc); gv.setContentsMargins(18, 12, 18, 14); gv.setSpacing(8)
        r = QHBoxLayout(); r.setSpacing(8)
        r.addWidget(label("GENERATE", "h")); r.addStretch(1)
        r.addWidget(label("Supply", "muted"))
        self.supply_spin = QSpinBox(); self.supply_spin.setRange(1, 999999); self.supply_spin.setValue(100)
        self.supply_spin.setFixedWidth(100)
        r.addWidget(self.supply_spin)
        gv.addLayout(r)
        self.generate_btn = QPushButton("GENERATE"); self.generate_btn.setObjectName("primary")
        self.generate_btn.setCursor(Qt.PointingHandCursor)
        self.generate_btn.clicked.connect(self.generate)
        gv.addWidget(self.generate_btn)
        self.progress = QProgressBar(); self.progress.setValue(0); self.progress.setFixedHeight(12)
        gv.addWidget(self.progress)
        sr = QHBoxLayout()
        self.progress_text = label("Ready", "muted")
        sr.addWidget(self.progress_text); sr.addStretch(1)
        self.open_btn = ghost("Open Folder ↗"); self.open_btn.setEnabled(False)
        self.open_btn.clicked.connect(self.open_output)
        sr.addWidget(self.open_btn)
        gv.addLayout(sr)
        v.addWidget(gc)
        v.addStretch(1)
        return scroll

    # ================================================================ helpers
    def flash(self, msg: str):
        self.toast.setText(msg)
        QTimer.singleShot(5000, lambda: self.toast.setText("") if self.toast.text() == msg else None)

    def icon_for(self, path: str) -> QIcon:
        ic = self.icon_cache.get(path)
        if ic is None:
            pix = QPixmap(path)
            ic = QIcon(pix.scaled(QSize(144, 144), Qt.KeepAspectRatio, Qt.SmoothTransformation)) if not pix.isNull() else QIcon()
            self.icon_cache[path] = ic
        return ic

    def ask_name(self, title: str, default: str = "") -> str:
        name, ok = QInputDialog.getText(self, title, "Layer name:", text=default)
        return name.strip() if ok else ""

    # ================================================================ layers
    def add_layer(self):
        name = self.ask_name("New layer", f"Layer {len(self.project.layers) + 1}")
        if not name: return
        self.project.layers.append(Layer(name))
        self.refresh_layers(select=len(self.project.layers) - 1)

    def add_layer_from_folder(self):
        d = QFileDialog.getExistingDirectory(self, "Pick a folder of trait images")
        if not d: return
        files = sorted(p for p in Path(d).iterdir() if p.suffix.lower() in IMG_EXT)
        if not files:
            self.flash("No PNG/WebP files in that folder"); return
        layer = Layer(Path(d).name, [Item(str(p), p.stem, 1.0) for p in files])
        self.project.layers.append(layer)
        self.refresh_layers(select=len(self.project.layers) - 1)
        self.flash(f"Imported {len(files)} traits into “{layer.name}”")
        self.shuffle_preview()

    def rename_layer(self):
        row = self.layers_list.currentRow()
        if row < 0: return
        name = self.ask_name("Rename layer", self.project.layers[row].name)
        if name:
            self.project.layers[row].name = name
            self.refresh_layers(select=row)

    def delete_layer(self):
        row = self.layers_list.currentRow()
        if row < 0: return
        del self.project.layers[row]
        self.refresh_layers(select=min(row, len(self.project.layers) - 1))

    def move_layer(self, delta: int):
        row = self.layers_list.currentRow()
        new = row + delta
        if row < 0 or not (0 <= new < len(self.project.layers)): return
        L = self.project.layers
        L[row], L[new] = L[new], L[row]
        self.refresh_layers(select=new)

    def _layer_row_widget(self, idx: int, layer: Layer) -> QWidget:
        w = QWidget()
        h = QHBoxLayout(w); h.setContentsMargins(12, 9, 12, 9); h.setSpacing(10)
        num = label(f"{idx + 1:02d}", "muted"); num.setFixedWidth(22)
        name = QLabel(layer.name); name.setStyleSheet("font-weight:600; font-size:14px;")
        badge = label(str(len(layer.items)), "badge")
        h.addWidget(num); h.addWidget(name, 1); h.addWidget(badge)
        return w

    def refresh_layers(self, select: int | None = None):
        cur = self.layers_list.currentRow() if select is None else select
        self.layers_list.blockSignals(True)
        self.layers_list.clear()
        for i, l in enumerate(self.project.layers):
            it = QListWidgetItem()
            it.setSizeHint(QSize(240, 46))
            self.layers_list.addItem(it)
            self.layers_list.setItemWidget(it, self._layer_row_widget(i, l))
        self.layers_list.blockSignals(False)
        if self.project.layers:
            self.layers_list.setCurrentRow(max(0, min(cur if cur is not None else 0, len(self.project.layers) - 1)))
        self.populate_items_table()
        self.update_stats()

    def on_layer_selected(self, row: int):
        self.populate_items_table()

    # ================================================================ traits
    def populate_items_table(self):
        self.table.blockSignals(True)
        self.table.setRowCount(0)
        row = self.layers_list.currentRow()
        has = 0 <= row < len(self.project.layers)
        self.empty_hint.setVisible(not has or not self.project.layers[row].items)
        if not has:
            self.layer_title.setText("Select a layer")
            self.table.blockSignals(False)
            return
        layer = self.project.layers[row]
        self.layer_title.setText(f"{layer.name}  ·  {len(layer.items)} traits")
        self.table.setRowCount(len(layer.items))
        for i, it in enumerate(layer.items):
            icon_item = QTableWidgetItem()
            if os.path.exists(it.path):
                icon_item.setIcon(self.icon_for(it.path))
            icon_item.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
            self.table.setItem(i, 0, icon_item)
            self.table.setItem(i, 1, QTableWidgetItem(it.name))
            w = QTableWidgetItem(f"{it.weight:g}")
            w.setTextAlignment(Qt.AlignCenter)
            self.table.setItem(i, 2, w)
        self.table.blockSignals(False)

    def on_item_changed(self, item: QTableWidgetItem):
        row = self.layers_list.currentRow()
        if row < 0: return
        layer = self.project.layers[row]
        r, c = item.row(), item.column()
        if not (0 <= r < len(layer.items)): return
        if c == 1:
            layer.items[r].name = item.text()
        elif c == 2:
            try:
                layer.items[r].weight = max(0.0, float(item.text()))
            except ValueError:
                layer.items[r].weight = 1.0
                self.table.blockSignals(True); item.setText("1"); self.table.blockSignals(False)

    def add_items_to_layer(self):
        row = self.layers_list.currentRow()
        if row < 0:
            self.flash("Add or select a layer first"); return
        files, _ = QFileDialog.getOpenFileNames(self, "Add images", "", "Images (*.png *.webp)")
        for f in files:
            self.project.layers[row].items.append(Item(path=f, name=Path(f).stem, weight=1.0))
        if files:
            self.refresh_layers(select=row)
            self.shuffle_preview()

    def remove_selected_items(self):
        row = self.layers_list.currentRow()
        if row < 0: return
        layer = self.project.layers[row]
        for idx in sorted({i.row() for i in self.table.selectedIndexes()}, reverse=True):
            if 0 <= idx < len(layer.items):
                del layer.items[idx]
        self.refresh_layers(select=row)

    # ================================================================ stats & preview
    def update_stats(self):
        counts = self.project.counts()
        target = self.project.max_unique()
        self.stat_formula.setText(" × ".join(str(c) for c in counts) if counts else "Add layers to see the math")
        self.count_anim.stop()
        self.count_anim.setStartValue(int(self.shown_max))
        self.count_anim.setEndValue(int(target))
        self.shown_max = target
        self.count_anim.start()

    def shuffle_preview(self):
        self.sync_project_fields()
        if not self.project.layers or any(len(l.items) == 0 for l in self.project.layers):
            self.preview.setPixmap(QPixmap()); self.preview.setText("Add traits to every layer")
            self.preview_traits.setText("")
            return
        try:
            picks = pick_traits(self.project)
            img = composite_images([it.path for _, it in picks], (self.preview.width() * 2, self.preview.height() * 2))
            pm = pil_to_pixmap(img).scaled(self.preview.size(), Qt.KeepAspectRatio, Qt.SmoothTransformation)
            self.preview.setPixmap(pm)
            self.preview_caption.setText("PREVIEW")
            self.preview_traits.setText("   ".join(f"<b style='color:{CYAN}'>{ln}</b> {it.name}" for ln, it in picks))
        except Exception as e:
            self.preview.setText(f"Preview failed:\n{e}")

    # ================================================================ project io
    def save_project(self):
        self.sync_project_fields()
        path, _ = QFileDialog.getSaveFileName(self, "Save Project", "", "JSON (*.json)")
        if not path: return
        with open(path, "w", encoding="utf-8") as f:
            f.write(self.project.to_json())
        self.flash(f"Saved  ·  {Path(path).name}")

    def load_project(self):
        path, _ = QFileDialog.getOpenFileName(self, "Load Project", "", "JSON (*.json)")
        if path:
            self.load_project_file(path)

    def load_project_file(self, path: str):
        with open(path, "r", encoding="utf-8") as f:
            self.project = Project.from_json(f.read())
        self.width_spin.setValue(self.project.width)
        self.height_spin.setValue(self.project.height)
        self.enable_rarity.setChecked(self.project.enable_rarity)
        self.refresh_layers(select=0)
        traits = sum(self.project.counts())
        self.flash(f"Loaded  ·  {len(self.project.layers)} layers  ·  {traits} traits")
        self.shuffle_preview()

    def sync_project_fields(self):
        self.project.width = self.width_spin.value()
        self.project.height = self.height_spin.value()
        self.project.enable_rarity = self.enable_rarity.isChecked()

    # ================================================================ generate
    def choose_out_folder(self):
        d = QFileDialog.getExistingDirectory(self, "Select Output Folder")
        if d: self.out_dir.setText(d)

    def generate(self):
        if self.worker and self.worker.isRunning():
            self.worker.stop(); return
        self.sync_project_fields()
        if not self.project.layers or any(len(l.items) == 0 for l in self.project.layers):
            QMessageBox.warning(self, "Missing data", "Add layers and images first."); return
        outdir = self.out_dir.text().strip()
        if not outdir:
            QMessageBox.warning(self, "Output", "Choose an output folder."); return

        self.generate_btn.setText("STOP")
        self.open_btn.setEnabled(False)
        self.progress.setValue(0)
        self.gen_started = time.time()
        self.preview_caption.setText("LIVE")
        self.worker = GeneratorThread(self.project, int(self.supply_spin.value()), outdir,
                                      self.collection_name.text(), self.description.text(), self.external_url.text())
        self.worker.progress.connect(self.on_progress)
        self.worker.finished_ok.connect(self.on_done)
        self.worker.error.connect(self.on_error)
        self.worker.start()

    def on_progress(self, current: int, total: int, img_path: str):
        self.progress.setMaximum(max(total, 1))
        self.progress.setValue(current)
        elapsed = max(time.time() - self.gen_started, 1e-6)
        self.progress_text.setText(f"{current} / {total}   ·   {current / elapsed:.1f} NFTs/s")
        pm = QPixmap(img_path)
        if not pm.isNull():
            self.preview.setPixmap(pm.scaled(self.preview.size(), Qt.KeepAspectRatio, Qt.SmoothTransformation))
        self.preview_caption.setText(f"LIVE  ·  #{current}")

    def on_done(self, out_dir: str, generated: int):
        self.generate_btn.setText("GENERATE")
        self.last_out = out_dir
        self.open_btn.setEnabled(True)
        secs = time.time() - self.gen_started
        self.progress_text.setText(f"✓ {generated} unique NFTs in {secs:.1f}s")
        self.flash(f"Done  ·  saved to {out_dir}")

    def on_error(self, msg: str):
        self.generate_btn.setText("GENERATE")
        self.flash(msg)
        self.progress_text.setText(msg)

    def open_output(self):
        if self.last_out:
            images = os.path.join(self.last_out, "images")
            open_in_explorer(images if os.path.isdir(images) else self.last_out)


def main():
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    app.setStyleSheet(QSS)
    w = NFTGui()
    w.show()
    if len(sys.argv) > 1 and sys.argv[1].endswith(".json") and os.path.exists(sys.argv[1]):
        w.load_project_file(sys.argv[1])
    app.exec()

if __name__ == "__main__":
    main()
