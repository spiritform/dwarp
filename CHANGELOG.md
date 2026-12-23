# Changelog

What changed in DWARP, newest first. Small styling tweaks are left out; the commit history has everything.

## 2026-12-23

- **The playhead's (+) stops stealing clicks from keyframes.** It kept clear of a keyframe by a
  gap measured in *frames* — on a long clip about a pixel and a half, against a mark 12 px wide —
  so it sat on top of one and ate the click meant for it. The gap is in pixels now, which is the
  only unit the question makes sense in. It was also unclickable: the rule meant to stop two
  plus-marks showing at once hid it on hover, so the pointer arriving to press it made it vanish.
  The other one stands down instead.
- **Adding a layer stopped quietly replacing one.** The file picker is shared between "add a layer"
  and "put new media in this one", and which it was doing lived in a variable set when you click a
  tile — cleared only when a file came back. Cancel the dialog and nothing cleared it, so the next
  **Media** found a leftover row number and put the file *into* that row instead of adding one.
  After a delete, that number pointed at a different layer than the one you had clicked. The add
  button now says outright that it is an add.
- **Dropping media onto a layer replaces it.** The Layers card had one answer to a drop — add —
  wherever it landed, so dropping a picture onto a layer left the old one there with a new one
  above it. A drop onto a row now swaps what is in it and keeps how it is being used: the blend
  mode, the opacity, the blur, whether it is a matte. The gaps, the dials and the space below the
  stack still mean add, and generated rows, the drawing and the source are left alone — they are
  drawn rather than loaded, or have a slot of their own. Both routes go through one `swapLayer()`.

## 2026-12-22

*On speed. Three of the changes below and one from Sunday are the same story: DWARP was paying
twice for work it had already done. A frame decoded for one render was thrown away and decoded
again for the next. A scrub asked ffmpeg to read a clip from its first frame to hand back its
thousandth — and again for every position the pointer passed through. An upscaler loaded a second
model onto a card the renderer had never let go of. None of it was a slow algorithm; it was work
repeated, and in each case the fix was to keep what had already been paid for, or not to ask for it
twice. The numbers are in the entries: 23× on a scrub at the far end of a long clip, a whole clip's
decode saved on every render after the first, and 11.4 GB of a 12 GB card handed back before an
enhance begins.*

- **Playing a stack composites at the render's size, not the clip's.** The preview builds every
  frame in the browser, and over a clip it used the clip's own box — so a 1080×1920 file was
  composited at 1080×1920 thirty times a second and then scaled into a stage a third of that. At
  your sizes that is **3.5× to 14× more pixels per frame** than the render itself uses, and the
  matte path walks every one of them in JavaScript to build its alpha. Playback now uses the
  render's box, which is what the engine composites at anyway. Stills are untouched and stay as
  sharp as the file is; stopping playback repaints and puts the sharp one back.
- **A layer only reads the frames the render will look at.** An overlay was read *whole* — all
  1446 frames of a clip to paint one of them — which on a stack was the whole cost of a Frame: 17
  seconds of decoding against 1.9 seconds of diffusion. It was read whole for a reason, mind: a
  layer shorter than the clip **loops**, and you cannot loop frames you never read. So now the
  length is checked, and a layer long enough to cover the window without coming round again is
  asked for exactly `[start, start + frames)`. Short ones still read whole and still loop.
- **Decoded frames are kept between renders.** Every render used to decode its clip from scratch,
  write the frames into its own folder, and have the sweep bin them the moment it finished — so the
  same seconds of ffmpeg were paid on every press of the button, a **Frame** render paid for the
  whole clip to use one frame of it, and a video sitting in the **layer stack** was read whole
  however few frames were wanted. They live in `inputs/.frames` now, named by their absolute number
  in the source, and a run gets hard links into that folder: no extra bytes, and the run's copy is
  still swept exactly as before. It fills with whatever was actually asked for, so a Frame caches
  one frame and a full render caches the lot — either way the next render of that clip at that size
  pays nothing. Keyed by the file, when it was last written, the render size and the fit; capped at
  12 GB and pruned oldest-first.
- **Scrubbing a long clip stops being slow at the far end.** Both routes that pull a single frame
  out of a video asked ffmpeg for `select=eq(n,N)` with no seek at all — which decodes the clip
  from frame 0 and discards everything in front of the frame it wants, once for every position the
  pointer passes through. The cost *was* the position, so a transport felt fine on the left and
  stuck on the right. They seek now (`-ss` before `-i`), which lands on the keyframe before that
  time and decodes a handful of frames wherever you are. On a 1446-frame 1080×1920 clip: frame 100
  0.74s → 0.26s, frame 700 3.79s → 0.20s, frame 1300 4.35s → 0.19s, for a byte-identical JPEG.
  The file's rate is read once and kept, since that is what turns a frame number into a time.
- **The prompt lane stops moving the playhead.** Hovering it used to scrub the stage, which was a
  fair trade when the lane was the only place to go looking for a frame. With the playhead now
  drawing its own mark in the lane the two drove each other — the pointer crossing the lane dragged
  the video with it, and the mark that means *where you are* chased the mouse. The frame peek still
  shows what is at the point you are over; it just costs the stage nothing.
- **Double-click the lane to add a keyframe, and click one to go to it.** Single click was too easy
  to do by accident on a lane you also drag along and press keyframes on, and a stray keyframe is
  not nothing — it splits the prompt travel and the render comes back wrong. Clicking an existing
  keyframe now takes the stage to the frame its words start on: a pointer wandering across the lane
  is not a decision, but picking a keyframe is. On a run it picks the nearest *rendered* frame
  rather than assuming the arithmetic lands on one.
- **The playhead gets a keyframe of its own.** Scrub the video and an empty **(+)** now stands in the
  prompt lane exactly where the transport is — click it and a keyframe lands on that frame, starting
  from the prompt in effect there, which is the one whose result you were just looking at. The lane
  already drew a (+) under the pointer, but that one follows the *pointer* and only while it is over
  the lane, which is no help when the thing you are lining a prompt up with is the frame on the
  stage. It steps aside when your pointer arrives, stays out of frame 0 where prompt 1 lives, and
  hides on top of a keyframe that already exists.

## 2026-12-20

- **A solid under your footage no longer renders nothing.** Put a generated layer — a solid, some
  noise — at the BOTTOM of the stack and every render came back empty: a black card, 0 frames, and
  a job that said it had completed. The engine asks the bottom layer how long the stack runs, and a
  generated layer is drawn rather than read, so it has no frames to count and answered zero. Its
  size was never in doubt; only its length. The length is the render's own window now — the one
  the base would have been read over — or what is left of the longest layer after the trim.
- **A single frame can be upscaled.** The two-frame rule belonged to interpolation, which needs a
  pair to invent between; an upscale never needed more than the frame in front of it, and the two
  were one guard. What comes out is a **PNG** rather than one frame wrapped in an mp4, listed and
  downloadable beside the enhanced videos. The Enhance panel says so on a one-frame run — the
  Smooth row stands down — and smoothing is clamped off when the job is sent, since those prefs
  are shared across runs. Cloud upscales are unchanged: they take a video and say so.
- **An enhance gives the card back first.** `free_models()` has existed in `engine/warp.py` since
  the pipeline cache did, and nothing had ever called it — so an upscaler loaded a second model on
  top of a resident checkpoint and a 12 GB card went to 11.4. A post job now unloads the renderer
  before it starts, unless a render is actually running, in which case the pipeline is held by that
  job's own locals and freeing would reclaim nothing.
- **A run that painted nothing says so** when you click it, instead of being a card that does
  nothing when pressed.

- **The cursor says what moves.** A card header is the handle its whole panel drags by, but it wore
  the finger — folding is the half a chevron already promises, so the hand goes to the half you
  cannot guess, and a click still folds. And in the runs strip, which is thrown by hand from
  anywhere that is not a thumbnail, the card's own `cursor: pointer` was quietly beating the strip's
  rules across its whole width: the two label lines under each run are a third of that grab band and
  they all said "click me". Finger on the picture, hand everywhere else, fist while you throw it.
- **A deployment gets the graph it published.** A workflow may now say `refs.loaders`: the LoadImage
  nodes the graph already carries, filled in order, instead of the synthetic ones DWARP builds for
  everything else. Stock Cloud takes any graph you hand it; a deployment of your own is a release of
  one particular graph. Along with it, the manifest's `drop` list no longer deletes the loaders a
  manifest means to fill — the two would otherwise cancel out in silence, the loaders deleted and
  synthetic nodes quietly built in their place.
- **The AnimateDiff Flow workflow is hidden** while its Comfy build is sorted out: it runs on a
  deployment rather than on stock Cloud, and its node pack has moved on a version.

## 2026-12-19

- **Draw's OUT square stays empty no longer.** A frame URL that fails is remembered so a repaint
  does not ask for it again on every stroke — but a run announces a frame a moment before the
  file is readable, so the first ask could fail and then be remembered for the rest of the
  session. The square sat empty while the Output tab, which never consulted that list, showed the
  same frame perfectly. A run reporting itself again now clears the slate.
- **The ControlNet tab stops disappearing when the render ends.** It showed while a run wrote its
  hints and vanished the moment it finished, which looked like a UI bug for weeks. It was not: a
  run's hints are scaffolding, and the sweep that strips a finished run of its second copy of the
  clip takes `control/` with it — one jpg per frame per net, several times the size of the mp4.
  The live hint tab now stands in for it, so the tab is simply always there, and it follows the
  panel instead of being a record of one render's settings. It also works with **no clip at all**:
  a Text → Video stack is a source too, which is the case — drawing on a solid — where you most
  want to see what the net is reading.
- **load, beside save: a picture onto the canvas.** Any picture — a drawing you saved, a frame out of an edit,
  something made elsewhere — fitted in whole at the render's size with its transparency kept. What was on the
  canvas becomes an undo step rather than simply going.
- **Taking an older run's settings now brings its drawing back.** It always meant to, but it only worked on an
  empty canvas: with anything in hand the old drawing was skipped, so the panel said one thing and the canvas
  showed another — and the render used the run's drawing while you looked at yours. The canvas is now made to
  match what you loaded (Ctrl+Z puts yours back), and a run whose files have been swept is drawn again from its
  strokes and written out afresh.
- **Bloom and Bleed stop doing everything in the first centimetre.** They went from nothing to a
  cloud inside the bottom fifth of their travel and then had four more units to give you nothing new
  — a slider that behaves like a switch with a long tail. A dial can now declare the **curve** of its
  travel, and those three take it: the thumb has further to move at the bottom and less at the top.
  The number under the label is unchanged by this. It is still the engine's own parameter, and still
  what gets stored; only the distance your hand moves to reach it is different.
- **Ink is much thicker when you lean on it**, and the hand now decides how much arrives: alpha is
  `flow × pressure^bite`, a new engine parameter, and ink's **bite** of 1.5 keeps a light pass as a breath of
  ink in water while a firm one goes down black. Its load went from 0.16 to 0.50 — at 0.16, with Bloom
  spreading that pigment over several times the area it was laid on, both ends of the stroke were crushed
  into the same thin wash. Ink gains a **Load** dial too.
- **Pressure and Speed are two dials now, because they are two hands.** A tablet reports real pressure; a
  mouse reports none, so the stroke's *speed* stands in for it. One dial drove both, which meant turning a
  tablet's pressure up also made a mouse fade, and a mouse user who wanted no variation had to give up pen
  pressure to say so. **Pressure** is the tablet's and **Speed** is the mouse's, each idle while the other
  hand is on the canvas. Speed starts at 0.35 rather than the 0.7 it inherited — at 0.7 a quick stroke was
  landing near a third of full strength, which is a large part of why mark after mark came out washed out
  whatever the style was set to.
- **The knife is held, not steered.** Its blade turned to follow the stroke, which is right for a bristle
  brush and wrong for a blade: a square-cornered bar that swivels throws a ragged flare at every change of
  direction, because the corner sweeps through paint the last stamp did not cover. It now keeps one **Angle**
  (a dial, 0–180°) for the whole stroke, so a curve comes out the way a calligraphy nib draws one — fat
  across the blade, thin along it. What it *drags* still follows your hand; that is the hand, not the blade.
- **The drawing is a layer.** (And the flatten obeys the card, not its own copy of the old rule —
  the plate had a second "drawing goes on top" in it, so for one build the stage showed noise
  covering your paint and the render came back with the paint over the noise.) It was pushed in over everything, always, and nothing in the Layers
  card could say otherwise — so noise laid on top at full opacity covered the solid beneath it and
  not your paint, and there was no way to ask for anything else. The canvas now has a **row**, which
  you drag where you like, with the blend mode, opacity, blur and eye every other row has. The card
  is the order; there is no hidden rule above it. Its cross switches the canvas off, because there
  is one drawing and the row is where it sits rather than a copy of it. (Decided against once —
  the drawing was simpler as "always the top" until the day you want something over it.)
- **The dropper says it is the dropper.** Holding alt changed nothing you could see, because the
  canvas is a crosshair already and stayed one. It still is a crosshair — that part was right —
  with a small disc of the colour under the pointer sitting in the gap at its middle. The disc is
  part of the **cursor**, not a div following it: a cursor is drawn by the system and a div by the
  page, so the two drift apart by however far behind the page is. It reads a pixel at most once a
  frame, because that means a 1x1 draw and a flush of the WebGL buffer, and the cursor itself is
  rebuilt only when the colour in it changes, which over any one mark is hardly ever. Over the
  right-hand square it reads the render instead of the paint.
  Held alt also **borrows** the dropper rather than choosing it, so the card goes on showing the
  tool you will have back — its styles, its dials, its size and pressure. Swapping all of that for
  the dropper's one row and swapping it back is the panel jumping under your hand, and under the
  scrollbar, for the sake of a key you are holding down.
- **Hold Alt for the dropper.** Let go and your brush is back, whichever one it was — the eraser
  and the smear tools included. Taking a colour while you hold it does not hand the brush back
  early, in case you want two. (Two small things it has to get right: alt on its own moves focus to
  the browser's menu bar on Windows, and alt+tab means the key never comes back up, so the window
  losing focus puts your tool back as well.)
- **The stage no longer highlights blue when a stroke leaves the canvas.** A drag over there is a
  brush stroke, a scrub or a divider and never a text selection, but the browser was treating it as
  one, so overshooting the canvas lit the whole pane. The log, the help, the Runs window and the
  prompt still select — those are words you might want to copy out.
- **Bristle brushes stop laddering on a curve.** The row of hairs turns to follow the stroke, which
  is what makes them streak along it instead of combing across it, but it was snapping round on
  every wobble — and on a curve the long hair stamps swept through each other and left the rungs
  of a ladder. The turn is smoothed four times harder, the hairs are a little shorter, and dry and
  oil stamp closer together so successive rows overlap rather than leaving gaps to read as rungs.
- **The stage comes back on the tab you left it on.** Draw, Depth, Split — whichever you pressed is
  part of the session now, so a reload does not drop you back on Output. Only a tab you *chose* is
  remembered: the stage moves the view about by itself, to Output when a render lands or off a tab
  whose layer has gone, and none of that is a decision you made. If the tab has nothing behind it
  by the time you come back, it falls back to Output or Source as it always did.
- **Tooth is paper now, and the dry brush actually breaks.** Tooth did almost nothing for two
  reasons: it was per-pixel white noise, which at any size averages out to a flat dimming — paper
  has a weave, not static — and it was seeded **per stamp**, so every dab scrambled it afresh and
  going over the same place twice could never hit the same tooth, which is the only way a texture
  builds. It is value noise at two scales, locked to the canvas, and it is a threshold rather than
  a dimmer: where the paper dips the brush misses it, so a dry mark is broken instead of pale.
  (Every style with grain gets this — air and stipple included.) It **resists** the brush rather
  than forbidding it: locked to the canvas it must be, or a texture could never build in the same
  places twice, but as an absolute mask the hollows were holes nothing could ever reach however
  hard you pressed — paper, not a stencil. How deep it bites depends on how loaded the stamp is,
  so a dry touch skips across the top of the weave and a full one presses into it, and it never
  bites the whole way, so even a light hand fills in eventually.
  The dry brush's bristles also **lift and catch** as they travel, each on its own rhythm so the
  gaps never queue up across the ferrule — a new **Break** dial, and far more of what reads as
  "dry" than any amount of waving. Which is the other half: its wander was a single sine per hair,
  so eighteen regular waves crossing each other came out as basket weave. Two frequencies now, and
  a third of the travel it had.
- **Weight makes a drip fall faster.** A bead gathers mass as it runs, that mass pulls harder, and
  it leaves the thin stuff standing — which is what gravity actually looks like: nothing much
  happens, then one run gets away from the rest. A thin film now barely moves however long you wait,
  and the top of the Drip dial is half as fast again as it was.
- **Drips are rounder, and they carry a bead.** They came out as a picket fence — straight sides,
  flat bottoms — because a column's speed was drawn per six-pixel bucket: every column inside one
  bucket ran at the same rate and stopped at the same moment, and the seam to the next was a hard
  edge. The lane is a smooth field across the frame now, two octaves of it, so a wide run carries
  narrower ones inside it and the sides wander. And paint moves readily into paper that is already
  damp while resisting dry — surface tension at the advancing tip — so instead of extending at a
  flat front, a run piles up just behind its frontier. That is the darker, rounded bead a real drip
  carries at the bottom.
- **Drips run further, and no two the same.** One threshold was doing two jobs it could not do at
  once: it had to be high enough that paint pooled before it went anywhere, and that same height was
  laid back down on every pixel the run crossed, so the head bled dry within a few dozen pixels.
  They are two numbers now — paint must reach **GO** to start moving, and leaves only **KEEP**
  behind once it is — so a bead keeps most of itself and travels. A column's speed also varies
  *along* its length now, on a slow noise, so runs stall and surge instead of descending in a row at
  one speed; and a wet stroke stays live longer, which is the other half of getting anywhere.
- **Watercolour's dark edge stopped changing colour.** The rim is pigment piling up at the perimeter
  as the water evaporates inward, and it is meant to *darken* a colour, not replace it. The buffer is
  premultiplied, so scaling every channel together should mean "more pigment, same colour" — but the
  boost could push a channel past 1, and clipping catches them at different times. A yellow lost its
  red first and came out orange. The boost is now held to what keeps the pixel inside opaque.
- **Gravity is a flux now, not a lean on the bleed — and drying stopped eating the paint.** Two
  deeper things, both of which made wet paint read as *falling in front of the canvas* rather than
  running down it.
  A weighted gather **transports the whole field**: biasing those five taps downward did not make a
  blot run, it made it travel, so holding the brush in one place left no colour where the cursor was.
  Gravity is separate from the bleed now and works the way paper does — it moves only the paint the
  paper **cannot hold**. The source keeps its mark because it sheds only its surplus, a run leaves a
  trail because every pixel it crosses keeps its share on the way past, and nothing moves at all
  below the holding threshold, so paint pools under a held brush and goes only once there is enough
  of it. That last part is the "eventually" of a drip, with no timer anywhere.
  And **drying was taking the pigment with the water**: `dryRate` sets how long paint stays live, but
  it was also multiplying it down to a *tenth* of itself before it was ever baked into the picture.
  That is most of why no wet style could be the colour you picked. Drying now leaves a fixed share
  behind, and water, ink and drip have their loads set against it.
- **Only a bead runs, and Bleed is no longer secretly the drip's stride.** Two more things were making
  paint *fall* instead of pooling under the brush. Every wet pixel was pulled down at the same rate
  whatever was in it, so a thin stain slid as eagerly as a pool and holding the brush still sent the
  whole mark travelling; gravity is now gated on how much paint is actually above each pixel, which
  also gives the "eventually" for free — hold the brush, the paint builds past the bead, it goes, the
  pool thins and it stops. And the downward step was measured in units of **Bleed**, so a wide bleed
  threw paint a long way per tick and a Bleed of 0 could not drip at all however wet it was. Gravity
  has its own stride now, in pixels. Water's Bleed also starts at 1.1 rather than 1.7.
- **Drip is how wet the stroke is — watercolour on a slanted canvas.** The first pass at gravity was
  calibrated as if every setting meant a downpour: at water's own default a column took half its paint
  from four texels above, and the 3 px lanes made a comb, so it read as *rain* rather than as paint
  sagging. Three things fixed it. The lanes are 6 px and the whole pull is halved, so the bottom of
  the dial is a lean and only the top is a torrent. The run now **arrests as the paint dries** — a
  slanted canvas slides fastest the moment it lands and stops as the water goes, which is where a run
  gets its tapered tail; holding the pull constant for the whole wet life was most of the rain. And
  Drip buys **drying time** as well as pull, because that is what it now means: how much water went
  down with the stroke. A loaded brush is still moving long after a damp one has set.
- **Run is now Drip, and it drips.** It was a nudge on one of five samples while the other four stayed an even
  cross, so however far you pushed it a blot stayed a blot — just a lopsided one. Gravity now squeezes out the
  sideways creep and any climbing back up, and the pull is drawn **per column**: neighbouring columns run at
  different speeds, and that difference is what makes a finger. At zero it is the even bleed it always was.
- **drip: a smear tool that is water, not paint.** Drag it over something you painted earlier and it takes that
  colour into the wet layer and lets it run down the frame, leaving the mark itself where it is. Over bare
  canvas it does nothing, like the rest of the smear tools.
- **Stipple and water land solid when you lean on them.** Neither could reach the colour you
  picked. Stipple's dabs went down at a little over half strength, with a soft rim and a quarter
  of the ground mixed back in, so black came out grey however hard you pressed. Watercolour was
  worse: a tenth strength, with nearly *half* the ground mixed in, so overlapping strokes went
  paler and muddier instead of deeper. Both now lay real pigment at full pressure — the wetness
  is untouched, so water still bleeds, runs and dries with its ring — and both gain a **Load**
  dial, the one the knife already had, for when you want a wash back. Light pressure is still
  light: that is what pressure is for.
- **✕ can delete a run from disk.** A new switch in **Settings → Removing a run**. Left alone, ✕ does what it
  always did — takes the run off the strip and leaves every file in `renders/`. Turned on, it deletes the run's
  folder for good, and the card asks **delete?** instead of **remove?** so the two are never confused. The All
  runs window can still do either, whichever way the switch is set.
- **A drawing can be saved.** **save** sits beside **clear** in the Draw card and writes the canvas out as a PNG at
  the render's size — the ground and your paint composited, which is what you are looking at. Built from the
  paint buffer rather than from the square on screen, so it is the render's pixels and not the pane's blown up.

- **Auto-render on lift.** The Draw card has a **Render** switch: *manual*, or **on lift**. Set to on
  lift, a **Frame** fires by itself a beat after you stop painting — draw, look, draw again, without
  reaching for a button. The beat is the drawing's own save, because the two pictures a stroke is
  written as are what the render starts from. Painting through a render queues nothing: the ask waits
  and is spent when that render lands. A timelapse recording switches it off while it records.

## 2026-12-18

- **auto crossfade says what it is waiting for.** Pressing it with no render running *arms* the
  cross rather than performing it — the fader is walked against the render's own frame counter,
  and off-air there are no frames to walk. But the button lit up and still read "auto crossfade",
  so it looked switched on and broken. It now reads **crossfades on render** while armed, and
  **crossfading…** while it is actually moving.
- **A pass you have set gets a tab on the stage, before you render.** The control tabs came only
  from what a run had already written, so setting depth or canny and then looking for it found
  nothing — you had to render to see what the net would be given. A pass that is set but that no
  run has written now gets a live tab, computed off the clip and scrubbing it the way Source and
  Diff do. Tile has none, because tile's hint is the frame and that is the Source tab.
- **The hint previews in Guidance stopped after the first render.** They are skipped while a job
  runs, but the test asked whether a job *existed* rather than whether one was *running*, and the
  job snapshot is never cleared when a render finishes — so after your first render every preview
  fell back to the raw frame for the rest of the session.
- **A Guidance row shows the hint, not the frame.** Depth has always previewed its map; every
  pass does now — canny its outlines, lineart its lines, scribble its strokes — computed through
  the same annotator the render uses, so what you are looking at is the hint rather than an
  impression of it. A pass you cannot see is a pass you set by guesswork. Tile still shows the
  frame, because for tile the frame genuinely is the hint. Not while a render is running: making
  a hint loads an annotator onto the same GPU, and a thumbnail is not worth taking VRAM from a job.
- **Four more ControlNets: tile, canny, lineart and scribble.** The **Guidance** list was depth,
  edge and pose; it is now seven, loosest grip last. **tile** has no preprocessor at all — the net
  reads the frame as it is, which is what makes it hold a picture to itself so tightly, and it is
  what you want when the composition should stay and only the surface should be repainted. It was
  reachable only through Refine before. **canny** is hard thin outlines and grips harder than soft
  edge; **lineart** lays the lines an inker would, following form rather than every change in
  brightness; **scribble** is the loose end of the family, a few thick strokes that hold the
  gesture of a shape and leave the model free with the rest — the one for painting over a rough
  drawing. On SDXL none of them needs anything downloaded: the Union model you already have covers
  all four. On SD 1.5 each is one file, fetched the first time you use it.
- **A recording starts where the drawing does.** The in-point is set to the first stroke, so
  frame 1 is a picture rather than an empty sheet. That matters more than it sounds: colour is
  matched to frame 1, Frame Lock holds later frames to it, and the warp carries it forward — all
  three anchored to a blank sheet pull a render toward flat grey, which is a faded video from
  settings that are all correct. The trim, not the file: drag it back to zero whenever opening on
  an empty page is the effect you want.
- **The eyedropper works on the render too**, not just the canvas — often the more useful of the
  two, since that is where the colour you want came out.
- **A frame that will not load leaves the square empty** instead of the browser's broken-picture
  glyph.
- **The panel keeps the order you put it in.** It was being saved all along, but only restored in
  Text → Video, so in clip mode the panel looked like it had forgotten. Restored at startup now,
  in every mode.
- **The fold arrow leads each card header** rather than trailing it, in a lighter grey — a
  disclosure mark belongs where the eye starts.
- **A layer you add goes on top.** Solids used to drop to the bottom of the stack instead, on the
  reasoning that a solid is a floor for the rest to stand on — but a layer that lands somewhere
  other than where you added it is a layer you have to go looking for, and a floor at the bottom
  of the stack is still above the *source*, so footage loaded under one was hidden completely.
  That is what put a blank sheet over a freshly recorded drawing: the clip was never missing, it
  was covered. The sheet the canvas adds for you is also taken away again when a recording
  becomes the clip.
- **Record the drawing, and the recording is the clip.** *record* in the Draw card captures the
  canvas as you paint — the frame with your strokes over it, exactly what you are looking at —
  and hands it back as an mp4 in `inputs/`, loaded as the source. Nothing downstream is new: it
  goes in through the same door as any dropped video, so trim, FPS on twos, prompt travel and
  the warp all work on it, and optical flow has real motion to follow instead of guessing
  between unrelated frames. **1× / 2× / 4× / 8×** winds it forward, because in real time most of
  the frames are a hand not moving. The canvas switches off when the clip arrives — left on, the
  same marks would be painted over footage that already has them.
- **The panel is yours to order.** Drag a card by its header and the column rearranges under your
  hand — put Prompt directly above Draw if that is the pair you are working. The order is
  remembered, and a card added in a later version keeps its place in the markup rather than
  falling off the end of a saved list.
- **An eyedropper.** *pick* takes the colour under the pointer from what you can actually see —
  the frame with your paint over it, not the paint alone, which is empty exactly where you most
  want to sample from. It hands the brush straight back afterwards.
- **Switching the canvas on adds a ControlNet edge, held at 60%.** A drawing is lines, and edge is
  the net that reads lines — without one, a sketch at any denoise worth using is a suggestion the
  model talks over. Held rather than full, so it follows what you drew without tracing it. One you
  take away stays away until you switch the canvas off and on again.
- **A real paint engine behind the canvas.** Drawing used to be a 2D canvas replaying a list of
  strokes; it is now WebGL, working on one buffer held at render size, with the square you draw in
  showing a scaled view of it. The new **paint** tool is a brush with bristles — each hair traces
  its own streak for the length of the stroke, the load runs out as you drag so a long stroke goes
  dry and streaky, and the colour picks up what it is pulled through and smears it forward. The
  round **brush** mixes a little too; **pen**, **fill** and **erase** work as before. Undo and redo
  now step whole states of the canvas, so a bucket fill and even **clear** undo like anything else.
- **Styles under each tool.** The tools are icons now, with a second row under them for the
  styles of whichever one is in hand, and each style brings its own dials — the numbers that
  actually make it that style, not a layer over the top. **brush** has soft, marker and air;
  **pen** has ink and liner; **erase** has soft and hard.
- **Ways to paint that are different marks, not one mark at different settings.** A stamp can
  now be stretched and turned, so a brush is not forced to be a row of circles: *dry* is the raked
  one, each hair drawn out along the stroke so it streaks instead of laddering; *oil* is five fat
  overlapping hairs, the ridges of thick paint without the comb; *knife* has no bristles at all
  but a square-cornered bar held across the stroke, which is what a blade actually leaves;
  *stipple* throws loose dabs in a disc.
- **A smear tool, beside the brushes rather than among them.** Moving paint that is already down
  is not painting, so it has its own place and no colour of its own. *smudge* pulls paint along
  the stroke; *liquify* pushes it, hard in the middle of the brush and not at all at the rim, so
  it warps rather than shoves; *blur* softens without moving anything. The Colour row now hides
  for these and for the eraser, which never used it either.
- **Ink in water.** *ink* lays almost nothing and then keeps stirring it: the wet layer blooms
  outward and a curl-noise field — divergence free, so it stirs without pumping the ink away —
  drags it into tendrils. Spreading alone only makes a blot bigger; the curl is what makes it
  read as water. It stays live for the best part of ten seconds. *Billow* and *Bloom* are dials.
- **The panel reads as a ladder of greys.** Behind the cards is darker and a card is lighter, in
  three even steps of about thirteen — it used to step 7 then 14, so the cards sank into the
  panel while the controls on them stayed perfectly legible, and the column read as one mass.
  The style row under the tools is a step *down* rather than up, so it reads as nested.
- **Watercolour that stays wet.** *water* lands in a layer of its own that goes on moving after
  you lift: it creeps into the paper, runs downhill, gathers pigment at the drying edge into the
  dark ring watercolour leaves, and after about three seconds dries into the paint for good. The
  drawing saves itself again once it has stopped, so what the render sees is the settled paint
  rather than the first wet instant. *Bleed* and *Run* are on dials.
- **Pressure.** A dial in the Draw card for how much of your hand reaches the brush: press harder
  and the mark goes wider and heavier, not just wider. A tablet's own reading is used where there
  is one; on a mouse, which reports no real pressure, the stroke's speed stands in for it, so a
  quick stroke lands light.
  What a drawing *is* has not changed: the same paint-and-matte pair goes to the stack, so a
  drawing still breaks down frame by frame exactly as it did.


- **Less writing in the Draw card.** The line under it and the words under its Denoise slider are
  gone; the tools say what they are.
- **ControlNet is off until you ask for it.** A render is plain img2img to begin with — depth and
  edge were on by default, which is a strong hand on the picture and easy to mistake for the
  model's own. Add a net in **Guidance** with **+ NEW** when you want one. A session you have
  already set keeps what it has; starting new (the wordmark) opens with none.
- **Switching the canvas on picks a fast model.** Drawing is a conversation — draw, look, draw
  again — and a 20-step model at CFG 5 makes every turn of it a wait. Turning on **canvas** now
  reaches for an LCM checkpoint in the current family and sets the dials that go with it (6 steps,
  CFG 1.5, LCM sampler, trailing). Only if what you have is not already a fast model: a model you
  picked yourself is never overruled.
- **The empty OUT square is empty.** It carried the thin box a browser draws around a broken
  picture, and the label no longer reads `out · press Frame`.
- **“Size / Duration” is just **Settings** now** — one line in the card head instead of two — and a
  fresh page opens at **768, 1:1, 24fps**.
- **Starting new left the Length as `NaN`.** The reset keeps only the keys the state literal
  itself has, and a good half of what the panel reads is filled in at boot instead — Length,
  aspect, Source mix, Frame Lock, the camera. That filling-in is its own function now, and both
  boot and the reset run it.
- **The wordmark starts a new document.** Click DWARP, top left, and the page is what it was the
  first time you opened it: no drawing, no stack, no clip, no prompt, no Shape, every dial back to
  its default and the stage back to the name. Nothing on disk is touched — every run is still in
  the strip, and “use settings” on one brings that whole setup back, drawing included — so the
  only thing a mis-click costs is a drawing you had not rendered yet. It won't do it mid-render:
  cancel is one button along.
- **Every stroke reaches a running render, not just the first.** A live layer edit was taken only
  if every file in it had already had its frames pulled — and a drawing writes a *new* file on
  every stroke, so the second one named a file nobody had extracted and the whole edit was
  dropped: the drawing froze at whatever it was when the stack began. A still is one resize, so it
  is pulled as it arrives now; a clip still cannot join mid-render, because that means stopping to
  decode it. (How strongly the drawing shows is **Source mix** — it is how much of the source
  enters each frame, and it is live, so you can raise it while the render runs.)
- **Ctrl+Z works after you have touched a dial.** The shortcut stood aside for anything called an
  `INPUT`, and a range slider *keeps focus* once you drag it — so one touch of Brush or Denoise
  turned undo off for the rest of the session. It now stands aside only for boxes with words in
  them, and putting the brush down takes the keyboard back from whatever you touched last.
- **Live works in Text → Video at all.** The live channel recorded the *job's* video and every
  push asks about the *panel's*: in Text → Video those are different (the job's is the flattened
  plate, which is rewritten on every stroke), so the two never matched again and Denoise, the
  camera, prompts and layers all stopped at the first line of their function. It records what the
  panel renders from now, which is what each of them is asking.
- **A stroke made mid-render lands on the frames still to come — in Text → Video too.** There the
  stack is flattened *before* the first frame, so a stroke could never reach it. The drawing goes
  up as a live layer instead, and a stack of stills or generated layers may now begin to exist
  partway through a render: it joins as an overlay and is composited onto each frame as it is
  loaded or painted, rather than being written in place of it. A clip still cannot join mid-render
  — pulling its frames means stopping the render to decode it — and a live edit that fails is
  logged and dropped rather than ending the render. **Needs a `run.bat` restart.**
- **“Use settings” brings the drawing back.** A run stores its strokes as well as the two pictures
  the stack reads, so taking an older run's settings puts that drawing on the canvas again — handy
  after a clear. If the pictures have been swept out of `inputs/`, the strokes draw them again.
- **The Shape card says which shape is on.** Its summary was all dials — `◐ · fill · repaint 0.00
  · blur 18` — and never the name, so a `gradient` preset left loaded sat there multiplying a ramp
  into the start of every frame with nothing on screen admitting it. The name comes first now.
- **A drawing on its own is the picture.** With no other layers in the stack, a drawing counted as
  nothing: no plate was flattened, so the render started from a blank and came back a plain
  text-to-image however low you set Denoise — the canvas might as well have been empty. And with
  no composite to show, the left of the Draw stage fell through to whatever was last on the stage,
  which is why a cleared canvas still had the last render's lighting under it. A canvas covers the
  frame, so it is now a picture in its own right: it gets flattened, it is what the render starts
  from, and the preview puts the same sheet of grey paper under it that the render uses.

## 2026-12-17

- **Draw gets tools.** A row of four at the top of the card — a **brush** with a soft edge, a
  **pen** with a hard one, a **paint bucket** and an **eraser** — instead of the eraser sitting
  among the colours as if it were one. Each tool keeps its own width, so the pen opens fine and
  the eraser fat, and the slider's number never lies about what is in your hand. Under them the
  eight colours plus **one you pick yourself**: a colour wheel chip that holds whatever you chose.
  The bucket is a click, and it is kept as *where you clicked* rather than as pixels — so it
  undoes like a stroke, weighs nothing, and floods the region again at render size instead of
  being a stage-sized fill blown up. The brush's softness is real transparency: the drawing is
  played back onto one transparent canvas now, and the matte is written from its alpha, which is
  what stops a soft edge coming back with a dark fringe around it.
- **Denoise is on the Draw card too.** Under the brush size — the same dial as the Sampler's, not
  a second one, so dragging either moves both and a render already going picks it up. How far the
  model is allowed to leave what you painted is the question you ask while painting, and the
  Sampler is half a panel away by then.
- **The Layers card shows up in Text → Video.** There the stack *is* the picture — it goes in
  through the plate rather than as an overlay — and the card was hidden on the strength of that,
  so the grey sheet Draw puts under your first stroke was a layer nobody could find. Whether the
  stack is flattened onto the frames and whether you can see it are two different questions now.
- **Ctrl+Z undoes a stroke** while the canvas is up — and **Ctrl+Shift+Z** (or Ctrl+Y) puts it
  back. Not while the cursor is in a box, where it is the browser's own undo and would eat a word
  of your prompt. Undo on an empty canvas still brings a cleared drawing back.
- **The OUT square holds the render.** It showed what you were painting *on*: the browser writes
  its composite of the layer stack into the stage's own image, and in Draw that happens on every
  stroke, so the square meant for what came back was mirroring the plate. It reads the run
  directly now and keeps the last frame until **Frame**, **Preview** or **Render** puts a new one
  there — and hovering it brings up the download button the stage has.
- **A swept run's source frame comes back again.** ffmpeg was being asked to write a file called
  `000000.tmp` — the name is deliberate, so a render extracting into the same folder cannot pick
  up a half-written frame, but with no extension ffmpeg could not choose a format and every
  request failed. Needs a `run.bat` restart.
- **The OUT square shows the render.** In Draw, a finished frame painted into the stage the right
  square mirrors — but the mirror ran a moment before the frame arrived, so the first render of a
  session left it black.

- **Download frames.** Beside mp4 and gif, a run's frames as PNGs in a zip — for an edit
  timeline, a retouch, or anything that wants pictures rather than a video. A run is one mp4 on
  disk now, so the server unpacks it first (the same second the stage pays to scrub it) and the
  zip is written as it is sent, so a long run is never copied to disk twice.
- **Draw: a canvas that is a layer.** A new card gives the stage two big squares — paint on the
  left, the render on the right — with a colour, a brush, an eraser, undo and clear. With the
  canvas on, the Prompt card comes down under the Sampler, beside the brush: what you type and
  what you paint are the same thought. Which stage is up — the two squares or the ordinary frame —
  is one class on the body, decided by CSS, because applyView has three early returns and every
  one of them was a way to end up with both of them on screen at once.
  With no clip loaded the drawing IS the picture, on a sheet of grey paper the card puts under it;
  with a clip it rides over the footage as the top layer. A stroke is not a
  new kind of input: lifting the brush writes two WebPs, the paint and a white-on-black of where
  the paint is, and they join the stack as a matted pair, which is how a layer has always had
  transparency here. So everything downstream already knows what to do with it — the plate, the
  flatten, Frame, Preview, Render, “use settings” — and because a stack edit already reaches a
  job that is running, **a stroke made mid-render lands on the frames still to come**. Paint sits
  in frame space for now, like a sticker on the lens; carrying it along the optical flow so it
  sticks to what you painted on is the next step.
  **Clear really clears**, which took three goes: the strokes and the canvas always went, but the
  left square's background is the browser's composite of the stack, and that only ran on the
  Source view and only while no run was on the stage — which is exactly when you are drawing. It
  runs in Draw now, with the drawing left out of it (the canvas over it is the drawing), so a
  cleared stroke cannot go on showing. And a clear is undoable: one press is a whole drawing, so
  the strokes are kept aside and undo on an empty canvas puts them back.
- **No phantom chip while an enhance finishes.** Copying the soundtrack onto an enhanced clip is a
  remux, and it was written beside the finished file in the run's post folder — which is the list
  the chips are drawn from, so for those few seconds there were two, one of them half-written. It
  is written as a `.part.mp4` now, which that list already skips, and the list skips a leftover
  `.snd.mp4` too, so a remux that failed on an older build no longer leaves a chip behind for good.

## 2026-12-15

- **"Maximum call stack size exceeded" in SD 2.1 (and any mode past the first two) is fixed.** The
  ControlNet rows are built lazily: `cnRows()` asks `legacyRows()` to convert the old `state.cn[mode]`
  string into rows, and `legacyRows()` reads that string through `cnOn()`. But `state.cn` only seeds
  `sd15` and `sdxl`, so in `sd2` (or h3/comfy) the entry is missing and `cnOn` was handed `undefined` —
  which it treats as "read the passes back from the rows", calling `cnRows()`, which calls `legacyRows()`,
  which calls `cnOn(undefined)`… until the stack overflows. It surfaced as the panel failing to render
  and renders failing to start. A missing entry now converts to the same `both` default a null gets,
  so the three functions no longer chase each other.
- **A preview no longer fails on its own source frames.** The viewer re-extracts a run's source a
  frame at a time (the Split view, the live Diff), writing each through a temp file. That temp was
  named `000001.tmp.jpg` — and a render extracting into the same `src/` lists frames with
  `glob("*.jpg")`, so it would catch the half-written temp and then fail with "No such file …
  `000001.tmp.jpg`" when the rename moved it out from under the render. The temp is now a `.tmp` that
  the glob ignores, the way the output frames' temp already does, so the two threads stop colliding.
- **An expired Hugging Face login can no longer fail the install.** Everything DWARP pulls from the
  Hub — the depth model at install, the ControlNet detectors (MiDaS, PiDiNet, HED, Lineart) at render
  — comes from a public repo and needs no account. But `huggingface_hub` attaches whatever token is
  cached on the machine to every request, so a token left expired by some other project turned a free
  download into a `401 Unauthorized` that read as "Repository Not Found" — and the depth fetch is the
  one install step that goes through the Hub, so that is where the install stopped. DWARP now asks for
  anonymous access outright — `HF_HUB_DISABLE_IMPLICIT_TOKEN` for the whole process, so even the
  detectors whose `from_pretrained` takes no token argument go unauthenticated — because it never had
  a reason to log in. If you hit this before the fix, `huggingface-cli logout` clears the stale token.
- **Any `.ckpt` loads now, not just `.safetensors`.** A `.ckpt` reused from a ComfyUI folder —
  `v1-5-pruned-emaonly` among them — is a pytorch-lightning pickle, and diffusers reads it with
  `weights_only=True`, which refuses the training metadata inside and surfaces only as the opaque
  "Unable to load weights from checkpoint file". DWARP already converted SD 2 `.ckpt` files to fp16
  safetensors for exactly this reason; the strict loader rejects every family's pickle, not just
  SD 2's. That conversion is lifted into one helper (`models.loadable_checkpoint`) and now runs for
  any `.ckpt` on first use — tensors read straight from the zip, no pickle, cached once under
  `models/converted` — so the render, AnimateDiff and embedding-training paths all take a `.ckpt`
  where before only a `.safetensors` would load.

## 2026-12-13

- **H3 · First → Last can have its shot written for it.** The same Prompts switch, on the plain
  two-frame workflow: Gemini looks at the frame it opens on and the frame it closes on and writes
  the shot between them. With it on, the sectioned brief steps aside — two ways of saying the same
  thing cannot both be what goes up — and the box becomes an optional line of direction.
- **One AnimateDiff in the dropdown, and it is his.** DWARP's own version — the same pictures
  rendered one pair at a time on stock Cloud and laid end to end — is parked rather than deleted:
  out of the picker, still in the manifest, still rendering by id, and one `"hidden": true` away
  from coming back if the build ever goes. What is offered is the whole flow in one job.
- **The Length chips on the AnimateDiff flows count in frames.** `56f · 73f · 124f · 243f · 362f`,
  the way his node and his window table do, instead of seconds that were rounding a lie — `5s` was
  always 5.2s, because H3 only makes 17n+5 frames. The line underneath still gives the seconds and
  what the whole flow comes to.
- **His whole workflow, run whole: a second AnimateDiff Flow that goes to a build of your own.**
  Kentskooking's Multi Image Flow needs his node pack, which stock Comfy Cloud does not have — so
  it runs on a **custom build** you cut on the Comfy developer platform, and DWARP now speaks to a
  deployment as well as to Cloud. Same key, its own endpoint, Comfy's **v2 API** (`POST
  /api/v2/jobs`, outputs as signed URLs) picked by two keys in the manifest: `"api": "v2"` and
  `"base"`. Everything else about a workflow works the same there.
  What that buys over the version DWARP builds itself: **one job rather than one per journey**, his
  continuation sampler carrying **context frames across each junction** instead of cutting there,
  his **loop trim** so a ring really closes, and the AnimateDiff LoRA on his bypass loader with its
  **sigma window** (live from 1.0 down to 0.60), which is the thing that lets 0.78 morph without
  going waxy. His Gemini node is in that graph too, so the Prompts switch drives his writer rather
  than ours — and `Length` sets the sampler's context frames with it, 22 for a short window and 39
  for a long one, the pairing from his own table.
- **The prompts can write themselves.** A new **Prompts** switch on AnimateDiff Flow: leave it on
  **mine** and nothing changes, set it to **written** and the graph grows a Gemini node that is
  shown the two pictures of the journey it is about to make and writes that journey itself. On a
  flow it happens once per pair, so eight pictures are seven prompts nobody typed, each written
  from the two frames it actually travels between. A line you did write goes up with the pictures
  as the brief, and is expanded rather than replaced. This is
  [Kentskooking's auto-prompt](https://huggingface.co/kentskooking/MiniMax-H3-AnimateDiff-LoRAs)
  rebuilt: his own graph needs a node pack Comfy Cloud does not have, but underneath it is one
  Gemini call per pair, and his director's notes are in the repo as `engine/comfy/writer_flf.txt`
  (MIT, unchanged). The writing happens inside the graph, so it costs no extra round trip — one
  text call a journey, billed as Comfy API credits. **What it wrote is printed in the log and kept
  in the run as `prompts.txt`**, because otherwise there is no copy of it anywhere. The switch is
  named after whatever writes it — **Gemini**, from the manifest — and with it on the prompt box
  says what it has become: a line of direction, or nothing at all.
- **A flow can close the ring, and journeys can be short.** Two things from his graph that DWARP
  did not have. **once / loop** under Length: loop adds one more journey, from the last picture
  back to the first, so the clip plays round with no seam — his `loop_all`. And the Length chips
  now start at **2.3s and 3s**, which land exactly on the **56** and **73** frames his continuation
  windows use: short hops with the LoRA driving the motion, rather than one long morph. (Both are
  under what H3 was trained on, ~124–362 frames, which is why they were not offered before; they
  work here because the AnimateDiff LoRA is doing the moving.) The line under the chips now says
  what the whole flow comes to, not just one segment: `73 frames · 3.0s · 5 journeys, 15.2s in all`.
- **A finished Comfy render becomes a run again.** Since a run became a file in the day it was
  made on, the move only happened for a render that handed back frames — and a cloud render hands
  back none on purpose, because its mp4 came down whole, with its sound, and a frame list would
  have the assembler rebuild it and throw that away. So a Comfy render stayed in its working
  folder: a black card, nothing to scrub, no file in the day folder. Tidying up now looks at what
  the folder holds rather than at what the engine returned. A flow also extracts its stills at
  the end, as the single-shot path always did.
- **Two pictures on AnimateDiff Flow render again.** Its two named frame sockets are declared in
  its `flow` block, and the flow branch only ran above two pictures — so an exact pair fell through
  to the plain path, where nothing wired the pictures in at all. A pair is one journey now, down
  the same road as eight.
- **The prompt box has a heading of its own in Comfy**, now that it sits under the aspect and the
  length rather than in a card called Prompt. And a brief composed before the panel started
  keeping track of its own text is swept out of the box once, on sight.
- **Comfy mode is one card.** The prompt box, and the switch that decides who writes it, now sit
  in the Workflow card for every workflow — under the references, the length and the aspect that
  belong to the same job. A sectioned brief already worked that way; everything else left the
  Prompt card stranded underneath as a second place to look. Leaving Comfy puts it all back.
- **Size / Duration is gone from Comfy mode.** Every workflow is its own: it decides the size it
  paints at, the lengths it offers and the fps it runs at, and all three are under the picker.
  A second set of numbers above them, disagreeing, was only ever something to misread.
- **A composed brief does not follow you to a workflow that has no brief.** The brief form writes
  into the prompt box — it *is* the prompt — so switching from Pika Flex to AnimateDiff left a wall
  of “<Picture 2> is a style reference” sentences sitting there, and sent them. The panel now
  clears that on the way out, and only ever what the panel itself wrote: a line you typed over the
  top of it is yours and stays.
- **The AnimateDiff LoRA is asked for by the name Comfy Cloud gives it.** An imported model is
  renamed after the repo it came from, so the graph was asking for a file that does not exist
  under that name. Import it as a plain **LoRA**, not an AnimateDiff one: the type decides the
  folder, and the LoRA loader only reads one of them.
- **The strength slider steps by 0.01, and has air above it.** It moved in steps of 0.05, which
  could not land on 0.78 — its own default, and the number Kentskooking gives for a smooth
  morph. It also sat directly under the Workflow dropdown.

- **AnimateDiff Flow: a row of pictures and the journeys between them.** The second Comfy mode
  from his pack, and the interesting one. Add up to **eight** pictures — the References list grows
  as you fill it — and every neighbouring pair is rendered as one first-to-last-frame segment with
  the AnimateDiff LoRA over it, then laid end to end. Eight pictures is seven journeys; Length is
  how long each one takes, so eight at 5 s is a 35 second clip.
  One prompt covers every journey. (The engine takes a prompt per journey, and the keyframe lane
  was meant to carry them, but the lane is hidden in Comfy mode and the page never sends it: a
  line each is still to come. Until then, **written** prompts are the way to have the journeys
  differ.) The joins are invisible and need no crossfade, because both ends of every
  segment are pictures you supplied: the last frame of one IS the first frame of the next, the
  same file used twice. That also means no segment waits on another, and a failure part way leaves
  you the segments that landed.
- **The Template row is gone from the two H3 frame workflows.** The brief's starting points are
  about how to treat a clip — follow the plate, new scene — and these workflows have no clip:
  their input is two pictures. It was offering a choice between two ways of handling something
  that was not there.
- **AnimateDiff (Kentskooking), in the Comfy modes.** A new workflow beside H3 First → Last: the
  same two frames and the road between them, with [Kentskooking's AnimateDiff motion LoRA for
  MiniMax-H3](https://huggingface.co/kentskooking/MiniMax-H3-AnimateDiff-LoRAs) over it — surreal
  morphing motion trained to keep H3's photographic look instead of going waxy. The LoRA chains
  after the Pika adapter, so everything the FL2VA workflow already does still applies, and his
  trigger word is put in front of the prompt by the workflow rather than being something to
  remember to type. **It needs `H3_AnimateDiff_V2_768.safetensors` imported into your Comfy Cloud
  account**: it is not in the shared catalogue.
- **A workflow's strength dial is not only a motion track's.** The generic strength a graph can
  declare went onto the model node and was only ever drawn inside the tracks card. It can now name
  the node it belongs to, which is how a dial drives a LoRA's weight, and any graph that declares
  one gets a slider in the panel with its own label — **AnimateDiff**, 0.75–0.80 for a smooth morph
  between the two frames, higher to drive the motion harder and hold the frames less.

- **Reverse.** A button beside Enhance run that plays the run backwards and keeps it as a run of
  its own, labelled `reverse · <what it came from>`, with the settings of the render it was made
  from riding along. The one it came from is left alone, so it is a thing you try: does the smoke
  look better gathering than spreading. Built by feeding the frames to ffmpeg backwards down a
  pipe -- one frame in hand at a time, so a long render costs no more memory than a short one, and
  exactly as many frames come out as went in. A soundtrack is reversed with the picture. A
  single-frame run has nothing to reverse and says so.

- **The flattened-stack previews stop piling up.** Every edit to a layer stack draws a plate, named
  after the settings that made it so that moving a slider back finds the old one still sitting
  there -- and nothing ever emptied the folder. It had reached **20,607 files and 49.7 GB**, larger
  than every render ever made. It is a cache now: 3 GB of the most recently used, oldest out first,
  and a plate counts as used when it is reused rather than when it was drawn. **The first plate
  drawn after this update will take the folder down to its budget.** Nothing in there is the only
  copy of anything -- each one is redrawn in a moment from the stack that names it.

- **An upscale, a smooth or a reverse carries its settings.** Since a run became a file, everything
  it knows lives inside the file -- but only a render stamped itself on the way out. Anything
  *adopted* (an enhance's output, a reverse, a track visualiser) arrived from ffmpeg or the cloud
  unstamped and became a run with no label, no settings and no job. It is stamped as it lands now.
  The same re-tagging would also have dropped a clip's soundtrack, because the mapping it used
  named the picture alone; it takes every stream.

- **Two fixes to yesterday's run-is-a-file change.** A render with a layer stack died on frame 0
  with `No such file or directory: .work\<n>\src\000000.jpg`: the run's folders are made at the
  first write now, and the one write that did not go through that helper was the composite of the
  stack itself, which is the only thing that writes the source frames when there are layers. It
  makes its own folder.
- **Nothing that points into a run's working folder can be caught out by it.** Those frames are a
  cache of the mp4 beside them and are thinned when another run is opened, and two things held a
  path into one across that: **Refine**, which is handed a `frames/` folder when its panel opens
  and sends it back whenever you press Render, and an **enhance**, whose output is written inside
  the run it came from and is the only copy until it becomes a run of its own. A render whose
  source is a path in there now puts those frames back rather than failing on them, and the
  thinning leaves alone any folder holding an enhance -- which an enhance now claims when it is
  queued rather than when it first writes. Everything else a panel can point at (a style ref, a
  colour ref, a layer, a Shape, a reference picture, a drawn noise or pulse or mask, a motion
  track) was already copied into `inputs/` when it was dropped, and never pointed into a run.
- **A gif in a picture slot draws again.** A gif is a video in DWARP -- dropped on Source it is a
  clip -- but it is also a picture, and the style ref, the colour ref and the layers all take one.
  They showed a broken-picture icon over a file that was perfectly fine, because the endpoint that
  serves a picture only knew about stills. It serves a gif now, animation and all.

## 2026-12-12

- **A run is a file.** A render used to be a folder: frames, the source re-extracted at render
  size, a hint image per frame per net, the stack's clips cut up, debug snapshots, two json files,
  a thumbnail cache, and the mp4 somewhere in the middle of it. Six thousand runs was six thousand
  folders to open one at a time, and 49 GB. A finished run is now **the thing it made**, sitting in
  the day it was made on:

      renders/20261212/raw-render_3610376655_3351.mp4
      renders/20261212/raw-frame_2484707939_3350.png

  and that is the whole run. A day is a list of renders you can sort by size, drag onto a timeline
  and delete in Explorer, which is what cleaning up should have been all along.

  **The settings are inside the file.** Everything the two json files held -- the panel you set, the
  engine's resolved job, the label, the rate, how many frames -- travels in the picture itself: a
  compressed `dwarp` chunk in a PNG, the comment tag in an mp4. So the run can be one file and still
  answer every question DWARP asks of it, and **dropping a DWARP picture or video on the page
  background** puts the panel that made it back, the way a ComfyUI PNG carries its workflow. That
  works on a file you saved months ago somewhere else entirely. Dropping it on **Source** still
  means "be my clip"; the status line tells you the settings are in there.

  **Working files are made again when they are wanted.** A render still needs somewhere to paint
  frames one at a time and for you to watch them arrive, so it builds in `renders/.work/<n>/` --
  one hidden folder, not six thousand -- and when it ends the output moves up into the day folder
  and the working folder goes. Open a finished run again and it is **unpacked** back there from
  its own mp4: one ffmpeg pass, a second or so, and the stage scrubs it, Split compares it, refine
  and enhance read it exactly as before. The last few stay unpacked; the rest are thrown away,
  because they are a copy of the file sitting beside them. The hint maps are the one thing that
  does not come back -- re-deriving those means running the detectors again -- so Depth / Edge /
  Pose now show what the nets are reading **while a render paints**, and go when it ends.

  **One frame is a picture, not a film.** A Frame render no longer assembles a one-frame mp4 that
  plays as a blink; that PNG is the run. The page already offered the picture rather than the
  video for a still, and both the gif and the local enhance already refused one.

  Nothing already on disk is touched or moved: runs made as folders are still read as folders,
  including VibeWarp's. The strip, the Runs grid, labels, hiding, deleting, enhance, refine and
  "use settings" all work the same on either. Hidden runs are a list in `renders/.hidden.json` and
  the strip's pictures are in `renders/.thumbs`, so that a day folder holds renders and nothing
  else. The debug snapshots the warp used to write every tenth frame are off unless `DWARP_DEBUG`
  is set in the environment.

- **The camera is held to 720p, and both halves of a take run on one clock.** 1080p was 2.25x the
  pixels through every step that matters -- a detection a frame, the markers drawn twice over, the
  picture pushed into a live render -- all of it scaled to the render's own size in the end anyway,
  and none of it ever seen. It is a ceiling now rather than a preference, so a camera that would
  rather give 1080p no longer does, and one that can only manage 640x480 still can. The frame rate
  is deliberately NOT capped: smoothness is what a performance is made of. The markers are filmed
  at whatever rate the camera turned out to be giving rather than a fixed 30, because a take is
  read frame for frame and two halves on different clocks drift apart at the ratio between them.
  The status line says the size and rate you actually got when the camera opens.

- **You can perform into a render that has already started.** A guidance clip is cut to frames
  before the first one is painted, so a performance could never steer a render by being a source --
  by the time you are performing, the sources are settled. Under **Live**, with the camera open and
  a pose pass on the guidance list, the markers are pushed into the running job instead: the canvas
  the recorder films, which is already the OpenPose drawing the net was trained to read, sent as a
  small PNG a few times a second. The engine keeps the last one and hands it to the pose net in
  place of the frame or a clip, so the render follows you about a frame behind -- the time it takes
  to paint one. The card says `camera · live` while it is happening.
  It is Live only, and only while the camera is open: the moment either goes away the pushes stop
  and the net goes back to whatever the card said it was reading, with no restart. It outranks a
  clip dropped on the card for as long as it is arriving. The picture is filled into the render's
  frame rather than fitted, the same as a guidance clip and the same as the box the camera view
  draws, so what you saw yourself inside is what the net is handed.

- **The card with nothing on it shows the frame it reads.** A guidance card you have dropped
  nothing on reads the render's own source, every frame -- and it drew a placeholder icon, so the
  one card whose input never changes was the one you could not see. It shows that source now: the
  clip you loaded, or the one your layers make, and the depth map rather than the footage when the
  card is set to depth, the same as a card with a clip on it. It asks for the source the same way
  the job does, so the two cannot disagree. Text -> Video painting from the prompt alone keeps the
  placeholder, because there is nothing underneath until the render makes it. The card is called
  "current frame" rather than "the frame being painted".

- **The markers pause while something renders -- but not under Live.** MediaPipe runs a detection
  a frame on the same card the render is using, so a camera left on through a render was two jobs
  over one GPU, and the one you were watching was the slow one. The detector is held for the length
  of a job and comes back when it ends. Held, not closed: the camera stays open, so there is no
  permission to ask for twice and the picture is still on the screen, it is simply not being read.
  **Live is the exception**, because Live is working while it renders -- a render you are steering
  is one you are present for, and taking the camera away for the length of it takes it away exactly
  when it is in use. Turning Live on part way through a render brings the markers back; turning it
  off takes them away again. It covers Frame, Preview, Render, refine, enhance, and a page reloaded
  onto a job already going. A take rolling when a render starts is stopped rather than frozen --
  the markers are recorded off the canvas the detector draws, so holding it would leave the marker
  half stuck on one frame while the camera half kept going, and two halves that disagree is the one
  thing a take is built not to be.

- **Noise has a speed.** A dial under each noise layer for how fast its own clock runs. At the top
  it is what it always was -- a new draw every frame for the kinds made of blocks, a cloud boiling
  at its own pace -- so nothing already made moves. At the bottom the clock stops and the whole clip
  is one frame of noise, held, which is a layer the warp can carry forward instead of one it has to
  keep up with. Between, the hard kinds hold each draw for several frames and the soft ones simply
  boil more slowly. A stopped layer is also the cheap one: it is drawn once and kept, like a solid.
  All three compositors slow the same clock -- the page and the local render step the field, and the
  flatten generates at the lower rate and lets `fps` hold each frame the rest of the way.

- **Two more kinds of noise, and the pickers stop talking.** **Blobs** is the cloud with a hard
  edge -- the same boiling field, cut in two, so what was a soft mass is a flat island with an
  outline. It is cut at the field's own average rather than at mid grey: a blob that size is made
  of a handful of lattice points, and the average of any one draw of them sits where chance put it,
  so a fixed line gives you a white frame with two holes in it as often as it gives you blobs.
  **Boxes** is Cells at three sizes at once, each lattice twice as fine and half as strong as the
  one under it and none of them interpolated -- big slabs with smaller ones sitting inside them,
  every edge hard. Both are drawn by all three compositors (the page, the local render, the
  flatten's filtergraph), so what the dials do under your hand is what the render paints.
  And the kind cards -- Pulse, Noise, Mattes -- lost the sentence under each name: the card is a
  loop of the thing itself, and twelve paragraphs is a page to read rather than one to look at.
  The sentence is the card's tooltip now, and the three blurbs above the grids are a line each.

- **A depth card shows the depth.** The picture on a guidance card was the footage, which is not
  what that pass reads -- so the card said depth and showed a room. It draws the map now, the same
  one the stage's Depth tab draws, in the card that asked for it. The map costs a pass on the GPU,
  so it is not asked for while a render is using the card: until the run ends the tile is the
  footage, and the cards redraw when it finishes. Markers are already the picture the net wants and
  are unchanged; pose and edge have no preview yet.

- **The Curve on the denoise ramp is gone again.** It only ever bent a line that only exists when
  the ramp is on, and the ramp was being asked for something it is bad at -- a strong first frame.
  That belongs to the style ref, which holds the look by conditioning instead of by pixels, so the
  frames after the first can stay loose enough for ControlNet to bite. A control whose only job is
  to patch another control is one too many. The ramp is a straight line between its two ends again;
  the engine still understands a bend, so runs rendered with one still load.

- **A take is both halves now, and the + knows where each one goes.** One press of record keeps
  the camera *and* the markers the overlay is already drawing — same press, same length, nothing
  drawn after the fact, so the two can never disagree. The eye is what you watch while you perform;
  it no longer decides what you end up with. Press + on that take and it is read for what it holds:
  the markers go to the pose net as drawn (they were tracked live, on the camera's own picture —
  better than running a detector over footage afterwards), and the footage is run through the depth
  detector. So the performance drives the pose while the room it was shot in drives the depth.

- **Camera off, and the black rectangle goes with it.** It was a picture that is not coming, held
  open in case it does. The switch above it already says off; the panel is the switch and the takes.

- **DepthDiff is a card of the same shape.** Where a guidance card names a take, this one names the
  frame being painted — because that is what it reads. Its tile shows the frame as luma or as
  depth with a band saying which, the dropdown asking which sits under the picture it is asking
  about, and the mask's shape (black, white, gamma, contrast, blur, amount) takes the whole right
  half: six drag boxes in three rows, instead of six sliders with a name and a readout each.
  Invert is a mark on the header. Off, the card is gone and only its header is left to press,
  which is what opens it — the same **+ NEW** the ControlNet list has.

- **A guidance card is a layer card, and holds its own Hold.** Same shape, same header, same marks,
  the same box the layers drag for opacity — because it is the same question asked about a
  different kind of input, and a panel that answers one question two ways is two things to learn.
  Hold was one slider over every net; each net has its own range, so one number meant two different
  strengths. It sits on the card now, per pass: hold the pose hard while the depth stays loose.
  The cards stay in Guidance rather than joining the Layers stack, because a layer is painted into
  the picture and a guidance input is read and never seen — blend modes are the tell.

- **Guidance is a list now, and the row of net names is gone.** off / depth / edge / pose only ever
  said *which nets are on* — which is what a list of rows says, so a net that is on IS a row. Each
  row is a picture of what it reads (the frame being painted, or a take) and a dropdown of what it
  reads it as. Drop a take on a row to point that one pass at it; press + on the take to fill the
  rows it can. No rows is ControlNet off. Every pass carries its own input, so depth can follow the
  render while pose follows a performance recorded once — and the next preprocessor to arrive is
  one more line in a dropdown rather than a wider row of buttons. DepthDiff always reads the frame
  it is painting, never a take.

- **The source card has a cross.** It is a layer like the others, so taking the input out is done
  where the input is, as well as at the clip slot.

- **The pose slot holds a picture of the pose, and a take can be sent to it.** Where the pose comes
  from used to be a dropdown. It is a slot now, the same card the colour reference uses: the take's
  own thumbnail, its length, loop, and an ✕ to go back to reading the pose out of the frame. A
  take card drags onto it, and the **+** on a take sends it there — switching the pose net on if it
  was off, because pointing at a pose with the net down is a setting with nothing to do. The + used
  to add the take to the layer stack; a marker take is not something you look at, so it no longer
  does.

- **A marker take stops trying to be footage.** Clicking one used to make it the source clip, which
  meant the render painted the skeleton itself — a dark frame with lines through it, and the pose
  net steering a picture of the pose. A take that is markers now goes to the pose slot however you
  send it: the + , a drag, or a click on the card. Footage takes are unchanged, and are still what
  the source is for. If the take in the slot is also the source, the panel says so.

- **What you watch and what the net reads are two different drawings now.** The overlay is
  MediaPipe's own tracking markers — all 33 points it gives, joined its way, red on green,
  including the fifteen the ControlNet's own format throws away. The picture the net is handed is
  still the OpenPose skeleton on black, drawn on a canvas of its own. Two consequences: the overlay
  can show anything without changing the render, and the marker recording no longer depends on
  whether you happened to leave the solo view on. Markers the camera cannot actually see — legs
  guessed below the bottom of the frame — are left out of both.

- **A take drags into the Layers stack.** It is a video, so it can be a layer: drag the card out of
  Capture and drop it on the stack. The markers half comes in as itself, for when a skeleton over
  the picture is the thing you want to see. The **+** on the card still sends it to Guidance —
  the two are different questions, and now each has its own gesture.

- **The capture controls come off the picture, and the picture can take the stage.** Solo, hands
  and face were marks on the camera view, covering the performer in a 290 px panel — they are a
  row under it now. The camera gets a **Capture** tab beside Source for as long as it is on —
  it is an input like the clip, so it is a tab, not a button asking for the stage — and there
  it is drawn at stage size, markers and crop guide and all. A face mesh is 2556 lines; in the
  panel it is a smudge, and on the stage it is a face. The tab leaves when the camera does.

- **A 16:9 capture into a square render is cropped, not squashed — and you can see the crop
  while you perform.** A guidance clip used to be fitted into the frame: the whole 16:9 picture
  letterboxed into the middle of a 1:1 render, which puts the performance in a band and tells the
  net that nothing happens in the bars. It is centre-filled now, the way the camera preview already
  shows it, and both halves of a take are cropped identically so depth and pose cannot drift apart.
  The camera view dims what falls outside the render's frame: perform in the bright part. Nothing
  dims when the two shapes already agree.

- **The pose net is never told to guess twice.** A take's markers are the landmarks MediaPipe
  tracked live, on the camera's own picture, and they are handed to the net as drawn — no
  detector runs over the footage afterwards. Point a pose card at a take and it takes the markers
  even when you drop the footage half on it. The card's band says which you are getting: **MARKERS**
  when the landmarks are being drawn, **ESTIMATED** when there is nothing to read but pixels.

- **The denoise ramp has a shape now, not just two ends.** Denoise start to Denoise end was a
  straight line across the clip, so a strong first frame could only be had by dragging the whole
  ramp up with it. **Curve** bends that line: early puts most of the move in the first frames —
  frame 0 at full Denoise, and a long subtle drift after it — late holds near the start and
  moves at the end. Straight is where it sits until you drag it, and the slider is only there when
  there is a ramp to shape. It takes live edits mid-render like the other dials.

- **The hands were tracked all along; the overlay was throwing them away.** Markers for points the
  camera cannot see are left out, judged on the landmark's visibility — but only the body model
  fills that in. The hand model leaves it at zero, so every one of its 21 points read as unseen and
  nothing was drawn, while the picture handed to the net had the hands in it the whole time. Hands
  are drawn on what the model returns now, and the take's track no longer records a confidence the
  hand model never gave.

- **A face on its own is a performance too, and the markers are kept for it.** The marker half of
  a take was only saved when the body track had frames in it, so recording with pose off and the
  face mesh on produced footage and nothing else — and pointing the pose net at that take ran
  a detector over the pixels, which is the estimation the capture was meant to replace. Anything
  drawn now counts: body, hands, face, in any combination. The card says *video · markers*.

- **Three switches, and whichever model owns a part of the body wins it.** pose, hands and face,
  each tracked only when it is on. The body model carries a face of its own — nose, eyes, ears,
  mouth — and a stub of each hand, which with the face mesh or the hand model running are the
  same features said worse, scribbled over the top of the better ones. Those points now step aside
  for the model that has them properly. pose off is a face, or a pair of hands, on their own.

- **Hands and a face, if the performance has them.** Two switches on the picture, off until asked,
  because each is another model looking at every frame. Hands are 21 points each, drawn for the net
  the way OpenPose draws a hand: a hue a finger, which is how the net tells a thumb from a little
  finger. The face is MediaPipe's mesh: 478 points as a web over the performer, features
  picked out the way MediaPipe picks them out, so there is something to act against. The net is
  handed the contours of that mesh instead — jaw, brows, eyes, lips, about 136 points —
  because OpenPose's face is roughly seventy points on the features, and the whole mesh drawn out
  reads as a ball of dots where a head should be. install.bat fetches both models. The take's track
  keeps the body and the hands, small enough to retime or mirror or hand to a cloud workflow; the
  face is 478 points a frame and travels in the marker video instead.

- **Capture: record a performance, and steer a render with it.** A new panel opens the
  camera (only when you press it), tracks you live with MediaPipe, and records. The eye over the
  preview decides what the take *is* — the footage, or the skeleton on black that a ControlNet
  reads. Either way the landmarks are kept beside the take as JSON, so a performance can be
  redrawn, retimed or sent somewhere that is not a ControlNet at all.

- **A pose ControlNet can be handed a pose instead of guessing one.** With *pose* on, a slot under
  it says where the pose comes from: read from the frame as before, or a take, or any video you
  point at. Given one, the detector never runs — so a performance recorded once can drive a still
  picture, or a clip of something else entirely, which detection could never do. It holds on its
  last frame when the render outlasts it, or loops if you ask.

- **The source is a layer you can move.** It sat at the bottom of the stack because that is where
  the engine read the render's size and length from — nothing to do with how a stack looks. It
  reads them off the clip wherever the clip now sits, so the source card has a handle like every
  other card, and a blend mode once it is off the bottom. Put a layer *under* it and a matte on
  the source reveals that layer instead of black, which is the whole point of being able to move
  it. Noise and solids can go under it too.

## 2026-12-11

- **Auto crossfade arms, instead of going off in your hand.** Pressed with nothing rendering, it
  used to slide the fader across there and then — so the render began at the far deck with the
  cross already spent. Now the fader stays where it is and the button lights up: the target goes
  out with the job and the engine walks it from the first frame, which is where a crossfade was
  always meant to happen. Press it again, touch the fader, or put a record on to call it off. It
  keeps across a reload. The bar also follows the engine exactly now, a flat step a frame rather
  than a slide spread over the journey — it used to run slightly ahead and land a frame early
  whenever the length and the distance did not divide evenly.

- **The long hover notes are gone.** Every one of the two hundred and fifty little essays that
  appeared when the pointer rested somewhere — what Zoom does, what an embedding is, how
  InstantStyle works — has been taken out. The panel is quiet now, and the Help panel under the
  **?** is where the explaining happens. What is left on hover is only ever a reading: what a
  render will cost in time, which keyframe you are on, where a link goes. Help itself gained a
  paragraph on *style only* against *style + content*.

- **The runs strip stops building what you are not looking at.** It drew a card for every run
  there was — eight hundred of them here — so every render landing rebuilt the lot and the page
  hung on it. Twelve now, then another two dozen each time you scroll within reach of the end,
  and it stops at 240: the last card says how many are past it and opens the Runs panel, which
  was built for the whole catalogue and fetches its pictures as they come into view.

- **Style only is back, over the records.** Two buttons above the Style Mix decks: *style only*
  reads a record for its look alone — colours, strokes, mood — and *style + content*, the
  default, lets what is in the picture turn up in the frames as well. It is asked of both decks
  at once, which is why it sits over them, and it can be switched mid-render: the next frame
  has it, with nothing re-encoded.

- **A seed on noise layers.** Which take of the noise you are looking at, in a box beside the
  grain the way a pulse has had one: drag it sideways for the take next door, double-click to
  roll a fresh one. The same seed always draws the same noise, so one you like comes back. It
  takes the two columns it needs to show ten digits, which fills the row — a noise layer used to
  leave half its card empty.

- **Style Mix: the style ref is a pair of decks.** LEFT and RIGHT side by side, each with its own
  **strength** under the picture, dragged the way the Layers dials are. One record on one deck is
  the style ref you always had, and both stay optional. Put a second on and a fader appears between
  them — it mixes the pictures *and* their strengths, so each end of its travel is exactly that
  deck on its own. Slide it, or **click a record** — or press **auto crossfade**, which names no
  deck and just sets off for the side you are not on — and the fader moves over on its own, taking
  the time in the box beside the button. While a render is going it is walked by the render, a step
  a frame, and the bar follows its frame counter, so what you watch is what the frames are doing
  however long each takes to paint. Click the other record mid-slide and it turns round from where
  it got to — left, right, left is three clicks. Neither deck is the special one: while the right
  is playing you can take the left off with its ✕ and cue something else up on it.

- **Swapping records no longer piles up in VRAM.** Every picture that had ever been on a deck
  stayed encoded for the rest of the render; now only the pair playing and the two before them are
  kept, which is four and about five megabytes. The image encoder is 1.2 GB to move onto the card
  and off again, so it goes up once for however many new records an edit brings rather than once
  each, and the pool is cleared before it goes rather than only after — 1.2 GB of parameters
  carved in among a frame's own allocations leaves holes the driver cannot have back. Each swap
  now logs the gauge, so a climb is visible rather than inferred.

- **And all of it works mid-render.** A record changed on either deck, either strength, the fader
  and the crossfade button all reach the frames still to come. A new picture costs about a second
  to encode between frames; the fader and the strengths cost nothing — they are a mix and a
  scale, not an encode. Every move is written into the run with the frame it happened on, so a
  performance can be read back afterwards.

- **The *style only* switch is gone**, and a style ref is style + content from here on. InstantStyle
  restricted the picture to the style layers, which took its colours but let the look itself go —
  not worth a control that made renders worse. Runs made before this keep their own setting, so
  replaying an old one still gives back what it gave the first time.

- **Pose, next to depth and edge.** A third ControlNet that draws a stick figure from each source
  frame and holds the render to it: limbs, stance, where the body is. Worth adding when a person is
  the subject and the style keeps dissolving their arms — depth and edge will not hold a figure on
  their own. The row is a set of toggles now rather than off / depth / edge / both, so any
  combination works, and your saved choices read exactly as before. On SD 1.5 and SD 2.1 pose is a
  third net to load, so it costs VRAM and a little speed and the file downloads on first use (0.7 GB);
  on SDXL the Union net already had a pose head and it is free. Bodies only — no hands or faces,
  which twitch frame to frame on stylized footage.

## 2026-12-10

- **Comfy keeps its own prompt.** A shot brief written for a cloud model and the style words you
  feed a sampler are not the same kind of writing, and until now they were the same box — switch to
  SD 1.5 and you were looking at your Comfy brief. The two sides park their prompt when you cross
  between them and hand it back when you return; the first crossing copies what you have to both,
  so nothing is lost. And the Look's style words no longer reach a Comfy render: the Look picker
  lives in a card Comfy mode hides, so it was adding words from a control you could not see.

- **Two fixes to HappyWan, both found on its first render.** Its seed stops at 2^31-1 and the page
  rolls up to 2^32, so about half of all renders were refused by the graph checker — *after* the
  references had been uploaded — with `value_bigger_than_max`. A workflow can declare `seed_max`
  now, and the seed is folded into range with a modulo, so two seeds over the line are still two
  seeds. Flux 3 declares its own ceiling for the same reason.

- **And the prompt tags follow the workflow.** H3 was trained on `<Video 1>`; HappyWan reads
  `@Video1`. The panel was offering H3's tags whatever was picked, so a HappyWan prompt named its
  references in a language the model does not read. The tag is a `tags` key on the workflow now,
  and the chips, the mask legend, the status line and the log all ask for it.

- **HappyWan · Reference to Video in the Comfy mode.** Pictures, clips and their sound in one call,
  with a shot list for a prompt — `@Image1`, `@Video1`, `@Audio1` name them, and `[Shot 1]`,
  `[Shot 2]` cut between them while the designs and the scale hold across the cuts. 2–45 s at 720P,
  with sound. It is the first workflow here that wants the CLIP rather than its frames, and the
  first whose sockets are numbered from one, so the manifest learned `video.whole` and `base`:
  nothing else changed, and every workflow that reads a clip as pictures still does.

## 2026-12-09

- **Wan 2.2 Creative rolls a fresh seed.** It was the one cloud upscaler with a seed that nothing
  re-rolled, so it ran on the number baked into the shipped graph every time — and it is the
  *creative* one, where the seed is what makes a second attempt a second attempt. Asking again at
  the same settings built the identical job, which comes back identical (or straight out of the
  cloud's cache). Every run is its own roll now, like the Flux upscaler already was.

- **A run's mp4 is named after the run.** Every run folder held a file called `video.mp4`, so a
  folder of downloads was a row of identical names and the only thing that said which was which was
  the folder you took it out of — gone the moment you dragged it onto a timeline. The file is now
  called what the run is called: `raw-render_1884273891_2955.mp4`, `upscale-raw_1884273891_2958.mp4`
  — what made it, the seed that made it, and the run's own number. Renaming a run renames its clip
  with it, and a download is saved under that same name instead of a second one the page invented.
  Nothing reads the name: runs made before this keep theirs and are found exactly as before.

- **Flux 3 · Video in the Comfy mode.** Black Forest Labs' video model, picked from the Workflow
  list like any other: pictures in, a 5–20 s 720p clip with its own sound out — one picture
  animated, two morphed from the first into the second, or up to ten spread across the shot in
  order. It is the first workflow DWARP ships that takes no clip at all, and the first that is given
  the *name* of an aspect ratio rather than a width and a height, so the manifest learned to say
  both: `size.aspect` picks the nearest ratio a model offers to the box you asked for, and a
  `length.options` list snaps the length to the whole seconds it will accept.

- **An upscale shows up in the Runs strip while it runs.** It only became a run at the very end —
  the file has to exist before it can be adopted — so for the minutes before that the only sign of
  it was a line in the status bar, and the card that wore a badge was the run being read rather than
  the one being made. Now the run it is going to make stands at the front of the strip from the
  start: black, badged, named the way it will be named, with what it is doing on the line
  underneath. The real card takes its place when it lands, the same as a render.

## 2026-12-06

- **Aspect means something again when the layer stack is the source.** With a stack standing on
  nothing, the thing rendered is the clip the stack is flattened into — and that flatten happens at
  the render's own shape and length. The page decided whether to flatten again by looking only at
  the layers, so moving Aspect to 9:16, or Size to 768, changed nothing it could see: the old square
  plate stayed, and the render came out square. The shape and the length are part of that question
  now, and Render waits for a flatten still in flight rather than going out reading the plate it
  replaces.

- **The Runs strip and the media grid open at once after a restart.** Both were already remembered
  against the times of the files they are built from, so a second look cost nothing — but that memory
  lived in the server process, and every restart threw it away and read every run folder again. On a
  renders folder sitting on an external drive that meant a wait before the page had anything to show.
  The same memory is now kept in a file beside the runs, so a restart reads one file instead of
  listing a thousand folders: measured here, the grid went from 33 seconds to 0.24, and the strip
  from 9.6 to 0.13. Nothing is trusted blindly — a run whose files have moved since is read again,
  exactly as before.

## 2026-12-05

- **Clouds and Ink mattes draw again.** Picking either of the two noise patterns for a matte or a
  mask failed with `_fbm() takes 4 positional arguments but 5 positional arguments were given`.
  They had never worked: the call passed a state dict and a random generator the noise does not
  take, on the idea that a boiling field has to be carried from frame to frame. It does not — each
  lattice is drawn from the seed and the frame it belongs to, so any frame can be painted on its
  own. The other seven patterns were unaffected.

- **A still rendered with AnimateDiff is as long as you set it.** The length on a picture source was
  honoured by Warp and Boil but not by AnimateDiff, so a still came out a single frame whatever you
  asked for.

## 2026-12-01

- **Style / subject training with custom embeddings.** `+Create`, beside **Embedding** in the Style card, opens a panel over
  the stage: drop 20 to 30 pictures of one style or one subject, make up a trigger word, press
  **Start Training**. What comes out is a word — put it in any prompt, keyframe, Look or negative,
  with the Strength dial already beside it. Nothing in the model changes: textual inversion adds a
  few rows to CLIP's token-embedding table and trains only those, which is why a style costs about
  fifteen minutes and a few hundred kilobytes rather than a LoRA's hour.

  It writes `emb_params` into a `.safetensors` file, which is the one key A1111 and Forge look for
  by name and the single key diffusers will take whatever it is called — so a word trained here
  works in all three, and the embeddings you trained in a WebUI years ago sit in the same folder
  and pick from the same dropdown.

  The choices are a checkpoint, the word, **Style** or **Subject** (which set of prompt templates
  it trains against), **Quality** or **Fast**, and 512 or 768. Learning rate, warmup and the save
  interval live in the profile, because the learning rate is the one number that should not be
  guessed at. It saves every 250 steps under `word-250`, `word-500` and so on — the second dropdown
  beside the Embedding picker already reads that naming — so a style that overcooks by the end can
  be used from the middle, and a crash costs 250 steps rather than all of them.

  A trigger word already trained says so under the box as you type it, the button becomes
  **Retrain**, and the files from before are deleted when the training starts — a shorter retrain
  cannot leave orphan steps behind that still answer to the word. **delete** takes the word, every
  step of it and its log. Both are refused for a word that clashes across formats: the picker keys
  on the file NAME, so a `waterpaint.pt` from 2023 and a new `waterpaint.safetensors` are one word
  with two files and one of them invisible.

- **Captions, for a style that is a style.** Click a picture in the training panel and a *Caption*
  box takes a line about what is **in** it. Every step asks the model to rebuild a picture from a
  sentence, and whatever the sentence leaves out is what the new word has to carry — so a style
  trained on twenty portraits against "a painting in the style of ___" learns *portrait* along with
  the look. Name the subject and the word is left with the style. Pick several pictures to caption
  them at once. Saved as a `.txt` beside the picture, the way AUTOMATIC1111 keeps it, so a set
  captioned elsewhere arrives captioned — drop its `.txt` files in with the pictures.

- **The README and the ? guide cover training.** A section of its own in the README, and three
  paragraphs under Embeddings in the guide: what Style and Subject actually change, what the step
  files are for, and how to test a new word away from the footage (one Frame, ControlNet off,
  Denoise near 1, phrased the way it was trained) before judging it in a render.

- **A trained word says what it was trained as.** `already trained · 13 files` now reads
  `already trained · 13 files · style · 8 vectors · 3000 steps`, read back from the word's own log,
  with the set, the size and the checkpoint on hover. A style word and a subject word are the same
  shape on disk, and training a style against the subject templates — "a photo of a {}" — is the
  most common way a word comes out looking like nothing in particular. Now the mismatch is on
  screen before Retrain rather than findable afterwards in a log.

- **Picking pictures no longer scrolls the set back to the top.** Selecting rebuilt the panel, and
  a rebuilt box starts at the top; it now only moves the class on the cards already there.

- **Training against an SD 2 checkpoint works, and training over a word is no longer destructive.**
  The trainer loaded its checkpoint the way nothing else in DWARP does, so an SD 2.1 `.ckpt` — a
  pytorch-lightning pickle that PyTorch 2.6 refuses to unpickle by default — failed on a model that
  renders perfectly well. It now loads exactly the way a render does: the community architecture
  config, and a one-time conversion to fp16 safetensors under `models/converted`, which is the same
  cache a render fills and reads. It also takes `prediction_type` from the same place, which matters
  more than the loading: a 768-v model predicts **v**, not noise, and training it against epsilon
  would have produced a confident and useless word.

  And **Retrain** cleared the old files before the model loaded, so a training that could never
  start took a finished word with it. The run now writes over the old names as it goes, and only
  once a final file is on disk does it sweep up what the run before left behind. A training that
  fails, or is stopped before the first step, leaves the word exactly as it was.

- **A training writes its log to a file as it goes.** `<embeddings>/<word>.log`, flushed a line at
  a time, with the traceback of anything that escapes. The job log lives in the server's memory, so
  a machine that locks up or loses power takes it with it — and the line you needed is the last
  one. The panel shows the same log live under the pictures, because the panel covers the stage and
  the log behind it cannot be reached.

- **One press is one training.** The page and the server both refuse a second one while another is
  queued or running: one GPU, a quarter of an hour, and a training queued behind another looks
  exactly like a training that died. Closing the panel no longer kills the stream it is watching,
  reopening picks it back up, and a dropped connection asks the job how it is rather than
  announcing that it ended.

## 2026-11-29

- **Live says where a prompt will land.** It works under ADiff — the engine takes the edit
  between windows — but a motion model paints sixteen frames at a time, so there is no "frame
  being rendered" to morph from: it joins the next window, up to sixteen frames away. The button
  and the hint said the next frame, which is what made a working thing feel broken. They say
  window now, and the tooltip adds the two things ADiff really does ignore: live camera and live
  layers.

- **A pulse at the bottom of the stack no longer 404s.** The flatten endpoint excused a generated
  layer only when it was noise, so a stack whose lowest layer was a pulse came back
  `no layer at ` — naming no file, because a pulse has no file and never had one. It only showed
  up once a stack became an input, since the endpoint that flattens a stack to a still never had
  the guard. A failed flatten now says so in the Input card and is tried again on the next change,
  instead of sitting at *flattening…* for ever.

- **A layer stack is an input you built.** No layers is Text → Video: the prompt paints it and the
  Camera card carries the paint forward. Add any layer — a Solid, some noise, a pulse, a clip — and
  the stack flattens to a clip at this render's size and the length Size / Duration asks for, and
  that clip is the input. From there it is a source like any other: Warp follows whatever motion is
  in it, **ADiff** reads it, ControlNet and DepthDiff see every frame of it, Boil and Source mix
  mean what they always meant. The Input card says so, and the Layers card says *the input*.

  What it replaces: a stack used to be cut in two at the topmost layer that covered the frame. That
  half was flattened to a single **still** and became frame 1; the rest was composited over each
  painting as it was made. Two meanings for one stack, decided by a point of opacity — and a stack
  that moved had its movement thrown away before the render saw it. Two things go with it. A pulse
  in Text → Video no longer beats over the paint as it is laid down; it is in the source now, and
  the paint goes over *it*. And layers in Text → Video are baked when the render starts, so moving a
  layer dial mid-render no longer lands on the frames still to come — in Video mode it still does.

- **Wan 2.2 Creative is back in Enhance, on trial.** It was pulled on 22 November when the
  WanVideoWrapper sampler called an attribute ComfyUI core had dropped — a run queued, waited for
  a GPU, sampled for a minute and died. The pack registers cleanly in the cloud's catalog again,
  but it always did: that failure was at sample time, so the only way to know is to run one. The
  graph is restored and it is in the picker. If it still dies, it comes straight back out.


- **A cloud upscaler says no before it spends anything.** Each one has ends it does not say out
  loud. Topaz is a video model and wants at least five frames: give it one and it takes the upload,
  spends the credits, and comes back `input_frame_count (1) needs to be >= 5`. Magnific is the
  opposite — its node takes exactly one image, so a clip comes back `Exactly one input image is
  required`, having cost just as much to find out. Both ends are declared per upscaler now, the
  panel checks them against the run's length before the button is pressed, and the button is off
  with the reason under the picker.

- **The cloud upscaler cards say nothing at all now.** Magnific's was four paragraphs — what it
  is, what it costs, its megapixel ceiling, why invented detail shimmers across a clip. All of it
  is gone, on every upscaler, and so is the line of advice under Refine's dials. What is left is
  the part that acts: the button goes dead and says **Takes one frame** or **Needs at least 5
  frames**, with the numbers on hover. A control that refuses is better at explaining itself than
  a paragraph above it.

- **Size comes back selected after a refresh.** It was a race with the page's own start-up. The
  Size row is rebuilt whenever the model row is, and the list of checkpoints arrives a moment after
  the page loads and rebuilds it — so the row was built, marked, and then built a second time with
  nothing marked and nobody left to mark it. Your size was never lost, only unlit. Each button is
  built knowing whether it is the one, the way the mode row beside it always was. A saved size the
  current mode doesn't offer now moves to that mode's default on load, as it already did when you
  switch mode by hand.


- **A render stops before it fills the card.** Running a 12 GB card right to the top on Windows
  does not always fail politely — the driver starts spilling across the bus to keep going, and
  the machine can stall hard enough to take the desktop with it. So there is a **VRAM ceiling** in
  Settings now, which starts at a little under whatever card you have. The render is checked before
  the models load and again at every frame (every window in ADiff), and if the card is past the
  line it stops and says so instead of carrying on. Frames already painted stay on disk, so you
  keep the part that rendered.

  One subtlety worth knowing, because it decides whether a limiter like this is useful or just
  annoying: the gauge reads what the driver has handed out, and torch holds on to blocks it has
  finished with so it can reuse them. A long render sits near the top of the gauge as a matter of
  course. So a reading over the line is never enough on its own — the cache is handed back first
  and the card is read again, and only a card still over the line after that has actually run out.

- **A run card says what shape it is.** Under the thumbnail: frames, aspect, size — `56f · 16:9 · 512`
  — which is what you are looking for when you are hunting through two hundred of them. The date
  it was made moved to the tooltip, and stays on the line for older runs that never recorded a size.

- **An upscale shows up in the strip, like a render does.** It works on the run it came from and
  only makes its own at the end, so until now nothing below the stage moved while it ran. The
  source run wears the same badge a render wears, and the progress bar fills with its frames.

- **Refine's dials say what they are.** <b>Hold</b> is called **ControlNet Weight**, because that is
  what it is — the weight of the tile ControlNet — and each of the three sliders now carries one
  line under it, the way the Upscale column's controls already did. Worth knowing, since it is the
  thing most often set wrong: in a detail pass it is ControlNet Weight, not Denoise, that holds the
  picture together. A tile at Denoise 0.9 with the weight at 0 has been replaced, not detailed.

- **The Flux upscaler's card stopped explaining itself.** Three paragraphs about what creative and
  precise do, what it accepts, and what to put in the prompt. The controls say which is which; the
  card says what it costs.

- **Motion (AnimateDiff) is now called ADiff.** Two different things were called Motion: the way
  frames connect, and the paths a motion-control model follows. The one on the Warp / Boil row is
  ADiff; Motion is the paths.


- **The page comes up quickly again.** Two things were making a boot feel slow, and neither of them
  was the picture.

  Every run card's thumbnail URL carried a token minted when the page loaded, so no two loads ever
  asked for the same address twice and the browser threw away every thumbnail it already had. A
  strip of two hundred runs meant two hundred pictures fetched again from nothing, every single
  time, for frames that had not changed in weeks. The URL says which run, which frame, and when
  that frame was written — which is all a cache needs to be told, a reused run id included — and
  the server now says to keep it. Measured on a strip of 245 runs: the last thumbnail landed 8.3 s
  after the page opened, and now lands at 1.3 s with nothing at all fetched over the network.

  And the listing behind the strip re-read every run's `meta.json` and `job.json` and asked the
  disk about all 4,855 frame files, every time it was asked — at boot, and again after every
  render finishes. A run that has finished never changes again, so each row is now kept against the
  times of the four things it is made of, and rebuilt only when one of them moves. 288 ms to 75 ms
  warm, and a great deal more than that on a cold disk at start-up.

## 2026-11-27

- **A pulse layer is generated, not rendered.** It was an mp4: pick Clouds and ffmpeg drew five
  octaves of fractal noise over the whole clip, encoded it, and left a few hundred kilobytes on
  disk — and then did it again for every nudge of Scale. For a layer whose entire content is a
  formula and a beat. It is drawn where it is composited now, the way noise already was: in the
  page for the preview, in numpy as the render paints each frame. **The dials move under your
  hand**, nothing is written to disk, and the final frames are the composite — there is no clip in
  between to be the wrong length or the wrong size.

  What made that possible is that the patterns stopped being a stream. They used to carry state
  forward — where a front had travelled to, which cells were lit, how far the band had fallen — so
  frame 300 could only exist after the 299 before it, which is fine for a file written once and
  useless for a playhead you drag. Every one of those is now replayed from frame 0 instead, and the
  fractal lattice is keyed by its own step rather than handed down, so any frame can be drawn on
  its own. All fourteen patterns, scrubbable.

  The one thing still worth asking the engine is the **beat**: a count could be worked out in the
  page, but then the page and the render would each have their own idea of where the hits are, and
  a hit landing a frame apart from itself is the one disagreement you would actually see. So the
  envelope — one number per frame — is fetched once when the count, the drift or the track
  changes, and every dial that moves the picture stays local. The tile in the panel is the layer
  itself now rather than a recording of it, so it beats at whatever the layer beats at.

  Layers you already have carry on working: the stale mp4 is simply not opened, and the envelope
  is fetched for them when the page loads. One mp4 remains, in one place — Video mode's flatten is
  an ffmpeg filtergraph and there is no filter that draws a ring travelling out of the middle of
  the frame on a beat, so a pulse under a clip is still drawn to a clip there. That happens when
  you render, once, and nothing a dial does goes near it.

- **A solid is a colour.** It was black, white and the greys between — which is what a floor for a
  stack usually wants to be, but not always. **Click its thumbnail** and twenty-four squares open
  under it: neutrals, then warm, cool and the far end of the wheel, each row running dark to light
  so a row is a ramp rather than an assortment. One square for *no colour* (back to a grey) and one
  for *any* colour, which hands off to the system picker and follows the wheel as you move around
  it.

  The Level dial is gone with it. A number between black and white was a smaller way of saying the
  same thing, and a worse one now that the whole wheel is there — the thumbnail is the colour, so
  it is also how you change it. And a solid's thumbnail no longer opens the noise picker: it is
  drawn by that code because the machinery for a layer with no file is that code, but a solid is
  not a kind of noise and there is nothing in that gallery it could become.

  The colour carries through all three compositors, so what the panel shows is what the render
  paints. A solid saved before this keeps the grey it had until you click it.

- **A pulse layer's seed is a number you can read.** It was a die you could press: it rolled another
  take and gave you no way to say which one you were on, or to go back to the one before. It is the
  seed itself now, in the same column and the same width as the die was — drag it for the take next
  door, double-click to roll a fresh one. A new pulse layer arrives on a take of its own rather than
  on the engine's fallback, so two Clouds layers in one stack are two different clouds.

- **A pulse that cannot be drawn says so.** Two requests for the same clip arrive whenever a dial is
  nudged back to where it was a moment ago — and they shared one part file, so two ffmpegs wrote it
  and whichever finished first moved it into place while the other still had it open. On Windows
  that is a PermissionError, which reached the panel as *Internal Server Error* with nothing in it.
  Each draw gets a part file of its own now, and the one that loses the race throws its copy away,
  since the name is the contents. Anything else that goes wrong comes back named, with the
  traceback on the console.

- **In Text → Video, Source is the layer stack — playing.** The input slot is empty there, so the
  Source tab had nothing to be and showed whatever was last on the stage, usually the previous run.
  But there was a source all along: the stack is the only thing the render starts from. It is
  composited in the browser now, the same way a stack over a clip already was, on a track as long as
  the render will be — scrub it, press play, step it with the arrows, save a frame of it. The whole
  stack, not half of it: the part the engine flattens into frame 1 and the part it lays over every
  frame are both what goes in, and a preview of either on its own is a frame that never exists. Move
  a dial and the picture moves under your hand; change the length or the size and the track and the
  canvas follow. Picking a run no longer takes the tab away — Source means the input, whatever is
  on the stage, exactly as it does over a clip.

- **A stack that covers the frame can be guided.** It became the picture the render starts from a
  few days ago, which quietly made Text → Video an img2img job — but the panel still said there was
  nothing to steer and sent the engine an empty ControlNet list. The Guidance card is there now
  whenever the stack covers the frame, with ControlNet, DepthDiff and the live Diff tab over the
  stage, all reading the picture the stack makes. A stack that is only an overlay still has nothing
  under it, so the card steps aside again. **Check the card before your next render:** ControlNet
  comes up at whatever it was last set to for that model, which may not be *off*.

- **Scale and boil, on the pulse patterns made of fractal noise.** Clouds, Smoke, Fall and Veins
  were four fixed fields — the cell count and the rate they churned at were numbers in the
  engine. They are two dials under the beat now: **scale** is how big the masses are, from a fine
  froth to a handful of great billows, and **boil** is how fast the field moves under the hit, from
  held still (the beat alone opens it) to twice what it was. Both sit in the middle, which is
  exactly where the pattern was before it had dials — to the last bit, so every pulse clip
  already drawn is still the right answer and nothing is redrawn until you move something. The
  patterns that are not made of noise have neither dial, and are not asked. Double-clicking Drift
  now redraws the clip as well, which it never did: it put the number back and left the picture
  alone.

- **The Shape presets are recipes now, with a speed and a density of their own.** Every preset in
  the library was drawn once, at numbers written into the code: a spiral had 3.5 turns because that
  is what the line said. Pick one and the card now carries what it was drawn from — **density**,
  which is the pattern's own count (a spiral's turns, a sunburst's spokes, a halftone's dots, a
  disc's size), and for a loop a **speed**. Move either and the mask is drawn again at those
  numbers and kept, so coming back to one you liked costs a stat() rather than a draw. Speed is the
  **length** of the loop and not the rate it is played at, which is the only way it can still meet
  itself at the end: at 2 it is half the frames and comes round twice as often, and it is still
  seamless. A preset at its defaults is the file the gallery is already showing, so the dials cost
  nothing until they are touched — and a mask of your own is a file, with no recipe behind it
  and no dials offered.

- **Three fractal loops in the Shape library: clouds drifting, smoke rising, veins flowing.** The
  same fields the pulse layers are made of, as seamless black-and-white masks. The pulse version
  streams — it holds the two faces of noise it is between and draws a new one as it passes them
  — which is right for something paced by a beat and wrong for a library loop, because a loop
  has to meet itself. These wrap in time instead: each octave is a ring of faces sampled round and
  round, so the last frame leads into the first by construction rather than by being faded into it.
  Smoke climbs by a whole lattice cell over the loop, for the same reason.

- **A Strength slider for embeddings.** Under the embedding picker, 0 to 1.5. There is nothing to
  turn down after an embedding has loaded — it is not a module hanging off the model, it is extra
  rows in CLIP's token table, and once they are in, its name is a word like any other — so the
  slider scales the trained vectors on the way in instead, and changing it reads the file again
  rather than rescaling what is already there. It is **not** a LoRA weight: every real word in the
  model's vocabulary is about the same size, so turning this up makes that one word shout over the
  rest of the prompt rather than adding more of the style. Below **1** it reads honestly as less of
  it, past about **1.3** it starts drowning everything else, so it earns its keep mostly on an
  embedding that is too strong at **1**. (Writing `(name:1.2)` in a prompt still does nothing —
  DWARP has no prompt weighting; this is the knob.)

- **A stack that covers the frame is a picture, not an overlay — so Text → Video paints from it.**
  A layer set to `normal` at `100%` with nothing matting it covers everything beneath it. In Text →
  Video the thing beneath it is *the painting so far*, so such a layer was not sitting on the render,
  it was throwing the render away and putting itself there, every frame — which is why a single
  Frame looked right and a sequence came out as the raw layer. It was never an overlay: it is the
  picture. The stack from the bottom up to and including the **topmost covering layer** is now
  flattened once into frame 1, and the render carries on from it the way Image → Video starts from
  a still. Only what sits above the coverer stays a stack, composited onto every frame — so a pulse
  over an opaque picture still beats on each one instead of being baked into the first. There is no
  switch for this, because it is a tautology: if it covers, there is nothing for it to be over. Take
  a point off its opacity, give it any blend but normal, or matte it, and it is an overlay again.
  The Layers card says which it is.

- **ffmpeg was compositing every `normal` layer backwards, and nobody could see it.** The flatten
  wrote `[under][over]blend=all_mode=normal:all_opacity=X`, which reads as *how much of the layer
  underneath survives*: a `normal` layer at 100% vanished completely and the same layer at 0%
  replaced everything below it. The per-frame numpy compositor was always right, so renders looked
  correct while the plate behind them — the Source tab, the cloud upload, and the picture Image →
  Video starts from — quietly dropped every opaque layer. Measured across all 256×256 pairs of
  values, ffmpeg's `blend` does **not** take its inputs the same way round for every mode: `normal`
  wants the layer first, while `overlay` and `hardlight` want it second and were already correct.
  Only `normal` is swapped now, and `tools/blend_test.py` checks every mode against numpy, with and
  without a matte, so this cannot come back. (Soft light still differs by ~30/255 — ffmpeg's own
  formula, as before.)

- **A solid layer, so a stack can stand on something you made rather than on footage.** **Solid** is
  one flat level over the whole frame — black by default, white at the top of its dial, every grey
  between — and like noise it is never written to a file: the page fills it into a canvas, the local
  render into the numpy stack, and the flatten hands ffmpeg a `color` source, so moving the dial
  costs nothing. It goes on at the *bottom* of the stack rather than the top, because the only
  reason to add one is to give the rest of the stack a floor: noise over black, a pulse over white.
  It is not in the noise picker — a frame of one colour is not an answer to "what kind of grain".

- **Layers can now be added while a render is running, as long as nothing has to be loaded for
  them.** A live edit used to be thrown away whole if it changed how many layers there were, so
  adding noise to a running render looked like noise that did not work. A generated layer — noise,
  a solid — has nothing behind it on disk: it is drawn at the moment it is composited, so one can
  simply begin to exist mid-render, and dropping one puts the picture back exactly. In Text → Video
  the stack can start from nothing at all this way. A layer with a *file* behind it still cannot:
  its frames are pulled at the render's size before the first one is painted, and one that turned
  up since has none — the log now says so instead of going quiet. A matte that arrives live mattes
  the layer under it, because the pairing is read off the stack as it stands rather than as it was.

- **One line for a pulse's beat, and no die where the seed does nothing.** The speed now leads the
  row — bpm, take, swing, drift, four boxes across the four columns the card is already built on —
  instead of the count wrapping onto a line of its own with the metronome beside it. The metronome
  is gone: it clicked out a number you can already hear in the tile. And the die only appears where
  the seed is actually read. Grain and Burst draw their static from it, Grid picks which cells
  light, Slabs where the rectangles fall, and Clouds, Smoke, Fall and Veins their fractal fields —
  but Flash, Bloom, Blocks, Circle, Wipe and Rings are the same picture at every seed, because the
  shape *is* the envelope. Turn **drift** up and the die comes back whatever the pattern, because
  where a loose hit lands is chosen out of that seed too.

## 2026-11-26

- **Layers in Text → Video, so a pulse can beat over a thing that isn't there yet.** The stack
  needed a source to stand on — a clip, or the picture Image → Video starts from — and Text → Video
  has neither, so the whole card was hidden there and **add audio** with it. But Text → Video does
  have something each frame is painted *from*: grey to begin with, then the picture so far, carried
  on by the camera. That is what the stack goes over now. The engine composites it at the moment
  each frame exists rather than flattening anything up front, so a pulse lands on the paint every
  frame instead of being dragged along by the move — and every layer in the stack is an overlay,
  the bottom one included, which means it keeps its blend mode and its matte. Drawn layers are cut
  to the render's own size and length and recut when you change either. There is nothing to show on
  the stage until it renders; the layer's own tile plays the beat.

- **A pulse set to a count stops being redrawn for nothing.** A pattern that repeats exactly is
  drawn one beat long and tiled, but it was being measured against the render's whole length — so
  it counted as stale every time and was redrawn, identically, whenever anything changed around it.
  Fixed, along with a beat that could not be drawn at all: picking flash, bloom, blocks, circle or
  wipe on a count failed with "could not draw that pulse".

## 2026-11-25

- **Sound on a run that is still rendering, and a speaker that covers it.** Playing a live run was
  silent on purpose — the sound would have run on past frames that did not exist. But the frames
  that *do* exist are a stretch of clip like any other, so it plays them with their sound now, and
  the sound stops when it reaches the head rather than looping; from there it goes back to taking
  each new frame as the renderer finishes it. The speaker on the transport also reaches a run's
  soundtrack at last: it is an `Audio()` rather than a `<video>`, so muting the stage silenced the
  clip and the live stack but left a run playing on, out loud.

- **A folder per day, and a delete that doesn't make you wait.** A thousand runs in one flat `renders/`
  folder is not something you can look through, so runs now go in `renders/<YYYYMMDD>/<n>/`, a folder
  per day. A run is still named by its number alone — the day folder is only where it sits — so
  nothing that points at a run has to change, and runs made before this stay put and open exactly as
  they did. `tools/tidy_runs.py` moves the old ones under their day when you want them tidied.
  Deleting is the other half: a run is thousands of PNGs, so **All runs** used to sit there for
  minutes while the disk chewed through a selection. Now the folders are moved aside in one rename
  each — the cards go the instant you confirm — and a background thread empties the bin, picking up
  again at the next start if DWARP was closed half way. **All runs** also opens straight away now,
  with the runs it already knows, instead of showing you nothing until the disk has been read.

- **Noise is generated, not rendered — and it has a size.** A noise layer used to be an mp4 drawn at
  the render's size and length: ffmpeg over the whole clip before any of it could be seen, and a
  frame extraction after it, every time the grain dial moved. For a layer whose entire content is
  `random()`. It has no file under it now. It is generated at the moment it is composited — in the
  canvas for the preview and the tile, in numpy for a local render, as a generated ffmpeg input for
  the flatten — so adding one is instant and the dials move under your hand. Which leaves room for
  the dial that was missing: **Cells**, **Clouds** and **Lines** each take a **size** as well as a
  grain, from a coarse static up to slabs the warp drags about whole, and the size is a share of the
  frame, so what you judge on the preview is what the render draws.

- **A drawn layer can no longer leave a corpse behind.** A pulse, a noise layer and a drawn matte are
  all cached under a name made from their settings, and the check for "is it already drawn?" was
  whether a file of that name existed and was not empty. An mp4 keeps its index at the *end*, so a
  write that was interrupted left a file that passed that check and could never be read — and from
  then on every composite and every Frame was handed the same dead clip, reporting *invalid data* for
  a layer that had worked seconds earlier. They are written to a part file and moved into place now,
  which is atomic: a reader sees either nothing or the whole clip, and an interrupted write leaves
  something no cache will ever accept.

- **A pulse on a count is drawn once, not once per beat.** Flash, Bloom, Blocks, Circle and Wipe do
  the identical thing on every beat, so a 1437-frame clip was 120 copies of the same 12 frames. Only
  one beat is drawn now and the compositors loop it — which they already did for any layer shorter
  than the clip. At 120 that is 12 frames instead of 1437: instant, and kilobytes instead of
  megabytes. It picks the fewest beats that land on a whole frame, so 133 bpm draws six beats rather
  than rounding one into a slightly wrong tempo. Anything that varies still draws in full: a drifted
  count, a beat taken from sound, and the patterns that boil on a clock of their own.

- **Source plays the part you selected.** The transport spanned the whole source file while the trim
  selected a piece of it, so you could scrub into footage that was not in the render — and then
  Frame and Use frame pointed at a frame nothing was going to paint. The in and out points are the
  track now, playback stops at the out point, and pausing lands inside it.

- **Thumb through a render while it runs.** A frame landing used to move the playhead to it, whatever
  you were looking at. Now it only follows if you were already on the newest frame: park on frame 12
  and you stay there while the renderer works ahead. Press **play** on a run still being made and it
  runs up to the newest frame and waits there, taking each new one as it arrives — so play becomes
  watching it being made rather than looping the opening second.

- **A sound switch on the transport**, after the timecode. One switch over everything the stage plays:
  the clip's own audio, a finished run's mp4, and the layer carrying the sound while a stack plays
  live. It applies to whatever is playing at the time, not just the next thing you start.

- **The beat row is one line.** The die leads it and the metronome ends it, instead of the two
  buttons wrapping onto a row of their own: seed, swing, drift, speed, tick.

## 2026-11-24

- **Drift: a count that is not a metronome.** A hit used to land on exactly the beat, forever, which
  is why even a pattern boiling on its own clock pulsed like a machine. Turned up, each hit wanders
  off the line by up to half a beat, lands with a different weight, and now and then does not land
  at all. The count is still the count — it has stopped being quantised. It is a count's dial and
  shows only there, since a sound has no grid to come off.

  Beside it, **a die**: a seed for the layer. It decides which take of a drifted beat you get, and
  it also reaches the patterns that were always random but never repeatable — which cells Grid
  lights, where Slabs fall, how the noise fields boil. The same seed draws the same clip, so one you
  like comes back.

- **Wipe, Fall, and Smoke redrawn.** **Wipe** is a band of light falling down the frame, linear and
  untextured: every row is one value, so what travels is where the white is. **Fall** is the same
  travel with a noise field inside it, drifting downward with the front rather than against it.
  **Smoke** is no longer thick at the floor and thin at the ceiling — it billows out of nothing on
  every hit until it has taken the whole frame, then draws back. Its masses are stretched taller
  than they are wide now, because an even field reads as foam however it is cut.

- **Circle closes instead of vanishing.** It filled the frame, held white, and then cut to black in
  a single frame — a pop you feel more than see. It opens over nine frames, holds whole for one and
  shuts in three. The hold had to go entirely: at 120 the opening plus the old hold came to exactly
  one beat, so the next hit restarted it before the close could ever run.

- **A pulse used as a matte keeps its beat.** Turning one into a matte took its speed, swing and
  count away and put the matte's levels there instead — so the thing driving the shape you were
  cutting with became unreachable, and the only way back was to turn the matte off. The layer gets
  both rows now: what it makes, and what is done with it. Noise keeps its grain the same way.

- **add pulse is now add audio.** The button named one of the things the layer can be. It is a layer
  drawn to sound, and a pulse is one of the ways it can answer.

- **The playhead stays where it is when you change tabs.** Source and Diff scrub the clip; Output and
  Split scrub the run. Those are different timelines — a run is a trimmed, every-nth window on the
  clip — and each tab kept its own index, so switching dropped you wherever the other one happened
  to be pointing. The moment under the playhead is carried across now instead of the number. Going
  back to a run it finds the rendered frame nearest that moment, because on twos and fives most clip
  frames have no frame of their own.

- **A layer's thumbnail shows what its dials are doing.** Blur and opacity are applied to the tile
  as you drag them, so softening a hard-edged pulse is something you watch rather than guess at and
  check on the stage. It is the compositor's own curve, measured against the tile instead of the
  frame, so the number means the same softening on a 128px thumbnail as it does on a 1280px render.
  Blend mode is left off on purpose: a tile has nothing underneath it, so every mode would draw the
  same picture.

- **Two hard-edged pulses, and one of them is the beat itself.** **Blocks** was a stack of squares
  travelling outward and dimming as they went; it is now a single white square whose *size* is the
  envelope — nothing from nothing on the hit, out to the whole frame, and closed again, once a beat
  for as long as the clip runs. **Circle** is new beside it: a disc opening out of the middle until
  it has filled every corner, holding the frame completely white for a few frames, then gone until
  the next hit. Neither dims as it moves. Fading a shape that is already changing size says the same
  thing twice and leaves the moment it covers the frame a grey field, which is the one thing these
  two are not for — what you get is white, black, and the line between them, which is what makes
  them hold up as a matte where Bloom's falloff does not.

  **Prism** is gone. Twelve patterns now.

- **A redrawn pulse is no longer invisible.** The picker's previews are cached for an hour and their
  addresses said nothing about which draw they were, so a pattern that had changed kept showing the
  old loop — through a reload, through a restart, with nothing to suggest why. The draw version
  travels with the catalogue now and rides on every preview URL, so changing a pattern changes its
  address and the browser fetches it. The hour still stands for everything that has not changed.

- **Picking a pulse pattern lands on Pulse.** Choosing a new pattern for a layer that was paced by an
  imported track used to keep the track, leaving the Import tab naming a file you had chosen for the
  pattern you just replaced. A pattern now comes with its own count, and the track is let go.

## 2026-11-22

- **The row under the stage reads as a row of actions.** Every label is sentence case now, and
  **Enhance run** leads it — it is the one that makes something new, the rest copy or download. The
  arrow came off *Use frame*, which was the only label wearing one. While the Enhance panel is open
  its button stays lit in a brighter grey, so you can see which panel you are in without hunting for
  it; the button watches the panel rather than being told, which matters because a dozen things close
  that panel.

- **Wan 2.2 Creative is gone from Enhance.** It was the one upscaler that loaded a real model on a
  Comfy Cloud GPU instead of calling a partner API, and it broke at their end: the WanVideoWrapper
  sampler calls `comfy.model_management.is_directml_enabled`, which ComfyUI core no longer has, so a
  run queued, waited for a GPU, sampled for a minute and then died. Nothing here could pin around it
  — the versions in a graph's `_meta` are editor notes, and `/api/prompt` runs whichever build the
  cloud has installed. **FlashVSR**, **Topaz Astra**, **Flux BFL** and **Magnific** are untouched,
  and a saved choice that no longer exists falls back to the first in the list on its own. The graph
  is kept in git, so it can come back if the pack is repaired.

## 2026-11-17

- **The tour walks the panel as it is now.** It dims one area at a time and says what it is for — but
  the panel has been reorganised under it, and a stop whose card is hidden is dropped without a word.
  On Comfy that left six stops of twelve, and the two that mattered most were among the missing: the
  prompt (its boxes move into the **Workflow** card there, so the stop was pointing at an empty one)
  and **Layers**, which never had a stop in any mode. Both are in now, and the stops that stayed no
  longer describe things that aren't on screen — no Stable Diffusion families on a cloud workflow, no
  *Frame* and *Preview* where only **Render** exists, no "drag the strip's ends" on a still. **copy
  prompt** joined the list of what a run offers, and **Frame Lock** is described as holding each frame
  to the one before, which is what it does with nothing loaded as much as in a warp.

## 2026-11-16

- **Magnific · creative**, a fifth cloud upscaler under Enhance. It is a *picture* upscaler, so the
  graph pulls the run apart into frames, sends each one, and puts the clip back together with its
  sound: 2x to 16x with the detail invented, steered by a prompt, plus Creativity, Resemblance, HDR
  and Fractality on their −10..+10 dials, a subject hint and Magnific's own engines. Auto-downscale
  is pinned on, so a scale that would pass the 25.3 megapixel ceiling comes back smaller instead of
  failing the run. It bills **per image**, and a clip is images — which is why its cost line says so
  and why a single Frame is where it fits best.

  Its nine subject presets are the first cloud control too long to be a row of buttons, so a choice
  with more than four options is drawn as a dropdown now, and a control may carry `labels` beside its
  `options` — the option stays the word the API wants, the label becomes the words you read
  (`science_fiction_n_horror` → *Sci-fi & horror*). Nothing is ever chosen by label: the clamp that
  guards the graph only knows the options.

- **The orange fill on the transport means this track, or it is not drawn.** The playhead has always
  stopped at the last frame that exists — but a **refine** renders a *different* run, of a different
  length, and its progress was being painted on the track of whatever was on the stage. So the fill
  stopped early, the playhead carried on past it, and the bar looked broken when it was only
  describing something else. The fill and the stop come from one place now: it fills when the run on
  the stage is the one being rendered, or when the clip view has a live edge to hold the playhead at,
  and otherwise a refine reports itself in the status chip alone. It is also re-read when the stage
  changes view, not only when a frame lands.

- **copy prompt**, beside *copy settings* under a run. *copy settings* brings a run's whole panel
  back — model, sliders, seed, clip, stack — which is more than you want when the only thing you
  liked about an old run is what it was asked to paint. This takes the words and nothing else: the
  prompt, the keyframes and the negative. Keyframes come because a keyframe *is* a prompt, and
  leaving them would quietly drop most of what a travelling run was made from.

- **Dropping a render on the Input slot shows it there.** With nothing loaded the panel is in its
  text-to-video state, and that state has an Input card of its own: the empty one. Loading a clip
  drew the card before it cleared the flag, so the drop landed, the clip became the source and the
  stack showed it as SOURCE — while the card at the top still read *nothing yet · the prompt paints
  it* and offered to import media. The flag falls first now, so the card you get is the clip's.

## 2026-11-15

- **Frame on a picture renders the frame you are on.** It always rendered frame 1 instead. A
  picture is a single frame as far as ffprobe is concerned, so the frame range was pinned to 0 to
  keep ffmpeg from being asked for a frame the file does not have — but once there is a stack over
  that picture the plate is a proper clip: the picture holds still while the layers over it move,
  and a pulse at frame 30 is a different plate from the one at frame 1. The number is now read as
  where the overlays start rather than as a trim into the picture, which has nothing to trim, and
  the engine leaves a picture base untrimmed so the render cannot fail on it. Without a stack
  nothing changes — every frame of a picture is the same picture.
  This also explains the playhead jumping back to frame 1 after a Frame on a still: it was not the
  playhead moving, it was the run honestly reporting that frame 1 is what it had rendered. The run
  now records the frame it came from, so the playhead stays where you left it and **use frame →**
  and the clip-time readout line up with it.
- **Blur at 100 is three times the blur it was.** The dial was linear and topped out at a sigma of
  4% of the short side — 31px on a 768 render, which softens an edge but leaves a square a square.
  The bottom of the dial is unchanged, because that is where a matte's feather lives and it wants
  the fine travel it has always had; a cubic term now rides on top of it and only really arrives
  near the end, so 100 is about an eighth of the short side (92px at 768) and a pulse turns into
  light rather than a soft-edged shape. Anything already set below half moves by a pixel or two;
  above that it gets noticeably softer. The page's canvas, PIL and ffmpeg all take a standard
  deviation and all three read the same curve, so the preview still predicts the render — and
  ffmpeg's gblur gets three passes above a sigma of 20, where its one-pass approximation starts to
  show seams.
- **The mode is called Warp on a picture too.** The Warp | Boil switch renamed itself to
  *Camera* whenever the source was a still, which put a second Camera on the page right under the
  Camera card and made the mode look like a different one. It is the same mode: carry the paint
  forward. All that changes on a still is what does the carrying — the camera move rather than the
  footage's own motion — and the button's tooltip says so, along with the part that matters, which
  is that **Source mix** is what lets the layer stack land on each frame rather than only on frame 1.
- **Colour: a picture to hold the render's colour to.** Every render has always pulled each painted
  frame's colour back toward the render's own first frame, at a strength of 0.5 that nothing in the
  panel could reach. Two things change. The strength is a dial now, under Style ref. And the
  reference can be a picture you give it, instead of frame 1 — drop one on the slot, or drag a frame
  off the stage that looks the way you want the whole render to look. A picture is a target that
  cannot itself drift, where frame 1 is only ever whatever the model happened to make that time;
  with one set, every frame is matched to it, the first one included. It moves colour and nothing
  else — per-channel mean and spread — so unlike **Source mix** it puts nothing spatial back into
  the frame, which is why it costs nothing while the camera is moving: Source mix at a camera move
  is the stationary plate being laid back over paint that has just travelled. Motion renders take
  the same reference.
- **The runs strip keeps its place.** Removing a run you had scrolled a long way back to find put
  you at the beginning of the list again, and so did every render finishing while you were reading
  the far end of it: the strip is rewritten from nothing on each refresh, and a rewritten element
  is scrolled back to its start. It remembers where it was now and goes back there — and because
  the first paint is only twelve cards wide, a place further right than that is reached again as
  the background fill appends the chunk it was in. Touching the strip yourself calls the restore
  off, since a strip scrolling itself under your hand is worse than one that lost where it was.
- **The mattes are transitions now, and there are nine of them.** A matte that ends where it
  started says nothing — it is a loop, and a matte that loops is a flicker. Every pattern now runs
  from one end to the other across the clip: as a matte that is white to black, the layer there and
  then gone, with **invert** on the card to turn it round. **Circle** opens until it has swallowed
  the corners rather than stopping at the short side. **Split** closes in from both edges instead of
  drifting either side of the middle. **Orbit** still goes round, but swells as it goes and comes
  home having taken the whole frame. **Blobs** is discs arriving one after another and running
  together, every other one mid grey, rather than two discs circling forever. **Thirds** is three
  steps in time — white, then mid grey, then black — so the levels can single out any one of them.
  Three are new: **Polygon**, a six-sided shape opening out of the middle and turning as it grows;
  **Clouds**, fractal noise eating the frame away; and **Ink**, a blot spreading out of the middle
  with its edge broken up by that same noise. The two noise ones are brought up to size smoothly
  rather than with nearest-neighbour, which the flat-colour ones still need.
- **A gallery for noise, and a grain dial.** *add noise* made one kind of static and dropped it on
  the stack. It opens a picker now, the same one the mattes and pulses use, with four kinds that
  are genuinely different instructions rather than one blurred six ways: **Static** (per-pixel,
  redrawn every frame), **Cells** (the same thing with a far bigger brush, hard-edged blocks),
  **Clouds** (fractal noise boiling slowly) and **Lines** (whole rows at a time, the way a tape
  drops out). Each sits on its card as a moving loop, because four grey rectangles all look alike
  until they move. The layer itself gets a **grain** dial: every kind rests at mid grey, so at 0 the
  layer is not there under overlay or soft light and at 100 it is black-to-white. Dragging it
  redraws the clip underneath without rebuilding the row, the way a pulse's swing does.
  Double-clicking a drawn layer's thumbnail — noise, pulse or matte — now opens the gallery it came
  out of rather than a file picker. There is no mp4 you could load into a noise layer that would
  still be noise.
- **A matte can be put on the source itself.** The bottom of the stack could not be matted: a
  matte there was quietly thrown away, on the grounds that there is nothing under the base to
  reveal. There is — black. It is the same black the base's own opacity has always faded into, and
  every compositor fills with it before the source goes down, so there was a floor there all along
  and only the matte was being denied it. A matte directly above the source card now punches the
  source out against that black: a drawn shape, a pulse, a luma pulled off another clip, anything
  that makes a matte for a layer now makes one for the source. Nothing new appears in the panel —
  a black layer you would have to see and manage is not the point, the floor is.
  All three compositors do it: the per-frame one for local renders, the ffmpeg flatten for the
  cloud (where the dropped matte used to leave an unconsumed filter output and take the render down
  with it), and the browser's canvas, so the preview still predicts the render.
- **The noise patterns are not soft any more.** Clouds, Smoke and Veins came out looking blurred
  with the blur dial at 0, which is the layer panel telling you something untrue about its own
  control. It was not blur: three octaves off a three-cell lattice stop at twelve cells across the
  frame, so the smallest thing in the picture was a twelfth of it. Five octaves (four for the
  ridged one) reach forty-eight — the masses are the same size and the same shape, and now they
  have grain on their edges. The cut is tighter to match, since the field's own detail makes the
  edge rather than a gradient across it. About 50 ms a frame at 768, up from 40.
- **Import asks for the track.** Choosing Import with nothing loaded opened a row that said "no
  sound yet" next to a load button — a tab whose job is to take a file, asking you to press
  something else to give it one. It opens the picker itself now. The chip stays for swapping the
  track afterwards, and for the case where you close the picker without choosing, so the row is
  never a dead end.
- **An inverted matte's tile is inverted.** The *invert* button sits right beside the tile and
  changed nothing you could see there, so the card and the stage disagreed about what the matte was
  doing — the stage has always drawn it inverted. The caption over it stays the right way up.
- **A video handed to a pulse that has no soundtrack says so.** An mp4 is a perfectly good thing to
  drive a beat with: its audio is what gets read. A video with no audio in it is the usual way to
  get this wrong, and ffmpeg's own words for it were "Stream map '0:a:0' matches no streams", which
  tells you nothing about what to do next. It now names the file and says a beat needs a track with
  sound in it.
- **The layers card says add media, because that is what it took all along.** The button said
  *add video*, and the picker, the drop handler and the layer card had all accepted a picture since
  the day they were written — the label was the only thing claiming otherwise, so a picture on the
  stack was a feature you had to find by ignoring the button. A picture layer holds still under
  everything moving over it, which is what you want from a texture, a logo or a plate.
- **Seven more pulse patterns: five kinds became twelve.** The five that were there were round and
  soft — a ring, a disc, static — and nothing in the list made a shape you could point at.
  Four hard ones: **Blocks**, a square launched at nothing on every hit and expanding until it is
  off the frame on all four sides, fading as it spreads, so a square inside a square is the one that
  just landed; **Grid**, the frame cut into big squares with half of them lit at random on each hit,
  each fading on its own clock; **Prism**, Rings with corners — a wide hexagon opening out of the
  middle, turned differently every time; and **Slabs**, big flat rectangles thrown across the frame
  and held a moment, never twice in the same place. Three are fractal noise, written here rather
  than pulled in: a coarse lattice per octave, smoothed on the way up to the frame and crossfaded
  between two draws of itself, so the field boils instead of flickering. **Clouds** opens whole
  billows out of nothing on the hit, **Smoke** drifts the same field upward with every layer at its
  own speed, and **Veins** ridges it into thick marbled filaments. The beat moves a threshold set
  from the field's measured range, which is what keeps them properly black at rest. About 40 ms a
  frame at 768. The picker's cards are bigger too — a pattern is easier to recognise than to read
  about.
- **The Pulse and Mattes panels say what they are properly.** The line of text under the title was
  laid out as a row of controls, which is what a header usually holds, so every bold word in the
  sentence was pushed into a column of its own and the sentence read in pieces across the page. The
  title sits on its own line now with the text under it, at a width you can read across, and the
  sentence about blend modes is gone: the stack itself says that.
- **The strip draws what you can see, then the rest.** Every run on disk became a card in one go,
  each with a thumbnail to fetch — on a folder with a few hundred runs that is a few hundred
  requests for pictures sitting off the right-hand edge where nobody is looking. Twelve cards are
  drawn now, which is about a screen of them, and the others are fed in a chunk at a time while the
  page is idle. Their thumbnails still wait until you scroll to them. Nothing is hidden: the whole
  strip is there a moment later, and it arrives without the page stopping to build it.
- **The loading shimmer sweeps the whole cell.** It was a wide gradient slid behind the cell, which
  meant the light started and finished inside it and every loop snapped back across — the jolt you
  could see while the runs arrived. The sheen is its own layer now, entering off one edge and
  leaving by the other, so at both ends of the cycle the cell is simply flat and there is nothing to
  snap. Each cell starts a little after the one to its left, so the light crosses the strip rather
  than every cell flashing at once.
- **download gif, next to download mp4.** A Preview is five frames meant to be looked at and shown to
  someone, and an mp4 of it is an awkward thing to paste into a message — so any run of more than one
  frame now also saves as a looping gif. It is made from the run's own mp4 rather than from the
  frames, so every timing decision the assembler already made is baked into it: the clip's rate, a
  run held on twos or threes, where the trim started, a render you stopped half way. The long side
  is fitted to 640 and a smaller run is left at its own size, the palette is chosen from the whole
  clip rather than frame by frame, and the dither is ordered — error diffusion re-rolls its noise
  every frame, which crawls on screen and roughly doubles the file. The gif is kept beside the mp4,
  so asking twice is a file read, and it is made again if the mp4 changes underneath it. A gif
  carries no sound, and the size is reported when it lands rather than being a surprise. A one-frame
  Frame still offers download image, which is what it is.

## 2026-11-14

- **The stack plays live, so the dials stay live while it does.** Playing Source with layers on used
  to show the flattened file, which has every opacity, blend and blur baked into it — move a pulse's
  opacity while it played and nothing happened until ffmpeg had been round the whole clip again, and
  the repaint when it landed stopped the playback. Now each layer plays in the browser on a shared
  clock and the stack is composited every frame, by the same code that draws the still. Drag an
  opacity, a blur, a blend mode or a matte's levels and the picture changes under your hand, while it
  runs. The clip underneath is heard as it plays, a layer redrawn mid-play joins in on the next
  frame, and pausing hands back to the exact frame it stopped on.
- **The frames play with the clip's sound under them.** The stage shows PNGs, not the mp4 — while a
  render is still going there is no mp4 yet, and the Depth, Edge, Diff and Split views are frames
  whatever happens — so pressing play gave you a silent sequence. It now plays the clip the run was
  made from underneath, at the right place in it: the run knows which source frame each of its
  frames came from, trim and twos included. The sound is the clock and the picture follows it, so
  they cannot drift apart, and the loop takes the sound round with it. It plays while the render is
  running, which is most of the point of it — and where a run was made from a flattened plate, as a
  cloud render is, the plate is pictures only, so the sound comes from the clip that was flattened
  instead; the run wrote down which one that was. A clip with no soundtrack
  steps the frames as before, and so does a Preview, whose frames are not a continuous stretch of
  anything. Playing the Source tab is no longer muted either.
- **"copy settings" on an upscale opens the Enhance panel.** An upscale, a smooth and a refine are
  not made by the left panel, so copying their settings into it only ever got you back to the run
  underneath. Those runs now keep the Enhance settings they were made with — upscaler and scale,
  smoothing and its timing, or the cloud upscaler and all its controls, or Refine's whole card with
  the prompt you typed — and "copy settings" puts them back, pointing the panel at the run they
  were run on rather than at the upscale itself. The left panel still gets the render settings that
  made the picture underneath. Runs made before this say so instead of pretending.
- **The playhead stops where the render has got to.** It already did in the run's own view; the
  Source and Diff views scrub the clip itself, so they let you drag off into frames that do not
  exist yet and sit there looking at black. They stop at the frame being generated now — wherever
  that frame sits in the clip, trim and twos included — and move on as it does. Playing the source
  stops there too instead of running on ahead. When the render ends the clip scrubs end to end again.
- **Refine is its own pass now.** It had been borrowing steps, CFG, sampler, schedule and the LoRA
  from the render panel, which is how a ⚡ pick quietly drove a detail pass at 8 steps and CFG 3 —
  and the panel might be on H3 or SD 1.5, where none of those numbers mean anything to an SDXL pass.
  It carries its own, following the model you give it the way the panel's do, and its own LoRA
  picker for a detail or realism LoRA that has nothing to do with what the render is using.
- **Carry.** How much of the last refined frame, warped into this one, the next frame starts from.
  It was fixed at 0.85, inherited from a render, where carrying the painted frame forward is the
  whole point of the warp. In a detail pass it is why a long clip goes soft: every frame is
  resampled once more than the one before it, a hundred frames deep. It starts at **0** now — each
  frame detailed from the run's own frame, nothing accumulating — and goes up if a clip needs
  steadying more than it needs edges.
- **Refine repaints a tile at a time.** A new **Detail** row — off, 512, 768, 1024 — says how big a
  bite the second pass takes. Off is one pass over the whole frame, as before. A tile smaller than
  the frame means the model paints at the size it paints best at, inventing texture rather than
  enlarging what is there, and it does that at 1×: this is about detail, not size. What holds the
  picture together across a hard repaint is **Hold**, the tile ControlNet — so Denoise goes up to 1
  now, and the panel says plainly when Hold is at 0 (each tile is replaced, not detailed) and when a
  high Denoise will make a clip boil because every frame is painted from noise.
- **A drawn layer follows the length it is drawn for.** A pulse, a drawn matte and static are all
  made here at the frame's size and length, so changing a still's length left them at the old one
  and the flatten looped or cut them — a pulse keeping time against nothing. They are redrawn now
  whenever the frame moves under them: a new length, or another clip loaded. A layer you loaded off
  disk is yours as it is and is never touched.
- **Black is black again.** A pulse lays down what it draws, like every other layer, and the blend
  mode decides how that reads. Driving a pulse's alpha from its own brightness was tried and taken
  out: it made a pattern safe in every mode at the cost of half of them doing nothing at all. The
  rule to keep instead is that a pattern made of light wants a mode that adds light — and the ◐ in
  a pulse layer's header draws it the other way up, white at rest, which wants multiply.
- **A blurred layer reaches the edge of the frame.** The preview's blur now carries the edge pixel
  outward the way PIL and ffmpeg do, so a dark layer on multiply no longer leaves a bright rim all
  the way round. The render was always right; it was the preview that lied.
- **A still's FPS row says what it will draw.** On ones, twos or threes, with the drawing count for
  the length you gave it — the clip card always filled those in, a picture never did.
- **A picture arrives with a length.** Eight seconds, so an imported picture is a source you can
  stack over, pulse on and run a camera across from the moment it lands. Clear the length and it is
  frame 1 of something the camera carries on, as before — that is now something you ask for rather
  than what you get by accident. It was the quiet mode: the stack is flattened into that one frame
  and never again, Source mix does nothing, and a pulse layer sits there keeping a beat that cannot
  happen. So a beat on a picture with no length now says **"no length — flattened into frame 1"**
  instead of offering a speed, a swing and a metronome for something that will not move.
- **A picture with a length can have a camera on it.** A still renders as an image sequence like any
  clip — the stack re-composited over every frame, the transport, the mp4 — but it has no motion in it
  to carry the paint along, which is what Warp means. So on a still the first choice is **Camera**: the
  previous painted frame moved through space (2D, or 3D where the frame's own depth lifts it and near
  things slide faster), with this frame's plate mixed back in at Source mix. Overlays land on every
  frame while it generates rather than being dragged along by the move, and the camera can be steered
  live mid-render. The Camera card sits under Sampler now, where the rest of how a frame is made lives.
- **A beat is an opacity, and at rest it is nothing.** A pulsing layer rests at 0% and rises on the hit,
  so no blend mode can touch the picture between hits — a bloom on overlay used to darken every frame
  and crush the render. Patterns drawn on black matte themselves, keeping all their motion; grain and
  anything else get the beat drawn as a flat clip. **Any layer can take a beat** now (the metronome in
  its header), so a video or a picture can arrive on the music, and **invert** turns it over: full at
  rest, punched out on the hit — multiply's neutral where the light one is screen's.
- **A ramp says which end it is.** The sliders read **Denoise start** and **Denoise end** when a ramp is
  on. The note under them went stale in Video mode whenever anything but its own slider moved Denoise,
  and stayed on screen in Motion where there is no ramp; it repaints with everything else now. Frame
  Lock is sent as the share it is on the slider, so a ramp that starts at 0 keeps the lock you set
  instead of silently falling back. A first frame asked for less than one step is left exactly as it
  arrived — the picture you loaded, so a transition opens on it.
- **copy settings brings a run back whole.** The ramp was the one setting that survived every copy, so
  nothing you loaded looked like what you loaded; a run that held Denoise still now turns yours off.
  The **stack** comes back with it (each layer's file checked, a dead one dropped), and a picture-with-a-
  length comes back as that rather than being pushed through the video prober.
- **use frame keeps the mode you are in.** It used to switch you to Motion — right when it was the only
  way to make a still move, wrong now that a source can be painted frame by frame with a camera on it.
  A picture with no length still turns Motion on.
- **A pulse tile beats at its own speed.** The thumbnail is a loop drawn at a steady 120, so it
  now plays at bpm/120 — the number has a picture of itself beside it, and it keeps up while you
  drag. Nothing is redrawn for it: the same loop, faster.
- **Play no longer sticks on a one-frame run.** It was starting a loop over a single frame: the
  button flipped to pause and nothing could move. Pressing play there now drops back to Source
  and plays what actually moves — the still with the stack over it — which is where scrubbing
  already took you.
- **A picture's length is whole seconds.** Tenths were a precision nobody was using; the floor is
  a second, and below the dash the picture is animated as before.
- **The bar under the stage reads copy settings · use frame → · enhance.** "use settings" is
  **copy settings** again, and the two that take something out of a run and put it back in the panel
  now sit together; enhance follows, since it is the one that leaves the run as it is.
- **A layer is a card.** It has a header — the name, and the marks for matte, hide and remove —
  a shade brighter than the card, running corner to corner, with an outline round the whole thing
  and twice as much air between one card and the next. You drag a layer by that header now, not by
  its picture: a card is picked up by its lid, and the thumbnail is the thing you most want to
  double-click. Pressing hide or remove no longer picks the card up by accident.
- **The thumbnail is 16:9**, across the left half of the card — the shape of the thing being
  rendered, rather than a square crop of it.
- **The card is halved, and each half halved again.** Four columns, one 6px gap between everything,
  so the picture's edges and every control in the card land on the same five lines. The right half
  stretches to the picture's height and splits into rows of equal height. A value box carries its
  name above the number instead of beside it, because at a quarter of the card a label and a number
  on one line cut each other in half.
- **One corner radius, everywhere.** Cards, value boxes, selects, chips and thumbnails all round by
  the same very small amount, so a control sits inside a card instead of arguing with it.
- **A pulse is paced by the clip by default.** The tabs are **Clip · Pulse · Import** — what sets
  the speed of the layer, not where a sound comes from. The clip leads, because pacing the layer to
  what it is going over is what you get without choosing anything; Pulse is a speed you set and
  Import is a track you bring. "BPM" is no longer a tab, since that is the name of the box
  underneath it, and the hits-per-beat dropdown is gone — a pulse is a pulse, and types of pulse
  can come back as types.
- **The pulse ticks out loud.** A metronome beside the bpm box clicks at the speed you have set, so
  you can judge the cue without rendering anything — and it reads the number as you drag it, so the
  clicking speeds up under your hand. Scheduled on the audio clock, so it does not drift while the
  page is busy drawing.
- **"animate →" is "use frame →", and it works on any run.** It used to appear only on a one-frame
  Frame. Scrub a render to the frame you want — while it plays, if you like — and that frame
  becomes Image mode's picture with Motion on.

- **A layer row has a bottom row.** The beat and the length were squeezed into the right-hand
  column under the dials, lining up with nothing. The row is a grid now — picture, properties, and
  a row across both of them, ruled off with a hairline — which is where anything belonging to the
  whole layer goes. Beats per minute and a still's length are value boxes like opacity and blur:
  drag them, double-click to reset. The length box has a floor, and at nothing it reads as a dash,
  which is the picture being animated rather than painted — so one box says both things, and it is
  all that is left of the mode switch.
- **The source is a card now: Input.** With the tabs gone it was the one thing in the panel with no
  header, floating above the prompt — it folds, carries a line saying what is loaded (62 frames,
  a still and its length, animated, or nothing yet) and reads like everything else. The import slot
  is in it even when nothing is loaded, which it never used to be: that was a tab you picked on
  purpose, and now it is simply where you start.
- **No more Video / Image / Text tabs — what you load is the mode.** Three buttons were asking a
  question the panel could already answer. Import media and it renders from it; import nothing and
  the prompt paints it alone (Frame gives you one picture, Render a video). A picture is the only
  genuinely ambiguous source, since it can be frame 1 of something the camera moves through or the
  source itself — so that is the one question left, and it is not a mode either: it is the length a
  picture hasn't got. Leave it empty and the picture is animated; type seconds into it and the
  picture becomes the source, repainted every frame with the stack over it. The source slot says
  **Import media**, and it takes either.
- **A still can be the source, with a length you give it.** A picture has everything a clip has
  except a length, so that is the only thing it asks for. The seconds box sits in the Layers panel on the
  picture's own row, and everything follows from it — the stack is cut to that length, a pulse
  layer has frames to move over, the transport scrubs it, and the mp4 comes out that long. Boil
  repaints the same picture fresh every frame; Warp has no motion to follow, so the paint builds on
  itself. (The Image tab still does what it did: that is where a picture goes to be animated, this
  is where it goes to be painted.)
- **Layers in Image → Video.** The stack was tied to the clip, so loading a picture took the card
  away — but a picture is a source like any other, and putting something over it is the obvious
  thing to want. The bottom of the stack is now whichever source the mode has, and when that is a
  picture the plate is a picture: flattened to the one frame the render starts from, which is what
  the stage, the live Diff and the job all read. A video on the stack contributes its first frame,
  since that is the only frame of it that could have been used. Pulse is not offered there — a beat
  over a single frame is one frame of it.
- **Pulse: a layer that moves on a beat.** Next to add video / matte / noise there is now **add
  pulse** — a layer drawn at the render's size and length whose content follows a beat. Five kinds
  to start: **Burst** (static inside a ring opening out of the middle), **Grain** (static thickening
  on the hit), **Bloom** (a soft disc of light), **Flash** (the flat frame) and **Rings**. The beat
  comes from a BPM you type, from the clip's own soundtrack, or from a track you load — all three
  end up as the same signal, so the patterns cannot tell them apart. After that it is an ordinary
  layer: the blend mode decides how a hit reads (screen to bloom, multiply to stomp), and under Warp
  the paint from one hit is carried into the frames after it. Each kind rests at black or mid grey,
  so a pulse layer between hits costs you nothing.


- **A render keeps the clip's sound.** The frames are PNGs and silent, so an SD render always came
  out mute. Now, once the mp4 is assembled, the clip's own audio goes back on it — the exact span
  the run covers, since frame n is source frame (frame_start + n) × nth, cut to what was actually
  rendered, so a render you stopped half way gets the half you have pictures for. Nothing to take
  (a still, text-to-video, a silent clip) and it stays silent. Playing a run on the stage switches
  to the file when there is sound to hear, and the downloaded mp4 drops into an edit with its audio
  already in place. An upscale or a smooth carries it across too.

## 2026-11-12

- **A still layer no longer fails the render.** Every layer was read over the clip's trimmed range,
  so a picture — which has exactly one frame — had nothing to give when the trim started at frame
  84, and ffmpeg failed the whole job. The trim belongs to the clip: layers over it are read whole
  from their own first frame now and loop by frame number, which is what the preview was already
  showing you.
- **A layer keeps its shape in the live preview.** The flatten always cropped a layer to fill the
  frame; the browser preview stretched it to the frame instead, so a square picture over a wide clip
  looked squashed until the render came back. All three cover now — the flatten, the preview and
  the renderer — filling the frame, keeping the aspect, letting the overflow go off the edges.
- **An enhance no longer draws a false edge on the transport.** The orange fill is the live edge of
  the run you are scrubbing — frames exist to its left, and the playhead stops there. An enhance is
  building a different run with a different frame count (62 in, 123 out), so its progress on that
  track was a line that meant nothing to the frames under it. It reports itself in the status chip,
  which was always the more precise of the two.
- **The Prompt card came back from Comfy.** Switching from a Comfy workflow to SD 1.5 left the
  prompt box, and the card it lives in, still packed away in the Workflow panel: putting the boxes
  back asked for a neighbour that had not been put back yet, so the whole restore gave up halfway.
  They now go home from the bottom up.
- **Render is Sampler.** The card is Denoise, the frame modes and their dials — it has always been
  the sampling half, and the thing called Render is the button.
- **The layers card lost its paragraph.** What it said is in the tooltips and, better, on the Source
  tab, which shows the flattened stack itself.
- **The Denoise ramp turns itself off.** The little "off" link is gone: the end handle now starts
  level with Denoise, which is the flat line, and dragging it away is what makes a ramp. That also
  gives 0 back its real meaning — ramp down to 0 and the paint fades out into the source by the
  last frame, instead of reading as "no ramp".

## 2026-11-10

- **MiniMax H3 is in the workflow list, plain.** The same reference-to-video weights Pika Flex is
  built on, without the Flex adapter: `res_multistep` at 20 steps on the beta schedule instead of
  six distilled ones. It is the control sample — when Flex holds your clip so hard that the prompt
  cannot move it, this says whether that is the adapter or the model. Nine pictures, three videos,
  sound, and a Fast switch that drops to MiniMax's own 4-step turbo LoRA.
- **Context Smasher is parked.** It is out of the workflow picker while the reference behaviour is
  being worked out — still in the manifest, still renderable by id, nothing deleted. One flag back.
- **The colour mask is only offered where it means something.** A mask is an instruction the brief
  has to explain, and that brief belongs to Context Smasher — anywhere else it would go up as a
  video of coloured rectangles. The manifest says which workflow has them now.
- **The H3 brief is a form now, and its wording moved to the server.** H3 reads a sectioned
  document, and inside it the words `fully_preserved`, `attribute_transfer` and `weak_reference`
  are what decide whether the thing you loaded is followed or ignored — and they were sitting in a
  text box looking like prose you had written. That is how a layer stack came back unused: "new
  scene" had quietly written `weak_reference only` over your plate. The Prompt card now asks what
  the shot is, and gives every loaded clip and picture one row saying what it is *for* — keep the
  shot · keep it exactly · loose reference for a clip, the subject · the look · a hint for a
  picture. The document is composed from the answers and shown before you spend anything. A new
  starting point, **follow the plate**, is the one for a layer stack: it tells H3 the clip's
  surfaces are the scene. "Write it myself" hands you the composed text; a brief you had already
  written by hand opens that way and is never composed over.
- **No negative prompt on Comfy Cloud.** None of the cloud graphs has a negative conditioning
  input, so the fold is not offered there — it went nowhere.
- **The Diff tab is gone from Comfy Cloud.** Leaving the guidance tab on DepthDiff and switching to
  a cloud workflow left a Diff tab on the stage for a thing that workflow cannot do.
- **The playhead stops at the frame being rendered.** While a run was being made the track covered
  only the frames that already existed, so it grew under your hand — and the orange fill, which is
  a percentage of the whole job, ran on a different scale from it: the playhead could sit well past
  the orange and look like it had got ahead of the render. The track is now the whole run from the
  first frame, the orange marks how far it has got, and the playhead stops at the last frame that
  exists. This much is made, that much is still coming.
- **H3 First to Last shows both of its slots.** The References row was built for workflows that
  simply number their pictures, so it offered one "add" box at a time — which hid the fact that
  this one has two sockets that mean particular things, and made the closing frame unreachable
  until the opening one was filled. A workflow with named slots now draws every slot, labelled,
  and the one you drop on is the one you fill. Taking a picture out leaves that slot empty instead
  of promoting the next picture into it, which would have turned a closing frame into an opening
  one without saying so. An empty slot is drawn as the card it is about to become — the same
  picture-shaped well, the slot's name on the same band — so the row reads as two image slots,
  one of which happens to be empty.
- **Flattening the layers no longer freezes the whole server.** The plate is ffmpeg over the
  entire clip, and it was running inside the request's own thread — so while it composited, DWARP
  answered nothing else: the frame thumbnails the live preview is built from never arrived (the
  layers simply never appeared over the source), the status sat on "compositing the layers", and
  reloading the page spun. It runs beside the server now instead of in front of it. The same goes
  for the noise clip and the colour masks.
- **The plate waits a moment longer before it rebuilds.** Nudging a dial used to queue a full
  flatten 400 ms later, so a drag could start several of them; it is 900 ms now. The preview in
  the browser is the live one and is unaffected.
- **Dragging a value box keeps up with the pointer.** Every pointer event was compositing the
  stack, running the matte's levels over every pixel in the browser, encoding a frame and handing
  it back to the stage — more work than the screen has frames for, so the picture ran behind your
  hand. A repaint is asked for rather than done (one per frame at most), the same arrangement is
  never drawn twice, and a matte's alpha is kept until something it depends on actually changes.
- **The value boxes are grey, not orange.** The fill is a step up from the track rather than a
  wash of accent colour, and the text sits lighter on it. Orange is for the box you are dragging.
- **Layer rows: a square thumbnail down the left, everything else beside it.** The dropdown and
  both dials now stack to the right of the picture instead of below it, which takes about 25 px off
  every row — a five-layer stack fits on screen without scrolling. The dials keep their shared
  grid, so they still line up down the whole stack.
- **The source on its own is a stack of one.** Fading or blurring the clip with no layers over it
  always rendered, and the stage did catch up once the server had composited a plate — but the
  instant in-browser preview was gated on there being two layers to combine, so dragging the slider
  sat still for the best part of a second before anything moved. It responds as you drag now, the
  same as every other arrangement.
- **A layer row is a picture and three rows.** The name, then how it is laid down, then what it is
  set to — with a 90 px thumbnail as tall as all three. The file name finally has somewhere to
  live: it was only ever a tooltip, which is no help in telling two clips apart at a glance. A matte
  puts LUMA MATTE where the blend mode would be, with invert and rgb beside it, so it is the same
  three rows and the same height as everything else.
- **Opacity and blur are draggable value boxes, side by side.** Drag one sideways to change it the
  way the seed field already works (1 per 2 px, Shift for quarters), double-click for its default.
  The proportion is the fill behind the text, so nothing is lost by not having a track — and two
  of them fit on the row a single slider used to take.
- **Black, mid and white are one levels bar.** Three handles on a single track, painted with the
  curve they make: solid black up to the black point, solid white from the white point, the ramp
  in between. The grey handle is the gamma — it sits where the half-way value lands, which is
  exactly what the engine builds its lut from, so dragging it is dragging the curve. A matte row is
  now feather + levels, the same height as opacity + blur.
- **The eye and the delete stay visible.** They were appearing on hover, which meant a hidden layer
  looked like a dimmed one with no explanation unless you went looking.
- **The thumbnail is the handle.** The drag grip is gone and the picture does its job: drag the
  thumbnail to reorder, double-click it to put a different video or picture in that slot. Swapping
  this way keeps how the layer is being used — blend mode, opacity, blur, matte and its levels —
  and changes only what is in it, which is not the same as deleting the layer and adding another.
  Double-clicking SOURCE loads a different clip.
- **matte is a mark, not a word.** Between it and the grip, the blend dropdown gets about 45 px
  back, which is the difference between reading "difference" and reading "differe…".
- **An eye on every layer.** Next to the remove ✕, and hidden means hidden everywhere: out of the
  live preview, out of the server's plate and out of the render. The layer keeps its place and all
  its settings, the row dims, and the eye stays showing while it is off so something says why the
  picture changed. Hide every layer and the clip renders on its own with no flatten at all.
- **No more window-wide dropzone.** Dropping a video anywhere on the page replaced the source
  clip, and a run dragged off the strip did the same anywhere in the panel. That was fair when the
  source was the only place a video could go — it now competes with references, layers, video
  contexts and Motion, so missing a slot by twenty pixels quietly threw away the clip you had
  loaded. Every drop has to land on the slot it is meant for now, the source among them, and any
  drag — a file off the desktop or a run off the strip — lights up the slots that can take it. A
  drop that lands nowhere says where it could have gone and changes nothing.
- **H3 · First → Last.** A second H3 workflow on Comfy Cloud, built on MiniMax-H3's FL2VA model
  with Pika's matching Flex adapter. Give it two pictures — Reference 1 is the frame the shot opens
  on, Reference 2 the frame it closes on — and the prompt describes the journey between them. Both
  ends are held, so a shot lands exactly where you want it instead of wherever the model drifts to.
  Five to fifteen seconds, with sound, same six steps and native 1344×768 as Pika Flex. It brings
  a brief of its own, **first → last**, which states on the clock where each picture sits and leaves
  you the timed description to fill in. The References card names the two slots FIRST FRAME and LAST
  FRAME rather than numbering them, which a workflow can now ask for in the manifest.
- **A render you stopped part-way is a render.** Cancelling used to skip assembling the mp4, so
  those runs could not be played, downloaded, enhanced or dragged back in as a source — Enhance
  simply said “this run has no mp4 to upscale” and left you with no way to make one. The frames
  cost what they cost, so now they are assembled like any other run's, and the log says it stopped
  early. Enhance also builds the mp4 itself before a cloud upscale, which fixes the runs already
  sitting there without one.
- **A dropped connection no longer throws away a paid cloud job.** Every call to Comfy Cloud is
  now sent again when the failure is the network rather than an answer — a reset connection, a
  timeout, a 502 — with the one exception of `/api/prompt`, because a second of those is a second
  job and a second bill. A 4xx still fails at once, as it should. Uploads and downloads also stop
  sharing the 45-second budget meant for a status poll: a whole clip goes up in one POST and now
  gets fifteen minutes, and the finished file gets the same on the way back. Before this, a single
  blip while polling a running job lost the job — the cloud finished it and billed for it, and
  DWARP had already given up.
- **Flux Video Upscale joins them, with two minds.** Black Forest Labs' super-resolution as a
  fourth cloud upscaler: **creative** restores and invents fine detail, **precise** only
  sharpens what is already there, and a prompt steers what gets invented. Target 1080p, 2K or 4K.
  It takes 1–20 seconds of video and renders at 24 fps whatever went in, so a clip rendered on
  twos or threes comes back retimed — that is in its limits line. Upscale graphs can now declare
  a `seed` the way render graphs do, and it is rolled fresh every run, so asking again is another
  roll rather than the cloud's cache.
- **Topaz Astra 2 replaces Clarity Crystal in the cloud upscalers.** Clarity restored what was
  already there and nothing more, which is the wrong instinct for a render that was painted rather
  than filmed. Astra 2 enlarges to 1080p or 4K and rebuilds as it goes, with a **Creative** slider
  saying how far it may invent, a **Realism** pull (leave it at 0 on a stylised clip) and an
  optional scene **Prompt** — setting the prompt caps the clip at 450 frames. Still a partner API
  node, so it bills per call rather than against GPU time, and it keeps the frame count, the fps
  and the sound. FlashVSR and Wan 2.2 Creative are unchanged.

## 2026-11-09

- **Denoise can climb across the clip.** A **ramp to** slider under Denoise: the model keeps more of
  the source at the start and invents more by the end, so a shot drifts out of itself as it runs
  rather than hallucinating evenly throughout. Frame Lock is a share of Denoise, so it rides the
  same ratio instead of staying pinned to where it was at frame 0 — at 0.40 → 0.85 with lock 0.6,
  the carried-paint strength climbs 0.24 → 0.51 alongside it. Off by default, and `off` puts it back.
- **Denoise, Frame Lock and Source mix are live too.** The loop already read Source mix per frame
  and Denoise for the first one; Frame Lock's derived value is simply re-derived the moment any of
  them moves. So all three ride the same channel as the prompt, the camera and the stack, and land
  on the frames still to come — recorded in `job.json` beside every other live edit.
- **Live layers: move a slider while the render runs and the frames still to come follow.** The
  painting modes no longer flatten the stack up front — every layer is kept as frames and the one
  being painted is composited at the moment it is painted, which costs **11 ms** against roughly two
  seconds of diffusion. So the stack arrives on the same channel Live camera and Live prompt come
  down: drag opacity at frame 40 and frames 41 onward are composited differently, recorded in
  `job.json` as a live edit like any other. A layer cannot be added or removed mid-render, since the
  frames for it were never extracted; the settings are what moves.

  The blend maths is the separable set from the compositing spec, which is what a browser canvas
  computes too — so what the panel previews is what the engine paints. The cloud path still
  pre-flattens, because there the plate is the thing that gets uploaded.
- **The source is a layer too.** It has its own opacity and blur. Nothing sits under it, so turning
  its opacity down cannot reveal anything — it scales the channels instead, which is a fade to
  black, and that is the useful thing about it. The engine does the same with `colorchannelmixer`
  rather than an alpha blend, so the preview and the render agree.
- **One grid down the whole stack.** Every dial sits on the same three columns — name, bar, number —
  so `opacity` and `feather` and `white` cannot push each other's sliders out of line, however long
  the word is. The select, the chips and the delete share one height and one row; the delete stays
  quiet until the row is under the pointer but keeps its place, since a control that appears and
  shoves the rest of the row along is worse than one that is simply quiet.
- **Blur per layer, and the dials moved under the thumbnail.** Opacity and blur get the card's full
  width in their own rows rather than a third of it squeezed beside a picture — a slider you cannot
  aim is worse than one more row. A matte gets **feather** instead, applied after its levels so a
  hard-edged pattern can be softened without the levels clipping the softness straight back off.
  Blur is stored as a share of the frame, not a number of pixels, so what you judge in a 480px
  preview is what the flatten makes at 1440. The base row says **SOURCE** and has dropped its
  caption; a thumbnail at the bottom of a stack does not need telling it is at the bottom.
- **The stack previews live on the stage**, the way DepthDiff's mask does: each layer's frame is
  fetched once and kept, and the composite is rebuilt in the browser on every change — **4–6 ms** to
  redraw, so an opacity slider moves the picture under your hand. Play, and it plays the server's
  plate instead, because twenty-four composites a second is what the flatten is for; pausing and
  scrubbing hand straight back to the local one, which is never a few hundred milliseconds behind
  whatever you last moved.

  The blend modes are now only the eleven a browser canvas and ffmpeg both have and agree on. A mode
  the preview cannot show is a mode that would make the preview lie, so ffmpeg's `vividlight`,
  `pinlight`, `phoenix` and the rest are out and a saved layer wearing one falls back to `normal`.
- **Layers: a stack of sources flattened into one clip before anything is rendered.** Its own card
  below Style, in every mode that paints from a clip. Each layer has a blend mode (ffmpeg's eighteen
  Photoshop modes) and an opacity, and a black and white layer can be set as a **luma matte** for the
  layer below it — it is not drawn itself, its brightness becomes that layer's alpha, and Black / Mid
  / White shape an arbitrary grey clip into a usable matte. The matte sits in the stack where you can
  see it rather than hiding inside a slot, which is the After Effects rule and the right one. Drag to
  reorder; the clip is the base underneath it all.

  In the cloud the stack flattens at the render's size and length and becomes the reference. In the
  painting modes it flattens to the shape of its own base — the clip — and stands in for it, so trim,
  range, fps and every size decision downstream behave exactly as they did and the only difference is
  what the frames have in them.

  This replaces the colour masks, and it replaces them because they were measured and they do not
  work: handing H3 a mask video and explaining the colour code in the brief makes the model **paint
  the mask**. A test render with a brief that said in as many words that the mask's own colours must
  never appear came back 50% pure red and 50% pure green by its middle frame. A mask is a thing to
  composite with, not a thing to describe — so the mask library now draws in black and white, is
  called **Mattes**, and the patterns are cut to the size and length of whatever they are matting.
- **The reference pictures are cards too, the same size as the video contexts.** `<Picture 1>` was
  faint grey type beside a 38px thumbnail, which is not where your eye goes — and that tag is what
  the prompt calls it. Same card, same `PICTURE 1` band across the foot of the picture, same delete
  box, two across. The filename moved to the tooltip, where it is still there when you want it.
- **The log says how much video actually went up.** A video context has no trim of its own, so the
  window it asks for is H3's whole 15 s ceiling — and printing *that* made a 5-second mask look like
  it was being stretched to fifteen next to a 5-second generation. Nothing was: trimming past the end
  of a file just stops at the end. It now probes what came out and prints that.
- **Picking a mask was taking twelve seconds, every single time.** Two reasons, both silly. The file
  was written under a random id, so a pattern you had already chosen was drawn again from nothing on
  every pick — it is named after the request now (pattern, size, length, amount), and asking for the
  same mask twice is a `stat()`. And every frame was painted at the full render size: a megapixel of
  flat colour per frame, 380 MB of raw video pushed through a pipe for one 5-second clip. These are
  flat regions with hard edges, so they are painted at a whole-number fraction of the size and scaled
  back up with nearest-neighbour, which reproduces hard edges exactly — anything smoother would
  invent colours along every edge that are neither red nor green, and the colour *is* the instruction.
  **12.1 s → 0.50 s on a first draw, 1 ms on a repeat.** Needs a restart to take effect.
- **One delete control.** The ✕ on a run card, a library card and a video slot were three
  slightly different black circles at three sizes. They are one subtle rounded box with a small bold
  ✕ now, and the ones that sit on a panel rather than on a picture wear the same glyph without the box.
- **The colour strip under the mask tile is gone**, and its chip says `colour mask` rather than
  `Circle · library`. Every slot wears its colour on its own frame now, so the strip was a second
  reading of the same thing in a place that invited you to read it as part of the pattern.
- **Each slot is framed in its colour, with its tag across the foot of the picture.** `<Video 3>` in
  small green type under a thumbnail is something you have to go and read; a green frame round the
  frame with VIDEO 3 on it is not. The label sits on a dark band in white, not on the colour itself —
  white on `#19d23c` is hard to read, and the mask colours are not up for changing: those pixels are
  the instruction the model reads, and the brief says "green is `<Video 3>`" in words, so the word has
  to match the pixel. The clip card wears one too, which also gave it its meta line back — the tag
  used to wrap `440×768 · 24 fps · 124 frames` onto two rows. The mask's own frame is a bright
  neutral grey: it hands the colours out rather than being one of the things aimed.
- **The colour key follows you down to the prompt box.** Which colour means which video is the whole
  technique, and it was only legible on the cards — which sit above the prompt and scroll away exactly
  when you are writing the line that uses them. The same bands now sit above the box you type in.
  Click one and it drops the tag in at the cursor in its exact form, `<Video 2>` with the brackets,
  because that is the string the model matches on and VIDEO 2 on a band is not it.
- **A workflow with one brief arrives with it chosen.** Picking Context Smasher already writes the
  brief into the box, so "no template" sitting over the top of it was never true — and after a reload
  it said so again, because the pick was read off the dropdown rather than remembered. It is saved
  with everything else now, and an explicit choice (including no template) sticks.
- **Every picture of a mask is 16:9 now.** They used to be drawn in the shape of the render, on the
  grounds that a mask is a map of the frame — but a portrait render turned the library into a row of
  thin strips with no pattern readable in any of them. The mask that actually renders is still drawn
  at the render's own size; this is only the picture of it, and one shape means one cached preview per
  pattern instead of one per render size.
- **In Comfy the prompt sits below Model.** The clip, the reference pictures and the video contexts
  are one argument — the slots are named against the clip and the prompt calls them all by tag — and
  a prompt box between the clip card and those slots meant the source video was off the top of the
  panel while you filled them in. The other modes keep the order they had.
- **Opening the mask library a moment too early no longer tells you to restart the server.** The list
  arrives with the rest of boot; before it lands it is empty, which is not the same thing as a server
  too old to draw them. It says it is looking, and fills in when the list turns up.
- **Context Smash is now Context Smasher**, and its video slots look like what they are. Each one is
  a card with a frame of the video in it — a loaded clip showed a grey film icon before, so the only
  way to know which video was in which slot was to read the filename. The card is outlined in the
  colour the mask sends its way, and so is the clip card, since the clip is `<Video 1>`: one glance
  says red is the clip and green is the other one, instead of a legend to go and find. The empty slot
  wears the colour it is about to take, so you can see where a video will land before you drop it in.
- **The slots sit side by side, and you can drag one past another.** The order they are in is what
  hands the colours out — first colour to the first video that is not the mask — so reordering is how
  you re-aim the mask, and until now the only way to do it was to remove both and add them back the
  other way round. The tags renumber as you drop, and the status line says what the colours mean
  afterwards, because a brief you have already written still names the old numbers.
- **A mask tile that lost its source no longer sits black for ever.** A video element does not retry
  on its own; if the request was dropped while the server was busy the tile stayed empty until the
  page was reloaded, which is the thing these tiles were brought in to fix. It asks once more.
- **The console window says something.** uvicorn's own banner is logged below the level the server
  runs at, so start-up was a black window with a cursor in it — indistinguishable from the hang it
  used to be while torch loaded. It now prints when it starts and prints the address when it is up.
- **Nothing loads a deep-learning framework to read a filename.** Listing your LoRAs meant importing
  `engine/warp.py`, which imports torch — so asking "which LoRAs do I have?" paid for a cold CUDA DLL
  load first: **50 s** on the first call, 533 ms on the second. The scanning helpers moved to a new
  `modelscan.py` that imports nothing heavier than the standard library, and the engine re-exports
  them so the render path is untouched. Embeddings were the stubborn case — a `.pt` file is a pickle,
  and the obvious reader is `torch.load` — so they now go through the same shape-only unpickler that
  already read `.ckpt` files, with every tensor stubbed out and no code from the file run. Checked
  against `torch.load` on all 12 embeddings on disk: same answer every time.
- **A folder is walked once per session**, not once per question, keyed on the folder's own mtime so
  adding a file still shows up. Second call to any of these dropped from seconds to 5–350 ms.
- **The page asks only for what it is about to show.** The model folders are no longer read at
  start-up; each list is fetched by the control that paints it — the Style card asks for LoRAs and
  embeddings, the Model row for checkpoints, Motion for its modules. In Comfy Cloud mode those cards
  are hidden, so none of it is ever read. Start-up also stopped asking the server whether each
  preset's checkpoint exists (seven round-trips feeding a flag nothing read) and stopped making
  `/api/config` walk every checkpoint just to count them — Settings asks for the total when it opens.
- **A cloud workflow stops pretending it has a prompt timeline.** The keyframe lane sat under the
  prompt box in Comfy mode, where there is one prompt and nothing to travel along. The code already
  said so — but the lane had no `hidden` of its own, so it was on screen from the first paint, and
  nothing called `paintKeys` on the way into a cloud workflow. It starts hidden now and is shown by
  the one function that knows whether it applies. H3's brief box also opens shorter: 300px of empty
  monospace pushed everything under it off the panel.
- **The workflow's help is a grey disc at the end of its row**, instead of an orange link wedged in
  among the words.
- **DWARP opens in seconds instead of minutes.** `run.bat` used to sit on a black terminal long
  enough to look broken, and it was: `post.py` imports torch, torch loads its CUDA DLLs, and off a
  cold disk that is minutes — all of it before the port could be bound, so nothing would answer.
  Nothing the page asks for at start-up touches a tensor (which upscalers are on disk, whether
  RIFE's weights are there, what job is running), so torch now waits for the first thing that
  actually needs one, and warms on a background thread meanwhile. **Ready to answer in 26s instead
  of about 222s**, and `/api/post/options` went from 12.7s to nothing.
- **The page stops asking one question at a time.** Seven independent lookups ran in a row while the
  panel sat empty — cold, `/api/loras` and `/api/post/options` alone were 8s and 13s. They go out
  together now and cost the slowest one.
- **A library for the colour masks, so you can see one before you pick it.** The row used to wear two
  colour swatches, which are the *legend* and not the mask — Circle, Wipe, Split and Orbit all drew
  the same two stripes, so the only way to find out what a pattern did was to render with it. The
  pattern chip now opens a grid of every mask actually moving, drawn in the frame shape you are
  rendering, and the slot's own tile loops the mask you chose. The swatches stay behind it, so a mask
  whose file has gone still says which videos it speaks for.
- **Split is half and half, and the blobs stop eating each other.** Split opened near 20/80 and closed
  near 80/20, sweeping straight past the middle, so a frame you asked to halve started lopsided — it
  now holds about a half each way throughout. Blobs sent both discs along one path at different
  speeds, so they met and blue (drawn second) swallowed green: *"<Video 3> only"* for those frames, at
  exactly the moments that read as keyframes. They now ride opposite ends of one ellipse and can
  never touch.
- **H3 · Context Smash, with the mask already in the slot.** H3 reads up to three whole videos as
  context at once and the prompt names them — `<Video 1>`, `<Video 2>`, `<Video 3>` — so three
  unrelated clips come back blended. DWARP wired one of those slots; now a workflow of its own opens
  all three. It is the same graph as Pika Flex asked a different question, and **Pika Flex is exactly
  what it always was**, one clip as `<Video 1>`.
- **DWARP draws the colour masks.** The way you aim a smash is to make one of the videos flat colour:
  red where `<Video 1>` belongs, green for `<Video 2>`. `engine/masks.py` renders them — **Circle**,
  **Wipe**, **Split**, **Orbit** for two videos, **Thirds** and **Blobs** for three — flat, saturated
  and hard-edged on purpose, since a gradient reads as content rather than as an instruction. No GPU,
  a second or two. Picking Context Smash puts one in a slot straight away, and the dropdown on that
  row swaps the pattern. Change Aspect or Length and the mask is redrawn before the render: a map of
  the frame has to be the frame's own shape.
- **The brief writes the plumbing.** The mapping only exists in words — to the model a mask is pixels
  like any other video — so Context Smash fills the `video_contexts:` block in for you, naming every
  slot and spelling out which colour means which. It works the mapping out from the slots as they
  stand, skipping the mask's own tag (it cannot stand for itself), and says *"green has no video yet"*
  rather than pointing at a slot that is not there. The tags on the panel wear their colours, so you
  can see the mapping without reading it. The only line left blank is what the shot is.
- **Less to read on the panel.** The paragraph under the Workflow dropdown is gone, replaced by a **?**
  beside the label that opens the help, where there is now a Context Smash section. The add rows are
  one line once a slot is filled instead of a card-sized landing strip, a video and a colour mask sit
  side by side as the two ways in, and the card hover lift is gone — it was lifting the card to the
  point where the rows sitting on it stopped reading as controls.
- **Motion is translated to the render, never refused by it.** A path node takes exactly one point per
  frame, so motion drawn at 3s and rendered at 5s used to come back as an error telling you to do it
  again. That is a refusal over arithmetic. `fit_tracks()` re-spaces the paths to the render's frame
  count instead: the shape you drew is untouched, it simply takes the new number of frames to describe
  it, the ends stay exactly where you put them, and anchors hold their point at any length. The log
  says it happened. The panel still redraws the field first when it can — a redraw re-eases the
  motion where the engine can only re-space it — and a render now waits for that rather than leaving
  with the old file, which is how the mismatch got out in the first place.
- **Render in the shape of your picture.** Aspect gained a **ref** button: the box takes the first
  reference's own proportions, so none of it is cropped away — and until you click Aspect yourself,
  that is what a loaded picture gets. Give a model one picture and the obvious output is that picture
  moving, not a crop of it; the canvas you draw on *is* the box, so this is also what makes drawing
  one to one with what gets rendered. The reference chip keeps the picture's shape too, instead of
  showing a square crop that disagreed with the canvas below it. The model fits a picture into the render
  box with a centre crop — a 4:5 photo in a 16:9 box loses its top and bottom — and until now that was
  something to find out about rather than something to choose. 16:9, 1:1 and 9:16 still crop, and now
  that is a decision. The button appears once DWARP knows the picture's shape: new references record
  it, older ones learn it from the preview.
- **“measure | field” is now “track motion | draw motion”**, and the dropdown under it says **Path**
  rather than Field. Two things you do, named as such; *field* stopped being the right word the moment
  you could draw the paths by hand. And the empty tracking slot no longer dead-ends: its note offers
  *“or draw the motion yourself”*, which puts you on the canvas with your reference underneath and
  Draw already picked. Loading a picture and finding nowhere to draw on it was the way in that was
  missing.
- **Click to pin.** A click on the Draw canvas, rather than a drag, leaves an **anchor**: a path that
  holds its point for every frame, saying *this stays put*. It is the difference between moving an
  object and moving the camera — a couple of lines and nothing else is a sparse instruction, and the
  model spreads that motion over the whole picture, which reads as a camera move in the opposite
  direction. Pin the walls and the floor, draw lines across the thing that should move, and the
  instruction stops being ambiguous. Anchors show as grey rings and are counted apart from the lines;
  a field of nothing but anchors is refused, since it asks for no motion at all.
- **The preview crops the reference the way the model does.** WanMove fits your picture into the render
  box with a **centre crop**, and DWARP was stretching it to fill the preview instead — so with a
  portrait reference in a 16:9 render you were drawing on one picture while the model looked at
  another, and a line aimed at a chair could land on the floor at the bottom edge. The backdrop is now
  cropped exactly as the node crops it, so what you draw on is what gets rendered.
- **A prompt box the model barely reads says so.** A workflow can declare `prompt_hint` in its manifest
  entry; the Prompt card then dims and prints what was measured under it. WanMove is the first: four
  renders on one seed and field showed a completely different scene prompt moving colour a little and
  changing nothing else, and nothing at all on *fast* — where the box is now disabled outright. Dimmed
  rather than hidden, because it still nudges colour, and typing in it brings it back.
- **Draw the motion yourself.** The Field dropdown gained a **Draw** kind: drag across the preview and
  that line becomes a path, from where you started to where you let go, one drag per path. The picture
  underneath is the picture about to move, which is the point of drawing there rather than on a blank
  square — you aim the lines at what is in the frame. How fast you drag is not part of it: a line is
  resampled by its length, so a hand slowing down to aim is never read as the picture slowing down.
  **Amount** becomes how far along your lines it travels, **Paths** goes away because you decided that
  by drawing, and **undo** takes back the last line. The lines are kept normalised, so they survive a
  change of Aspect, Length or seconds, and a reload. A tap, or a line that goes nowhere, is refused
  rather than becoming a path that never moves.
- **Amount and Motion strength said apart.** They are two different dials and read like one: Amount
  belongs to the paths and decides how far they travel; Motion strength is the graph's own, handed to
  the model with the paths, and decides how much the picture obeys them. Both tooltips and the help
  now say so.
- **Videos DWARP makes are runs now, not chips.** An upscale, a smooth, or the track visualiser a
  motion graph writes used to land as a file in the button row, where none of them could be scrubbed,
  compared or thumbnailed — but it is a video you want to
  look at, so it goes in the runs strip like Refine's does. It gets its own frames and a label naming
  what it came from: **upscale · wanmove** beside the **wanmove · render** it was made from, with the
  settings it used kept on it and the source run's own settings still behind *use settings*. The page
  jumps to it when it finishes, the way a render jumps to itself. WanMove's tracks visualiser arrives
  the same way, as **tracks · wanmove**. Videos made before this stayed where they were; moving them
  across is `runs.adopt()` on each.
- **Enhance keeps a log.** A cloud upscale has as much to say as a render — what it sent, the size it
  asked for, the queue id, how long it has waited — and all of it was going into a field that holds
  one line. Post jobs now carry a log to the same panel renders use, with the once-a-second poll line
  left in the status bar where it belongs. Local upscales log what they are about to do too.
- **Upscale on your card, or in the cloud.** Enhance's Upscale section gained a **your card | cloud ☁**
  switch. The cloud side lists video upscalers that run on Comfy Cloud, and picking one swaps the
  controls with it, because each declares its own: **FlashVSR** a target height, **Clarity Crystal** a
  scale factor, **Wan 2.2 Creative** a scale, a *Creative* amount and a prompt. They live in
  `engine/comfy/workflows.json` next to the render graphs, so another one is a graph plus an entry —
  no page edit. The result lands in the run's post folder and shows as the same chip a local upscale
  does, and because none of it touches your card it can run while a render has the GPU. Enhance was
  until now entirely local, so every cloud entry carries a line saying what it spends — partner API
  upscalers bill per call, a GPU workflow bills GPU time — shown before the button, not after.
- **Refine picks its own model, and a Comfy run can be refined at all.** Refine always runs here, on
  your card — but it took its model and family from the panel, which is nothing at all with the panel
  on Comfy, and would have posted the frames back to the cloud as an engine job. It now has a **Model**
  row of its own — an SDXL checkpoint, picked there and only there, never changing the panel behind
  the dialog. A fast model (⚡) brings its own steps and CFG, shown under Scale. And a cloud run's frames
  were always on disk — only the engine's `job.json` was missing, which Refine reported as *“no engine
  frames to refine”*. Their size is read off the first frame, and the prompt and seed off the saved page
  state, so **WanMove → Refine** now works: the graph gives it the motion, diffusion gives it the look.
- **Motion you draw instead of measure.** Measured tracks turned out to be a motion *signature* rather
  than a match for what is in the picture, so the video was only ever a roundabout way of asking for
  "drift left" or "turn slowly". The Motion slot now takes a **Field** as well: a **measure | field**
  switch under it picks which, and whichever side you are not on is kept rather than thrown away, so
  going back to a track you measured never means measuring it again. Pick one of six fields — **Pan**,
  **Push / pull**, **Orbit**, **Swirl**, **Wave**, **Drift** — set **Amount**, **Direction** and
  **Paths**, and the same path JSON comes out of a formula in milliseconds, with no clip and no GPU.
  It is the identical format through the identical slot, so WanMove cannot tell the difference.
- **A measurement follows the panel now, instead of asking to be redone.** All the cost of tracking is
  the chase — RAFT, both ways, over every frame — and Length, output shape and how many paths to keep
  were only ever decided out of that array afterwards. So the chase is saved beside the JSON (about a
  megabyte), and changing any of those three refits the same measurement in a blink, on the CPU, while
  a render has the card. Change **Paths** and the preview is redrawn too, since it would otherwise be
  showing dots that are no longer the ones going up. Only a different clip or trim measures again.
- **Measured motion no longer dictates the render's shape.** It used to, because path coordinates are
  pixels in the output frame and a measurement had nothing but its numbers. Now that it can be refit,
  **Aspect** is yours again with a track loaded — so a landscape clip's movement can drive a tall
  frame. It stretches the motion into that shape, which is exactly what a motion *signature* is for.
- **Speed: quality or fast, for a workflow that carries both.** WanMove's graph has one switch that
  moves model, steps and CFG together — 20 steps at CFG 6 on the full model, or 6 steps at CFG 1 with
  the lightx2v step-distill LoRA, about 3× quicker. DWARP was always running the quality side (and the
  workflow list claimed a distill LoRA it wasn't using, which is fixed); now it is a **Speed** row in
  Model, remembered per workflow. A graph that declares no `speed` switch shows no row.
- **The field animates while you set it.** A measured track gets an mp4 because it has frames of its own
  to be checked against; a drawn one has none, so it is drawn on the panel over your first reference —
  dots and trails, live, following the dials as you drag them. Click it to pause.
- **A drawn field follows the render instead of dictating it.** Measured paths set the output's shape,
  because their coordinates are pixels in the frame they were measured against. A field has no shape of
  its own, so it takes the size and Length you picked and is silently redrawn when either changes —
  no mismatch warning to clear, because redrawing costs nothing. **Drift** reads the seed, so a roll
  gives a different wander.

## 2026-11-08

- **WanMove joins the Workflow list.** Wan 2.1 + WanMove with the lightx2v distill LoRA: one picture
  plus measured motion, and whatever the tracks do is what moves. Pick it and the **Motion** slot appears;
  drop a clip or one of your own renders in, and the paths DWARP measured go up with the job. It also
  brings back the graph's own **track visualiser** — the dots drawn on the finished render — as a
  `tracks` chip under the stage, so the cloud's view of your paths and DWARP's can be compared.
- **The Comfy tab opens a Workflow picker inside Model**, with only the controls that workflow actually
  takes under it. Model's own summary line names the workflow and what is loaded into it.
- **The prompt box follows the workflow.** H3's sectioned brief — and the **Start from** template
  picker that lays it out — is H3's own vocabulary, so it now appears only for a workflow that declares
  `brief`. WanMove prompts like everything else: an ordinary description, the **random** link back, and
  the normal-sized box.
- **Two dials for driving a picture with motion.** **Paths** (8 / 16 / 24 / 48) is how many trajectories
  to measure — a few read as camera drift, a dense field churns the whole surface — and **Motion
  strength** is how hard they pull, from a drift to being dragged along the vectors. Strength is a
  manifest key, so it appears only for a workflow that has such an input, and is remembered per workflow.
- **The motion source sets the render size, and Length gets an `auto` that matches it.** Path
  coordinates are pixels in the output frame, so whatever the motion was measured against decides the
  shape — measure in one box and render in another and the paths land squashed into part of the picture.
  After the motion it is the clip, then the Aspect buttons; Aspect hides itself when something else is
  deciding. If the two ever drift apart, the slot says so and offers to measure again rather than
  letting the render go out wrong, and the engine refuses one point count against a different frame
  count before spending anything.
- **Motion tracks (experimental).** A **Motion** slot on the Workflow card, shown only for a workflow
  whose manifest asks for tracks: drop a video in — your footage,
  or one of your own warp renders — and DWARP measures its movement into the path data that motion-control
  models like Wan-Move follow. It is the same RAFT optical flow the warp already runs, chased frame to
  frame, with the occlusion test deciding when a point has been lost. Out comes the JSON plus a preview
  with the dots and trails drawn on your frames, because flow chaining drifts and watching it is the only
  honest way to know whether it drifted too far. A workflow declares `tracks: {"coords": [node, input]}`
  and the measured JSON is written straight onto that input when the job goes up; **copy** on the slot
  puts it on the clipboard for pasting into ComfyUI by hand in the meantime.

- **The H3 tab is now **Comfy**, and H3 is one workflow inside it.** The mode is no longer one model: it runs
  whichever ComfyUI graph is picked in the new **Workflow** dropdown, and the controls under it follow what that
  graph takes — no reference slots in its manifest, no References card; no audio, no Sound switch. Adding one
  means exporting a graph in API format into `engine/comfy/` and naming it in `engine/comfy/workflows.json`,
  which says where the prompt, seed, size, length and reference slots go. No Python. `engine/h3.py` became
  `engine/cloud.py`; runs made before this keep working.

- **The H3 prompt templates moved below the Prompt header and work without a picture.** The picker was in
  the card header, where opening it collapsed the card; it is now a **Start from** dropdown above the prompt
  box. All three briefs — character swap, full restyle, new scene — now come in two cuts: with a reference
  loaded they point at `<Picture 1>` as before, and with none they leave you a line to describe the medium,
  line and palette in words. A reference picture holds an identity; a style can just be written down.
  Switching between them now **replaces** the brief rather than folding the old one into the new one's
  description, and keeps the lines you wrote into it — your features, soundscape and music carry across,
  our `...` placeholders do not. **no template** is in the list too: it strips the sections away and leaves
  only what you wrote.
- **Drag the stage into References.** Whatever frame you are looking at becomes `<Picture n>` — a run's
  frame as before, and now a frame of the source clip too, taken at the playhead and saved at the size H3
  actually reads. Handy for pinning your own footage as the look reference.
- **The runs strip is easier to move.** Grab it anywhere but a thumbnail and throw it sideways, or roll the
  wheel over it — no aiming at the scrollbar, which is also now a 12 px target. Dragging a card no longer
  paints its label blue. The thumbnail itself is left alone: it still picks a run, and still drags one onto
  a clip or picture slot.
- **You can hear an H3 render in the viewport.** ▶ on a run with sound plays its mp4 over the stage instead of
  stepping the PNGs — the frames never had the audio. Scrubbing and every other mode are unchanged.
- **H3 ☁ — a new Model tab that makes a clip with sound.** [MiniMax-H3](https://huggingface.co/MiniMaxAI) through
  Pika's H3 Flex adapter. Your loaded clip goes in as `<Video 1>` and its sound as `<Audio 1>`, alongside up to
  nine reference pictures — a face, a costume, or a painted DWARP frame for its whole look — called `<Picture 1>`,
  `<Picture 2>` … in the prompt; either input is enough on its own. Out comes a new 5–15 s clip **with its own
  soundtrack**, the only DWARP mode that makes audio. H3 reads what you give it as *references* rather than
  repainting frame by frame, so it follows your footage without tracking it shot for shot — for that, Warp and
  Motion are still the modes.
- **Comfy Cloud, optional and off by default.** H3 is the one thing in DWARP that doesn't run on your own GPU: the
  model is a 61 GB transformer and a 32-billion-parameter text encoder, far past a 12 GB card, so the job goes to
  Comfy Cloud and the mp4 comes back. Paste an API key in **Settings → Comfy Cloud** to switch it on; without one
  the mode just says so, and nothing else in DWARP changes. The key lives in `config.json` (gitignored) and is
  never shown back. A render spends Comfy credits and takes a few minutes.
- **H3's log says which part of the clip it sent** — "2.1s to 14.0s" — and says so when a trim longer than
  the 15 s H3 reads gets cut short, instead of quietly dropping the tail.
- **Prompt templates for H3.** H3 wants a sectioned brief, not style words — subjects, summary, how hard each
  reference binds, the shot, the soundscape, the music. The **template** picker in the Prompt card lays one out,
  filled in from the clip and references you have loaded, keeping anything you had already written. Three to pick
  from, and the difference between them is how hard the clip binds: **character swap** keeps your footage exactly
  as filmed and replaces who is in it, **full restyle** redraws every surface in the reference's style, and
  **new scene** takes only the energy and pacing.
- **H3 Length: auto**, matching the trimmed clip — the only way to ask for a length the chips don't offer. The
  chips never gave the length they name (H3 only makes 17n + 5 frames, so "5s" is 5.2s), so the line under them
  now says what you will actually get.
- **H3 Sound: keep / silent.** Picture and sound are made in one pass, so silent leaves the track out of the file
  rather than saving time — for when you are cutting your own music over it.

- **Denoise rules the whole render.** Frame Lock is a share of Denoise now, not its own separate amount:
  later frames paint at Denoise x (1 - lock), so turning Denoise down turns the whole clip down. Before
  this, Denoise 0.07 with Frame Lock 0.17 still repainted every frame after the first at 0.83. Saved
  settings and older runs carry over to the same strengths.
- **Shape: Aspect** (stretch / fit / fill). A mask whose shape doesn't match the frame no longer has to be
  squashed into it — fit keeps it whole inside black bars, fill crops it to the frame. A circle stays a circle.
- **Shape library: circle, expanding** replaces "circle, pulsing" — white opens from nothing until it fills
  the frame, then black does the same over it, and it loops.
- **Collage look.** Torn paper cutouts, hard cut edges, halftone print texture — in the Look drop-down next
  to Comic.
- **Motion renders again** with motion modules that have no mid block (TemporalDiff, v1): FreeNoise's memory
  split skips that block instead of crashing on it, and a render's clean-up no longer swallows the real error.

## 2026-10-07

- **Depth: ZipDepth option.** Settings → Depth picks the depth model behind the depth ControlNet, DepthDiff's
  depth and the 3D camera: MiDaS (as before, the default) or [ZipDepth](https://github.com/fabiotosi92/ZipDepth),
  about 20× lighter. It downloads on first use (27 MB).

## 2026-10-02

- **Get-started tour.** On the first visit, a short walk through the screen, area by area. Skippable, and
  replayable from Help → Tour.
- **Motion: Smooth long clips** (Settings, experimental). Clips longer than 16 frames render in one pass with the
  motion model's windows blended at every step (FreeNoise), for one motion all the way through. Needs more VRAM.
- **Motion:** noise tied to each frame (no repeating loop), an 8-frame eased handover between windows, and the
  Camera card works with Motion.
- **animate →** on a single Frame: it becomes Image mode's picture with Motion on.
- GPU drop-down: VRAM, load, temperature, power, CPU and RAM.
- Fixed: Motion stretched wide pictures and clips to a square (512×512); it now keeps the render size.
- Fixed: after loading a picture, the Size / FPS buttons were empty until a page refresh.

## 2026-10-01

- **Motion (AnimateDiff)** as the third way frames connect: Warp · Boil · Motion. SD 1.5; Quality / Fast;
  motion LoRAs for camera moves and effects in Image mode. Style ref and the Style card's LoRA work with it.
- **Shape library:** ready-made black / white masks and loops, plus your own.
- Shape: loop a mask video; drag the stage or a run in as a mask video.
- **Models download on first use**, checked against their SHA-256.
- All runs: a Removed filter.

## 2026-09-29

- Preview renders at the Render size, so the same seed paints the same frame 1.
- Runs strip: arrows browse runs, Delete removes the run on the stage (press twice to confirm).
- One-frame runs offer "download image" (PNG) instead of an mp4.
- Fast models get their settings (steps, CFG) when picked.
- ControlNet gets an "off" button, like DepthDiff's.
- Unlocked seed: the box shows each run's roll, so locking keeps the seed you just saw.

## 2026-09-28

- **Edges: padded.** Each frame is painted with a mirrored margin, so long Warp runs don't darken or smear at the border.
- **QR Code Monster** for Shape: the scene's light and dark bend into your mask.
- **All runs:** every run on disk, with sizes. Hide, show back or delete from disk.
- Use settings also brings back the run's Shape and Edges.
- Page intro animation; progress shown on the transport.

## 2026-09-27

- **Shape:** a mask picture or video (white = the subject) that steers where things are and how they move. Repaint,
  Blur, Opacity, Background, 3-point levels and a filmstrip with in / out.
- Frame Lock in Text / Image mode.
- Live Diff in Image mode.

## 2026-09-26

- **Text → Video** and **Image → Video**, with a 2D / 3D camera that can be steered live.
- **SD 2.1** mode, embeddings, samplers and schedules.
- **Style card:** LoRAs, embeddings, a **Style ref** picture (IP-Adapter) and Looks.
- **Enhance panel:** Refine (a second diffusion pass, 1× to 2×), Upscale and Smooth (RIFE or FILM).
- **Frame Lock**; negative prompt; random prompt.
- Settings: model, embedding and LoRA folders.
- Drag a render from the stage onto the source or Style ref slot; browse runs during a render.

## 2026-09-25

- **Boil:** repaints every frame fresh, for a hand-painted shimmer (next to Warp).
- **Source mix:** stops Warp's feedback from overcooking over long clips.
- FPS on ones / twos / threes.
- Help panel; download mp4; play the source clip; timecode on the scrubber; "use settings".
- Draggable seed; sliding trim selection.
- Removing a run only takes it off the list; the files stay.

## 2026-09-24 — first release

- **DWARP:** restyles a video frame by frame with Stable Diffusion, carrying each painted frame along the
  footage's motion (RAFT optical flow).
- **DepthDiff:** luma or depth decides per pixel where the style repaints (differential diffusion), with
  invert, levels, gamma and amount.
- **Prompt travel:** prompt keyframes on the clip's timeline, with a blend, and Live prompts during a render.
- **SDXL** (Flash Mini by default), with depth + edge through one ControlNet Union ProMax.
- Single Frame / Preview / Render; Source, Depth / Edge / Diff, Output and Split views.
- One-click installer (uv, PyTorch cu128, ffmpeg, RIFE; all SHA-256 pinned).
