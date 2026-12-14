# Changelog

## Unreleased

### UV Check: Layout only, Fix All, Split to Tile (2026-12-14)

- The report shows the layout (uv_tiles) only, as counts - no Select / Step per row.
- Fix All (blue): small broken islands unwrapped anew and packed on their tile, spots in
  the big islands unwrapped with 3 rings of neighbours (border pinned); a step that leaves
  more wrong faces is undone. What it cannot fix ends selected in Edit Mode - delete it
  and start that spot over. Heal Torn UVs sits beside it (out of the U menu / 03 row).
- Off its tile: [Select] [Split to Tile] - each piece split off (border marked as seam),
  moved onto its own tile and left selected to put in place.
- Update Paint UV stays as one button; the paint UV's own categories are not shown.
- Green ("UV OK") when the layout's errors cover less than 5% of the surface; the
  timer row and the close X are gone; the whole check (report, Fix All, Auto Layout
  Selected, Match Tiles) is one collapsible box.
- The UV Check button no longer turns blue when open; a wide colour swatch carries the
  state: green under 5% of the surface wrong, orange 5-20%, red above 20% (the button
  turns red too).
- Faster panel: the UV Check button hashed both UV maps on every redraw to see if its
  result was outdated (~37 ms on a 55K-face mesh); now only after the mesh changed
  (depsgraph / undo / load) - 0.6 ms.
- Faster sidebar overall (WALL_Left, Object Mode): ~74 ms of add-on Python per redraw
  down to ~5 ms. The Split Parts counts, uv_normal collapsed check, "a tile's ALB_ is
  outdated" and Seam Fix's why-not are kept until the next change (steps.memo) instead
  of reading every face attribute / UV each redraw; tile override and NOR_ stamp file
  checks go through the 2 s file cache (Google Drive stats).
- Tile texture rows keep their Baked / Outdated state until the next change: the bake
  stamp hashed the tile's faces + projection inputs every redraw (~11 ms a tile).
  Rack_right: 128 ms -> 8 ms a redraw.

### Heal Torn UVs (2026-12-14)

- New button under Project Pin Border (03, uvMesh row): faces whose corners sit in two
  islands (a sliver or a spike out of an island border - Project Pin Border can leave them)
  are laid back into one island: the corners that belong stay (uv_tiles: the face's tile;
  else the side joined by no-seam edges), the others are rebuilt from the face's 3D shape
  and snapped onto the island's own vertex. Selected faces, or all visible; active UV map.
  A face that would stay torn or come out mirrored is left as it was.

### Texture Tiles: a tiled object always lands on uv_tiles (2026-12-14)

- Whenever a tiled object becomes active, or goes into Object or Edit Mode, uv_tiles is
  made the active UV map (the one the UV Editor shows and edits). Texture Paint left
  uv_normal active and nothing switched back. Not in the paint modes (they paint through
  uv_normal), not while a bake runs; a click on uv_normal in the list stays until the next
  mode or object change.

### Fix: Baked Tiles showed nothing in Edit Mode (2026-12-14)

- The tile materials read a UV map GN-Tiles made (MCP_TILE_VIEW); Edit Mode drops
  GN-made UV maps, so the tiles had no UV there. They read uv_tiles itself now (Repeat
  images: tile k at u + k shows the same pixels; the Edit Mode tile view stays right).
  During an export GN-Tiles still writes each tile's 0-1 layout into uv_normal.

### Texture Tiles: the bar and the view follow the tiles (2026-12-14)

- A tiled object's view is Processing | Baked Tiles (no one-texture Baked view).
- The 04 / 05 bar's ALB_ / NOR_ dropdowns set every tile's Bake | Load (Load shows when
  all tiles are on Load). Load is offered only when every tile's file is in 02.Overrides
  ("Load (not found)" stays on Bake); then an export button beside it writes the tiles
  there and picks Load. Each tile row has the same Bake | Load rule.
- Finalize follows each tile's own mode; the bar's inpaint button is per tile now (rows).

### Fix: 03 / 05 / 07 outdated again and again in Edit Mode (2026-12-14)

- In Edit Mode the mesh data reads empty: the stamps saw "mesh shape, uv_normal changed"
  and every bake / Finalize warned again. The last Object Mode reading (or a mesh copy)
  stands in now.
- Showing a tile moved uv_tiles -1 / +1 with float noise, which changed the tiles' stamps:
  the layout comes back exactly.
- A tile bake puts a shown tile's layout back first; 05 says a tile's ALB_ is outdated
  instead of the whole-object one.
- UV Check runs in Edit Mode (it crashed) and checks the real layout while a tile is shown.
  Its button now also sits at the top of 04 and 05-06-07 Textures.

### One texture row everywhere; names open in the UV Editor (2026-12-14)

- Every texture list (06 Inpainting, Tile Textures, Advanced, 07) uses one row layout
  (baking/texrow.py): name | edit buttons | Bake/Load dropdown | file | export, folder |
  refresh - the columns line up from row to row.
- A click on any texture name shows it in the UV Editor: this window's, else its Image
  Editor turned into one, else a new window. A tile's texture shows with the tile's UVs.

### Texture Tiles: whole-object texture inside Advanced (2026-12-14)

- A tiled object always shows 05-06-07 Textures; the switch no longer swaps panels.
- Advanced holds the object's own ALB_ / NOR_ (uv_normal) rows - show, Bake|Load, export,
  folder, refresh - and "Bake one texture for the whole object too" (off: only the tiles
  are baked). Seam Fix's Texture lists "Whole object" while that ALB_ exists.

### Texture Tiles: Fix Seam per tile, Tiles | One texture switch (2026-12-14)

- Fix Seam / Seam-leveling / Bake / Apply work on the tile chosen in Texture: they run on a
  helper (the tile's faces, its uv_tiles square as uv_normal, the tile's ALB_); the object
  shows as wire meanwhile. Apply writes the tile's ALB_ file (backup in _seamfix_backup) and
  the new layout into the tile's faces of uv_tiles; the tile stays current. Reset drops it.
- [Tiles | One texture (debug)] switch on top of 05 and 07 while the debug view is on, and in
  Advanced - the way back to the tiles.

### Texture Tiles: tiles only, Seam Fix per tile (2026-12-14)

- A tiled object's bakes (05, 07, Finalize) make only the tiles' ALB_ / NOR_; the object's
  own ALB_ / NOR_ on uv_normal only with Advanced > One texture for the whole object (debug).
  Steps 05 / 07, Lock and Finalize count the tiles; Export checks each tile's files.
- Level / Blur Seam: a Texture dropdown picks the tile's ALB_ - the seams of that tile's
  faces on its uv_tiles square, preview in the tile's material, Apply into its file.

### Texture Tiles v2: UV Check, Update Paint UV, 05-06-07 Textures (2026-12-14)

- UV Check (03, Texture Tiles box): checks uv_tiles and uv_normal for Folded, Overlapping,
  Collapsed, Off its tile / Outside 0-1, plus notes (Stretched, Uneven tiles). Counted in
  groups of faces, tiny groups apart. Grey / amber / blue / green swatch; the popup selects
  a category or steps through it group by group (the stepping row stays in the panel).
  04 and 05-06-07 always show a line while something is to fix.
- Update Paint UV: only the faces UV Check flags on uv_normal get a new place (their uv_tiles
  shape when healthy, else unwrapped, at the paint UV's pixels per metre), packed around the
  rest LOCKED - every other face keeps its UV exactly, so its painting stays.
- Fix All Tiny (uv_tiles): unwrap the tiny folded / collapsed groups with a pinned ring.
- Auto Layout (was Arrange UV on Tiles) repacks uv_tiles' own shapes (hand edits stay) with
  Even Density; Auto Layout Selected (Edit Mode); Match Tiles.
- The "Work on" switch is gone: a warning when uv_normal is the active map, Edit uv_tiles.
- A tiled object shows one panel, 05-06-07 Textures (05, 06, 07 folds + every tile's ALB_ /
  NOR_ with Bake|Load) - 07's whole-object rows that could not Load a tile are gone. The
  old panels come back with Advanced > One texture for the whole object (debug).
- Split Parts only in 03 (the main file's or the work window's); the Object Data panel is
  removed, 09 shows one line, IO in a work window shows the folders only.

### Texture Tiles: the layout map is uv_tiles (2026-12-14)

- uv_final is now called uv_tiles (the artists' map; the FBX still gets it as uv_normal).
- Old files: uv_final is renamed on load, on Receive from an older work file and on leaving
  Edit Mode; data, edits and bake stamps stay.
- Plan for Texture Tiles v2 in docs/PLAN_texture_tiles_v2.md.

### Texture Tiles: a tile's texture under its UVs (2026-12-14)

- Clicking a tile's ALB_ / NOR_ row shows the image and moves all of uv_final so that tile sits
  on 0-1 under it, in Edit Mode (from Object Mode it enters Edit Mode, uv_final active), so the
  UVs can be edited against the texture.
- Leaving Edit Mode puts the tiles back on their squares; the move is read from the data
  (MCP_TILE against u), so undo and faces moved by hand are safe. Arrange UV on Tiles and the
  tile Inpaint allow for a moved layout.

### Renaming the project with work files out (2026-12-11)

- An object sent out to a work file keeps its old texture files when it is renamed (copies, not
  moves): the work file still uses them by the old name.
- The export's and Check Textures' clean-up no longer bin a linked work file's textures, nor the
  01.Bake original of a texture the main file shows from the Export folder.
- 08 Lock Finish: a Texture Tiles object is checked for its tiles' textures in Export (it read
  Missing for a whole-object ALB_ / NOR_ that is never exported).

### Texture Tiles: inpaint on the tiles only (2026-12-11)

- With Texture Tiles on, 06 lists each tile's ALB_ (Inpaint + Undo) instead of the uv_normal
  ALB_ / BAo_, which can no longer be inpainted: bake everything to the tiles, then paint there.
  Camera photos stay. The copying of uv_normal inpaints onto the tiles (same day) is gone again.
- A tile's ALB_ inpainted since its bake is kept in _previous when the tile bakes again (Undo
  brings it back).

### Work window: refetch the budget, tiles in Viewport Overlays (2026-12-11)

- A refresh button beside Send Back (and in Polycount Estimation) reads the object's triangle
  budget again from the main file - from its autosave when that is newer, so a Calculate there
  counts before it is saved.
- Viewport Overlays > Guides has one Texture Tile switch (3D View and UV Editor together, also in
  the Texture Tiles box) when the active object uses tiles; the tint hides with the overlays.
- "Work window: ... of" shows the main file's name again.

### Texture Tiles: Arrange UV on Tiles keeps the uv_normal shapes (2026-12-11)

- Unwrap All Tiles is now Arrange UV on Tiles (and the button on each tile): instead of unwrapping
  again it takes the islands of uv_normal in exactly their shape and packs them onto the tile
  of their split part. They are only moved, turned by 90 degrees where that gains room, and
  scaled by one amount per tile.
- Work on uv_normal: the UV Editor shows uv_normal in Object Mode too. In the Baked Tiles view
  it showed the tiles' layout on top of itself.

### Split Parts: one part per face, and the Tile dropdown (2026-12-11)

- Assigning faces to a split part takes them out of every other part: the last one wins.
- Fixed: a part added while Texture Tiles is on could stay on "(new)" with no Tile dropdown.
  It now has one right away, also in Edit Mode.

### Project Pin Border (2026-12-11)

- U menu (U, then P) and 03. Mesh Editing: projects the seam islands of the selected faces from the view
  (nothing selected: all), pins their borders there, and unwraps the inside between the pins
  (Angle Based, then Minimize Stretch; Relax in the redo panel sets how long).
- The projection is scaled to fit 0-1, always without perspective. It refuses to write over the
  scan's own UV map while the mesh has a uv_normal.

### Seams and UVs survive Ctrl+Z after the Decimate Brush (2026-12-11)

- Blender 5.2.2 loses every seam, UV map, color and face set when Ctrl+Z steps back past the
  end of a Dyntopo session (the Decimate Brush) and Dyntopo is left again. The add-on now
  remembers them at that undo and puts them back, also before a save and before Send Back.

### Folders follow a renamed room (2026-12-08)

- A folder setting (Scan Textures, Bake, Export, Photos, Overrides) whose folder is gone points
  at the same folder next to the .blend when it is there, on open and before every save: a room
  folder renamed (13.PanelA_Open -> 14.PanelA_Open) no longer leaves the add-on on the old name.
- A folder that exists is never changed, and one with nothing like it next to the file stays as
  it is (an Export into the Unity project on another computer is not reset).
- The bake and export folders are made only inside the .blend's folder or where their parent
  exists: a save no longer makes an empty copy of the old room folder.

### Camera boxes deleted (2026-12-08)

- RealityCapture puts a small closed box at every camera into the scan mesh (15.Curtains01:
  157 boxes for 157 cameras), textured from the photos. Import Scan Folder deletes them.
- 01 Setup: Delete Camera Boxes finds them in every mesh of a file made before (the scan and
  its Remesh copy, where the Decimate left them as small leftovers), selects those objects,
  lists the count and deletes them on OK. About 5 s for a 15M-face scan, no Edit Mode. Objects
  sent out to a work window are skipped.

### No full-size Remesh copy in the main file (2026-12-08)

- A 0C Remesh copy whose Decimate was left to a work window that never comes (Automate's
  Keep Local, a Send Out that failed, End Link, Keep Local) gets its Decimate in the main file,
  as the window would: the Estimation's budget, GN muted, locked until Apply. Before, it stayed
  the whole scan (15M faces) with its GN on, and the file was barely usable.
- A file saved like that is fixed when it opens.
- Above 2M faces a new Decimate starts with its preview off (the panel shows the ratio's
  estimate): each preview evaluation of a scan takes minutes.
- Import Scan Folder saves the new file in Solid view, with every Spreadsheet on the original
  mesh and the selection only, and the scan slimmed.

### Import Scan Folder (2026-12-08)

- 01 Setup: Import Scan Folder takes a RealityCapture delivery (FBX with the mesh and every
  camera, CSV, undistorted `00000.jpg` photos, in any sub-folders) and makes a ready main file
  `ENV_<nn>_<Name>.blend` at the folder's root. A popup shows what was found and what moves first.
- A background Blender sorts the files into 00.Scan/00.Photos and 00.Scan/01.FBX/fbx, imports,
  checks the CSV against the cameras, levels the floor to Z=0, turns the object along X with the
  cameras on -Y, applies a scale (mesh and cameras at scale 1), gives every camera its photo and
  runs Project Setup (prefix PROP by default). The status bar shows progress; Esc stops, a new
  run goes on from there. Then the file opens.
- The scale is a guess: the 90th percentile of the camera heights is taken as 1.65 m (the
  photographer's top row). 01 Setup shows it with Rescale (a value, or a measured vs shown
  length), allowed until EXPORT has objects.

### Knife back on K, Surface Cut on Shift+K (2026-11-10)

- Edit Mode: K is Blender's own Knife again; Surface Cut moves to Shift+K (in place of Blender's
  Knife Select Through).

### Boundary Extrude (2026-11-06)

- uvMesh row and Edit Mode right-click (face select): every seam on the selected faces is cleared,
  their border too; the faces stay and an exact copy of them, joined to their border by walls,
  moves along their normal. Click / Enter confirms, Esc takes everything back. Only the copy's
  border is a seam, and the copy stays selected.
- A copy rather than an n-gon: it keeps the surface's shape, so it cannot poke through it.
- A whole closed part has no border and is refused with nothing changed.

### Stop at Seam; Enter / double click end a cut open (2026-11-06)

- Stop at Seam (new toggle, Surface Cut only): the path ends on the first seam it reaches, a
  magenta dot in the preview. A click on or past it finishes the cut without an island: its edges
  selected, and a seam with Auto Seam. A seam under the first click does not stop it.
- Surface Cut and PolyCut finish the same way: Enter / double click end as an open line; Shift +
  Enter / Shift + double click or a click on the first point close it; too few points: the tool
  keeps running. PolyCut's closing preview only shows while Shift is held.

### Surface Cut on K: a cut that walks over the surface, one island per loop (2026-11-06)

- Edit Mode: K is Surface Cut, Blender's Knife moves to Shift+K. Click points (snapped like the
  Knife: vertex, else edge, else face); first point or double click closes, Enter: open line,
  Shift: grey closing preview, Backspace / Ctrl+Z: drop the last point, Esc: cancel.
- The path walks face to face over the surface (a plane through two points standing on the
  surface; wraps around a leaf's edge; steered where a leaf bends; along the open rim; the mesh's
  edges as a last resort), so it never jumps to another surface. The first click locks the piece;
  later clicks land on it (behind other leaves along the ray, else its nearest point).
- Preview while drawing: yellow, red where this view cannot see the path (behind faces or turned
  away), cyan along the open rim, orange along existing edges.
- The cut splits the crossed edges and faces in one undo step. A closed loop splits its piece
  into one island; the outline is exactly that island's border.
- New toggles (03 row, tool header): Invert (Select Faces picks the rest of the piece) and Close
  Border (the open rim stretch is part of the outline and its seam). Like the others they also
  apply to the last cut when switched afterwards (mcp_cut_rim, mcp_cut_piece remembered).
- K / J back to Blender's own in PolyCut: PolyCut no longer overrides K (K is Surface Cut now);
  the J popup is gone, Vertex select right-click Selected as Seam stays.

### PolyCut: one-island seams, a live preview, Select / Auto Seam toggles, K in Edit Mode (2026-11-06)

- A closed cut through the mesh gives one closed seam: the line splits the mesh into pieces and
  a piece is inside when most of its area is, so a long bent face can no longer leave a gap.
  The seam is only the outline: no edge the cut added across a face.
- While drawing, the cut is previewed on the mesh: yellow on the surface the view sees, fainter
  on every layer behind it with Cut Through. Points are drawn as discs that scale with the UI
  (they were 1 px on some GPU backends) and the first point is green once it can close the shape.
- 03 Mesh Editing row: Select Edges, Select Faces, Auto Seam, PolyCut, Cut Through, Clear Face
  Sets, Clean Floating. Select Edges / Faces (one at a time): no popup, Edit Mode with the cut
  edges / the faces inside selected. Auto Seam: the outline a seam right away, no popup.
- The last cut is remembered on the mesh (mcp_cut_edges, mcp_cut_inside) until the next one:
  switching Select Edges / Faces / Auto Seam on afterwards applies it to that cut.
- Edit Mode: K starts PolyCut in place of Blender's Knife; Ctrl+Shift+K also works in Edit Mode.
  Vertex select right-click: Selected as Seam (e.g. the path J just made).
- Known issue: PolyCut started in Edit Mode (K) does not work perfectly yet - check the result,
  or use Ctrl+Shift+K (Sculpt Mode) for now.

### PolyCut: a clean cut, then only Set Seam (2026-11-06)

- PolyCut (Ctrl+Shift+K, Ctrl+Click) works like Living Lacquer's: click points, click the first
  point (it turns green) or double click for a closed shape, Enter for an open line, Esc to cancel.
- The mesh is cut exactly along the line. Cut Through (the tool's header and 03 Mesh Editing):
  on - through the whole mesh, the back too; off - only the faces the view sees.
- After the cut its outline shows in yellow and one popup asks Set Seam or No Seam. A closed shape
  gives the border of what is inside (one island), an open line the edges on it: no seam across
  a face the cut split. The cut stays either way; Ctrl+Z takes it back.
- PolyCut no longer makes a face set and no longer opens Set Faces; L is gone from the tool.
  Clear all Face Sets stays in 03.
- Edit Mode right-click (Face select): Clear Seam and Boundary as Seam at the top, as in Living
  Lacquer. Set Faces is no longer in the right-click and Face menus.

### Receive: the preview always shows the latest ALB_ and NOR_ (2026-11-04)

- Receive now reads the object's ALB_, its inpaint and NOR_ again from their files, whether or
  not the work file sent them. Before, a texture on Load in 02.Overrides kept its old pixels
  after the work file changed that file. An image with unsaved edits in the main file is left
  alone, and Receive's report names it.
- Fix All and Fix + Export now reload every Load texture from 02.Overrides first. Fix All also
  works with nothing to fix, as a one-click reload.
- Export always takes the latest file in 02.Overrides for a texture on Load, Locked or not.
  Before, a Locked object kept the copy made when it was locked. Baked textures on a Locked
  object stay as they were locked, and a Locked copy stays if its override file is gone.

### Seam Fix: an old version sharing materials no longer takes over the preview (2026-11-04)

- Level Seam and Blur Seam could treat another object using the same materials as the previewed
  one. Apply then stopped with "No uv_normal on ..." and the sliders stopped updating, with
  nothing written to ALB_. The preview now stays on the object it was started on.

### Bakes stay valid between computers; black bakes are caught (2026-11-04)

- Offloaded scans were linked with this computer's full path (`D:\ggdrive\...`), so on another
  computer they opened as empty meshes: bakes read as outdated and asked for a rebake. Links are
  now relative, older ones turn relative on the next save, and a link that did not open is
  looked for on this computer when the file opens.
- A scan that did not open no longer outdates its bakes, and Originals shows a red line naming
  it. Bake from Source, Send Out and Offload refuse it: before, they could replace the real scan
  file with an empty one.
- An all-black BAo_ or ALB_ no longer reads as current: the object drops out of Baked, Export
  reports it and a rebake replaces it. A bake that comes out black now stops with an error and
  leaves the old file alone. Blender's temp folder is made again before each Cycles bake, a
  known cause of black bakes at 4K and above.

### Export: one Unity script per project (2026-11-04)

- Every export folder got its own `Editor/MCPTexturePostprocessor.cs`, and two copies in one
  Unity project stop it compiling (CS0101). When the export folder is inside a Unity project,
  the script now goes to `Assets/Editor/`, other copies move to the Recycle Bin (noted in the
  report), and `.git/info/exclude` keeps it out of commits on this machine. The team only needs
  the `.meta` files. Outside a Unity project it still travels with the export folder.
- The script is written before the textures, so a Unity refresh during a long export can't
  import them without its settings.

### Export: a transform fix no longer sends objects back to Raw (2026-11-04)

- Fix / Fix All / Fix + Export apply the transform by rewriting the mesh's local numbers, which
  read as "mesh shape changed": BAo_, ALB_ and NOR_ went outdated and the object back to Raw
  though nothing moved in the world. Bakes that were current now stay current, with their bake
  times; a real mesh edit still outdates them. A Received object stays Received and its Receive
  doesn't warn.
- Locked objects get the transform fix too (textures, stamps and the lock stay). They were
  skipped, so their Fix button stayed red and did nothing.
- 03's route line no longer raises an error on a 2D Only Project object with a BAo_.

### Overrides: one 02.Overrides per room (2026-10-29)

- A work file (saved in 01.Bake) read `//02.Overrides` against itself and loaded from, or
  exported to, `01.Bake\02.Overrides` - a second folder per room. In a work file the
  Overrides folder is now read against its main file: every file of the room shares the
  room's `02.Overrides`, so a texture can be loaded (and locked) from a work file too.
- Send Out keeps the folder relative; saving a work file turns an absolute or `//..\` one
  into the main-file form. In a work file the folder shows read-only (set in the main file).
- On open, every Loaded ALB_ / NOR_ is pointed at the room's override file (the missing-file
  relink used to take the same name from Export).
- A Load whose file is only at the old `01.Bake\02.Overrides` stays on Load (never flipped
  to Bake); Check Project / Fix moves such a work-file copy into the room's Overrides
  instead of the Bake Folder.

### Export: Fix Transforms keeps a parented object clean (2026-10-28)

- Fix Transforms on an object with a scaled / rotated parent (a scan under its camera
  Empty, scale 0.1) left the object's own transform as the inverse of the parent's (scale
  ~10 plus a rotation). The world looked right, but the object stayed hard to work with.
  The parent now goes into the parent inverse: the object stays a child, with scale 1 and
  no rotation of its own, and nothing moves.
- The Export check flags such an object ("rotation/scale only cancel the parent's"), so
  Fix cleans the ones already in a file.

### Projection Painting: camera lens shift, modifiers above the projection (2026-10-27)

- The projection now uses each camera's lens shift (Shift X / Y). Metashape cameras
  imported by LivingLacquer carry their calibrated principal point there. Before, a camera
  with a large shift projected the wrong part of its photo (e.g. the backdrop, showing
  white). Camera scoring and the visibility check use it too. The node groups rebuild
  (version 15); the shift is driven from the camera, like Focal.
- Each camera row shows its lens shift ("Lens +0.27 +0.00") when it isn't zero, red past
  half a photo: worth checking that sensor's calibration in Metashape. It is separate from
  the X / Y fields, which are the object's own photo nudge.
- A modifier from another add-on above GN-CameraProject (MeshBuildTimelapse's playback)
  gets a red warning in 04 with **Move Below**: it goes to the end of the stack, before
  GN-Final. Above the projection, the cameras projected onto that frame's build stage, so
  paint followed the frame and "VCMix does not match the mesh" could stop painting.

### Check Project / Fix replaces Auto Detect and Fill Folders (2026-10-26)

The IO Folders & Collections button **Check Project** checks the open main file. It reads
everything and changes nothing:
- the role folders;
- every object's own textures (they belong in the Bake Folder; a Loaded ALB_ / NOR_ in
  Overrides);
- each linked work file, read by a background Blender: it belongs at the top of the Bake
  Folder, pointing at this main file and Bake Folder.

The report opens when the check is done:
- What is wrong is red.
- A file found twice is merged when identical. When the copies differ, you pick which one
  stays, with both dates. The linked copy is the default; a Locked object keeps the Bake
  Folder's.
- One **Fix** button:
  - goes one object at a time: moves its textures into the Bake Folder, saves its work file
    there (paths remapped, pointing at this file) and relinks the object here;
  - checks each object (its link state, images, work file). The first failure stops Fix,
    and nothing is removed then.
  - Once every object has passed, it sends what was left behind to the Recycle Bin, removes
    the folders that are left empty, makes missing folders (02.Overrides) and saves the file.
- Only the add-on's own files are touched, and nothing outside the .blend's folder is
  removed. Scan .blends, photos and scan textures are never touched.

The old Auto Detect jobs (pickers, wiring, viewport, Estimation) are all in **Project
Setup**. A .blend inside 00.Scan no longer gets 01.Bake / Export folders made next to it.
Send Out from such a file warns. This is how Corridor2's bakes ended up in
00.Scan\01.FBX\01.Bake.

### TexOverride module: ALB_ / NOR_ on Bake or Load (2026-10-22)

A new module (Infos row: Tex_override). Each object's ALB_ and NOR_ has its own mode, saved
on the object (survives Drive syncs, Send Out / Send Back):
- **Bake**: 05 / 07 make it into 01.Bake, as before.
- **Load**: the finished file in **02.Overrides** (next to 01.Bake, the new default folder)
  is used as it is - the image points at it, nothing is baked or copied into 01.Bake.
- **07 Generate Normal** shows an ALB_ row and a NOR_ row: a [Bake v] dropdown ("Load (not
  found)" while 02.Overrides has no file for it - picking it stays on Bake), the file it
  uses + Show in Folder, Refresh (read the file again after editing it) and Delete Override
  (Recycle Bin, back to Bake). A Load whose file is gone goes back to Bake on Refresh or
  the next bake / Finalize, which then bakes it. A Bake row
  says when an override is found. NOR_ on Bake is generated from a loaded ALB_ (no BAo_
  needed); NOR_ on Load turns 07's button into "Load NOR_".
- **Cameras panel**: the 05. Bake Albedo button is replaced by the two dropdowns; the 05
  panel keeps its button.
- **Finalize** follows the modes: Load points at the file (missing: back to Bake), Bake makes
  it only when missing or outdated (a current one is kept; a saved ALB_ inpaint is dropped
  only when ALB_ is baked new), then locks.
- Lock Finish copies both into Export/Textures; a Locked object's copies are not taken again
  from a changed override until it is locked again.
- Switching Load -> Bake asks for a new bake. A loaded texture is never "outdated"; Export
  reports its size / bit depth as a soft warning and never bakes over it.
- Override files are never recycled with their object, never renamed: an object rename
  copies the override to the new name (the old file stays for other .blend files).
- ALB_ inpaint (06) and Inpaint Final are greyed while ALB_ is on Load.
- Once per file: objects that already have an override file start on Load; an empty
  override folder setting becomes //02.Overrides/. Replaces the Texture Override copy below.

### Camera switch keeps the spot you look at (2026-10-26)

Switching camera inside solo (eye, photo, arrow keys, and in Focus / Lock the Paint brush,
the Fill bucket and the eraser - which now looks through its row's camera too) no longer
jumps: the point of the object nearest the middle of the camera view stays where it was on
screen, as big, in the next photo - zoom and pan are set from it. A point behind the new
camera or far off its photo leaves the view as it was. Entering solo is unchanged.

### View mode buttons in the Selected Cameras header (2026-10-26)

Focus / Lock / Freestyle are a group of their own right after the header's title, the
current one highlighted. The X next to each camera's tools clears only that camera's paint
(its channel of VCMix / VCMix2, or CMX1_ / CMX2_); Clear All Projection (every camera) is
the X in the header, after Isolate. A camera's eye no longer cycles them: it only looks through that camera
(Ctrl+click leaves solo). The selected cameras' big photo is a button: a click shows it
bigger, a click on that looks through the camera.

### Export to 02.Overrides (2026-10-26)

07's ALB_ and NOR_ rows have an Export button before Show in Folder: the texture's file is
copied into 02.Overrides as its override, after a confirm (Overwrite when one is there -
the old one goes to the Recycle Bin). Nothing switches: pick Load to use it. Greyed in the
tooltip's words when there is no file yet, no Overrides folder, or the row is on Load.
The Bake | Load dropdowns carry their name - ALB_Bake / ALB_Load, NOR_Bake / NOR_Load (red
"Load (not found)" without the file) - instead of a label in front. ALB_'s Inpaint sits
right after ALB_ in that row; the separate Inpaint Final button after Finalize + Lock is
gone: once the object is Locked the same button is Inpaint Final.

### Image thumbnails (2026-10-26)

Every image the panels show has a small thumbnail instead of the plain image icon: the
camera photo fields, the Baked Source / ALB_ / photo original / _inpaint dropdowns, 06's
rows, the Inpaint and Liquify boxes, the Clean list. Read from the file the way the File
Browser does (OS thumbnail cache) - a 45 MP photo is never loaded for it; a saved _inpaint
gets a new one. The selected cameras' boxes start with the photo, a square as tall as the
box (a centred crop), then name / tools and the photo field / X Y; Other Cameras' rows
start with their photo. Thumbnails are drawn from pixels the add-on sets (a file's own
preview often left its icon blank).

### 06. Final Texture Fix: Inpainting + Seam Fix (2026-10-26)

Step 06 "Inpainting" is now **06. Final Texture Fix**: the Inpainting rows, then Seam Fix as
its sub-panel (greyed with the step; under the main panel when the Image Editor module is
off). The Image / UV editor keeps its own Seam Fix panel.

### Seam Fix module (2026-10-23, work in progress)

A new module (Infos row: Seam_fix) to hide UV seams of a finished albedo. Panel: 3D view
(MultiCamProject, last sub-panel) and Image / UV editor (MultiCamProject tab).
- **Fix Seam**: overlapping islands are left out and selected; uv_new = uv_normal with islands
  shrunk for room; uv_fixseam unfolds each seam's target side into its source's margin; a
  blend mask fades it in. For hand-painted textures with paint past the island edges.
- **Seam-leveling**: both sides of every seam meet at their average colour, faded into each
  island - the one that helps scans and projection bakes.
- **Bake** to `<image>_seamfix` on uv_new (albedo + alpha, normal map carried along).
- **Original / Mask / Preview / Baked** view switch, **Reset**, **Apply to Files**
  (destructive: originals backed up to `_seamfix_backup`, bakes written over them, uv_new
  becomes the only uv_normal). Apply and Reset are not tested yet - see docs/PLAN_seam_fix.md.

### Project Setup: Collections + Folders, TEMPLATE (2026-10-22)

- The popup opens with a **Collections + Folders** box: the four roles (Objects, Original
  Mesh, Export, Cameras), each collection auto detected (picked, else found by its usual
  name) or picked from a search field, and its folder (detected, or typed / browsed). Applied
  on OK; replaces the "Fill the empty collection pickers" tick. "Set every role folder" is
  now "Make missing bake / export folders" (the folders themselves come from the box).
- **Rename to default** (A↓Z button): in the popup (on OK) and in IO Folders & Collections
  next to the picker, renames the collection to OBJECTS / Original Mesh / EXPORT / CAMERAS.
  Skipped with a warning when another collection already has that name.
- **ROOM_Template is now TEMPLATE** (parts TEMPLATE.Ceiling, ...). Old files: ROOM_Template is
  still found and renamed TEMPLATE by Project Setup's Create step; old part objects count as
  there (no duplicates).
- Create step: **TEMPLATE with the room meshes** on / off (remembered per file). Off: an
  empty TEMPLATE collection. Both ticks now sit in the Collections + Folders box.
- **Resolution** (1K / 2K / 4K / 8K) in the box: the global bake resolution (objects set to A).
- **Texture Override** folder (popup + IO Folders & Collections): an ALB_<name>.png /
  NOR_<name>.png found there is not baked - 05 / 07 copy the file as the object's ALB_ / NOR_
  (into the bake folder), and Export copies the override file into Export/Textures (also one
  added after the bake). Empty = off.

### uvMesh module: uvTube, uvExtrude, Close Hole (2026-10-17)

A new module (Infos row: Uv_mesh). Its row sits in 03. Mesh Editing, under the Decimate Brush.
- **Close Hole** (Edit Mode, face select): the selected faces go, their border becomes one
  n-gon, flattened onto its plane and triangulated (Beauty), wound like the faces around it.
  The mesh's open edges count as border; a hole inside the selection is covered.
- **uvExtrude** (face select): seams inside the selection cleared, its border marked, then
  Blender's extrude along the normal. Enter / click confirms, Esc takes everything back
  (seams too). After it: base ring seamed, top ring not, one random vertical seam per closed
  wall ring. (No unwrap.)
- **uvTube** (edge select): the edges become a curve with the MCP-uvTube Geometry Nodes
  modifier, live until Enter / Esc. Edit the points, Alt+S scales a point's radius,
  Ctrl+Wheel sides, Shift+Wheel segments; the uvTube panel has Sides, Segments, Radius,
  Smooth (Catmull-Rom) and Caps. Enter: the tube's faces go into the mesh with uv_normal
  (u around, v along, caps planar, in 0-1 - pack afterwards) and seams; the source edges that
  had no faces go. Esc: the curve goes, the mesh is as it was.

### Finalize, camera view modes, Send Back that stays final, new ROOM_Template (2026-10-15)

**05 row: Finalize in one click**
- The 05 row is now: green | **05. Bake Albedo** + ALB_ inpaint (the wider part) | green |
  **lock** | **Finalize + Lock** (main file) / **Finalize + Send Back** (work window) | **Send**
  (work window only) | green | gear.
- **Finalize** takes the Processing look as it is now as the final: a saved ALB_ inpaint is
  dropped (Recycle Bin), ALB_ is baked new, NOR_ made from it, then Lock Finish (ALB_ / NOR_
  copied into Export). Nothing is locked if a bake fails.
- In a work window Finalize also puts the origin at the bottom center (Export's check) -
  nothing moves in the world, bakes that were current stay current - locks the object there
  and sends it back. The Send Back button then reads **Send Back Final to Main File**.
- **Send** (after Finalize, work window): send an already final object again without baking.
- **Lock** button (after the middle green pad): Lock Finish / Unlock, in any mode.

**Send Back / Receive**
- Receive of a final: unlocks, takes everything, drops the main file's ALB_ inpaint, centers
  the main object's origin the same way (parent kept), then locks it (Export reads Ready).
- Receive refuses an object locked in the main file unless what comes back is a final.
- Fix: NOR_ came back "outdated" (its stamp was never sent), so a final was not locked.
- Receive keeps the window's verdict: a bake current in the window that reads outdated here is
  stamped again, and the message says what differed (e.g. "BAo_ (Cage changed)"); if the object
  would still be Raw, Receive warns why.
- Send Back writes the mesh in world space whatever the window object's transform.
- Send Back button: **now / budget** tris (was budget / now).

**Camera list**
- The highlighted camera's eye cycles a view mode, one for all cameras:
  **Focus** (camera icon, the default) - Brush / Bucket / Eraser solo their camera first;
  **Lock** (lock icon) - as Focus, and no camera view can be rotated (middle mouse, trackpad,
  numpad 2/4/6/8, Alt+middle drag); **Freestyle** (eye) - the view stays put, the row of the
  camera last painted with is highlighted. **Ctrl+click** the eye leaves solo. Another
  camera's eye starts over at Focus.
- The highlighted row has an **Overlays** toggle (the camera photo). The camera brush no
  longer turns Overlays off; switching camera or brush keeps them as set.
- **Baked Source** row laid out as a camera row: BAo_'s inpaint and a dropdown with its file
  (original / _inpaint - MCP_ and 05 take the one picked, both files stay) where a camera's
  photo is, and a short **03. BAo_ 8K** over the slot buttons.

**Projection**
- A face counts as seen by a camera only when **all its corners** see it (was: its center).
  Removes the ghost of an object painted onto the surface behind it with a saw-tooth edge,
  mostly in cameras 4-6. Paint Textures (CMX_) keep the old mix until Reset Camera Mix.

**Setup File IO**
- **ROOM_Template** is now the one of ENV_05_KR_Corridor2.blend: Ceiling, Floor, Wall_A-D, each
  with its own origin. The old combined room box and Wall_Windows are no longer made; a file
  that has a ROOM_Template only gets the parts it is missing.

### Paint Textures: camera mix and blend mask painted at 1K on uv_normal (2026-10-12)
- New toggle **Paint** in the projection box (on by default): the camera paint buttons paint
  1K textures through uv_normal instead of the mesh's vertices - precise, whatever the
  topology. Off: VCMix / VCMix2 painting as before; MCP_ then reads the vertex layers again.
- **CMX1_<name>**: R, G, B = cameras 1-3, **A = the blend mask**; **CMX2_<name>**: cameras
  4-6 - they work exactly as VCMix / VCMix2: painting a camera brings the projection back,
  Erase lowers the alpha (BAo_ shows), Shift+Erase raises it. Each starts as a copy of what
  VCMix / VCMix2 show. Named like the export textures, PNGs in the bake folder, saved with
  the .blend. (The separate MSK_ of the first version is converted into CMX1_'s alpha.)
- A camera 4-6 stroke turns cameras 1-3 off under it in CMX1_ and brings the projection back
  there (only where the faces turn toward the painted camera; CMX2_'s alpha is the stroke
  marker) - its own undo step: Ctrl+Z once the clear, twice the stroke. Known limit: after a
  Redo, undoing further back can show that area as before the stroke.
- Selection Fill, Clear Alpha, 02 Projected / Baked and Reset Camera Mix (R, G, B from the
  cameras, mask kept) write the textures. A camera may paint a face it sees any part of.
- The bake fingerprint follows the painted pixels; Send Out / Send Back save them first;
  rename, Receive and the clean-up know the textures.
- 05 shows the Bake Route prompt under Processing | Baked, and a warning while From Original
  hides the projection.
- Needs uv_normal and a bake folder (the panel says what is missing). Not yet: carrying the
  paint over to a new uv_normal (0D Retopo, Edit UV) - paint after the UV is final.

### Clean Floating, Decimate Brush detail key, Close Hole (2026-10-08)
- **Clean Floating** (trash button at the end of row 01, Edit Mode, **Ctrl+Shift+L**): select
  a bit of the one big mesh to keep - Select Linked (Normal only, seams ignored), Face then
  Edge select mode, Select Invert, delete the edges: every floating piece goes.
- Keys, all Ctrl+Shift (free in the 3D View, none of Blender's own replaced): **K** the
  PolyCut tool and **D** the Decimate Brush (Object and Sculpt Mode), **F** its detail,
  **L** Clean Floating (Edit Mode). Written on the buttons.
- **Ctrl+Alt+L** Liquify, **Ctrl+Alt+K** Lasso (were L / K) - Image Editor and a soloed
  camera view; free in every editor, so nothing of Blender's is covered any more.
- 02 Select & Set button removed (L with the PolyCut tool, after a PolyCut, Edit Mode's
  right-click / Face menu open it); Clear all Face Sets moved onto the 01 row.
- Camera list: a grey hint line with the solo keys.
- **Shift+Wheel** in the 3D View: zoom at half the wheel's speed (camera views too; Blender's
  zoom-to-mouse / invert-wheel preferences kept).
- Fix: the camera solo keys (arrows, 1-6, X, numpad .) piled up a copy per add-on reload;
  register now clears what an earlier one left behind.
- **Ctrl+Shift+F** in the Decimate Brush: drag the Dyntopo detail like F drags the size
  (Relative px / Brush %: the radial circle at the detail's real size;
  Constant / Manual: Blender's detail edit).
- **02 Select & Set > Close Hole**: the region is deleted, the hole filled with one cap and
  the cap triangulated; the seam option goes on the cap's outline. In Edit Mode a closed
  ring of selected edges (e.g. a seam loop) is enough - the smaller side gets selected.

### EXPORT header: Room and Room Template buttons (2026-10-07)
- Two more hide / show buttons after Cameras: **ROOM** (house) and **ROOM_Template** (box),
  found by their collection names; a button shows only when its collection is in the scene.

### Bakes / exports switch the 3D views to Solid while they run (2026-10-07)
- Material Preview / Rendered views go to Solid when a job starts and back when it ends (or
  is stopped). A Bake from Source shows the scan and swaps its 100+ materials to Emission
  and back; EEVEE in the viewport compiled and loaded all of it, and Blender froze.
- **Fix: Bake from Source hung Blender for good right after the Cycles bake** (stuck at
  ~9 s, 0% CPU). While Cycles is the scene's engine the UI starts Cycles material preview
  renders; setting the engine back made Blender wait for them while holding the Python lock
  they need. The job now waits (at most 30 s) until no preview render runs.

### Bake Route per object: From Original / From Projection / Mixed (2026-10-05)
- **Dropdown at the start of 06's Albedo / Normal / Both row**, each object its own:
  - **From Original:** BAo_ / BNo_ baked from the Bake Source (Cycles); ALB_ / NOR_ are file
    copies of them. Nothing about the projection is checked.
  - **From Projection:** BAp_ rendered from the projection (EEVEE, grey where no camera sees
    the face), BNp_ generated from it (High-pass / AI); ALB_ / NOR_ are their copies.
    Nothing about the original is checked.
  - **Mixed:** VCMix / VCMix2 RGB pick the cameras, their alpha blends BAo_ -> projection
    (ALB_) and BNo_ -> BNp_ (NOR_, a plain mix). The "Projected" slider is gone.
- **Normal Map (the gear at the end of Bake), per object, From Original and Mixed:**
  Original = *From Original's Surface* (BNo_) or *Generated from Albedo High-pass* (from
  BAo_ with the engine below). Projection is always generated from BAp_. Mixed blends the
  two by the VCMix mask.
- **Processing shows the generated normal too:** the original's side generated from BAo_ is
  kept as BNoG_ (a 16-bit file, made again only when BAo_ or the settings change) and MCP_
  shows it when Original = Generated.
- **EXPORT list: normal map toggle** next to the hand - flat normals in the viewport (MAT_ and
  MCP_) while off. Viewing only: the FBX export always writes the normal map.
- **Solo (EXPORT row eye):** after the object and its original are soloed, only the object
  stays selected and active.
- **Nothing is packed any more.** BAo_ / BNo_ / BAp_ / BNp_ are PNG files in the bake folder
  (normals 16-bit). Once per file the old packed BA_ / BN_ become the files BAo_ / BNo_
  (they were baked from the original), each object gets the route it baked with so far
  (projection + Bake Source = Mixed), and ALB_ that was up to date stays up to date.
- **One Processing material (MCP_) holds all three:** a ROUTE frame with two Values (Use
  Original / Use Projection) picks the mask - no rebuild, no second material. Its normal
  shows BNo_ -> BNp_ by the same mask.
- **The route follows Setup:** 0B alone -> From Projection, 0C alone -> From Original, 0D ->
  From Projection plus a prompt. Adding a second workflow keeps the route and shows a
  prompt row in 06 (From Original / From Projection / Mixed / keep). Mixed is only picked
  by hand.
- **Remove one workflow:** X next to 0B removes the projection from the active mesh only
  (modifier, UV_camN, VCMix, camera slots, MCP_, BAp_ / BNp_; the cameras stay; route ->
  From Original). X next to 0C unlinks the original (Bake Source, BAo_ / BNo_; the low poly
  and the hidden original stay; route -> From Projection). Reset still removes everything.
- **Check Textures** (trash next to the material Refresh): lists unused images, stale copies,
  old BA_ / BN_ and this .blend's files nothing uses (optionally the work textures of routes
  not in use); after a confirm the images go and the files go to the Recycle Bin.
- Export checks and Update outdated follow the route; renaming an object renames its work
  texture files too.
- Tested on the LivingRoom file (not saved): migration, From Original (ALB_/NOR_ = BAo_/BNo_
  byte for byte), From Projection (= BAp_/BNp_), Mixed (ALB_ = BAo_ where the mask is 0 and
  BAp_ where it is 1, NOR_ likewise), auto route, both removals, Check Textures.

### Cage per object, normals follow VCMix in Processing (2026-10-05)
- **Cage per object.** The Cage next to the Bake Source (and in Bake Settings) is the active
  object's own; changing it outdates only that object's BA_. **Fit Cage** sets the active
  object to its fit and grows (never shrinks) the other selected ones. Once per file, every
  object gets the Cage its BA_ was baked with (else the old scene Cage).
- **Processing material (MCP_) mixes the normals by the blend mask:** BN_ where baked, NOR_
  where projected - painting VCMix alpha now changes the shading too. NOR_ is the last Bake
  Final's; without NOR_ it is BN_ alone as before. Not an input of ALB_ (no outdated).
- **BA_ outdated says why:** each Bake from Source now records what it depended on, and
  04, Bake Final and the Export check name what changed (vertex / face count, mesh shape,
  uv_normal, Bake Source, Cage, size). BA_s baked before cannot say.
- **Normal Map > Projected** slider: where projected, 0 = BN_ + the generated detail (as
  before), 1 = the generated normal alone (against a noisy or wrong BN_).

### Handmade: new UVs, rebaked on itself (2026-10-01)
- **Edit UV / Rebake from uv_old / Finish** under the EXPORT list for a handmade object (no
  Remesh copy; 0C Remesh is blocked on handmade objects). Edit UV keeps the painted layout as
  `uv_old`, copies ALB_/NOR_ to `<bake folder>/_previous/<name>_<date>.png` and opens Edit Mode
  on `uv_normal`. Rebake reads only from those copies (so it can run again; an Undo cannot
  pair uv_old with a rebaked file) and carries ALB_ (EEVEE) and NOR_ (Cycles Normal bake,
  re-expressed in the new tangents) over to `uv_normal` at the object's size. The new files
  go into the bake folder next to every other ALB_/NOR_ (a file the object used elsewhere,
  e.g. `textures/`, stays there) and are copied into `<export>/Textures/` right away, so it
  always holds the latest. MAT_ showing an identical copy (e.g. the export's) is pointed back
  at ALB_/NOR_; a different picture is refused. Finish removes `uv_old`.
- Tested on every handmade object of the Bedroom file (copy): ALB_ identical, NOR_ within
  0.2 deg (median) at the map's own size.

### 07: Clean the export's Textures folder (2026-10-01)
- **Trash button at the end of the Export row.** It checks `<export>/Textures/` for ALB_/NOR_
  PNGs that the export of EXPORT does not write (old names, removed objects, another .blend's
  exports). With none it reports the folder as clean; otherwise a dialog lists them, marks
  the ones another .blend wrote, and Move sends them to the Recycle Bin. An export itself
  still only removes this file's own old textures.

### Liquify in camera view (2026-10-01)
- **Liquify button** on every camera row (Camera Project panel, next to the paint tools): solos
  that camera and starts Liquify on its photo in the 3D Viewport - the brush paints on the
  camera background where you see it, the projected mesh follows live. Same brushes and keys
  (W R S P B, F / [ ], Alt, Ctrl+Z). **Enter** bakes, **Esc** cancels; leaving solo for any
  reason (another camera, leaving camera or local view, the area closing) cancels too. Plain
  middle mouse is blocked while it runs (orbiting would leave the camera; Shift+MMB pans).
- The mouse -> photo mapping follows the background's Fit / Crop / Stretch, scale, offset,
  rotation and flips, checked against Blender's drawing to < 0.5 px (offset Y is in frame
  width / photo aspect, rotation is clockwise).
- **Image Editor:** Enter bakes and Esc cancels a running Liquify session, with any tool.

### Fix: grey model after the Workflow v4 blend mask (2026-10-01)
- Setups from before the VCMix alpha x VCMix2 alpha blend mask showed the No Bake grey
  everywhere when the last camera 4-6 stroke of the old design had left a few VCMix2 marker
  corners non-zero: the migration only ran on an exactly-zero VCMix2 alpha. It now runs when at
  most 2 % of the corners are non-zero.

### Image Editor module: Liquify (2026-10-01)
Plan: `docs/PLAN_image_editor_liquify.md`. Panel and tool live in the Image Editor only
(sidebar tab MultiCamProject).
- **Liquify tool** (Image Editor toolbar, View and UV modes): Forward Warp, Reconstruct,
  Smooth, Pucker, Bloat. LMB paints (Alt flips Pucker/Bloat), F drags the size, [ ] scale it,
  W R S P B pick the brush, tablet pressure scales the strength. Pucker, Bloat, Reconstruct
  and Smooth keep working while the pen rests.
- **Live preview:** Start Liquify (or the first click with the tool) swaps the photo for a 1K
  preview in every camera background, projection material and Image Editor, so the 3D Viewport
  shows the warp on the camera background and on the mesh while you paint.
- **Undo:** Ctrl+Z / Ctrl+Shift+Z in the Image Editor step through the session's strokes
  (50 steps); Esc or right click drops the stroke being painted. Reset removes the whole warp.
- **Bake** writes the original-size result as `<photo>_lq.png` next to the photo (the original
  file is never touched) and uses it everywhere; the warp is kept in `<photo>_lq.npz`. Start
  Liquify on a `_lq` image re-edits the warp of the original. **Cancel** puts the photo back.
- Previews never reach .blend files (swapped out around every save) and are put back after a
  file load, an undo past Start, or the module being turned off.

### 06: Albedo and the blend mask render with EEVEE (2026-09-30)
- Only **04 Bake from Source** (BA_ / BN_) still bakes with Cycles: it needs rays from the
  low poly to the high poly. ALB_ and the Normal's blend mask read the object's own
  material on its own uv_normal, so EEVEE renders them instead: a copy of the evaluated
  object laid flat in UV space, in a temporary scene of its own, with the margin added
  afterwards (same Margin setting).
- About **15-50x faster**: Desk_Box took 48.6 s in Cycles at 4K and 2.9 s in EEVEE. The
  mask at 1K went from 40 s to 0.5 s. The result matches Cycles (mean difference 0.3/255
  at 4K); at 1K EEVEE's mipmapped photos come out slightly softer.
- Samples now sets EEVEE's samples for these renders; Device applies to Bake from Source only.
- Bake from Source reroutes the Material Output that Cycles renders with, instead of
  whichever output is active.

### 07: Handmade EXPORT objects (2026-09-30)
- A **tick in front of each EXPORT row**: Handmade = baked by hand. Its own material becomes
  MAT_, its albedo / normal textures ALB_ / NOR_ (a packed or non-PNG texture is written
  as a PNG into the bake folder), and the textures' UV map is renamed to uv_normal.
- Handmade objects are only checked for names (object, MAT_, ALB_/NOR_ and files), the
  textures being PNG files, and uv_normal. They are never baked, rebuilt, unwrapped or
  transformed; overlapping / outside-0-1 UVs are notes only (tiling is allowed).
- They export through GN-Final like the rest - one FBX, one material, one UV, Color.
- Renaming a handmade texture **copies** its file (other files may use the old one).
- **Fix:** an excluded or hidden EXPORT collection exported the raw meshes (GN-Final was
  never evaluated). Export now shows EXPORT while it writes, then puts it back.
- Fix: a texture on another drive than the .blend could not be linked (no relative path).
- **Faster 07 panel on a network drive:** file checks (ALB_/NOR_ exist, their dates, the
  unused-PNG scan of the bake folder) are read at most every 2 s instead of on every
  redraw. Google Drive takes ~1 ms per check; 20 objects cost ~100 ms a redraw, now
  ~20 ms. Clean / Export still read the folder fresh.
- **Overlapping / outside-0-1 uv_normal is orange, not red.** A soft warning: the object
  shows "Ready (check UVs)" (orange strip, the warning in plain text), counts as ready,
  is not part of "Fix N + Export", and its fix column shows an orange triangle. The
  summary box lists it with the orange triangle, without the red alert.
- **Guard: a blank projection Mode.** The Mode menu's stored value can end up matching no
  item; GN-CameraProject then outputs nothing, the console fills with "current value '0'
  matches no enum", and a bake fails with "No UV map found in the evaluated object". Each
  object now remembers its last valid Mode (at save, after a group rebuild) and gets it
  back on load, at save and before a bake. With nothing remembered the bake stops with
  "projection Mode is blank - pick Sharp / Smooth / Combined".
- **Fix: "Bake Source is not in the view layer (collection excluded?)".** A Remesh original
  in an excluded collection (e.g. Original Mesh) stopped Bake from Source. The low poly
  and its source - and any object being baked or exported - are now shown for the time
  of the bake / export (`common.shown`) and their collections put back afterwards. The
  collections are looked up fresh each time: the old export helper held layer-collection
  entries that go stale once one is excluded.
- **07: a Fix column in the EXPORT list.** Every row that is not ready has a wrench button
  that makes that one object ready: apply a live Decimate (03) and unwrap uv_normal again,
  rename, apply the transform, make uv_normal, bake - only the steps it needs, in that
  order. The tooltip lists them, a click asks first. Handmade objects are only renamed;
  ready rows show a tick.
- **Apply + unwrap** on the "Decimate not applied (03)" summary row: applies the Decimate
  of those objects and unwraps uv_normal again (the old one was made on the dense mesh).
  Fix + Export still leaves live-Decimate objects out.
- **Fix: projection objects went empty after an add-on update.** When the shared GN groups
  were rebuilt, every other set-up object got Mode / Previous Bake / Occlusion written
  back before its own wrapper was rebuilt - the Mode menu had no items yet, the write
  failed silently, and Mode stayed blank. A blank Mode makes GN-CameraProject output no
  geometry (seen on the merged bedroom file: 5 of 6 objects). The wrappers are now
  rebuilt and updated first, then the values restored.
- **Clean only removes this file's own old bakes.** Each .blend keeps a list of the ALB_/
  NOR_ file names it has used or written (saved with it; recorded at save, after a bake,
  before a rename, and for an export's texture copies - never on load). Clean and the
  export's `Textures/` clean-up only touch files on that list that none of its images use
  any more. A bake folder shared with other .blend files is safe: their bakes are never
  listed (before, Clean in one file sent 34 bakes of two other files to the Recycle Bin).
  A file not saved since this update lists nothing to clean.
- **No more 1 s freezes with the 07 panel open:** any material / image / camera / node
  group update cleared the whole panel cache, so the next redraw re-ran the UV overlap
  scan of every EXPORT object (~1 s with 20 objects). Material Preview and the node
  editor send such updates constantly. The cache only holds mesh / transform / file
  values, so it is now dropped per object when its mesh is edited, it moves or gets
  another mesh. After a material update: ~1000 ms -> ~70 ms.
- **Bake folder default `//01.Baking/`** (was `//Textures/`): ALB_ / NOR_ are working files
  for the export, kept apart from a team's final textures so they are not shipped or
  cleaned up by mistake. Existing files keep their folder setting.
- **Photo sizes without decoding:** a camera's aspect came from `img.size`, which loads the
  whole 8K photo (~0.3 s and hundreds of MB each). It is now read from the PNG / JPEG
  header (packed images: from the packed bytes), cached per file. Rebuilding 6 projection
  wrappers (e.g. on the first load after a merge): 7.8 s -> 0.17 s, no photo decoded.

### 05: Clear Alpha next to Erase (2026-09-29)
- The All Projected / All Baked / Reset Camera Mix icons on the mode line are gone (only
  the VCMix layers, painted, decide the mix).
- New **Clear Alpha** (X) next to each camera's Erase: VCMix and VCMix2 alpha = 0 on the
  whole object at once. Works from Object, Vertex Paint, Edit and Sculpt Mode.

### Fix: broken-looking bakes on a low poly (2026-09-29)
- **All cameras averaged:** the paint layers were copied from the evaluated mesh, which
  in Final has no projection (GN-CameraProject off, GN-Final drops the layers) - they
  came out white, R = G = B = 1, an even mix of every camera. They are now read with the
  projection on, from the cameras alone. **Reset Camera Mix** (05, next to All Projected /
  All Baked) puts the camera weights back and keeps the mask.
- **Custom normals:** a low poly inherited the scan's custom normals, which Decimate /
  Dyntopo leave pointing anywhere - Cycles shades with them and aims the Bake from Source
  rays with them. They are cleared on the Remesh copy, after Apply Decimate, on Use
  existing high poly and at every Bake from Source.
- **Cage:** Bake from Source measures how far the low poly is from the source. When more
  than 2% is beyond the Cage, 04 says so and **Fit Cage** sets it to what reaches 99%.

### Decimate Brush button (2026-09-29)
- Cutting & Modelling, below 01: **Decimate Brush (Density)** - Sculpt Mode, Blender's
  Density brush (Sculpt brushes > Other), Dyntopo switched on (Blender's own toggle, so it
  warns when mesh data would be lost). In Sculpt Mode a Dyntopo toggle sits next to it
  (red while Density is active without Dyntopo). The Dyntopo detail sits left of the
  button, in any mode (the field follows the Detailing method: Relative detail size,
  Constant / Manual resolution, Brush percent).

### PolyCut in Sculpt Mode only; Clear all Face Sets (2026-09-29)
- The PolyCut tool is gone from the Edit Mode toolbar: Edit Mode's L is Blender's Select
  Linked Pick again (and Ctrl+Click extrude to cursor). 01 always goes to Sculpt Mode.
  Set Faces still works in Edit Mode on the selected faces (02, right-click Face menu).
- Set Faces: **Clear all Face Sets** - the whole mesh back to one face set (every PolyCut
  region / Sculpt face set goes, seams stay). Also a button next to 02, in any mode.

### Roughness 1 on every Principled BSDF (2026-09-29)
- Material refreshes set Roughness = 1 (a Roughness link is removed) on MCP_, MAT_ and the
  Bake Source's scan materials; MCP_ and MAT_ are built with it. The Roughness setting
  in Bake Settings (0.8) is gone.

### Fix: pink in ALB_ after Bake from Source (2026-09-29)
- Bake from Source rebuilds MCP_ to show the new BA_, and the rebuild left CamTex_1..n
  without their photos (only apply_slots filled them). An Image Texture without an image
  renders pink in Cycles, so the projected areas baked pink into ALB_. build_material now
  fills the slot cameras' photos itself, and Bake Final fills them again before baking -
  and stops with an error when a slot camera has no usable photo.

### Refresh Materials checks the Bake Source's materials (2026-09-29)
- Every material in the source's slots is checked and wired (not only those its faces
  use), against the Material Output Cycles bakes with (All / Cycles target, the active
  one); a material without nodes or an Output gets them.
- The source keeps only its scan materials: MCP_ / MAT_ (and any other add-on material)
  leave its slots on Refresh - a face still on MCP_ goes back to its scan material by
  uv_index. A new Remesh original is stripped the same way, and every Bake Source (also a
  picked high poly) is treated as an original: material sync never gives it MCP_ / MAT_.
- Every material the Bake Source's faces use must show its image through a Principled
  BSDF: image -> Base Color, BSDF -> Material Output Surface. The material row lists what
  is off ("Surface comes from Emission, not the Principled BSDF"), Export counts it as a
  material problem, and **Refresh** wires it (the Emission node stays, disconnected).
  Scan materials are often shared by several scan objects: the log says how many render
  lit instead of unlit afterwards.

### Fix: Bake from Source gave a black BA_ on unlit scans (2026-09-29)
- The scan materials are unlit (image -> Emission, the Principled BSDF unconnected), which
  a Diffuse Color bake reads as black. BA_ is now an EMIT bake: for the bake, every
  material the source's faces use sends its color (linked Base Color, else Emission
  Color) through a temporary Emission node; the materials are put back after.

### Baking: one resolution, 1K by default (2026-09-29)
- The 1K-8K toggles next to Bake are the only size control: ALB_, NOR_, BA_ and BN_ all
  bake at it. Work Resolution and the Resolution field in Bake Settings are gone.
- A texture baked at another size is outdated: BA_ is re-baked first, and a normal map
  alone at a new size remakes the albedo at that size too. 06 shows "Baked at 8K - bake
  again for 1K".
- New scenes default to 1K (was 8K).
- Fix: a BA_ / BN_ re-bake kept the old packed pixels (packing an already packed image
  keeps its old data). The bake now goes into a fresh image that takes the old one's place
  and name.

### Workflow v4, phases 2-5: steps 0A-07 (2026-09-29)
- **Setup** panel: **0A. Project from Sides** (settings behind its gear; highlighted while the
  scene has no camera; runs 0B after), **0B. Setup Camera Projection** (off without cameras),
  **0C. Remesh** + **Use existing high poly** (link icon: the active low poly bakes from the
  other selected mesh). Any order; 0C sets up the projection on the copy only after 0B.
- **Cutting & Modelling** (only for a low poly): Bake Source + Cage, **01. Poly Cut & Seams**,
  **02. Select & Set (L)** - Projected / Baked (both VCMix alphas), Protect from Decimate,
  Unprotect, Delete (right away), Seam only; seam Mark / Clear / Leave. Previews as overlay
  only. **03. Decimate amount** + **Apply** (one `Decimate`, `vg_Protect` inverted: weight 1 =
  kept); optional **Snap to Source** (Shrinkwrap on `vg_Snap`). **04. Bake from Source**:
  BA_ + BN_ at the Work Resolution, packed, enabled only with a clean `uv_normal`.
- The v3 stack (GN-Remesh + Decimate Overall / Selective) becomes one Decimate on load;
  the GN-Remesh group and the old vertex groups are left alone.
- **05. Projection Painting** (the Camera Project panel, shown once 0B is done): mode line
  (Mix / Projection only) + All Projected / All Baked.
- **06. Bake Final**: ALB_ = the Processing material baked onto the object itself with a
  temporary Simple Subdivision before GN-CameraProject (photos no longer slide on big
  triangles); no projection = ALB_ from BA_. A missing / outdated BA_ is baked first. The
  full-resolution twin and "Albedo from" are gone. NOR_ = BN_ + the albedo's detail
  (High-pass or AI) where the mask says projected; detail alone without BN_. "Bake from
  mesh" / "Mesh + Albedo" and the scene High Poly are gone (the Bake Source replaces them).
- Two fingerprints: BA_ (low poly shape + uv_normal + source + cage) and ALB_ (which now
  includes the BA_ bake).
- **Make uv_normal** (Smart UV, non-overlapping, 0-1): a fix button on "missing uv_normal" in
  the Export summary, in 06 Bake Final and in 04; Fix + Export still makes it where missing
  (never on a low poly whose Decimate is not applied).
- **07. Final Export**: a live Decimate is an error and the object is left out of the FBX;
  BA_ outdated counts as outdated (Update outdated re-bakes BA_ first); a low poly takes
  Color from ALB and its scan UV is not "known".

### Workflow v4, phase 1: Processing material + BA_ / BN_ (2026-09-29)
- MCP_ is now the **Processing** material: a **BAKED** frame (BA_ = albedo baked from the
  Bake Source, on `uv_normal`, BN_ through a tangent Normal Map; flat grey before a bake)
  replaces ORIGINAL MATERIALS. The **Original Scan** slider is gone: the blend mask alone
  decides (0 = baked, 1 = projected).
- New per-object `ba_image` / `bn_image` (packed work textures, named like ALB_/NOR_:
  `BA_<name>`, `BN_<name>`), `ba_fingerprint`, `ba_size`; scene `work_resolution` (4K).
  Material sync renames, releases (duplicates) and removes them with their object.
- Slots: an object with a Bake Source keeps only MCP_ + MAT_; one without keeps its scan
  materials after them (it may still become a Remesh original).

### Workflow v4, phase 0: blend mask = VCMix alpha x VCMix2 alpha (2026-09-29)
- The material multiplies both alphas. The GN writes camera coverage into VCMix2 alpha too.
- Camera 4-6 painting keeps VCMix2 alpha as the stroke marker: the real alpha waits in the
  hidden `_mcp_mask2` (the GN shows the larger of the two) and returns when another layer is
  painted or Vertex Paint is left. VCMix strokes (cameras 1-3, Erase) move VCMix2 alpha by
  the same amount; camera 4-6 strokes raise VCMix alpha where they claim.
- Load migration: a painted VCMix2 with no alpha anywhere (the old marker) takes VCMix's.

### Baking: albedo from the Remesh original (2026-09-28)
- A Remesh copy bakes its albedo from the original's full-resolution mesh: a temporary twin
  (the original's mesh, copied, + the copy's GN-CameraProject with its cameras, shifts and lens
  drivers; no GN-Remesh / Decimate / GN-Final) is baked onto the copy's `uv_normal` with
  Selected to Active, then deleted. The original is never touched.
- Baking panel: **Albedo from <original>** toggle (on by default) + **Cage** (shared with Bake
  from mesh). Off = the copy bakes its own decimated projection as before.

### Camera Project: cameras on the modifier again (2026-09-28)
- **Camera 1-n** are exposed on the GN-CameraProject modifier again (Group Input -> the shared
  group), no longer kept as the wrapper node's defaults. Material / Image inputs stay on the
  node. Measured in 5.2.1: the save leak that wrapper.py works around adds users in memory
  only (a reload resets them), so for cameras it only delays freeing a deleted camera.
- Wrappers carry a layout version; older ones are rebuilt on load with every value kept.

### Camera Project: Resort / Refresh (2026-09-28)
- The Selected Cameras header's one button is split: **Resort** (first, sort icon) scores every
  camera again and picks the best for the slots (the old Auto); **Refresh** (at the end)
  measures the camera list again (Selected + Other Cameras), keeps the picks that still see the
  object and have a photo, fills empty slots from the list, then loads them into the material
  and GN: the object's own MCP_ back in its slot, each Cam texture holding its slot camera's
  photo (fetched from the folder when missing), GN Camera 1-n rewired. It reports each fix.
- Fix: camera lists saved empty. Scoring right after a file load (the coverage migration)
  read every `matrix_world` as zeros, so no camera saw the object; the view layer is updated
  before scoring now. Press Measure Coverage on an object with an empty list.
- A duplicate kept the original's MCP_ in material slot 1, so the node editor showed the
  original's Cam textures. Refresh and Reload All now take that slot over with the object's own.

### Remesh fixes (2026-09-28)
- **Original's textures scrambled:** an object in Final has `uv_normal` as its render UV;
  Remesh stripped GN-Final from the original, so it stayed there and the scan textures read
  `uv_normal`. Remesh now puts the original's remembered UVs back.
- **Original's faces on the projection material:** MCP_ only draws through GN-CameraProject,
  which the original no longer has. Its faces go back to their scan material (by `uv_index`).
- Both repairs (`repair_original`) run at Remesh time and on every file load for the
  originals made before, so an existing broken original fixes itself when the file opens.
- **PolyCut follows the view:** the points are kept in 3D (on the surface under the mouse, or
  at the last point's depth) and re-projected on every redraw, so orbit / pan / zoom (mouse,
  trackpad, numpad, NDOF) keep the polygon on the object. The cut uses the view it is closed in.
- **Set Faces vertex groups:** Delete Geo also writes `vg_toDelete`, To Separate `vg_toSeparate`
  (next to the face attributes), exclusive with `vg_HighRes`. Remesh creates all three groups.
- **PolyCut Tool button:** in Sculpt / Edit Mode the Remesh panel shows it while the PolyCut
  tool is not active (each workspace keeps its own tool, so L / Ctrl+Click went to the brush).

### Remesh module v3 (2026-09-28)
Plan: `docs/PLAN_remesh_v3.md`. Replaces the Poly Cut button and the GN-Remesh face set picker
below (the boolean cut itself is kept).
- **Remesh** (one button, the panel is now 2nd, below Project from Sides): a full copy of the
  scan (own mesh) takes over its name, collections, EXPORT and MCP_/MAT_/ALB_/NOR_. The original
  is renamed `<name>_original` (plain rename, textures stay with the copy), moved to the
  **Original Mesh** collection, unlinked from EXPORT, hidden, and loses its GN modifiers and
  their drivers. The copy runs Camera Project Setup, then opens in Sculpt Mode with the
  **PolyCut** tool.
- **Stack of the copy:** GN-Remesh (an empty group, yours to build; an existing GN-Remesh is
  never overwritten) -> **Decimate Overall** (Collapse 0.5) -> **Decimate Selective** (Collapse
  0.5 on `vg_HighRes`, not inverted: weight 1 = decimated further) -> GN-CameraProject -> GN-Final.
  The panel shows the ratios and the Invert toggle. Decimate collapses across UV seams.
- **PolyCut tool** (Sculpt and Edit Mode toolbars; its keys only work while it is active, so
  Edit Mode keeps Blender's L and Ctrl+Click on the other tools):
  - **Ctrl+Click** starts a PolyCut (the click is the first point); Enter / double click cuts,
    then Set Faces opens for the new face set.
  - **L** picks the face set under the mouse (BVH of the base mesh, rebuilt when it changes)
    and opens Set Faces.
- **Set Faces** (dialog, Sculpt and Edit Mode; also in Edit Mode's right-click and Face menus):
  **High Density** (`vg_HighRes` = 1), **Delete Geo** (face BOOL `remesh_delete`), **To
  Separate** (face BOOL `remesh_detach`, marked only) or **Clear**; **Mark boundary as seam**
  (on by default; Clear removes that seam). The options replace each other on a region. The
  region is drawn in the option's color while the dialog is open. Edit Mode previews on the
  real data and Esc puts it back; Sculpt Mode writes once on Set, through Object Mode (Sculpt
  undo does not record vertex groups or seams).
- **Baking:** a per-object bake source (`multicamproject_bake.source`, set by Remesh) is used
  by Bake from mesh before the scene's High Poly; the hidden original is shown for the bake.
- Camera Project, Baking and Export move one place down in the sidebar.

### Remesh module (2026-09-28)
- **Poly Cut** (the one button in the Remesh panel, any mode): click points in the viewport,
  **Enter** or **double click** closes the polygon back to the first point, **Esc** cancels. The
  mesh is cut **exactly along the drawn lines** (Exact boolean, not along the scan's triangles)
  and the inside becomes a **new Sculpt face set**. The cut depth covers what the polygon shows.
- **face_set** (face INT): a copy of the Sculpt face sets that GN can read (GN cannot read
  `.sculpt_face_set`). Refreshed after every cut and whenever the object leaves Sculpt Mode.
- **Add GN-Remesh** (Remesh panel): a modifier at the top of the stack that reads the face sets.
  **Face Set** (number), **Isolate** (show only it), **Invert** (everything but it); it also
  stores `remesh_selection` (face BOOL) for modifiers after it. The panel shows its inputs and
  the face sets with their face counts; a Poly Cut switches it to the new face set.

### Baking + Export modules (2026-09-25)
Plan: `docs/PLAN_baking_export.md`.

#### Camera Project
- The projection material is now **`MCP_<object>`** (was `MAT_<object>`), renamed on file load.
  `MAT_<object>` is the baked export material. The leftover `MCP-MatIndex_to_uv` group is removed.
- The scan UV lookup skips `uv_normal`, the user's bake UV.

#### Baking (new module `baking`)
- **GN-Final** modifier, always last: **Projection / Final**. Final = `Color` (corner, byte) from
  the scan's `Attribute` (or sampled from ALB), `UV_cam*` / `VCMix*` / `uv_index` / scan UV / scan
  color removed, Set Material `MAT_`. The projection modifier is switched off and `uv_normal`
  becomes the active + render UV while Final is on; Projection puts everything back.
- **Bake Albedo**: Cycles Diffuse Color into `ALB_<name>.png` (8-bit, sRGB) on `uv_normal`, always
  the same file and image (no `.001`). Render settings are saved and restored (BakeLab 2 subset).
- **Normal map** `NOR_<name>.png` (16-bit, Non-Color, OpenGL): High-pass from the albedo, Bake from
  mesh (Selected to Active, optional smoothed copy); Full build adds Mesh + Albedo (RNM) and AI
  (onnxruntime). Preview at 2K; each run shows its size, source and time.
- **MAT_<name>**: ALB -> Base Color, NOR -> Normal Map, both on `uv_normal`. Nodes the user adds
  survive a rebuild.
- **Outdated** detection: a fingerprint of cameras, photos, shifts, Mode, Previous Bake, Original
  Scan, VCMix and `uv_normal` at the bake.

#### Export (new module `export`)
- **EXPORT** collection (yellow), active scene only, meshes only; Add links, Remove unlinks.
- Status list (click = select + frame) with stages, summary box with one fix per problem:
  **Rename objects** (object, mesh, MCP_, MAT_, ALB_/NOR_ images and files), **Fix transforms**
  (applied, origin at the bottom center; projection unchanged), **Update outdated**, **Bake
  missing**, per-scene **Delete** (the only confirm dialog). All warnings stay in the panel.
- **Export FBX** from temporary copies: one material `MAT_`, one UV `uv_normal`, one color `Color`,
  original names; textures copied to `Textures/`, `Editor/MCPTexturePostprocessor.cs` for Unity,
  `export_report.txt`. One FBX or one per object.
- **Fix + Export**: one confirm dialog lists the plan, then Export renames, fixes transforms,
  makes a Smart UV `uv_normal` where missing, rebakes outdated / not baked objects, exports, and
  leaves every exported object in Final. What cannot be fixed is warned about (dialog + report).
- **Name Prefix** `<code>_<scene>` (top of the Export panel, saved in the .blend), e.g. `00_30stBR`:
  objects `30stBR.00_Desk` (`##` numbered by the add-on), `MAT_00_30stBR.00_Desk`,
  `ALB_/NOR_00_30stBR.00_Desk`, FBX `ENV_00_30stBR.fbx` (the FBX Name field is gone). Only the
  `<name>` part is typed: F2 / Outliner renames are fixed live, and double-clicking a name in the
  status list edits just that part (the rest is shown greyed). MCP_, MAT_, ALB_/NOR_ and the
  texture files follow every rename. A copied object (Shift+D) lets go of the original's bake.
  Older names ending in `_##_Name` keep their number.
- **Textures folders stay clean**: `ALB_*`/`NOR_*` PNGs in the bake folder that no image of the
  .blend uses are warned about (Clean button) and removed by Fix + Export; `<export>/Textures/`
  keeps only the textures of the last export. Removed files go to the Recycle Bin. Other PNGs are
  never touched - the folder may be shared with other assets.

- **Normal Map: Lite | AI switch** with the last time of each source and size, to compare
  speed. **Set up AI** installs onnxruntime (PyPI, into Blender's user modules) and copies a chosen
  `.onnx` model into Blender's user data folder (survives add-on reinstalls).

#### Build
- `build_extension.py` puts `blender_manifest.toml` and `__init__.py` at the zip root (the old
  layout failed `extension validate`); `--full` bundles `./wheels/*.whl` and the model.
- `manifest.toml` follows the extension schema (tagline, maintainer, SPDX license, file permission).

### Project from Sides, up to 6 cameras, adaptive paint (2026-09-24)

#### Project from Sides (new module `project_sides`)
- Own collapsible sub-panel **Project from Sides**, above Camera Project. Its settings live on
  the scene, so they are saved with the file and shared by every object:
  - **Sheet** image - a reference sheet with the views side by side (Left, Right, Front, Back).
  - **Orthographic / Perspective**, **Height**, **Distance**, **Ortho Scale** or **Focal Length** -
    one set for all sides cameras. Dragging a field moves the cameras live.
- **Project from 4 Sides** creates any missing camera **Ortho.Front / Left / Right / Back**
  (`Persp.*` when perspective; Blender view names, Right = +X) in `Sides.Cameras` and resets all of
  them to the panel: image, type, lens, position around the active object's origin, looking level
  at it. It does not score or assign cameras - Setup / Reload All pick them up.
- **Defaults** (first Project, or the reframe button next to it): Height = half the Z of the
  object's highest point, Distance = Height, Ortho Scale / Focal Length fit ground..top into 85%
  of the sheet's height.
- **The camera frame has the sheet's aspect**: Blender has no per-camera resolution, so Project
  keeps the scene's resolution X and sets Y to the sheet's aspect (warns when it changes).
- Each sides camera shows the whole sheet; its UV shift starts on its panel (equal panels:
  Left +0.375, Right +0.125, Front -0.125, Back -0.375) and a re-run keeps a tuned shift.

#### Global cameras (Camera Project)
- A toggle at the end of every camera's slot buttons: **globe = global**, box = attached to the
  objects (default). Stored on the camera, so it belongs to the file.
- A global camera has **one UV shift for every object**; switching carries the active object's
  shift over, so the photo does not jump. **Reload All** leaves its image and clipping alone.
- Sides cameras are created global and tagged with their side. Switched to object-attached, a
  sides camera keeps its tag: Project neither resets it nor makes a new one.
- Otherwise they are ordinary cameras: scored, slotted, shifted, painted, soloed.

#### Orthographic projection
- The projection and camera scoring support **orthographic cameras**: per slot `Ortho N` and
  `Ortho Scale N` inputs, driven from the camera; facing and occlusion use the camera's view axis.
  Perspective is unchanged, and both types can be mixed on one object.

#### Up to 6 cameras
- **Cameras 3-6 dropdown** per object, in the Selected Cameras header. Slot buttons `1..N` and
  keys 1-6 over the sidebar tab follow it (keys above the count keep their usual job). Raising the
  count fills the new slots with the best-scoring unused cameras; lowering it keeps cameras 4-6
  stored, not projected.
- **VCMix2**: R, G, B = cameras 4-6. **Cameras 1-3 (VCMix) stay on top of 4-6** where both have
  weight; the GN stores VCMix2 first and VCMix last. Automatic weights: VCMix holds cameras 1-3's
  share of all cameras, VCMix2 the best of 4-6 - so the result is exactly the plain 6-way Sharp /
  Smooth blend, and a mesh painted with 3 cameras keeps its paint when the count goes up.
- **Node groups per count**: `GN-CameraProject` / `MCP-MixResult` for 3 (as before),
  `GN-CameraProject_N` / `MCP-MixResult_N` for 4-6, built when first used (node group version 12).
  The material is rebuilt with CamTex_1..N when the count changes (material version 5). A rebuild
  rewires every set-up object, whatever its count.
- Soft edges blend 1-3 into 4-6 without dark seams; where no camera covers a face the original
  scan shows.

#### Adaptive paint (4+ cameras)
- Switched by the camera painted with:
  - **Cameras 4-6: on** - a stroke into VCMix2 clears VCMix (cameras 1-3) under it, so 4-6 show.
  - **Cameras 1-3: off** - they are on top anyway; VCMix2 underneath is kept.
- Blender paints one color layer per stroke, so the clear runs right after each stroke (a timer
  that never touches the mesh while a stroke runs): a camera 4-6 stroke over painted 1-3 appears
  when the mouse is released. Soft strokes clear in proportion.
- **Only faces turned toward the painted camera are claimed**, so a brush reaching through the
  mesh or around its silhouette cannot hand the far side to a camera that cannot see it. Paint and
  Flood also turn on the brush's **Front Faces Only**.
- VCMix2 alpha (otherwise unused) marks where a stroke went, so painting a camera 4-6 over its own
  color still claims the area.
- **Undo: two steps per stroke** - Ctrl+Z once undoes the clear, twice the stroke.
- **Erase works on all layers**, from any camera row: it erases VCMix alpha, the blend mask of
  every camera, so the original scan shows (Shift+click brings the projection back).

#### UI and fixes
- Flood and Erase use standard UI icons (fill, eraser), centered like the brush - the toolbar
  icons were drawn large and clipped.
- Slot buttons and the global toggle are equal-width columns, so nothing is clipped at 4-6 slots.
- Solo refuses a camera that is no longer in the scene (e.g. its collection was deleted) with a
  clear message, instead of a misleading "hidden collection" warning.

### Camera Project - paint VCMix per camera (2026-09-24)
- The placeholder buttons on each selected camera now paint the mesh's **VCMix** in Vertex Paint
  (switching there from Object/Edit Mode), in the camera's channel: Camera 1 red, 2 green, 3 blue.
  - **Paint**: Draw brush with the camera color. Shift+drag smooths (Blender's own keymap).
  - **Flood**: fills the selected faces (Edit Mode with faces selected, or Vertex Paint with the
    face mask on) with the camera color, alpha 1.
  - **Erase**: brush erases VCMix alpha (original scan shows); Shift+click adds alpha instead.
  - The strokes go into the mesh's VCMix - the layer Previous Bake blends in. Without one it is
    copied from what the modifier shows, and Previous Bake is set to 1 so the paint shows 1:1.
- The shift X/Y fields have the buttons' height, so both rows end on the same line.
- Solo works in Edit Mode and Vertex Paint too, so the solo camera can be switched while
  painting; the eye buttons are never dimmed.
- **Up/Down arrows** over the MultiCamProject sidebar tab solo the camera above/below the soloed
  one (list order: Selected, then All). Elsewhere, or with no camera soloed, the keys keep their
  usual job. Bound in the "Frames" keymap: it handles Up/Down (Jump to Keyframe) before any 3D
  view keymap, so a binding anywhere else never sees the keys.
- **1 / 2 / 3** (number row or numpad) over the same tab make the soloed camera Camera 1/2/3,
  like its 1/2/3 buttons (swapping if it already sits in another slot).
- **All Cameras is a list widget** (12 rows, resizable, own scrollbar, name filter). Its active
  row is the soloed camera, so the list scrolls to every new solo; clicking a name solos it.
  **Numpad .** over the tab scrolls the list back to the soloed camera.
- **Solo shows the photo even when the cameras' collection is excluded/hidden**: the collection
  (and its parents) is included while soloed and restored on leaving solo. Only the object and
  the soloed camera stay in the solo view - Blender puts every object of a collection that gets
  re-included during local view into that view, so the others are taken out again.
- Flood and Erase icons: a paint bucket and an eraser (Blender toolbar icons).

### Camera Project - one material for scan + projection (2026-09-24)
- **Setup Camera Projection** now also merges the scan's materials (was a separate Convert
  Material button, never released). One button, one GN (`GN-CameraProject`), one material:
  - `MAT_<object>` sits in material slot 1; the scan materials move down, faces follow.
  - `uv_index` (face, int) is written into the mesh = the face's material slot. Setup and Reload
    All refresh it; faces already on slot 1 (after Bake View Mix) keep their value.
  - The material has three frames: **ORIGINAL MATERIALS** (each scan material's Base Color image,
    picked per face by `uv_index`, with an explicit UV Map node on the scan UV), **PROJECTION**
    (Cam 1/2/3 weighted by VCMix) and **BLEND**.
  - **Original Scan** slider (sidebar, stored in the material): 0 = projection, 1 = scan.
  - **Blend mask** in VCMix alpha = how much the cameras see the face (R+G+B, max 1). Faces no
    camera sees always show the scan. Baked with VCMix.
  - Migration: a `MATMCP_` slot is taken over in place and the material deleted; the
    `MCP-MatIndex_to_uv` modifier is removed (and its group, once unused).
- **Original Blend renamed Previous Bake** (value carried over on update).
- **Reload All** is now an icon at the end of the Folder row.
- **Camera blocks**: every camera is its own box, 1.25x taller. While a camera is soloed every
  other block is dimmed. The shift X field starts exactly under the image field.
- **Paint / Smear / Erase** icon buttons (1.4x) left of the shift fields, in place of the "Shift"
  label - placeholders, not implemented yet.
- GN-CameraProject inputs Occlusion, UV Shift Cam1-3 and Focal/Sensor/Aspect 1-3 are single values
  (structure type `SINGLE`), node group version 6.
- Fix: rebuilding the shared node groups reset the *other* set-up objects (Mode, Previous Bake,
  Occlusion, cameras, shifts) and broke their lens drivers. All users are now restored and
  rewired. Mode also no longer comes back empty after a rebuild.

### Camera Project - readable node layout, bake fixes (2026-09-24)
- **GN layout adopted from the hand-cleaned file** (node group version 4):
  - `GN-CameraProject` inputs grouped in panels: General Settings, Camera Shift, Cameras, Lens (driven).
    Shift inputs renamed `UV Shift Cam1/2/3` and are 2D vectors.
  - New sub-group `MCP-MixResult` holds the UV_cam store, Sharp/Smooth/Combined mix, VCMix blend and
    material. Output is identical to version 3.
- **Bake View Mix**: checks the node group's inputs *before* applying, so a mismatch can no longer
  leave the re-added modifier half-wired (lost cameras). A fake user on the mesh no longer counts
  as "shared by several objects".
- **Camera list** split into foldable *Selected Cameras* and *All Cameras* sections.

### Camera Project - shift in UV range, wider slot buttons (2026-09-23)
- **Shift is now in UV range** (-1..1, 5 decimals): -1 = one full photo to the left/down, 1 = to the
  right/up. Used as-is for the GN `UV Shift N` input and the camera background offset (no pixel
  conversion). Shift+drag for finer steps; 1 px on an 8192 px photo is ~0.00012.
- **Migration**: shifts stored in pixels by the previous version are converted once per object
  (`shift_version`), on addon load, on file load, and before any rewire.
- **Slot buttons double width**; row widths now come from the panel's pixel width, so the name and
  `1 2 3` keep their size in narrow panels and only the image field shrinks.

### Camera Project - shifting & list layout (2026-09-23)
- **Sorted camera list**: Camera 1/2/3 pinned on top (slot order), the rest alphabetical.
- **Per-camera pixel shift** under each slotted camera (`Shift X / Y`, sliders, 0.1 px steps):
  - Stored per object *and* per camera (`Object.multicamproject_cam.shifts`), initialised to (0, 0),
    never cleared by Reload All.
  - Live while dragging: updates the GN input `UV Shift N` (projection samples at `UV - shift`)
    and the camera's background image offset. After release nothing touches the camera, so other
    objects sharing it can set their own shift.
  - **Load Shifting** button copies the active object's stored shift onto the camera's background offset.
  - Conversion: `offset = px / image size` on both axes. Measured in Blender 5.2 - the background
    offset is in frame width (X) / frame height (Y); photos fill the frame, so it equals the UV shift.
- **Row layout**: eye, fixed-width name, image field fills the row, folder, narrow `1 2 3` on the right.
- GN node group bumped to version 3 (`UV Shift 1/2/3` inputs). Rebuild keeps Mode, Original Blend
  and Occlusion.
- Fix: solo state is stored on the window manager, so leaving solo after an addon reload restores
  overlays, background depth and camera visibility instead of crashing.

### Camera Project module (2026-09-23)
- **Setup Camera Projection**: builds shared GN groups `GN-CamProject_Single` / `GN-CameraProject`
  (built only when missing/outdated, rebuilt in place), per-object `MAT_<name>` with
  `CamTex_1/2/3` + `CamUV_1/2/3`, and the modifier with lens drivers.
- **Camera detection**: every scene camera scored by coverage x facing of the mesh; only cameras
  that hit the object are listed. Images live on each camera (`background_images[0]`), resolved
  from the object's folder by filename / camera name.
- **Exclusive slots 1/2/3**: reassigning swaps; top 3 auto-filled on first run only, afterwards user
  picks are kept unless a camera loses its image or the object (auto-replaced with a warning).
- **Reload All**: reload images, apply default clipping (0.01 / 100 m), re-score, check slots, rewire.
- **Solo view (eye)**: local view with the object, looks through the camera and draws its photo on
  top (overlays on, camera shown, depth Front) - all restored on exit.
- **Bake View Mix**: applies the modifier (bakes `UV_cam1/2/3` + `VCMix`) and re-adds it with the
  same settings so the baked mix is the base for the next blend.
- Module system scaffold, prototype kept in `docs/`, minimum Blender 5.2.
