# Texture Tiles v2: the artists' UV is the tile layout, the paint UV is automatic

Status: plan, 2026-12-14. Name in section 13: the artists' layout is **`uv_tiles`** (was `uv_final`); earlier sections keep the old name. Nothing built yet. **Round 3 (section 13) replaces sections 3, 4.3, 6, 7, 8 and 11.5: names stay, no texel transfer.** Builds on `PLAN_texture_tiles.md` (v1, merged
2026-11-23) and on the 2026-12-14 analysis of Arrange UV on Tiles.

## 1. What the artists asked for

1. They want to work on the tile layout (today `uv_final`), because there they can see the
   tiles. It should be called **`uv_normal`**.
2. Painting must stay on **one** texture space: projection painting with one 8K per tile
   would be far too slow.
3. The single paint space should be **made automatically from their layout and kept out of
   their way**. It should keep the islands' shapes and even out the texel density, so the
   quality isn't damaged.
4. The three fixes found on 2026-12-14 go into this revision (UV check, density, protect hand
   edits).

## 2. How it works today (v1)

| Map | Who makes it | Holds | Read by |
|---|---|---|---|
| `uv_normal` | Prepare (Smart UV), then the artist | one 0-1 space | projection preview, BAo_ (processing), BNo_, CMX1_/CMX2_/MSK_ (1K paint textures), the object's own ALB_/NOR_ (Baked view), inpaint, Seam Fix, the stamps |
| `uv_final` | Arrange UV on Tiles, then the artist | tile k in u [k, k+1] | tile bakes BAo_k / ALB_k / NOR_k, GN-Tiles (view + export), tile stamps |

**Arrange UV on Tiles** (`export/tiles.py` `_fit`):
- Per tile, it takes the islands of `uv_normal` (split at seams and at UV cuts).
- Blender's Pack Islands places them.
- Only each island's position, 90° turn and **one scale shared by the whole tile** are read
  back and applied to the exact `uv_normal` coordinates.

Measured on WALL_Left (2026-12-14):
- Shapes are copied exactly, damage included. `uv_normal` has 447 flipped and 14 zero-area
  triangles; `uv_final` has 34 flipped, because it was edited after the last Arrange.
  **Arrange again would overwrite those hand fixes with the folds.**
- The density ratios of `uv_normal` carry over one to one. Each tile has its own scale, so
  the tiles' pixels per metre differ.
- On this wall the spread is mild: density from 0.7x to 1.3x of the median (5th-95th
  percentile).

## 3. The core idea of v2

Swap the roles of the two maps:

| | Tiles off (unchanged) | Tiles on (v2) |
|---|---|---|
| **Layout UV**: what the artist edits, what the final bakes and the export use | `uv_normal` | **`uv_normal`** = tiles side by side (the old `uv_final`) |
| **Paint UV**: projection, BAo_, masks, preview | `uv_normal` | **`MCP_paint`**: made automatically, never edited by hand |

Everything in the code asks one of two functions instead of naming `uv_normal`:

```python
common.layout_uv(obj)   # "uv_normal" always
common.paint_uv(obj)    # "uv_normal" with tiles off, "MCP_paint" with tiles on
```

With tiles off, both return `uv_normal`, so **objects without tiles don't change at all**. Any
regression stays limited to tiled objects.

### 3.1 Why not UDIM paint textures instead of a hidden map

Blender can paint UDIM images, and they would make the paint UV unnecessary. Rejected:
- `paint_tex` does all its work in Python on `image.pixels`: headroom, prime, write/undo,
  migrate, Fill, Select & Set. Python can only reach a UDIM image's first tile.
- The Inpaint, Patch, Liquify and Seam Level tools are built on one image too.
- So does EEVEE `uv_render`.

### 3.2 "Hidden": how far it can go

Blender can't hide a UV map from the UV Maps list. There are two levels:
- **A (recommended first):** a real UV map named `MCP_paint`.
  - It is never active. The "Work on" switch goes away.
  - If someone makes it active in Edit Mode, a warning shows and the add-on switches back
    to `uv_normal`.
  - It is still visible in the UV Maps list, and that is all the artist ever sees of it.
- **B (later, optional):** keep it as a `FLOAT_VECTOR` corner attribute, which is not in the
  UV Maps list.
  - It would be turned into a temporary UV map only while painting or baking.
  - Truly hidden, but it adds a hook on paint-mode entry and recovery after a crash.
  - Only worth it if A still confuses artists.

## 4. The paint UV: automatic, shape-safe, even density

### 4.1 Algorithm (`MCP_paint` from the layout)

1. **Islands** come from the layout `uv_normal` (seams + UV cuts, as `_islands` does today).
   The islands of all tiles go into one 0-1 space.
2. **Health per island:** flipped triangles, zero-area triangles, and stretch (UV angle and
   area against 3D).
   - A **healthy** island keeps its exact shape.
   - A **broken** island (flips above about 1% of its area, or strong stretch) is unwrapped
     again for the paint UV only (Blender Unwrap on that island). Painting never bleeds
     through a fold, and the artist's layout is not touched; the problem is reported to the
     artist instead (section 5.1).
3. **Even density:** each island i is scaled by `s_i = sqrt(area3D_i / areaUV_i)`, so every
   island gets the same number of texels per metre. Its shape stays exact: one uniform scale
   per island, plus position and a 90° turn.
4. **Pack:** Blender Pack Islands (concave, 90° turns) on a temporary map. Only position, turn
   and the one global scale are read back, as `_fit` does now; the pre-scaled shapes stay
   exact.
   - Margin: the larger of the 1K paint dilation and the BAo_ bake margin.
5. **Write `MCP_paint`.**

### 4.2 When it is made again (stable on purpose; the artist presses the button)

**Update 2026-12-14 (user):** no automatic rebuild. The panel detects that the paint UV is out of
date and says so. The rebuild is **Update Paint UV** in the UV Check popup (section 11), which
also moves the painting over.

A new paint UV means every paint-UV texture has to be moved. So it is **rebuilt only when it
has to be**:
- the island set changed: a Knife, Heal Cut, Decimate, new faces, or a seam added or
  removed (a hash of each island's faces);
- an island became broken;
- the artist presses **Rebuild Paint UV**.

Moving, scaling or reshaping islands in the layout does **not** rebuild it. The paint UV stays
valid as long as the faces and seams are the same, because it doesn't need to match the
layout's shape; it only has to be a clean unwrap. So an artist tidying the tiles never loses
or resamples painted masks.

Timing: on leaving Edit Mode, with a delay, never during a job (`jobs.busy()`), never in paint
mode. Before any paint or bake step, a stale paint UV is rebuilt first. The panel shows one
line: "Paint UV: up to date / will update / updating".

### 4.3 What a rebuild moves

| Texture on the paint UV | How it follows |
|---|---|
| CMX1_ / CMX2_ / MSK_ (1K, painted by hand) | **moved over**: UV-to-UV resample from the old `MCP_paint` (kept as `MCP_paint_old` for the moment) into the new one. Reuses Handmade's "Rebake from uv_old" path. Cheap at 1K. |
| BAo_ / BNo_ (processing) | baked again from the source (automatic, a job), so no quality is lost to resampling |
| the object's own ALB_ / NOR_ (Baked view) | marked outdated; 07 bakes them again |
| tile bakes BAo_k / ALB_k / NOR_k | unchanged: they hang on the layout. The ALB_k stamps include the paint UV hash, because ALB_k reads the masks through it. |

## 5. The 2026-12-14 fixes, inside v2

### 5.1 UV check (the "destroyed parts" worry): superseded by section 11
- On the **layout** `uv_normal`, per tile: flipped, zero-area and stretched faces, overlaps,
  and faces off their tile.
- **Select Bad UVs** (Edit Mode) and a **density / stretch heatmap** overlay in the UV
  Editor.
- 05 / 07 / 08 show a warning (they don't block): a fold in the layout is a fold in the
  final texture.
- The paint UV handles broken islands by itself (4.1, step 2).

### 5.2 Density (the "pixel quality differs" worry)
- **Paint UV:** always even (4.1, step 3).
- **Layout:** the artist decides, but sees the numbers.
  - Per tile: px/m at the tile's resolution, plus the 5th-95th spread.
  - **Even Density** button: per tile or for the selected islands. It scales each island to
    the same px/m, then packs. Shapes stay exact.
  - **Match Tiles** option: every tile at the lowest tile's px/m, so AB and CD look the same.
    It leaves some space unused.
- Arrange (now called **Auto Layout**) uses Even Density by default.

### 5.3 Protect hand edits
- There is no second map that overwrites the artist's work any more: the layout **is**
  `uv_normal`.
- Auto Layout is an explicit button: for one tile, or for the **selected islands only**, which
  repacks them into the free space and leaves the rest alone.
- It asks first when the tile's islands were edited since the last Auto Layout (a stored
  hash).

### 5.4 Show a tile's texture under its UVs (built 2026-12-14, 4e2abb4)
Kept. It moves the layout `uv_normal` instead of `uv_final`; nothing else changes.

## 6. Turning tiles on and off becomes renames

- **On:**
  1. rename `uv_normal` to `MCP_paint`. All painted and baked textures stay valid; nothing is
     baked or moved.
  2. The new `uv_normal` = Auto Layout of it per tile, density even.
- **Off:**
  1. The tile layout is kept as `uv_tiles_off` (so switching back costs nothing).
  2. Rename `MCP_paint` to `uv_normal`.

## 7. Migration of existing tiled objects (WALL_Left, Bed)

There is a version number on `multicamproject_tiles` (`layout_version` 1 → 2). It runs on file
load and on Receive:
1. `uv_normal` → `MCP_paint`, `uv_final` → `uv_normal` (renames only, so no data loss).
2. Rebuild the code-built nodes that name the map: MCP_ (`camera_project/core.py` UV Map and
   Normal Map nodes), MAT_ (`baking/material.py`), the GN-Final "Keep UV" input per modifier,
   GN-Tiles and the tile materials. The user-owned GN-Final group itself only gets the name
   through its input, so its layout isn't touched (see gn-layout-is-user-owned).
3. Recompute stamps under the new names, keeping "up to date" where the content is the same.
4. Main file and work file each migrate on load. Send Back / Receive refuse to mix versions
   and say which file to open first.

## 8. Code audit (the big cost)

There are about **390 `uv_normal` references in 50 files**. Each is sorted into one of two
kinds:
- **paint** (projection, BAo_/BNo_, masks, paint_tex, paint_soften, inpaint on the object's
  ALB_, Seam Fix, handmade, fingerprint of processing bakes, remesh/prepare) → `paint_uv(obj)`
- **layout** (tile bakes, export/fbx, Split Parts, UV tools such as Project Pin Border and
  Tube, checks on the final UV, the panel) → `layout_uv(obj)`

Guard: a test that fails on any `"uv_normal"` literal outside `common.py`.

Largest files: baking/operators (30), handmade (30), engine (29), export/tiles (24),
export/checks (23), autofix (18), export/operators (14), paint_tex (14), remesh/workflow
(12), camera_project/core (12), fingerprint (12).

Cheaper alternative, if the name isn't essential: give the layout another name (for example
`uv_tiles`) and leave the code on `uv_normal`. That is about 10% of the work, but artists would
see an inactive map called `uv_normal` that isn't "their" UV. The user's request rules this
out, unless they change their mind.

## 9. Phases

| # | Phase | Result | Test |
|---|---|---|---|
| 1 | `paint_uv` / `layout_uv` + audit, still returning today's names | no behaviour change; the literal guard passes | headless bake + export round trip on a copy of WALL_Left, byte-identical stamps |
| 2 | Paint UV generator (4.1) + health + density | `MCP_paint` builder, used nowhere yet | headless on WALL_Left: no flips, density spread < 1.1x, fill % |
| 3 | The switch + migration (6, 7) | tiled objects use `uv_normal` = layout, `MCP_paint` = paint | migrate copies of WALL_Left + Bed; MCP_ preview identical before and after (pixel compare of the viewport render) |
| 4 | Rebuild policy + texture moving (4.2, 4.3) | edits keep the masks; a topology change moves them | Knife on a copy: MSK_ resampled, BAo_ job, stamps |
| 5 | Artist tools (5.1-5.3): check, heatmap, Even Density, Match Tiles, Auto Layout Selected | | GUI on a copy |
| 6 | Optional: hidden attribute (3.2 B) | | |

Phase 1 is the risky part, and it is pure refactoring. It can ship alone and be checked against
real files before anything changes for the artists.

## 10. Open questions for the user

1. **Name:** must the layout be called exactly `uv_normal` (full audit), or is another name
   fine (about 10% of the work)?
2. **Hidden level:** start with A (visible `MCP_paint`, guarded) and decide on B later?
3. **Layout density:** Even Density by default for Auto Layout, and Match Tiles on or off by
   default?
4. **Rebuild moves masks by resampling** (a small softening at 1K): acceptable, or should a
   topology change require repainting?

## 11. UV Check (design round 2, 2026-12-14)

### 11.1 What "healthy" means

An **island** is a set of faces joined by edges that are not seams and where the UVs meet. It
is the unit the paint UV copies.

An island is **healthy** when copying its exact shape gives a clean paint space:
- **no fold:** no face's UV is mirrored against the rest of the island (signed UV area of
  the opposite sign);
- **no collapse:** no face has (almost) zero UV area while it has real 3D area;
- **no self-overlap:** two of its own faces don't cover the same texels.

Not part of "healthy" (they are hints, see 11.2):
- **stretch:** the shape is copied as it is, and the final texture has the same stretch;
- **overlap with another island:** packing separates them in the paint space anyway.

An island that isn't healthy is unwrapped again **for the paint space only**. The layout is
never changed behind the artist's back.

### 11.2 Categories: Fix vs Note

The number on the button counts only **Fix** items, in **groups** (connected faces), not faces.
WALL_Left today: 447 folded faces = 184 groups, 0.34% of the surface. In uv_final: 27 groups,
most of them 1-3 faces, 0.03%.

| Category | Kind | Why it matters (the line the popup shows) |
|---|---|---|
| Folded | Fix | "The texture is mirrored and smeared here" |
| Overlapping (same tile) | Fix | "Two places share the same pixels - one of them gets the other's texture" |
| Collapsed | Fix | "No pixels here - it shows a stretched line" |
| Off its tile | Fix | "This face is baked into the wrong texture" (UV centre not in the tile's square, or crossing its border) |
| Too close | Note | "Less than the bake margin apart - colours may bleed across" |
| Stretched | Note | "Fewer pixels here than elsewhere" (area ratio against the tile's median < 0.5 or > 2, or strong angle distortion) |
| Uneven tiles | Note | "AB is sharper than CD" (px/m differ > 25%) |
| Paint UV out of date | Action | "The layout changed since the painting was laid out - Update Paint UV" |

Severity by size: a group smaller than about 4 px at the tile's resolution is **tiny**. Tiny
groups are listed as one line with **Fix All Tiny**: those faces are unwrapped again with
their border pinned (Project Pin Border's method), which is safe because they hold almost no
pixels. Only larger groups are stepped through one by one.

### 11.3 The button and its states

One row in the Texture Tiles box:

| State | Look | Click |
|---|---|---|
| Not checked yet (Edit Mode, mesh changed) | grey "UV Check" | runs the check |
| Fix items | amber "UV Check · 3 to fix" (not red: nothing is lost yet) | popup |
| Only notes / paint UV out of date | blue "UV Check · update paint" or "· 2 notes" | popup |
| All clean and paint UV current | green check "UV OK", inactive | - |

When it runs:
- after leaving Edit Mode (on a timer, never during a job);
- on the button in Edit Mode;
- before 05 / 07 / 08.

The result is cached by a hash of the mesh and the layout. Bakes **warn and don't block**:
"3 UV problems - bake anyway?", with the check one click away.

### 11.4 The popup

```
UV Check - ENV_13_BackPanel.01_WALL_Left          (re-check)
  Fix
    Folded        12 groups   0.3% of surface   [Select all] [< 1/12 >]
                  + 172 tiny                    [Fix All Tiny]
    Overlapping    2 groups                      [Select all] [< 1/2 >]
  Notes (fold-out, closed)
    Stretched      5 islands                     [Select]
    Uneven tiles   AB 6.1K px/m, CD 4.4K px/m   [Match Tiles]
  Painting
    Paint UV out of date: 2 islands changed      [Update Paint UV]
```

**Stepping through groups:**
- "<" and ">" select one group: Edit Mode, face select, everything else deselected.
- They frame the group in the 3D View and in the UV Editor.
- They say "Folded 3 / 12 - 14 faces, tile CD".

A Blender popup closes as soon as the mouse leaves it, and the artist has to leave it to fix
something. So stepping also **pins a small row in the panel**:

`Folded 3 / 12   < >   Re-check   x`

The artist works in the viewport and comes back to that row. After an edit, Re-check runs again
and keeps the place (same category, nearest group).

### 11.5 Update Paint UV: keep the painting

The painting that can be lost is **only the paint textures**: CMX1_ / CMX2_ (camera weights) and
MSK_ (scan against projection). The photos themselves are projected live through the cameras
and never baked, so they are never lost.

Update Paint UV:
1. **Before anything changes:** the current `MCP_paint` is kept as `MCP_paint_old`, and the
   three paint textures are copied to `_previous` (that is the Undo).
2. **Repack** (section 4.1): islands from the layout, healthy ones in their exact shape, broken
   ones unwrapped again, each scaled to even px/m, packed.
3. **Move the painting:** each new texel finds its face and barycentric position, then reads
   the old texture at the same point through `MCP_paint_old`. That's an exact point-to-point
   transfer, not a re-projection. At 1K, in numpy, it takes seconds.
   - Faces made since the last update (Knife, Heal Cut) still have `MCP_paint` corners,
     because Blender interpolates every UV map during mesh edits. So they carry painting too.
   - Faces with no usable old UV (collapsed, or made by a fill) take the nearest painted
     texel (dilate).
4. **BAo_ / BNo_ (processing):** baked again from the source as a job. They are not
   resampled, so no detail is lost.
5. **Stamps:** the paint textures are stamped with the new paint UV. The object's own
   ALB_ / NOR_ and every ALB_k are outdated (they read the masks).
6. `MCP_paint_old` is removed when the job ends.

**Undo Update Paint UV** puts `MCP_paint_old` and the `_previous` textures back. It is
available until the next update.

## 12. Holes found in the requirements (round 2)

1. **Layout edits after an inpaint lose it.** The tile ALB_k inpaints live on the layout.
   Moving an island in a tile that has an inpainted ALB_k outdates it, and the rebake sends
   the inpaint to `_previous`.
   - Proposal: UV Check shows a Note on that tile ("inpaint will be redone").
   - Order rule in the steps: layout final before 06 Inpaint.
   - (Moving inpaints along with the layout = the same texel transfer as 11.5, possible later.)
2. **A green button doesn't mean "nothing to do".** If the button turned inactive whenever there
   are no errors, Update Paint UV would be unreachable after a clean edit. That's why the
   button has the separate blue "update paint" state (11.3).
3. **Popups can't stay open while fixing.** Covered by the pinned stepping row (11.4).
4. **Counting faces scares people; counting groups is honest.** Plus "% of surface" and
   the tiny bucket (11.2).
5. **Overlap needs a definition that matches baking.** Edges shared between neighbours aren't
   overlaps. The check rasterises each tile's triangles at a check resolution (for example
   2K) and reports texels covered twice by faces that aren't neighbours. This is fast in numpy
   and finds exactly what would bake wrongly. A pure geometric test would also flag harmless
   touches.
6. **Where does stretch become an error?** Never: it stays a Note. The artist may want
   detail where it matters.
7. **Paint while the paint UV is out of date:** allowed. The old `MCP_paint` is still valid on
   all faces that existed before; new faces have interpolated UVs that may overlap. The
   panel says "update paint UV before painting new faces".
8. **Locked stages:** Update Paint UV and Fix All Tiny are greyed out when the object is
   locked (08), like the other edits.
9. **Work file and main file:** checks and updates happen in the work file. Send Back carries
   `MCP_paint` and the moved textures. The main file never rebuilds it by itself.
10. **Still open from round 1:** the exact name `uv_normal` (full audit) or a cheaper name.
    The hidden level (A: visible `MCP_paint` with a guard first) is assumed.

## 13. Round 3 decisions (2026-12-14): names stay, painting is kept by not moving it

### 13.1 The user's rules
1. Artists fix the UVs **before** projection painting. Painting lost after a later UV change
   is accepted.
2. UV Check **always** shows the errors, in every mode, and they can't be dismissed. Painting
   on an outdated or broken UV is the artist's responsibility.
3. Keeping the painting matters only in one case: the whole UV was painted, then a part
   changed. Only that part is expected to break.
4. The FBX gets one UV that samples the right texture. It would be nice if it were called
   `uv_normal`.

### 13.2 Goal 4 is already met today
`export/fbx.py` `_trim` keeps only `uv_normal`. During the export GN-Tiles writes each tile's
0-1 layout into it (`albedo_on`). **The FBX already has exactly one UV, called `uv_normal`,
that samples each tile's texture.** This holds whichever name the artists' map has in Blender.

### 13.3 Naming: two options

| | A: the layout is called `uv_normal` in Blender, the paint UV `MCP_paint` | B: names stay. Artists edit `uv_tiles` (always active), `uv_normal` = the paint UV |
|---|---|---|
| FBX | one UV `uv_normal` | the same: one UV `uv_normal` |
| Code | ~390 references in 50 files to sort into paint or layout. One wrong one = a silently wrong bake or paint, seen late | ~85 `uv_tiles` references, almost all in tiles.py / tiles_bake / tiles_view, which already handle it |
| Existing files | migration (renames + rebuild MCP_/MAT_/GN inputs + stamps) in the main file and every work file | none |
| Mixed add-on versions on the Drive | **dangerous**: an older add-on reads the layout as the paint UV. Prepare would Smart-UV it again (destroying the layout), bakes would go to the wrong place, and Seam Fix Apply keeps only one UV | as today |
| Artists see | `uv_normal` (theirs), `MCP_paint` | `uv_tiles` (theirs, active), `uv_normal` (not theirs - guarded) |
| Gain | the name in Blender | - |

**Decided 2026-12-14 by the user: B, with the layout renamed to `uv_tiles`** (code renamed the same day; old `uv_tiles` maps are renamed on load / Receive by `tiles.adopt_legacy`, data and stamps kept). The only thing A buys is the name inside Blender; the FBX is the same.
Its risk is wide (every module) and silent (wrong pixels, not errors). Mixed versions on the
shared Drive could even destroy an artist's layout. B keeps the risk inside the tiles code.
What B needs:
- **Guard:** with tiles on, `uv_tiles` is always the active map. "Work on" is removed. If
  `uv_normal` is made active in Edit Mode, a warning shows ("uv_normal is the paint UV -
  edit uv_tiles") and the add-on switches back.
- Tooltip and panel text: "uv_tiles = your UV, exported as uv_normal".

### 13.4 Keeping the painting: no transfer needed
With B, painting (CMX1_ / CMX2_ / MSK_, 1K) lives on `uv_normal`, and artists never edit it:
- **Editing the layout (`uv_tiles`) never touches the painting.** Moving, rescaling or
  reshaping islands, and re-packing tiles, leave `uv_normal` as it is.
- **Mesh edits** (Knife, Heal Cut, Decimate, delete) interpolate `uv_normal` like any UV map. So
  untouched faces keep their painting, and cut faces mostly do too. What breaks is exactly the
  changed part: folded, collapsed or new faces, and faces whose UV now overlaps.

**Update Paint UV** (in the UV Check popup) is incremental:
1. Find the paint faces that need help: folded, collapsed, overlapping in `uv_normal`, or
   without a valid UV (made by a fill).
2. Give them a fresh UV: their shape from `uv_tiles` where that is healthy, otherwise an
   unwrap. Scale it to `uv_normal`'s median px/m (even density).
3. **Pin every other face (LOCKED)** and Pack Islands with `scale=False`. Tested in Blender 5.2
   on 2026-12-14: the locked islands moved 0.0, and the new islands went into the free space
   with no overlap.
4. If there isn't enough free space: shrink the new islands step by step down to 50% density.
   After that, offer **Rebuild Paint UV** (a full repack from the layout, painting lost, asks
   first).
5. Outdate BAo_ / BNo_ (processing), which bake again from the source. The paint textures
   aren't touched: the repaired faces show the default (projection) until painted.

**Result:** only the changed part loses its painting, exactly rule 3. There's no texel transfer,
no `MCP_paint_old` and no undo machinery (the paint textures are never rewritten).

### 13.5 UV Check checks both maps, always visible

| Map | Fix | Notes |
|---|---|---|
| `uv_tiles` (layout: final quality) | folded, collapsed, overlapping in a tile, off its tile | stretched, too close, uneven tiles |
| `uv_normal` (paint) | folded, collapsed, overlapping, faces with no valid UV -> **Update Paint UV** | uneven density |

The button never hides an error: amber with the count in every mode, including Texture Paint.
In paint mode the 3D View header also shows a short line: "UV: 3 to fix".

### 13.6 Phases (replaces section 9)

| # | Phase | Test |
|---|---|---|
| 1 | UV Check engine: categories, groups, tiny bucket, rasterised overlap, cache | headless on WALL_Left: counts match the 2026-12-14 numbers (184 folded groups in uv_normal) |
| 2 | Button, popup, Select by category, < > stepping + pinned row, Fix All Tiny | GUI on a copy |
| 3 | Update Paint UV (incremental, LOCKED pack) + Rebuild Paint UV | copy of WALL_Left: painted texels of locked faces unchanged byte for byte, no paint-UV fold left |
| 4 | Guard: uv_tiles always active, "Work on" removed, texts | GUI |
| 5 | Layout tools: Even Density, Match Tiles, Auto Layout of the selected islands | headless + GUI |

## 14. One workflow: each feature once, in its step (2026-12-14)

### 14.1 The bug that started this
A tiled object (WALL_Left: tiles A and BC) shows its tiles' Bake | Load rows only inside the
Texture Tiles box (Split Parts, 03).
- 07 Generate Normal draws only the object's own ALB_ / NOR_ (`baking/ui.py` `_draw_tex_rows`).
- So a tile's NOR_ can't be loaded from 02.Overrides in 07.
- 06 Seam Fix also edits the whole-object ALB_, not a tile's.

### 14.2 Why things appear twice
`split.draw_parts` (Split Parts + the whole Texture Tiles box) is drawn from four places:
- 03 Mesh Editing, in a work window, through `linking/ui.draw_work`;
- IO Folders and Collections, also through `draw_work`, so it appears twice in a work window,
  Send Back included;
- 09 Export (`export/ui._draw_split`);
- Object Data properties (`split.py:524`).

### 14.3 New layout
- **Work window bar** at the top: Send Back drawn once. It leaves 03 and IO.
- **03:** the only Split Parts and Tiles editor, plus the UV Check button (sections 11 and
  13.5) and the layout tools (uv_tiles always active, the "Work on" switch removed). The Tile
  Textures rows leave 03.
- **04:** a UV status line that is always visible.
- **05:** BAo_, then one row per tile: ALB_ k [Bake | Load] file.
- **06:** Inpainting as now. Seam Fix gets a target dropdown (tile ALB_ k).
- **07:** one row per tile: NOR_ k [Bake | Load] file. One button for all tiles.
- **08:** unchanged (it already copies every tile).
- **09:** one read-only line "7 parts in 2 tiles · edit in 03".
- **IO:** folders and collections only.

### 14.4 Open decisions
1. Drop the whole-object ALB_ / NOR_ for tiled objects (one set of files, one bake less; the
   Baked view always shows the tiles)?
2. Object Data properties' Split Parts editor: keep it, make it read-only, or remove it?

### 14.5 Phase
UI regrouping = phase 6, after the UV Check (phases 1-2), so the new button lands in its final
place. The 07 NOR_ Load bug can go first on its own (a small fix: draw the tile rows in 05 / 07).

### 14.6 Round 2 of the layout (user, 2026-12-14): 05 + 06 + 07 become one step
**05 Textures** replaces 05 Bake Albedo, 06 Final Texture Fix and 07 Generate Normal.
- **Top: the actions, in order:**
  1. Bake Albedo [size] (outdated tiles only);
  2. Fix: Seam Level / Blur on [texture v], plus the image-tool hints;
  3. Generate Normal [size] [method];
  4. "Bake everything outdated" (runs 1 then 3).
- **Bottom: one texture list, grouped by tile:**
  - ALB_ k: [inpaint][undo] [Bake|Load] file [export][open][refresh];
  - NOR_ k: [Bake|Load] file [export][open][refresh];
  - then Sources: BAo_ (paint UV) and the BG photos, with inpaint.
  - Without tiles: the same list with one ALB_ and one NOR_.
- This removes the 07 bug for good: every texture has its row in one list.

Open decisions:
1. Renumber to 01-07 (06 Lock Finish, 07 Export) or keep 08 / 09? Stage locks and `steps.STEP_NAMES` follow either way.
2. Drop a tiled object's whole-object ALB_ / NOR_?
3. The Object Data properties panel "Split Parts (Export)": Properties editor, Data tab (green
   triangle), under UV Maps. It is a 4th copy of the 03 editor. Keep, read-only, or remove?

### 14.7 Decided (user, 2026-12-14)
1. **The step numbers stay.** One panel titled **"05-06-07 Textures"**. Inside, its actions keep
   their numbers: 05 Bake Albedo, 06 Fix (Seam Level / Blur), 07 Generate Normal. Then the
   texture list (14.6). 08 Lock Finish and 09 Export are unchanged. `steps.STEP_NAMES` and the
   stage locks keep 05 / 06 / 07 as three stages; only the drawing is one panel.
2. **The whole-object ALB_ / NOR_ of a tiled object is debug only.**
   - It is not baked by default.
   - An **Advanced** fold, closed by default, at the bottom of 05-06-07 Textures has a check
     "One texture for the whole object (debug)". When on, the object's own ALB_ / NOR_ bake
     too and show in that fold.
   - The Baked view always shows the tiles.
3. **The Object Data properties Split Parts panel is removed** (`split.py`
   `MULTICAMPROJECT_PT_SplitParts`). 03 is the one editor.
