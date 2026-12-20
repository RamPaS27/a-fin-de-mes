"""Genera resources/afm.png y resources/afm.ico (icono provisional dibujado con Qt)."""
import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QFont, QGuiApplication, QImage, QPainter


def draw(size: int) -> QImage:
    img = QImage(size, size, QImage.Format_ARGB32)
    img.fill(Qt.transparent)
    p = QPainter(img)
    p.setRenderHint(QPainter.Antialiasing)
    p.setPen(Qt.NoPen)
    p.setBrush(QColor("#2E7D32"))
    p.drawRoundedRect(QRectF(0, 0, size, size), size * 0.2, size * 0.2)
    f = QFont()
    f.setBold(True)
    f.setPixelSize(int(size * 0.6))
    p.setFont(f)
    p.setPen(QColor("white"))
    p.drawText(QRectF(0, 0, size, size), Qt.AlignCenter, "€")
    p.end()
    return img


def main() -> int:
    _app = QGuiApplication(sys.argv)
    out = Path(__file__).resolve().parents[1] / "resources"
    out.mkdir(exist_ok=True)
    draw(256).save(str(out / "afm.png"))
    ok = draw(256).save(str(out / "afm.ico"))
    print("ico:", ok)
    return 0


if __name__ == "__main__":
    sys.exit(main())
