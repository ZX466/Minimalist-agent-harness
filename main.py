"""极简 Agent 桌面客户端入口。"""

from __future__ import annotations

import sys

from PySide6.QtWidgets import QApplication

from app.config import APP_NAME, load_settings
from app.ui.main_window import MainWindow
from app.ui.theme import QSS


def main() -> int:
    settings = load_settings()
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setStyle("Fusion")
    app.setStyleSheet(QSS)
    window = MainWindow(settings)
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
