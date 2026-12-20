# Cammi - log.py
# What Cammi writes in FreeCAD's Report view: a short summary, the rest only when asked for.
#   say(text)     always: the short summary at start, and problems the user must know about
#   detail(text)  only with Settings > Report > "Details in the Report view" on: limits per tool, timings,
#                 how the panel and the legend found their place, numbers per operation ...
# Warnings (PrintWarning) are not routed through here: they are always shown.

SETTINGS = "User parameter:BaseApp/Preferences/Mod/Cammi"
KEY = "DetailedReport"


def detailed():
    import FreeCAD
    return FreeCAD.ParamGet(SETTINGS).GetBool(KEY, False)


def set_detailed(on):
    import FreeCAD
    FreeCAD.ParamGet(SETTINGS).SetBool(KEY, bool(on))


def _print(text):
    import FreeCAD
    FreeCAD.Console.PrintMessage(text if text.endswith("\n") else text + "\n")


def say(text):
    _print(text)


def detail(text):
    if detailed():
        _print(text)
