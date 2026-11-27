"""浅色主题：所有颜色集中在 QSS 中，替换此常量即可换肤。"""

from __future__ import annotations

BACKGROUND = "#ffffff"
SURFACE = "#f7f7f8"
SURFACE_SOFT = "#fbfbfc"
BORDER = "#e7e7ea"
TEXT = "#1b1b1f"
TEXT_MUTED = "#8b8b94"
TEXT_SOFT = "#5a5a63"
ACCENT = "#1f1f24"
ACCENT_HOVER = "#33333b"
BUBBLE = "#f1f1f3"
DANGER = "#b23b3b"

QSS = """
* {
    font-family: "Microsoft YaHei UI", "Segoe UI", sans-serif;
    font-size: 13px;
    color: #1b1b1f;
}
QMainWindow, QWidget#CenterPane, QWidget#ChatContent, QStackedWidget {
    background: #ffffff;
}
QWidget#TopBar {
    background: #ffffff;
    border-bottom: 1px solid #e7e7ea;
}
QWidget#Sidebar {
    background: #f7f7f8;
    border-right: 1px solid #e7e7ea;
}
QWidget#SettingsPanel {
    background: #fbfbfc;
    border-left: 1px solid #e7e7ea;
}
QLabel#AppTitle {
    font-size: 15px;
    font-weight: 600;
}
QLabel#PanelTitle {
    font-size: 15px;
    font-weight: 600;
    color: #1b1b1f;
}
QWidget#SettingsContainer {
    background: #fbfbfc;
}
QLabel#SectionTitle {
    font-size: 12px;
    font-weight: 600;
    color: #4a4a52;
}
QLabel#Muted, QLabel#DateLabel, QLabel#VersionLabel, QLabel#HintLabel {
    color: #8b8b94;
    font-size: 12px;
}
QLabel#WelcomeTitle {
    font-size: 22px;
    font-weight: 600;
    color: #1b1b1f;
}
QLabel#WelcomeLogo {
    font-size: 40px;
    color: #b9b9c4;
}
QLabel#EmptyLabel {
    color: #a3a3ac;
    font-size: 12px;
}
QLabel#MessageText {
    font-size: 13px;
    background: transparent;
}
QLabel#ReasoningText {
    color: #6f6f78;
    font-size: 12px;
    background: transparent;
}
QWidget#UserBubble {
    background: #f1f1f3;
    border-radius: 12px;
}
QWidget#AssistantBubble {
    background: transparent;
}
QWidget#ReasoningBox {
    background: #f6f6f8;
    border-radius: 10px;
}
QToolButton#ReasoningToggle {
    background: transparent;
    border: none;
    color: #8b8b94;
    font-size: 12px;
    padding: 0;
}
QToolButton#ReasoningToggle:hover {
    color: #4a4a52;
}
QFrame#ToolCallCard {
    background: #f7f7f8;
    border: 1px solid #e7e7ea;
    border-radius: 10px;
}
QLabel#ToolTitle {
    font-weight: 600;
    font-size: 12px;
}
QLabel#ToolStatus {
    color: #5a5a63;
    font-size: 12px;
}
QToolButton#ToolDisclosure {
    background: transparent;
    border: none;
    padding: 2px 0;
    color: #5a5a63;
    font-size: 12px;
}
QToolButton#ToolDisclosure:hover {
    color: #1b1b1f;
}
QPlainTextEdit#ToolDetails {
    font-family: "Consolas", monospace;
    font-size: 12px;
}
QToolButton#IconButton {
    background: transparent;
    border: none;
    border-radius: 6px;
    font-size: 15px;
    color: #4a4a52;
    padding: 4px 8px;
}
QToolButton#IconButton:hover {
    background: #f0f0f3;
}
QLineEdit, QTextEdit, QComboBox, QSpinBox, QPlainTextEdit {
    background: #ffffff;
    border: 1px solid #e3e3e7;
    border-radius: 8px;
    padding: 6px 8px;
    selection-background-color: #d9d9e3;
    selection-color: #1b1b1f;
}
QLineEdit:focus, QTextEdit:focus, QComboBox:focus, QSpinBox:focus, QPlainTextEdit:focus {
    border-color: #b9b9c4;
}
QTextEdit#ComposerInput {
    border: none;
    background: transparent;
    padding: 2px 4px;
}
QFrame#ComposerFrame {
    background: #ffffff;
    border: 1px solid #dcdce2;
    border-radius: 16px;
}
QComboBox#ModelCombo, QComboBox#ThinkingCombo {
    border: none;
    background: transparent;
    padding: 2px 6px;
    color: #5a5a63;
}
QComboBox#ModelCombo:hover, QComboBox#ThinkingCombo:hover {
    background: #f2f2f5;
    border-radius: 6px;
}
QComboBox QAbstractItemView {
    background: #ffffff;
    border: 1px solid #e3e3e7;
    border-radius: 8px;
    padding: 4px;
    selection-background-color: #f0f0f3;
    selection-color: #1b1b1f;
    outline: none;
}
QPushButton#SendButton {
    background: #1f1f24;
    color: #ffffff;
    border: none;
    border-radius: 16px;
    font-size: 14px;
}
QPushButton#SendButton:hover {
    background: #33333b;
}
QPushButton#SendButton:disabled {
    background: #c9c9d1;
}
QPushButton#PrimaryButton {
    background: #1f1f24;
    color: #ffffff;
    border: none;
    border-radius: 8px;
    padding: 8px 12px;
}
QPushButton#PrimaryButton:hover {
    background: #33333b;
}
QPushButton#GhostButton {
    background: transparent;
    border: 1px solid #e3e3e7;
    border-radius: 8px;
    padding: 6px 10px;
    color: #4a4a52;
}
QPushButton#GhostButton:hover {
    background: #f2f2f5;
}
QListWidget#ConversationList {
    background: transparent;
    border: none;
    outline: none;
}
QListWidget#ConversationList::item {
    border-radius: 8px;
    padding: 2px;
}
QListWidget#ConversationList::item:selected {
    background: #ececf0;
}
QListWidget#ConversationList::item:hover {
    background: #f0f0f3;
}
QCheckBox {
    spacing: 8px;
    color: #3a3a42;
}
QCheckBox::indicator {
    width: 15px;
    height: 15px;
    border: 1px solid #c9c9d1;
    border-radius: 4px;
    background: #ffffff;
}
QCheckBox::indicator:checked {
    background: #1f1f24;
    border-color: #1f1f24;
    image: none;
}
QSlider::groove:horizontal {
    height: 4px;
    background: #e7e7ea;
    border-radius: 2px;
}
QSlider::sub-page:horizontal {
    background: #1f1f24;
    border-radius: 2px;
}
QSlider::handle:horizontal {
    width: 14px;
    height: 14px;
    margin: -6px 0;
    background: #ffffff;
    border: 1px solid #c9c9d1;
    border-radius: 7px;
}
QScrollArea {
    background: transparent;
    border: none;
}
QScrollBar:vertical {
    background: transparent;
    width: 8px;
    margin: 2px;
}
QScrollBar::handle:vertical {
    background: #d5d5dc;
    border-radius: 4px;
    min-height: 24px;
}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {
    height: 0;
}
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {
    background: transparent;
}
QMenu {
    background: #ffffff;
    border: 1px solid #e3e3e7;
    border-radius: 8px;
    padding: 4px;
}
QMenu::item {
    padding: 6px 18px;
    border-radius: 4px;
}
QMenu::item:selected {
    background: #f0f0f3;
}
QLabel#Badge {
    background: #ececf0;
    color: #5a5a63;
    border-radius: 6px;
    padding: 1px 6px;
    font-size: 11px;
}
QSpinBox::up-button, QSpinBox::down-button {
    width: 14px;
    border: none;
    background: transparent;
}
"""
