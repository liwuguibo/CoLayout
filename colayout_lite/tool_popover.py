"""Small modeless tool palette; parameters disappear when canvas drawing begins."""
from PySide6.QtCore import Qt,QEvent,QPoint
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QDialog,QVBoxLayout,QToolButton
from .panel_chrome import header


def _is_wayland():
    return (QGuiApplication.platformName() or '').lower().startswith('wayland')


class ToolPopover(QDialog):
    def __init__(self,window,title,panel,cancel):
        self._embedded=_is_wayland()
        flags=Qt.WindowType.Widget if self._embedded else (Qt.WindowType.Tool|Qt.WindowType.FramelessWindowHint)
        super().__init__(window,flags)
        if self._embedded:
            # QDialog.__init__ re-applies Qt.WindowType.Dialog; reset explicitly so
            # Wayland treats the popover as a positioned in-window child widget.
            self.setWindowFlags(Qt.WindowType.Widget)
        self.owner=window;self.panel=panel;self.cancel=cancel;self.setObjectName('toolPopover')
        self.setWindowTitle(title);self.setMinimumWidth(310)
        self.setStyleSheet('QDialog#toolPopover { background:#292b2f; border:1px solid #555963; }')
        layout=QVBoxLayout(self);layout.setContentsMargins(1,1,1,1);layout.setSpacing(0)
        self.header=header(title,self.reject,self);layout.addWidget(self.header);layout.addWidget(panel)
        self.close_button=self.header.findChild(QToolButton)
        window.canvas.viewport().installEventFilter(self)

    def widget(self):return self.panel

    def show_near(self,button=None):
        for other in self.owner.findChildren(ToolPopover):
            if other is not self and not getattr(other.panel,'_running',False):other.hide()
        self.close_button.setEnabled(not getattr(self.panel,'_running',False))
        self.adjustSize()
        if self._embedded:
            # Wayland forbids client-side move() on top-level xdg_toplevel surfaces;
            # position as an in-window overlay relative to the owner window instead.
            if button is not None:
                anchor=button.mapTo(self.owner,QPoint(0,button.height()+3))
            else:
                anchor=self.owner.canvas.viewport().mapTo(self.owner,QPoint(12,12))
            max_x=max(0,self.owner.width()-self.width()-4)
            max_y=max(0,self.owner.height()-self.height()-4)
            self.move(max(0,min(anchor.x(),max_x)),max(0,min(anchor.y(),max_y)))
            self.show();self.raise_()
            return
        anchor=button.mapToGlobal(QPoint(0,button.height()+3)) if button else self.owner.canvas.viewport().mapToGlobal(QPoint(12,12))
        screen=self.owner.screen() or QGuiApplication.primaryScreen()
        if screen is not None:
            available=screen.availableGeometry()
            self.move(max(available.left(),min(anchor.x(),available.right()-self.width())),
                      max(available.top(),min(anchor.y(),available.bottom()-self.height())))
        else:
            self.move(anchor)
        self.show();self.raise_()

    def _can_pass_through(self):
        if not (callable(getattr(self.panel,'start',None)) and hasattr(self.panel,'draw') and getattr(self.panel.draw,'isEnabled',lambda:False)()):
            return False
        from .pour_panel import PourPanel
        if isinstance(self.panel,PourPanel) and not self.panel.net.text().strip():
            return False
        return True

    def eventFilter(self,obj,event):
        if self.isVisible() and event.type()==QEvent.Type.MouseButtonPress and event.button()==Qt.MouseButton.LeftButton:
            if obj is not self.owner.canvas.viewport():
                return False
            already_drawing=self.owner.canvas.region_select or getattr(getattr(self.panel,'capture',None),'active',False)
            if already_drawing:
                self.dismiss_for_drawing()
            elif self._can_pass_through():
                self.panel.start(True)
            elif not getattr(self.panel,'_running',False):
                self.hide()
        return False

    def dismiss_for_drawing(self):super().hide()

    def hide(self):
        if not getattr(self.panel,'_running',False):self.cancel()
        super().hide()

    def reject(self):
        if getattr(self.panel,'_running',False):return
        self.cancel();super().reject()

    def closeEvent(self,event):
        if getattr(self.panel,'_running',False):event.ignore();return
        self.cancel();super().closeEvent(event)
