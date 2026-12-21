# Cammi - CAM Toolpath Inspector & Simulator for FreeCAD

![Cammi in FreeCAD: a toolpath playing on the stock, colored by removal rate, with graphs and G-code](https://github.com/user-attachments/assets/c171c6a4-5d7d-4b74-a2ae-3b7a1e69b32a)

**Cammi**, short for *CAM Inspector*, is a pre-post simulation and inspection addon for FreeCAD's CAM
Workbench. It lets you visualize, analyze, and catch issues in toolpaths before sending G-code to a machine.

Cammi never changes your job or your G-code: it only reads them.

> **Beta:** the main features work, but so far Cammi has only been tested by me, on a few jobs and one
> machine (FreeCAD on Windows, and briefly on macOS). Check important results yourself before you run a job.
> Please report what works and what doesn't on yours, in the [issues](https://github.com/blue-vial/Cammi/issues).

---

## Features

- **2.5D Height-Grid Stock Simulation:** stock removal shown as it happens (`Show cut material`), tool
  engagement tracking, and adjustable stock color strength.
- **Synchronized Multi-Graph Stack:** stacked graphs sharing one timeline (Chip Thickness, Removal Rate, Feed
  Rate, Chip Load, Engagement, Radial Width, Axial Depth, and Power, Torque and Cutting Force estimates). Each
  graph has a limit line you can drag; the toolpath in the 3D view takes the colors of the chosen graph.
- **Interactive 3D Overlays:** color legend with several palettes (Viridis, Cividis, Turbo, Storm), trail
  view, tool display with the coated cutting length in gold, and a mini play bar when the panel is hidden.
- **Unified Issues Panel:** cuts over the limit, rapid moves through material, holder and shank collisions
  with the stock, cuts deeper than the cutting edge, plunges faster than the plunge feed, chips thinner than
  the material's minimum, and gouges into the part. Click an entry to jump to it.
- **Cycle-Time Breakdown:** time per operation, split into cutting, air cutting, rapid moves, dwells and tool
  changes.
- **Stock-vs-Part Comparison:** gouges (cut into the model) in red, uncut material in blue, on size in green.
- **Material & Tool Presets:** a built-in material table (Aluminium 6061-T6) gives chip thickness targets and
  minimums per tool diameter. Power, torque and force are estimated with the Kienzle formula; the power limit
  is your spindle's rated power times 0.8 (the share that reaches the cutter). You can save your own limit per tool and material.
- **G-Code Synchronization:** the job's path commands, linked both ways with the 3D playback.
- **Feeds tab:** what was measured per operation, to help you tune feeds and chip loads. Its feed suggestions
  are experimental and off by default.

### Supported tools

Flat end mill, ball end, bull nose, tapered ball nose, chamfer and V-bit, thread mill (with its thread form)
and drill (including the drilling cycles G73, G81, G82, G83 and G85). Lollipop, keyway, slitting saw, tap and
probe are skipped, and the Issues tab says so.

---

## Installation

Requirements: FreeCAD 26.3 or newer with the CAM Workbench. Nothing else: Cammi uses only Python, numpy, Qt
and Coin3D, which come with FreeCAD.

### Addon Manager
Cammi is not in the Addon Manager's list yet, but you can add it yourself:

1. Open FreeCAD's preferences (**Edit > Preferences**, on macOS **FreeCAD > Preferences**) and choose
   **Addon Manager**.
2. Under **Custom repositories**, click the **+** button. Fill in the repository URL
   `https://github.com/blue-vial/Cammi` and the branch `main`, then click **OK** twice.
3. Open **Tools > Addon Manager**, search for **Cammi** and click **Install**.
4. Restart FreeCAD.

### Manual installation
1. Download this repository (**Code > Download ZIP**) and unzip it.
2. Rename the folder to `Cammi` and put it in FreeCAD's `Mod` folder. To find that folder, type
   `App.getUserAppDataDir()` in FreeCAD's Python console (**View > Panels > Python console**); `Mod` is
   inside it. Make the `Mod` folder if it is not there yet.
3. Restart FreeCAD.

---

## Quick Start

1. Open a FreeCAD document containing a **CAM Job**.
2. Switch to the **CAM Workbench**.
3. Click the **Cammi** button, after CAM's own toolbars (or **CAM > Cammi** in the menu). The panel opens and
   the job is simulated: a few seconds, longer for a large job.
4. Play, scrub, or step through the toolpath with the playback buttons. After a click inside the panel, the
   keyboard works too:
   - **Space:** Play / Pause
   - **Left / Right Arrow:** Step backward / forward
   - **Home / End:** Jump to start / end
5. In the graphs: click to jump, **mouse wheel** to zoom, **Shift + wheel** or **middle-drag** to move,
   double-click to show everything, right-click for the graph menu.
6. After changing the job, click **Refresh**. Click the Cammi button again to close it: Cammi removes
   everything it drew.

Cammi writes a short summary in FreeCAD's Report view (**View > Panels > Report view**). For all the numbers
and timings, switch on **Settings > Report > Details in the Report view** in the Cammi panel.

---

## Notes & Limitations

- **Pre-Post Processor Inspection:** Cammi inspects FreeCAD's CAM operation paths before post-processing.
  It does not simulate a machine or its controller.
- **Height grid:** the stock is a grid of 0.1 mm columns (wider for very large stock), with extra layers where
  a thread mill cuts under material. Fast and exact enough for 3-axis milling; tools that cut under overhangs
  (lollipop, keyway) are not simulated.
- **Estimates:** power, torque, force and the chip thickness targets are engineering estimates from material
  constants and standard tool geometry. Your tested speeds and feeds always come first.
- **Workholding:** holder and shank collisions are checked against the stock only. Clamps, vises and other
  fixtures are not checked.

---

## License

Copyright (C) 2026 blue-vial

Cammi is free open-source software licensed under the **GNU Lesser General Public License v2.1 or later
(LGPL-2.1-or-later)**. See `LICENSE` for details.
