# Cammi - ui_hider.py
# Hides FreeCAD's own objects (stock, model, operation paths) while the stock view or the trail view
# is on, and gives them back afterwards. Both views can be on at the same time: an object comes back
# only when nobody needs it hidden any more, and always with the visibility it had before we hid it.


def _visible(obj, value=None):
    """Read (value=None) or set the visibility of a document object. None if it cannot be done."""
    try:
        if value is None:
            return obj.ViewObject.Visibility
        obj.ViewObject.Visibility = value
    except Exception:
        pass
    return None


class Hider:
    def __init__(self):
        self.saved = {}      # object name -> visibility before the first hide
        self.objs = {}       # object name -> the object
        self.owners = {}     # who asked ("stock", "trail") -> names of the objects it asked to hide

    def hide(self, owner, objects):
        names = self.owners.setdefault(owner, set())
        for obj in objects:
            name = getattr(obj, "Name", None)
            if name is None:
                continue
            if name not in self.saved:
                self.saved[name] = _visible(obj)
                self.objs[name] = obj
            _visible(obj, False)
            names.add(name)

    def release(self, owner):
        names = self.owners.pop(owner, set())
        held = set()
        for other in self.owners.values():
            held |= other
        for name in names - held:
            obj = self.objs.pop(name, None)
            before = self.saved.pop(name, None)
            if obj is not None and before is not None:
                _visible(obj, before)
