# Cammi - ui_stock.py
# the stock view ("Show cut material"). The stock is drawn as a surface in the 3D view,
# cut away to the moment the playback is at, and colored by the removal rate (or whatever graph
# colors the path) of the piece that made each spot.
# This file does the driving: it follows the playback, hides FreeCAD's own stock, model and
# operation paths while it is on, and gives the stock the colors of the coloring graph.
# The drawing itself (StockView) is in views_3d.py.
# Playing draws a coarse surface (fast); a moment after stopping it draws the fine one.

import time
import traceback

from PySide import QtCore

from cammi import data_builder, views_3d
from cammi import log

# While playing or jumping: at most DISPLAY_MAX_VERTICES (a 0.1 mm grid of 1260 x 900 is then drawn every second
# square, 630 x 450); a moment after stopping (REFINE_MS) every square, up to DISPLAY_FINE_VERTICES (room to spare
# over data_builder.MAX_CELLS 1 200 000: the grid's sides are rounded up). all 1.13 M points
# while playing made playing and jumping in the chart a lot slower; 250 000 played fine.
DISPLAY_MAX_VERTICES = 300000    # stock detail WHILE playing or jumping. Lower = faster.
DISPLAY_FINE_VERTICES = 1300000  # stock detail when stopped. Lower = faster.
REFINE_MS = 300                  # wait this long after a stop, then draw fine
STOCK_COLOR_STRENGTH = 0.65      # 1 = full color, 0 = grey (slider in the View tab)


class StockControl:
    def __init__(self, data, stack, playback, hider):
        self.job = data.job
        self.sim = data.sim
        self.records = data.records
        self.stack = stack
        self.playback = playback
        self.view = None                 # the StockView, built the first time it is switched on
        self.on = False
        self.strength = STOCK_COLOR_STRENGTH
        self.status = ""                 # a problem message for the View tab (empty = fine)
        self.on_change = []              # called after the stock view was switched on or off
        self.avg_refresh = 0.0
        self.last_refresh = 0.0
        self.hider = hider               # hides/restores FreeCAD objects (shared with the trail view)
        self.hide_list = []
        try:
            self.hide_list = ([self.job.Stock] + list(self.job.Model.Group)
                              + list(self.job.Operations.Group))
        except Exception:
            pass
        self.compare_on = False          # colors "Compare with part"
        self.compare = None              # its data (part heights, flags per piece), made the first time
        if getattr(data, "part_compare", None) is not None:     # made at start-up already
            import types
            self.compare = types.SimpleNamespace(pc=data.part_compare, thread=data.thread_flags, edge=data.edge_flags)
        self.compare_status = ""
        self.refine = QtCore.QTimer()
        self.refine.setSingleShot(True)
        self.refine.timeout.connect(self._on_refine)

    # ---- building ----
    def _values(self):
        """(values, limits, target) of the graph that colors the 3D path."""
        label, key, limit = self.stack.current()
        return self.stack.metrics[key]["values"], limit, data_builder.is_target(key)

    def _build(self):
        import FreeCAD
        try:
            t0 = time.perf_counter()
            values, limit, target = self._values()
            try:
                bottom = float(self.job.Stock.Shape.BoundBox.ZMin)     # the side walls go down to it
            except Exception:
                bottom = None
            self.view = views_3d.StockView(self.sim, values, limit, DISPLAY_MAX_VERTICES,
                                           DISPLAY_FINE_VERTICES, self.strength, target, bottom_z=bottom)
            if self.compare_on and self.compare is not None:
                self.view.set_compare(self.compare)
                self.view.update()
            log.detail(
                "Cammi: stock view %d x %d points, first draw %.0f ms.\n"
                % (self.view.nx, self.view.ny, (time.perf_counter() - t0) * 1000.0))
            self.status = ""
        except Exception:
            err = traceback.format_exc()
            FreeCAD.Console.PrintWarning("Cammi: stock view not available:\n" + err + "\n")
            self.view = None
            self.status = ("Stock view NOT available: " + err.strip().splitlines()[-1][:160]
                           + "  (details are in the Report view)")

    # ---- on / off ----
    def set_on(self, on):
        """Switch the stock view on or off. Returns False if it could not be switched on."""
        if on == self.on:
            return True
        if on:
            if self.view is None:
                self._build()
            if self.view is None:
                return False
            self.on = True
            self._hide_objects(True)
            self.view.attach()
            self.view.mark_full()
            self.sync(True)
        else:
            self.on = False
            self.refine.stop()
            if self.view is not None:
                self.view.detach()
            self._hide_objects(False)
        for callback in self.on_change:
            callback()
        return True

    def _hide_objects(self, hide):
        """While the stock view is on, FreeCAD's own stock, model and operation paths are hidden."""
        if hide:
            self.hider.hide("stock", self.hide_list)
        else:
            self.hider.release("stock")

    # ---- following the playback ----
    def on_move(self, t):
        """Called by the playback after every move in time."""
        playing = self.playback.timer.isActive()
        self.sync(not playing)             # standing still: always draw; playing: not too often

    def sync(self, force=False):
        if not self.on or self.view is None:
            return
        pb = self.playback
        self.sim.goto_record(self.records, pb.index_at(pb.t))
        now = time.perf_counter()
        wait = max(0.03, 2.0 * self.avg_refresh)
        if force or now - self.last_refresh >= wait:
            if self.view.fine or self.view.paused:
                self.view.set_detail(False)
            self.view.update()
            done = time.perf_counter()
            self.avg_refresh = 0.7 * self.avg_refresh + 0.3 * (done - now)
            self.last_refresh = done
            if pb.timer.isActive():
                self.refine.stop()
            else:
                self.refine.start(REFINE_MS)

    def _on_refine(self):
        if not self.on or self.view is None or self.playback.timer.isActive():
            return
        self.view.set_detail(True)
        self.view.update()
        if self.view.n_layer_faces:
            log.detail("Cammi: stock view: the pieces where a thread mill cut, %d faces in %.0f ms.\n"
                       % (self.view.n_layer_faces, self.view.layer_ms))

    def on_pause(self):
        """The play button was pressed while playing: draw the exact moment, then the fine one."""
        self.sync(True)

    # ---- compare with the part ----
    def _make_compare(self):
        """The part's heights on the grid and which pieces are thread mill / edge break cuts (once; ~0.03-0.5 s)."""
        import types
        from cammi import part_compare
        t0 = time.perf_counter()
        pc = part_compare.compare_from_job(self.job, self.sim)
        if pc is None:
            self.compare_status = "No part to compare with: the job has no model with a shape."
            return None
        cmp = types.SimpleNamespace(pc=pc,
                                    thread=part_compare.thread_flags(self.records),
                                    edge=part_compare.edge_flags(self.records, data_builder.op_kinds(self.job)))
        log.detail("Cammi: compare with the part: its heights on the grid in %.0f ms (%d spots next to walls read "
                   "again).\n" % ((time.perf_counter() - t0) * 1000.0, pc.n_wall))
        self.compare_status = ""
        return cmp

    def set_compare(self, on):
        """Color the stock by how it compares with the part, or like the path. Returns False if it cannot."""
        if on and self.compare is None:
            try:
                self.compare = self._make_compare()
            except Exception:
                import FreeCAD
                err = traceback.format_exc()
                FreeCAD.Console.PrintWarning("Cammi: compare with the part not available:\n" + err + "\n")
                self.compare_status = ("Compare with the part NOT available: " + err.strip().splitlines()[-1][:160]
                                       + "  (details are in the Report view)")
                self.compare = None
            if self.compare is None:
                return False
        self.compare_on = bool(on)
        if self.view is not None:
            self.view.set_compare(self.compare if on else None)
            self.sync(True)
        return True

    # ---- colors ----
    def on_recolor(self):
        """The graph that colors the 3D path changed (other graph, other limit): same for the stock."""
        if self.view is None:
            return
        values, limit, target = self._values()
        self.view.strength = self.strength
        self.view.set_colors(values, limit, target)
        self.sync(True)

    # ---- state, for Refresh ----
    def get_state(self):
        return {"on": self.on, "strength": self.strength, "compare": self.compare_on}

    def set_state(self, state):
        self.strength = float(state.get("strength", self.strength))

    def close(self):
        """The panel is closing: remove the stock view and give back what we hid."""
        self.refine.stop()
        self.on = False
        if self.view is not None:
            self.view.detach()
            self.view = None
        self._hide_objects(False)
