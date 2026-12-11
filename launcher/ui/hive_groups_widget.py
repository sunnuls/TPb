"""
HIVE Groups Widget — visual drag-and-drop team builder.

User drags phone cards into team slots to form HIVE groups.
One click launches all bots in a team with proper --agent-id/--team-id/--table-id.

⚠️ EDUCATIONAL RESEARCH ONLY.
"""

import logging
from typing import List, Optional, Dict

try:
    from PyQt6.QtCore import Qt, QTimer, pyqtSignal, QMimeData
    from PyQt6.QtGui import QColor, QDrag, QPixmap, QFont
    from PyQt6.QtWidgets import (
        QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
        QGroupBox, QFrame, QSizePolicy, QMessageBox, QScrollArea,
        QGridLayout, QComboBox, QLineEdit,
    )
    PYQT_AVAILABLE = True
except ImportError:
    PYQT_AVAILABLE = False

logger = logging.getLogger(__name__)

if PYQT_AVAILABLE:
    class PhoneCard(QFrame):
        """Draggable phone card widget."""
        
        dragged = pyqtSignal(str)  # emits account_id on drag start
        
        def __init__(self, account_id: str, nickname: str, serial: str, parent=None):
            super().__init__(parent)
            self.account_id = account_id
            self.nickname = nickname
            self.serial = serial
            self.team_id: Optional[str] = None
            
            self.setFrameShape(QFrame.Shape.StyledPanel)
            self.setStyleSheet("""
                PhoneCard {
                    background: #2a2f45;
                    border: 2px solid #4a5580;
                    border-radius: 8px;
                    padding: 8px;
                }
                PhoneCard:hover {
                    border-color: #6ab4ff;
                    background: #323850;
                }
            """)
            self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
            self.setMinimumHeight(70)
            
            layout = QVBoxLayout(self)
            layout.setContentsMargins(6, 6, 6, 6)
            layout.setSpacing(2)
            
            nick_lbl = QLabel(f"📱 {nickname}")
            nick_lbl.setStyleSheet("color: #e8eaf0; font-weight: bold; font-size: 10pt;")
            layout.addWidget(nick_lbl)
            
            serial_lbl = QLabel(f"serial: {serial or '—'}")
            serial_lbl.setStyleSheet("color: #8a90b0; font-size: 8pt;")
            layout.addWidget(serial_lbl)
            
            self.team_lbl = QLabel("solo")
            self.team_lbl.setStyleSheet("color: #5a7a5a; font-size: 8pt; font-style: italic;")
            layout.addWidget(self.team_lbl)
            
            self.setAcceptDrops(True)
        
        def set_team(self, team_id: Optional[str]):
            self.team_id = team_id
            if team_id:
                self.team_lbl.setText(f"🤝 {team_id}")
                self.team_lbl.setStyleSheet("color: #e040fb; font-size: 8pt; font-weight: bold;")
                self.setStyleSheet("""
                    PhoneCard {
                        background: #3a1a4a;
                        border: 2px solid #9b59b6;
                        border-radius: 8px;
                        padding: 8px;
                    }
                """)
            else:
                self.team_lbl.setText("solo")
                self.team_lbl.setStyleSheet("color: #5a7a5a; font-size: 8pt; font-style: italic;")
                self.setStyleSheet("""
                    PhoneCard {
                        background: #2a2f45;
                        border: 2px solid #4a5580;
                        border-radius: 8px;
                        padding: 8px;
                    }
                """)
        
        def mousePressEvent(self, event):
            if event.button() == Qt.MouseButton.LeftButton:
                self.dragged.emit(self.account_id)
                
                drag = QDrag(self)
                mime = QMimeData()
                mime.setData("application/x-phone-id", self.account_id.encode())
                drag.setMimeData(mime)
                
                # visual feedback
                pixmap = QPixmap(self.size())
                self.render(pixmap)
                drag.setPixmap(pixmap)
                drag.exec(Qt.DropAction.CopyAction)
        
        def dragEnterEvent(self, event):
            if event.mimeData().hasFormat("application/x-phone-id"):
                event.acceptProposedAction()
        
        def dropEvent(self, event):
            if event.mimeData().hasFormat("application/x-phone-id"):
                dropped_id = bytes(event.mimeData().data("application/x-phone-id")).decode()
                if dropped_id != self.account_id and self.team_id:
                    self.team_dropped.emit(dropped_id, self.team_id)
                event.acceptProposedAction()
        
        team_dropped = pyqtSignal(str, str)  # (dropped_phone_id, target_team_id)
    
    class TeamSlot(QFrame):
        """Drop zone for a HIVE team."""
        
        phone_dropped = pyqtSignal(str, str)  # (account_id, team_id)
        phone_removed = pyqtSignal(str, str)  # (account_id, team_id)
        
        def __init__(self, team_id: str, parent=None):
            super().__init__(parent)
            self.team_id = team_id
            self.members: List[str] = []  # account_ids
            
            self.setFrameShape(QFrame.Shape.StyledPanel)
            self.setStyleSheet("""
                TeamSlot {
                    background: #1e2433;
                    border: 2px dashed #4a5580;
                    border-radius: 10px;
                    padding: 10px;
                }
                TeamSlot:hover {
                    border-color: #6ab4ff;
                }
            """)
            self.setMinimumHeight(120)
            self.setAcceptDrops(True)
            
            layout = QVBoxLayout(self)
            layout.setContentsMargins(8, 8, 8, 8)
            layout.setSpacing(6)
            
            header = QHBoxLayout()
            self.title_lbl = QLabel(f"🤝 Team: {team_id}")
            self.title_lbl.setStyleSheet("color: #c8d0e0; font-weight: bold; font-size: 10pt;")
            header.addWidget(self.title_lbl)
            
            self.count_lbl = QLabel("(0/3)")
            self.count_lbl.setStyleSheet("color: #8a90b0; font-size: 9pt;")
            header.addWidget(self.count_lbl)
            
            header.addStretch()
            
            launch_btn = QPushButton("▶ Launch")
            launch_btn.setStyleSheet("""
                QPushButton {
                    background: #3ddc84;
                    color: #000;
                    font-weight: bold;
                    padding: 4px 12px;
                    border-radius: 4px;
                }
                QPushButton:hover { background: #4ae994; }
                QPushButton:disabled { background: #3a3a3a; color: #666; }
            """)
            launch_btn.setEnabled(False)
            launch_btn.clicked.connect(self._on_launch)
            header.addWidget(launch_btn)
            
            self.launch_btn = launch_btn
            
            remove_btn = QPushButton("✕")
            remove_btn.setStyleSheet("""
                QPushButton {
                    background: #ff5555;
                    color: #fff;
                    font-weight: bold;
                    padding: 4px 8px;
                    border-radius: 4px;
                    max-width: 30px;
                }
                QPushButton:hover { background: #ff7777; }
            """)
            remove_btn.clicked.connect(self._on_remove_team)
            header.addWidget(remove_btn)
            
            layout.addLayout(header)
            
            self.members_frame = QFrame()
            self.members_layout = QHBoxLayout(self.members_frame)
            self.members_layout.setContentsMargins(0, 0, 0, 0)
            self.members_layout.setSpacing(6)
            layout.addWidget(self.members_frame)
            
            self.empty_lbl = QLabel("drag phones here ↓")
            self.empty_lbl.setStyleSheet("color: #5a7a5a; font-style: italic;")
            self.empty_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            layout.addWidget(self.empty_lbl)
            
            layout.addStretch()
        
        def add_member(self, account_id: str, nickname: str):
            if account_id in self.members:
                return
            if len(self.members) >= 3:
                QMessageBox.warning(self, "Full", f"Team {self.team_id} already has 3 bots")
                return
            
            self.members.append(account_id)
            
            chip = QFrame()
            chip.setStyleSheet("""
                QFrame {
                    background: #2a2f45;
                    border: 1px solid #6ab4ff;
                    border-radius: 4px;
                    padding: 4px 8px;
                }
            """)
            chip_layout = QHBoxLayout(chip)
            chip_layout.setContentsMargins(6, 4, 6, 4)
            chip_layout.setSpacing(4)
            
            lbl = QLabel(f"📱 {nickname}")
            lbl.setStyleSheet("color: #e8eaf0; font-size: 9pt;")
            chip_layout.addWidget(lbl)
            
            rm = QPushButton("×")
            rm.setStyleSheet("""
                QPushButton {
                    background: transparent;
                    color: #ff5555;
                    border: none;
                    font-weight: bold;
                    font-size: 12pt;
                    max-width: 20px;
                }
            """)
            rm.clicked.connect(lambda: self.remove_member(account_id))
            chip_layout.addWidget(rm)
            
            self.members_layout.addWidget(chip)
            self.empty_lbl.setVisible(len(self.members) == 0)
            self.count_lbl.setText(f"({len(self.members)}/3)")
            self.launch_btn.setEnabled(len(self.members) >= 2)
            
            self.phone_dropped.emit(account_id, self.team_id)
        
        def remove_member(self, account_id: str):
            if account_id not in self.members:
                return
            self.members.remove(account_id)
            
            # rebuild chips
            for i in reversed(range(self.members_layout.count())):
                self.members_layout.itemAt(i).widget().setParent(None)
            
            # re-add remaining (caller will refresh)
            self.phone_removed.emit(account_id, self.team_id)
            self.count_lbl.setText(f"({len(self.members)}/3)")
            self.launch_btn.setEnabled(len(self.members) >= 2)
            self.empty_lbl.setVisible(len(self.members) == 0)
        
        def dragEnterEvent(self, event):
            if event.mimeData().hasFormat("application/x-phone-id"):
                event.acceptProposedAction()
                self.setStyleSheet("""
                    TeamSlot {
                        background: #1a3a1a;
                        border: 2px solid #3ddc84;
                        border-radius: 10px;
                    }
                """)
        
        def dragLeaveEvent(self, event):
            self.setStyleSheet("""
                TeamSlot {
                    background: #1e2433;
                    border: 2px dashed #4a5580;
                    border-radius: 10px;
                }
            """)
        
        def dropEvent(self, event):
            if event.mimeData().hasFormat("application/x-phone-id"):
                account_id = bytes(event.mimeData().data("application/x-phone-id")).decode()
                self.phone_dropped.emit(account_id, self.team_id)
                event.acceptProposedAction()
                self.setStyleSheet("""
                    TeamSlot {
                        background: #1e2433;
                        border: 2px dashed #4a5580;
                        border-radius: 10px;
                    }
                """)
        
        def _on_launch(self):
            self.launch_requested.emit(self.team_id, list(self.members))
        
        def _on_remove_team(self):
            self.team_removed.emit(self.team_id)
        
        launch_requested = pyqtSignal(str, list)  # (team_id, account_ids)
        team_removed = pyqtSignal(str)
    
    class HiveGroupsWidget(QWidget):
        """
        Main HIVE groups builder — drag phones into teams, launch with one click.
        
        Signals:
            launch_team(team_id, account_ids)
            team_created(team_id)
            team_removed(team_id)
        """
        
        launch_team = pyqtSignal(str, list)
        team_created = pyqtSignal(str)
        team_removed = pyqtSignal(str)
        
        def __init__(self, parent=None):
            super().__init__(parent)
            self.accounts = []
            self.teams: Dict[str, TeamSlot] = {}
            self.phone_cards: Dict[str, PhoneCard] = {}
            self._team_counter = 0
            
            self._setup_ui()
        
        def _setup_ui(self):
            root = QVBoxLayout(self)
            root.setContentsMargins(8, 8, 8, 8)
            root.setSpacing(8)
            
            # Top: instructions + new team button
            top = QHBoxLayout()
            instr = QLabel(
                "📱 Drag phones into team slots · 2-3 bots per team · "
                "▶ Launch starts all team bots coordinated via CentralHub"
            )
            instr.setStyleSheet("color: #8a90b0; font-size: 9pt;")
            top.addWidget(instr)
            top.addStretch()
            
            new_team_btn = QPushButton("+ New Team")
            new_team_btn.setStyleSheet("""
                QPushButton {
                    background: #9b59b6;
                    color: #fff;
                    font-weight: bold;
                    padding: 6px 16px;
                    border-radius: 4px;
                }
                QPushButton:hover { background: #a86cc1; }
            """)
            new_team_btn.clicked.connect(self._on_new_team)
            top.addWidget(new_team_btn)
            
            launch_all_btn = QPushButton("🚀 Launch All Teams")
            launch_all_btn.setStyleSheet("""
                QPushButton {
                    background: #3ddc84;
                    color: #000;
                    font-weight: bold;
                    padding: 6px 16px;
                    border-radius: 4px;
                }
                QPushButton:hover { background: #4ae994; }
            """)
            launch_all_btn.clicked.connect(self._on_launch_all)
            top.addWidget(launch_all_btn)
            
            root.addLayout(top)
            
            # Left: available phones pool
            pool_group = QGroupBox("📱 Available Phones")
            pool_group.setStyleSheet("""
                QGroupBox {
                    color: #c8d0e0;
                    font-weight: bold;
                    border: 1px solid #4a5580;
                    border-radius: 6px;
                    margin-top: 8px;
                }
                QGroupBox::title {
                    subcontrol-origin: margin;
                    left: 10px;
                    padding: 0 5px;
                }
            """)
            pool_layout = QVBoxLayout(pool_group)
            
            self.pool_scroll = QScrollArea()
            self.pool_scroll.setWidgetResizable(True)
            self.pool_widget = QWidget()
            self.pool_layout = QVBoxLayout(self.pool_widget)
            self.pool_layout.setSpacing(6)
            self.pool_scroll.setWidget(self.pool_widget)
            pool_layout.addWidget(self.pool_scroll)
            
            root.addWidget(pool_group, stretch=1)
            
            # Right: teams grid
            teams_group = QGroupBox("🤝 HIVE Teams")
            teams_group.setStyleSheet("""
                QGroupBox {
                    color: #c8d0e0;
                    font-weight: bold;
                    border: 1px solid #9b59b6;
                    border-radius: 6px;
                    margin-top: 8px;
                }
                QGroupBox::title {
                    subcontrol-origin: margin;
                    left: 10px;
                    padding: 0 5px;
                }
            """)
            teams_layout = QVBoxLayout(teams_group)
            
            self.teams_scroll = QScrollArea()
            self.teams_scroll.setWidgetResizable(True)
            self.teams_widget = QWidget()
            self.teams_layout = QVBoxLayout(self.teams_widget)
            self.teams_layout.setSpacing(10)
            self.teams_scroll.setWidget(self.teams_widget)
            teams_layout.addWidget(self.teams_scroll)
            
            root.addWidget(teams_group, stretch=2)
        
        def set_accounts(self, accounts: list):
            """Refresh phone pool with current accounts."""
            self.accounts = accounts
            self._refresh_pool()
        
        def _refresh_pool(self):
            # clear existing
            for i in reversed(range(self.pool_layout.count())):
                item = self.pool_layout.itemAt(i)
                if item.widget():
                    item.widget().setParent(None)
            
            self.phone_cards.clear()
            
            for acc in self.accounts:
                card = PhoneCard(
                    account_id=acc.account_id,
                    nickname=acc.nickname,
                    serial=getattr(acc, 'serial', '') or getattr(acc, 'emulator_serial', '') or '',
                )
                card.dragged.connect(lambda aid: logger.debug(f"drag start: {aid}"))
                self.pool_layout.addWidget(card)
                self.phone_cards[acc.account_id] = card
        
        def _on_new_team(self):
            self._team_counter += 1
            team_id = f"hive_{self._team_counter}"
            
            slot = TeamSlot(team_id)
            slot.phone_dropped.connect(self._on_phone_dropped)
            slot.phone_removed.connect(self._on_phone_removed)
            slot.launch_requested.connect(self._on_team_launch)
            slot.team_removed.connect(self._on_team_removed)
            
            self.teams[team_id] = slot
            self.teams_layout.addWidget(slot)
            self.team_created.emit(team_id)
            logger.info(f"Created team: {team_id}")
        
        def _on_phone_dropped(self, account_id: str, team_id: str):
            slot = self.teams.get(team_id)
            if not slot:
                return
            
            acc = next((a for a in self.accounts if a.account_id == account_id), None)
            if not acc:
                return
            
            # remove from other teams
            for other_slot in self.teams.values():
                if account_id in other_slot.members:
                    other_slot.remove_member(account_id)
            
            slot.add_member(account_id, acc.nickname)
            
            # update phone card
            card = self.phone_cards.get(account_id)
            if card:
                card.set_team(team_id)
            
            logger.info(f"Phone {account_id} → team {team_id}")
        
        def _on_phone_removed(self, account_id: str, team_id: str):
            card = self.phone_cards.get(account_id)
            if card:
                card.set_team(None)
        
        def _on_team_launch(self, team_id: str, account_ids: list):
            self.launch_team.emit(team_id, account_ids)
        
        def _on_team_removed(self, team_id: str):
            slot = self.teams.pop(team_id, None)
            if slot:
                for aid in slot.members:
                    card = self.phone_cards.get(aid)
                    if card:
                        card.set_team(None)
                slot.setParent(None)
                self.team_removed.emit(team_id)
        
        def _on_launch_all(self):
            for team_id, slot in self.teams.items():
                if len(slot.members) >= 2:
                    self.launch_team.emit(team_id, list(slot.members))
        
        def get_team_for_account(self, account_id: str) -> Optional[str]:
            for team_id, slot in self.teams.items():
                if account_id in slot.members:
                    return team_id
            return None