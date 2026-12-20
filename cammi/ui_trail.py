# Cammi - ui_trail.py
# the trail view ("Trail only"). Only a short stretch of the toolpath around the tool is
# drawn: a bit behind it (full colors) and a bit ahead of it (paler), always inside the same operation.
# This file does the driving: it follows the playback, uses the colors of the graph that colors the
# path, and hides FreeCAD's own operation paths and the colored path while it is on.
# The drawing itself (TrailView, trail_range) is in views_3d.py.

import traceback

from cammi import data_builder, views_3d


class TrailControl:
    def __init__(self, data, stack, playback, hider):
        self.job = data.job
        self.records = data.records
        self.stack = stack
        self.playback = playback
        self.hider = hider
        self.starts, self.ends, self.total = data_builder.timeline(self.records)
        self.view = None                 # the TrailView, built the first time it is switched on
        self.on = False
        self.before = views_3d.TRAIL_BEFORE_MM
        self.after = views_3d.TRAIL_AFTER_MM
        self.status = ""                 # a problem message for the View tab (empty = fine)
        self.on_change = []              # called after the trail view was switched on or off
        self.hide_list = []
        try:
            self.hide_list = list(self.job.Operations.Group)
        except Exception:
            pass

    def set_on(self, on):
        """Switch the trail view on or off. Returns False if it could not be switched on."""
        if on == self.on:
            return True
        if on:
            if self.view is None:
                try:
                    self.view = views_3d.TrailView()
                    self.status = ""
                except Exception:
                    import FreeCAD
                    err = traceback.format_exc()
                    FreeCAD.Console.PrintWarning("Cammi: trail view not available:\n" + err + "\n")
                    self.status = ("Trail view NOT available: " + err.strip().splitlines()[-1][:160]
                                   + "  (details are in the Report view)")
                    return False
            self.on = True
            self.hider.hide("trail", self.hide_list)
            self.view.attach()
            self.update()
        else:
            self.on = False
            if self.view is not None:
                self.view.detach()
            self.hider.release("trail")
        for callback in self.on_change:
            callback()
        return True

    def set_range(self, before, after):
        """New lengths (mm of path) behind and ahead of the tool."""
        self.before, self.after = float(before), float(after)
        self.update()

    def update(self):
        """Draw the trail around the tool position of the playback."""
        if not self.on or self.view is None or not self.records:
            return
        pb = self.playback
        i = pb.index_at(pb.t)
        r = self.records[i]
        frac = (pb.t - self.starts[i]) / r.time_min if r.time_min > 0 else 0.0
        j, k = views_3d.trail_range(self.records, i, frac, self.before, self.after)
        label, key, limit = self.stack.current()
        values = self.stack.metrics[key]["values"]
        target = data_builder.is_target(key)
        fade = views_3d.TRAIL_AHEAD_FADE
        pieces = []
        for m in range(j, k + 1):
            color = data_builder.color_for(values[m], float(limit[m]), target)
            if m > i:                                    # ahead of the tool: paler
                color = tuple(x + (1.0 - x) * fade for x in color)
            pieces.append((self.records[m].points, color))
        self.view.set_pieces(pieces)

    def on_move(self, t):
        """Called by the playback after every move in time."""
        self.update()

    def on_recolor(self):
        """The graph that colors the 3D path changed (other graph, other limit): same for the trail."""
        self.update()

    def close(self):
        """The panel is closing: remove the trail and give back what we hid."""
        self.on = False
        if self.view is not None:
            self.view.detach()
            self.view = None
        self.hider.release("trail")
