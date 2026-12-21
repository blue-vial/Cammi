# Cammi addon: registers the Cammi button, which opens and closes the Cammi panel
# FreeCAD runs this file automatically at start-up (it must be named exactly InitGui.py).
#
# Note: FreeCAD runs this file in a special way, so code inside the classes cannot see
# variables defined at the top of the file. That is why the toolbar name is kept inside
# the class and the imports are repeated inside the functions.

import FreeCADGui as Gui


class CammiOpenCommand:
    """The Cammi button: opens the Cammi panel, or closes it if it is already open."""

    def GetResources(self):
        import os
        import cammi
        icon = os.path.join(os.path.dirname(os.path.dirname(cammi.__file__)), "icons", "cammi.png")
        return {
            "Pixmap": icon,
            "MenuText": "Cammi",
            "ToolTip": "Open or close Cammi",
        }

    def IsActive(self):
        return True

    def Activated(self):
        from cammi import ui_workspace
        ui_workspace.toggle()


class CammiInCam:
    """Gives the CAM workbench a small Cammi toolbar of its own, after CAM's toolbars, and Cammi at the end of
    the CAM menu. CAM's own toolbars are not changed; the user can move or hide the Cammi one like any other."""

    WORKBENCH = "CAMWorkbench"
    TOOLBAR = "Cammi"

    def __init__(self):
        import FreeCADGui as Gui
        self.done = False
        Gui.getMainWindow().workbenchActivated.connect(self.activated)

    def activated(self, name):
        """A workbench was opened. The first time it is CAM: add Cammi, once. A moment later, because FreeCAD may
        still be making CAM's own toolbars now (when it starts in CAM)."""
        if self.done or name != self.WORKBENCH:
            return
        from PySide import QtCore
        self.done = True                    # before the reload: that activates the workbench again
        QtCore.QTimer.singleShot(0, self.add)

    def add(self):
        import FreeCADGui as Gui
        workbench = Gui.activeWorkbench()
        if workbench.name() != self.WORKBENCH:
            self.done = False               # already in another workbench: next time
            return
        workbench.appendToolbar(self.TOOLBAR, ["Cammi_Open"])
        workbench.appendMenu(["&CAM"], ["Cammi_Open"])
        workbench.reloadActive()            # show them now


Gui.addCommand("Cammi_Open", CammiOpenCommand())
Gui.cammi_in_cam = CammiInCam()             # kept here, or the connection would be gone at once
