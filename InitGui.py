# Cammi addon: registers the Cammi button, which opens and closes the Cammi panel
# FreeCAD runs this file automatically at start-up (it must be named exactly InitGui.py).
#
# Note: FreeCAD runs this file in a special way, so code inside the classes cannot see
# variables defined at the top of the file. That is why the toolbar name is kept inside
# the class and the imports are repeated inside the functions.

import FreeCAD as App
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


class CammiManipulator:
    """Adds the Cammi button to an existing toolbar."""

    # The name of the toolbar in the CAM workbench where the button should appear.
    # If the button does not show up, this name is the first thing to check.
    TOOLBAR_NAME = "Helpful Tools"

    def modifyToolBars(self):
        return [{"append": "Cammi_Open", "toolBar": self.TOOLBAR_NAME}]


Gui.addCommand("Cammi_Open", CammiOpenCommand())
Gui.addWorkbenchManipulator(CammiManipulator())
