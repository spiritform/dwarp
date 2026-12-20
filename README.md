# DWARP

**Diffusion warp** — turn a video into a painted, drawn or dreamed version of itself, frame by frame, locally on your GPU.

DWARP repaints each frame with Stable Diffusion, but instead of starting every frame from scratch it
carries the previous painted frame forward along the video's own motion (optical flow). Brushstrokes
travel with the things they belong to, so the result moves like the footage instead of flickering.

**What sets DWARP apart is DepthDiff**: it doesn't have to repaint everything. Built on spiritform's
[Comfy-DepthDiff](https://github.com/spiritform/Comfy-DepthDiff), a luma or depth map of each frame sets the
denoise *per pixel*, deciding **where** the style goes — keep a face photographic and dissolve the room into
paint, or paint only the shadows. [More below](#depthdiff).

One screen: drop a clip, pick a model and a style, write what's in the shot, hit **Frame** or **Preview**.

Everything runs on your own machine, with one opt-in exception: the **Comfy** mode, which runs models far too
big for a desktop card and renders on Comfy Cloud instead. [More below](#h3--pika-flex--a-clip-with-sound).

![DWARP: the panel on the left, the stage with a run, the runs strip below](docs/screenshot.png)

What's new: [CHANGELOG.md](CHANGELOG.md).

## How it works

For every frame:

1. **Flow** — [RAFT](https://github.com/princeton-vl/RAFT) optical flow between the previous and current source frame, both directions.
2. **Warp** — the previous *stylized* frame is pushed forward along that flow.
3. **Trust** — a forward/backward consistency check masks out occlusions, new content and off-screen areas; those fall back to the raw source frame (and get the full Denoise, so the footage doesn't show through). Everywhere else a share of the fresh source is mixed back in (**Source mix**, 15% by default), so paint carried over hundreds of frames levels off instead of overcooking.
4. **Repaint** — img2img from that blend, steered by ControlNets computed on the source frame — **depth** for the 3-D layout, **edge**, **canny**, **lineart** and **scribble** for the outlines at four strengths of grip, **pose** for a figure's skeleton, **tile** for the frame itself, each on or off on its own. The first frame gets the full Denoise; later frames a lower one set by **Frame Lock**, so they refine what's carried forward instead of re-rolling it — high Frame Lock holds on to frame 1's look. With DepthDiff on, Denoise is set per pixel (below).
5. **Colour** — each frame's colour statistics are pulled toward frame 0 to stop feedback drift.

Or switch **Warp** to **Boil**: steps 1–3 are skipped and every frame is repainted from its own source with its own
noise, so the strokes shimmer and redraw like hand-painted animation (*line boil*), while ControlNet keeps them on the
footage.

## DepthDiff

DWARP builds in **[DepthDiff](https://github.com/spiritform/Comfy-DepthDiff)** by spiritform — a ComfyUI node that
drives [Differential Diffusion](https://differential-diffusion.github.io/) with a luma or depth map. DWARP ports the
node's mask to its own pipelines (SD 1.5 and SDXL, with or without ControlNet) and runs it on every frame of the clip.

Instead of one Denoise for the whole frame, every pixel gets its own:

- **luma** — the source frame's brightness
- **depth** — its distance, from the same depth map the depth ControlNet uses

The map is shaped with the node's controls: **◐ invert**, **Black / White** levels, **Gamma**, **Contrast**, **Blur**
and **Amount**. White repaints at the full Denoise, black keeps the source, greys fall in between. During sampling
each pixel is held at the source (re-noised to the current step) until its turn comes: white pixels get the whole
schedule, mid-grey ones join halfway, black ones never change.

What it's good for:

- **Keep the subject, dissolve the world** — depth, inverted so the far background repaints and the person stays
- **Paint the shadows** (or the highlights) — luma, so only the dark (or bright) areas take the style
- **Stack it with ControlNet** — ControlNet holds the shapes, DepthDiff picks the areas

The **Diff** tab above the image shows the map live on the source while you drag the sliders — no render needed.

## Shape: a latent mask of your own

DepthDiff takes its map from the footage; **Shape** takes it from you. Drop a black-and-white picture or video on the
Shape card (a colour clip works too: its brightness is the mask) and it becomes a per-pixel mask in the latent, with
the same differential diffusion underneath:

- **Text → Video**: frame 1 is generated from noise only where the mask is white; outside it's held black. An
  animated mask (a circle growing, a wipe, a logo) draws its shape into the render over time.
- **Repaint**: from frame 2 on, white areas keep changing and black ones hold. Where the mask newly spreads is drawn
  fresh, so wipes and reveals come out clean.
- **Levels** (black / midtone / white) turn any footage into a crisp mask, **Blur** softens its edges into a fade,
  **Opacity** makes the whole effect subtler, **◐** swaps which side is the subject.
- **Background** (Text / Image mode): *off* keeps a clean cut-out on black; *on* fills the frame around the shape —
  a generated background in Text mode, your picture in Image mode.
- A filmstrip with **in / out** handles picks the part of a mask video to use (held at Out, or **looped** for animated textures), and the **Shape** tab above the image
  previews it (scrub it, and Frame renders at the mask frame shown).

**Shape library**: the *library* link on the Shape card opens ready-made black / white masks to try, drawn by DWARP itself (no downloads): spirals for the classic QR Code Monster "spiral illusion", rings, sunburst, checker, stripes, waves, halftone and simple shapes, plus seamless loops (turning spirals, rings moving out, a tunnel, shuffling QR-like blocks). Your own masks go in *Yours* (`shapes/yours`).

## Layers: a stack of sources

The clip is the bottom of a stack. **Layers** — its own card below Style, in every mode that paints from a source —
puts anything else over it, and what gets rendered is the composite rather than the clip on its own. The stack
stands in for the source at its own base's size and length, so trim, range, size and fps behave exactly as they did and
the only difference is what the frames have in them: in the painting modes each frame is composited as it is painted,
and the cloud path flattens the whole stack to one clip and uploads that.

Each layer is a card with a 16:9 thumbnail and its own controls:

- **What's in it** — another video, a run dragged off the strip, a picture, **noise** (static, cells, clouds or
  lines), a black-and-white **matte** pattern drawn here at this render's size and length, or a **pulse** (below). A
  noise layer has no file under it: it is generated as each frame is composited — in the canvas for the preview, in
  numpy for a local render, as a generated ffmpeg input for the flatten — so its **grain** and its **size** move
  under your hand, with nothing to draw and nothing to wait for. Drag a card by its header to
  reorder; an eye hides it (hidden means hidden everywhere, and a stack with every layer off renders the clip with no
  flatten at all) and a ✕ removes it.
- **How it's laid down** — a blend mode, an **opacity** and a **blur**. The blend set is the eleven modes a browser
  canvas and ffmpeg both have and agree on, because a mode the preview cannot show is a mode that would make the
  preview lie. Blur is stored as a share of the frame rather than a number of pixels, so what you judge in a 480px
  preview is what the flatten makes at 1440. The dial is not linear: the bottom of it is the fine travel a matte's
  feather needs, and a cubic term arrives near the top, where 100 takes a shape apart into light (a sigma of about an
  eighth of the short side — 92px on a 768 render).
- **Luma matte** — mark a black-and-white layer as a matte and it is not drawn: its brightness becomes the alpha of the
  layer below it, with **Black / Mid / White** levels to shape an arbitrary grey clip into a usable matte and a
  **feather** applied after them. The matte sits in the stack where you can see it, which is the After Effects rule and
  the right one. The drawn patterns are transitions — **Circle**, **Wipe**, **Split**, **Polygon**, **Orbit**,
  **Blobs**, **Thirds** (white, then mid grey, then black), **Clouds** and **Ink** — each running from white to
  black across the clip, which invert turns round. A matte at the very bottom works on the source itself: what is under the source is black — the same
  black its opacity fades into — so the matte punches the source out against that.

The source is a layer too, with its own opacity and blur. Nothing sits under it, so turning its opacity down scales the
channels instead of revealing anything — a fade to black, which is the useful thing about it.

**It previews on the stage, live**, the way DepthDiff's mask does. The Source tab shows the stack composited in the
browser rather than a file from the server, every layer playing on one clock, so dragging an opacity, a blur, a blend
mode or a matte's levels moves the picture under your hand — while it plays, not only paused.

**And it keeps moving while the render runs.** The painting modes do not flatten up front: every layer is kept as
frames and the one being painted is composited at the moment it is painted, which costs about 11 ms against a couple of
seconds of diffusion. So the stack arrives on the same channel as Live prompt and Live camera — drag an opacity at
frame 40 and frames 41 onward are composited differently, recorded in `job.json` as a live edit like any other. Layers
cannot be added or removed mid-render, since the frames for them were never extracted; the settings are what moves.
(The cloud path still pre-flattens, because there the plate is the thing that gets uploaded.)

### Pulse: a layer that moves on a beat

**add pulse** draws a layer at the render's size and length whose content follows a beat. Twelve kinds. Light and
texture: **Burst** (static inside a ring opening out of the middle), **Grain** (static thickening on the hit), **Bloom**
(a soft disc of light), **Flash** (the flat frame) and **Rings** (one launched on each hit, travelling outward). Hard
shapes: **Blocks** (a square launched at nothing on every hit and expanding past the edges of the frame), **Grid** (the
frame cut into big squares, half of them lit on every hit), **Prism** (a wide polygon opening out of the middle, turned
a little each time) and **Slabs** (big rectangles thrown across the frame, never twice in the same place). Fractal
noise, coarse and boiling: **Clouds** (billows opening out of nothing), **Smoke** (the same field drifting upward, each
layer at its own speed) and **Veins** (ridged noise — thick marbled filaments swelling on the hit).

The beat comes from one of three places, and the tabs name what sets the speed rather than where a sound comes from:

- **Clip** — the soundtrack of the video you are rendering, so the layer is paced by what it is going over. The default
  when the clip has sound.
- **Pulse** — a BPM you type, exact and repeatable and the same number you will cut this to later. A **metronome**
  beside the box clicks at that speed, reading the number as you drag it, so you can judge the cue without rendering
  anything.
- **Import** — a track you load.

All three end up as the same signal — one number per frame, 0 between hits and 1 on one — so the patterns cannot tell
them apart. After that it is an ordinary layer: the blend mode decides how a hit reads (screen to bloom, multiply to
stomp), **swing** says how far a hit carries it, and under Warp the paint from one hit is carried into the frames after
it. Every kind rests at black or mid grey and a pulsing layer rests at nothing, so no blend mode can touch the picture
between hits and a pulse layer costs the render nothing while it waits. **Any layer can take a beat** — the metronome
in its header — so a video or a picture can arrive on the music, and **◐** turns the beat over: full at rest, punched
out on the hit, which is multiply's neutral where the light one is screen's.

## Draw: paint into the frame

Switch **Draw** to *canvas* and the stage splits in two: the frame you are on, with a canvas over it, and
beside it whatever came back from the model. Paint on the left, press **Frame**, and the render starts from
what you painted. It is the shortest loop in DWARP — draw, look, draw again — and the thing it is for is
putting something in a shot that was never in the footage.

**It is a real paint engine, not a line tool.** The canvas is WebGL: one buffer held at the *render's* size,
with the square you draw in showing a scaled view of it, so what you looked at is exactly what the model gets.
A stamp can be stretched and turned, which is what lets a brush be something other than a row of circles.

| tool | styles |
| --- | --- |
| **paint** | **dry** — bristles, each hair drawn out along the stroke so it streaks; the load runs out hair by hair as you drag, and each one lifts and catches as it travels (**Break**), which is most of what the eye reads as dry. **Tooth** is the paper underneath: a weave locked to the canvas, so going over the same place twice hits the same grain — it resists a light touch and gives way to a loaded one. **oil** — fat overlapping hairs, the ridges of thick paint. **water** — watercolour that stays wet (below). **ink** — ink in water (below). **knife** — a palette knife: a square-cornered blade that carries little paint and moves a lot of it, *held* at one **Angle** rather than steered, so a curve draws the way a calligraphy nib does. **stipple** — loose dabs thrown in a disc |
| **brush** | soft, marker, air |
| **pen** | fine, liner |
| **smear** | **smudge** pulls paint along the stroke, **liquify** warps it — hard in the middle of the brush, not at all at the rim — **drip** wets what is already there so its colour runs down the frame, and **blur** softens without moving anything. None of them lays a colour, so the Colour row hides |
| **fill** · **erase** | a bucket, and a soft or hard eraser |

**Paint mixes.** A brush picks up the colour it is dragged through and carries it forward, read from behind the
stamp, which is what makes a smear a smear rather than a tint.

**Gravity is real — watercolour on a slanted canvas.** **Drip**, on water and on the smear tool's drip, is
how much water went down with the stroke: it gathers paint from above rather than nudging an even spread,
column by column at speeds that differ, so the wet edge breaks into fingers that run ahead of each other. A
wetter stroke also stays live longer, and the run **arrests as it dries** — fastest the moment it lands,
stopping as the water goes, which is where a run gets its tapered tail. Turned off it is the plain even
bleed it always was.

**Two of them stay wet.** **water** and **ink** land in a layer of their own that goes on moving after you
lift. Watercolour creeps into the paper, runs downhill and dries with the dark ring at its edge; ink blooms and
is stirred by a curl-noise field — divergence free, so it stirs without pumping the ink away — which is the
difference between a blot spreading and ink billowing. After a few seconds it dries into the paint for good,
and *the drawing saves itself again then*, so what the render sees is the settled paint rather than the first
wet instant.

**Pressure** and **Speed** are a dial each, for the two hands. With a tablet, Pressure reads the real thing
and the mark goes wider *and* heavier. With a mouse, which reports no pressure at all, the stroke's speed
stands in for it and **Speed** says how much — a quick stroke lands light, or at 0 every stroke lands the
same. Whichever you are holding, the other dial has nothing to say about it.

Switching the canvas on sets two things up for you, because a drawing wants both: it reaches for an **LCM
checkpoint** if you are not already on a fast model (6 steps, CFG 1.5 — a 20-step model at CFG 5 makes every
turn of the loop a wait), and it adds a **ControlNet edge at 60% hold**, because a drawing is lines and edge is
the net that reads lines. Held rather than full, so the picture follows what you drew without tracing it.

**Set Render to *on lift* and you stop pressing Frame.** One goes off by itself a beat after you put
the brush down, so the canvas answers back while you work rather than when you ask. The beat is the
drawing being saved — the two pictures a stroke is written as are what the stack is flattened from, so
the render cannot go any earlier without answering the stroke before last. Paint through one and nothing
stacks up: the ask is held and spent when that render lands, so you get one frame at the end of it
instead of a queue. Recording a timelapse switches it off for the duration, and **manual** is the way
back.

**save**, next to **clear**, writes the drawing out as a PNG at the render's size — ground and paint composited,
the picture the left square is showing. (The right square, the render, has had its own download on hover all along.)
**load** is the other half: any picture onto the canvas, fitted in whole and centred, transparency kept, with what
was there a single **Ctrl+Z** behind it. And taking an older run's settings brings that run's drawing back with
them — over whatever you have in hand, because the canvas is as much a part of a run as its Denoise is.

**Record it, and the recording is the clip.** **record** captures the canvas as you paint — the frame
with your strokes over it — and writes it to `inputs/` as an mp4, loaded as the source. It is not a
second kind of render: a timelapse of your hand is footage, and footage is what DWARP already eats, so
trim, FPS on twos, prompt travel and the warp all apply, and optical flow has real motion to follow
instead of guessing between unrelated frames. **1× to 8×** winds it forward, since in real time most of
the frames are a hand not moving.

The drawing is a **layer** — paint plus a matte of its own alpha — with a **row of its own in the Layers
card**: drag it where you want it in the stack, give it a blend mode, an opacity, a blur. Switching the canvas
on puts the row at the top, which is where a drawing usually wants to be, but nothing makes it stay there — so
grain, a gradient or a second clip can go over your paint rather than always under it. Its cross switches the
canvas off, since there is one drawing and the row is where it sits. **Strokes reach a
render that is already running**, like Live and the dials do. **Ctrl+Z** undoes, and because undo steps whole
states of the canvas, a bucket fill and even **clear** undo like anything else.

## Sound

DWARP paints silent PNGs, so sound is something it carries rather than makes — with one exception, [H3](#h3--pika-flex--a-clip-with-sound), which generates its own soundtrack in the same pass as the picture.

- **A render keeps the clip's sound.** Once the mp4 is assembled the clip's own audio goes back on it — the exact span
  the run covers, since frame *n* is source frame (frame_start + n) × nth, cut to what was actually rendered, so a
  render you stopped half way gets the half you have pictures for. An upscale and a smooth carry it across, and the
  downloaded file drops into an edit with its audio already in place. Nothing to take — a still, a prompt-only render,
  a silent clip, or a Refine, which reads the run's own frames rather than a clip — and it stays silent.
- **The frames play with that sound under them.** The stage shows PNGs, not the mp4: while a render is still going
  there is no mp4 yet, and the Depth, Edge, Diff and Split views are frames whatever happens. Press play and it plays
  the clip the run was made from underneath, at the right place in it — the run knows which source frame each of its
  frames came from, trim and twos included. The sound is the clock and the picture follows it, so they cannot drift,
  and it plays **while the render is running**, which is most of the point of it. Where a run was made from a
  flattened plate — the cloud path uploads one — the plate is pictures only, so the sound comes from the clip that was
  flattened instead; the run wrote down which one that was. A clip with no soundtrack steps the frames as before, and
  so does a Preview, whose frames are not a continuous stretch of anything.
- **The Source tab is heard too**, stack and all: the layer at the bottom is the one you hear while the composite plays.
- **A pulse layer can be paced by it** — the clip's soundtrack, or a track you import. [Above](#pulse-a-layer-that-moves-on-a-beat).

## Style / subject training with custom embeddings

**+Create**, beside Embedding in the Style card, trains a textual inversion from 20 to 30 pictures — of one style, or
one subject. It takes about a quarter of an hour on your own GPU and writes a few hundred kilobytes. What comes out is
a trigger word: put it in any prompt, keyframe, Look or negative, with the Strength dial beside it.

- **Style or Subject** is the choice that matters most. A style is trained against sentences that say nothing about the
  subject ("a painting in the style of —"), a subject against sentences that say nothing about the style ("a photo of
  a —"). The wrong one is the usual reason a word comes out looking like nothing in particular.
- **Captions** earn their keep on a style. Click a picture and a *Caption* box appears in the right
  column: say what is **in** it ("a woman's face, underwater"), not how it looks. Whatever the training sentence
  accounts for is what the trigger word does *not* have to — so naming the subject leaves the word the style, instead
  of a style that quietly also means "a portrait". Pick several pictures to caption them together. It is saved as a
  `.txt` beside the picture, which is where AUTOMATIC1111 keeps it: drop a set's `.txt` files in with the pictures and
  they come along. Uncaptioned pictures train as before, and the two mix freely in one set.
- **Quality or Fast** is the same recipe at a different length. Pictures are scaled and cropped square at **512** or
  **768**, fresh every step — any size in is fine.
- It saves as it goes (`word-250`, `word-500`…), which is the step dropdown beside the Embedding picker: a style that
  overcooks by the end can be used from the middle.
- The trigger is the **file name**, so a word that already exists says so as you type it, with what it was trained as,
  and the button becomes **Retrain**. Its files are replaced only once the new run has written its own.
- The file is one tensor under `emb_params` — what AUTOMATIC1111 and Forge read, and what diffusers takes — so a word
  trained here works in all three, and embeddings you trained in a WebUI years ago pick from the same dropdown.
- SD 1.5 and SD 2.x. Train against the checkpoint you mean to render with: a word travels across finetunes of the same
  architecture, but the look drifts. A training logs to `models/embeddings/<word>.log` as it goes.

## Comfy: the one mode that renders somewhere else

Every other mode paints on your own card. The **Comfy** tab sends the job to
[Comfy Cloud](https://www.comfy.org/) instead and brings back the file, which is how DWARP reaches models far
past a 12 GB card. **This is optional and off by default**: without an API key the mode simply says so. With
one, each clip spends Comfy credits and takes a few minutes.

What runs up there is whichever **Workflow** is picked at the top of the Model card. The controls below it
follow that choice — a graph with no reference slots shows no References card, one that writes no audio shows
no Sound switch — because the panel is built from the workflow's own manifest.

**Adding a workflow**: build the graph in ComfyUI, *Workflow → Export (API)*, drop the file in `engine/comfy/`
and add an entry to [`engine/comfy/workflows.json`](engine/comfy/workflows.json) naming which node takes the
prompt, which takes the seed, which carries the size and length, and which node's output *is* the render. The
file documents the full list at the top. No Python.

### HappyWan · Reference to Video — a shot list

The one workflow that takes everything at once: up to eight pictures, three clips and their sound,
all in the same call. You call them in the prompt by what they are — `@Image1`, `@Video1`, `@Audio1`,
numbered per kind in slot order — and then write the shots rather than a description:

> Use the storyboard as the shot list: `@Image1` scene, `@Image2` creature sheet. FIVE shots, hard
> cuts on action. `[Shot 1]` static high wide … `[Shot 2]` hard cut inside the helmet …

It holds the designs, the terrain and the scale across the cuts, which is what makes a sequence out
of it rather than five unrelated clips. 2–45 s at 720P, with sound. It bills by the second of
output, so a long one is a long bill — the Workflow note says the rate.

### Flux 3 · Video — pictures into a shot

Black Forest Labs' video model, through Comfy Cloud's API node. It takes pictures rather than
footage: one is animated, two morph from the first into the second, and up to ten are spread across
the clip in the order you put them in — so a run can be aimed frame by frame without a source video
existing. 5–20 s at 720p, 24 fps, **with sound**, in whichever of its seven aspect ratios is nearest
the one you picked. The prompt is expanded by the model before it renders, so it reads a described
shot (the sound included) rather than a list of style words, and there is no clip slot: it needs at
least one picture in References.

### H3 · Pika Flex — a clip with sound

The workflow DWARP ships with, and the reason the mode exists. Every other mode repaints *your* frames; H3
doesn't: it reads what you give it and generates a **new** 5–15 s clip that follows what it saw — **with its own
soundtrack**, picture and audio in a single pass. It is the only thing in DWARP that makes audio.

It is [MiniMax-H3](https://huggingface.co/MiniMaxAI) through Pika's
[H3 Flex](https://huggingface.co/Pika-Labs) adapter: a 61 GB transformer plus a 32-billion-parameter text
encoder, which is what puts it out of reach locally.

What goes in:

| | Where it comes from | Call it in the prompt |
|---|---|---|
| **Clip** | the video on the Video tab — the trimmed range, up to 15 s, sound included | `<Video 1>`, `<Audio 1>` |
| **Pictures** | up to nine, in References: click, drop a file, or drag a frame off the stage | `<Picture 1>`, `<Picture 2>` … |

Either is enough on its own. Those tags are how H3 was trained to read references, and it wants a *sectioned
brief* rather than style words — `subject_definitions`, `summary`, `retention_analysis`, `detailed_description`,
`overall_soundscape`, `non_diegetic_music`. **Start from** above the prompt box lays that out for you, filled in
from the clip and references you have loaded, in one of three shapes: a character swap, a full restyle, or a new
scene. With no reference loaded the same briefs leave you a line to describe the style in words instead.
Help → **Comfy** explains the rest.

**Setting it up**: Settings → **Comfy Cloud**, paste a key from
[platform.comfy.org](https://platform.comfy.org/profile/api-keys). It is kept in `config.json`, which is
gitignored, and DWARP never shows it back — Settings only reports whether one is set. Clear it by saving an
empty field. A render needs an active Comfy subscription.

## Features

- SD 1.5, SD 2.1 and SDXL checkpoints — reads your ComfyUI models folder and sorts checkpoints by family from their headers. SD 2.1 reads the original 768-v / 512 `.ckpt` files (converted once, safely, to fp16 safetensors) and has depth, HED edge and pose ControlNets
- **Embeddings**: drop textual-inversion embeddings into `models/embeddings` and pick one above Style, with its training step; DWARP reads which family each was trained for and lists it in that mode
- **[Custom embeddings](#style--subject-training-with-custom-embeddings)**: *+Create* trains one from 20 to 30 pictures of a style or a subject, on your own GPU, in about a quarter of an hour — a trigger word for any prompt, keyframe, Look or negative. The file it writes is the one A1111 and Forge read
- Style presets, Denoise (how much it repaints), Frame Lock (how tightly later frames hold frame 1's look), Source mix (how much fresh source each frame gets back) and Hold (how tightly it follows the footage) sliders, sampler + schedule (DPM++ 2M / SDE, Euler, Euler a, UniPC, DDIM, Heun, LCM; Karras, exponential, beta, trailing), steps, CFG, lockable seed
- **Prompt travel**: drop keyframes on the clip's timeline, give each its own prompt; the render morphs from one to the next over a Blend of frames
- **Text → Video**: no video needed, in the spirit of [Deforum](https://github.com/deforum-art/deforum-stable-diffusion)'s animation mode. The prompt paints frame 1, a camera move (zoom, rotate, pan) carries every next frame on from the last, prompt keyframes and Live steer it — the camera too: move its sliders while it renders; set a length, aspect and FPS. Denoise paints frame 1 and Frame Lock sets how much later frames keep, so long runs don't overcook
- **3D camera**: switch the camera to 3D and each frame's MiDaS depth lifts it into space — zoom becomes a dolly, plus turn and tilt, with near things passing faster than far ones (Disco Diffusion's 3D mode)
- **Image → Video**: the same, starting from your picture — frame 1 is the image repainted at your Denoise, and ControlNet / DepthDiff can hold its layout while the style comes in
- **Style Mix**: drop a picture and its look steers every frame ([IP-Adapter](https://github.com/tencent-ailab/IP-Adapter)). It is two decks, LEFT and RIGHT, each with its own strength — put a record on each and a crossfader appears between them, mixing the pictures *and* their strengths, so each end of its travel is exactly that deck on its own. Slide it by hand, click a record to send it over there, or press **auto crossfade** and it sets off for the side you are not on, taking the length of time set beside the button (up to 24 seconds, or straight across). Click the other record mid-slide and it turns round from where it got to. All of it works while the render runs — the record on either deck, either strength, the fader and the button all reach the frames still to come, and the bar follows the render's own frame counter rather than a clock, so what you watch is what the frames are doing. SD 1.5 and SDXL
- **LoRAs**: pick one per render from `models/loras` (or your models folder's, in Settings) with a strength; SD 1.5, SD 2.1 and SDXL, kohya / Stability / diffusers layouts
- **Warp or Boil**: carry the paint along the motion for smooth, sticky strokes, or repaint every frame for the boiling look of hand-painted animation
- **ADiff (AnimateDiff)**: a third way next to Warp and Boil (SD 1.5): a motion model paints 16 frames at a time, for smooth, coherent movement. Quality (TemporalDiff for video, AnimateDiff v2 for a picture) or Fast (AnimateLCM, ~2–3× quicker); motion LoRAs and the Camera move a still; Style ref, LoRAs and ControlNet still apply
- **FPS on ones, twos or threes**: render every frame, or every 2nd / 3rd and hold it like hand-drawn animation — half or a third of the render time, and the mp4 still plays at the clip's fps
- **Live**: while a Preview or Render runs, type a prompt and press Enter — the video morphs into it from the frame being rendered, saved as a keyframe
- **[DepthDiff](#depthdiff)**: the source's luma or depth decides where the style repaints, per pixel, with a live preview of the map
- **[Layers](#layers-a-stack-of-sources)**: a stack of sources composited into the frame the model paints — another video, a picture, generated noise, a drawn matte — with blend modes, opacity, blur and luma mattes with their own levels. It previews live in the browser and keeps following the dials while the render runs
- **[Draw](#draw-paint-into-the-frame)**: a WebGL paint canvas over the frame — bristle brushes that streak and run dry, a palette knife, stipple, smudge / liquify / blur, and watercolour and ink that stay wet and keep moving after you lift. Tablet pressure, and strokes that reach a render already running
- **[Pulse](#pulse-a-layer-that-moves-on-a-beat)**: a layer that moves on a beat — static, light, rings, big hard-edged squares and polygons, or thick fractal noise, paced by the clip's own soundtrack, by a BPM you type (with a metronome) or by a track you load. Any layer can take the beat
- **[Sound](#sound)**: a render comes out with the clip's audio on it, and the frames on the stage play with that audio under them — in sync, and while the render is still going
- **[Shape](#shape-a-latent-mask-of-your-own)**: your own mask picture or video as a latent mask — cut-outs, growing shapes, wipes and transitions, with levels, blur, opacity and in / out
- Seed you can drag left / right to step through nearby ones
- **A run is a file.** Every render lands in the day it was made on as the thing it made —
  `renders/20261212/raw-render_3610376655_2955.mp4`, or a `.png` for a run that painted a single frame — and that
  is the whole run. A day is a list of renders you can sort by size, drag onto a timeline and delete in Explorer.
  Everything else a run needs is **inside the file**: the panel you set, the engine's resolved job, the label, the
  rate, the length. So **drop a DWARP picture or video on the page background and the settings that made it come
  back**, the way a ComfyUI PNG carries its workflow — even one you saved somewhere else months ago. Working files
  (the source cut to size, the hint maps, the stack's layers) live in `renders/.work/` while a render runs and go
  when it ends; opening a finished run unpacks its frames back out of its own mp4 in a second. Runs made before
  this was true are folders under `renders/<YYYYMMDD>/<n>/` and still open exactly as they did; `tools/tidy_runs.py`
  moves older ones under their day if you want them tidied (`--dry` first to see what it would do)
- **Frame** renders the frame under the playhead; **Preview** renders 5 frames (every 2nd); **Render** does the trimmed clip. All three render at the chosen Size, so a locked seed starts each on the same picture. Every run fills the stage at the same size
- Source playback with sound, live split view (source / output), a scrubber with clip timecode, live log. While a render runs the playhead stops at the frame being generated — wherever that frame sits in the clip — and moves on as it does
- **Runs strip**: every Frame / Preview / Render, newest first. Click one, then **← →** browse runs and **Delete** twice takes the one on show off the strip (the files stay on disk); **copy settings** puts a run's settings back in the panel — and on an upscale, a smooth or a refine, which are not made by the left panel, it opens the Enhance panel with the settings that run was made with, pointed at the run underneath it
- **download mp4** saves the run, **download gif** saves it as a looping gif to paste somewhere — any run of more than one frame, fitted to 640px, built from the mp4 so the timing is the same
- **All runs**: a grid of every run on disk, hidden ones too, with sizes — filter by Frames / Previews / Renders, select, hide or show, or delete from disk for good (asked first). Deleting
  is instant however many you picked: the folders are moved aside in one go and emptied in the background
- A built-in guide: the **?** button explains every control
- **[Comfy](#comfy-the-one-mode-that-renders-somewhere-else)** (optional, cloud): runs a ComfyUI graph on Comfy Cloud, picked from a Workflow list you can add to. It ships with MiniMax-H3 / Pika H3 Flex: a 5–15 s clip **with sound** from your footage and reference pictures. Needs an API key; everything else in DWARP stays on your own GPU
- **Reverse**: play a finished run backwards, kept as a run of its own (the one it came from is left alone), with that render's settings carried across and its soundtrack reversed too
- **Enhance**: upscale any finished run with your ESRGAN-family models (via [spandrel](https://github.com/chaiNNer-org/spandrel)) and smooth it with [RIFE](https://github.com/hzwer/Practical-RIFE) or [FILM](https://github.com/google-research/frame-interpolation) frame interpolation (FILM downloads on first use)
- **Refine**: a diffusion upscale — render a finished run again (1× for a second pass, or 1.5× / 2× bigger) with a low Denoise and your prompt, held to its frames by a tile ControlNet and carried along by the warp. Big frames are painted in overlapping tiles, so detail comes out at the scale the model was trained at and VRAM stays flat

## Requirements

- Windows 10/11 with an NVIDIA GPU: 8 GB+ VRAM for SD 1.5, 12 GB recommended for SDXL
- ~6 GB of disk for DWARP itself (PyTorch + CUDA), plus your models

## Install

1. Download or clone this repo.
2. Double-click **`install.bat`**. It sets everything up inside the folder: its own Python,
   PyTorch with CUDA, ffmpeg if you don't have it, and the RIFE weights. It asks once where
   your models are. Press Enter to use DWARP's own `models` folder, or paste a ComfyUI `models`
   folder to reuse what you already have.
3. Models download by themselves the first time a render needs them: the default checkpoint of each
   family, the ControlNets, QR Code Monster and the ADiff models, each checked against its SHA-256. The
   panel says beforehand what a first render will fetch and how big it is. To use your own checkpoints,
   or to download ahead of time, see **[models/README.md](models/README.md)**.
4. Double-click **`run.bat`**. DWARP opens at http://localhost:8013.

Re-running `install.bat` is safe: finished steps are skipped. Every download is pinned and
checked against its SHA-256.

**If the install stops with a `401 Unauthorized` fetching the depth model** (`dpt_hybrid-midas`),
a stale Hugging Face login on your machine is being sent on a download that needs none. Clear it and
re-run `install.bat`:

```
.venv\Scripts\huggingface-cli.exe logout
```

(or move `%USERPROFILE%\.cache\huggingface\token` aside). DWARP never needs an HF login — every
model it fetches is public.

## Credits

Based on the work of **Alex Spirin ([Sxela](https://github.com/Sxela))**, who pioneered this technique with [DiscoDiffusion-Warp](https://github.com/Sxela/DiscoDiffusion-Warp), [WarpFusion](https://github.com/Sxela/WarpFusion) and [VibeWarp](https://github.com/Sxela/VibeWarp) ([Patreon](https://www.patreon.com/sxela)). DWARP is an independent re-implementation and contains none of their code.

- [Stable Diffusion](https://github.com/CompVis/stable-diffusion), [ControlNet](https://github.com/lllyasviel/ControlNet) (Lvmin Zhang), [diffusers](https://github.com/huggingface/diffusers), [controlnet_aux](https://github.com/huggingface/controlnet_aux)
- [SD 2.1 ControlNets](https://huggingface.co/thibaud/controlnet-sd21) (thibaud): depth, HED edges and OpenPose
- [OpenPose](https://github.com/CMU-Perceptual-Computing-Lab/openpose) (CMU Perceptual Computing Lab) for the pose hint, via controlnet_aux's body estimator
- Text → Video and its 3D camera follow the animation modes of [Deforum](https://github.com/deforum-art/deforum-stable-diffusion) and [Disco Diffusion](https://github.com/alembics/disco-diffusion); depth by [MiDaS](https://github.com/isl-org/MiDaS)
- [IP-Adapter](https://github.com/tencent-ailab/IP-Adapter) (Tencent AI Lab) and [InstantStyle](https://github.com/instantX-research/InstantStyle) (InstantX) for the style ref
- Refine's tiling follows [Ultimate SD Upscale](https://github.com/Coyote-A/ultimate-upscale-for-automatic1111); tile ControlNets by Lvmin Zhang (SD 1.5) and xinsir (SDXL Union ProMax)
- [RAFT](https://github.com/princeton-vl/RAFT) (Teed & Deng) via torchvision
- [ZipDepth](https://github.com/fabiotosi92/ZipDepth) (Fabio Tosi et al.), the light depth option; inference code as packaged by [ComfyUI-ZipDepth](https://github.com/Hullabalo/ComfyUI-ZipDepth) (Hullabalo)
- ADiff: [AnimateDiff](https://github.com/guoyww/AnimateDiff) (Guo et al.) and its v2 camera LoRAs, [TemporalDiff](https://huggingface.co/CiaraRowles/TemporalDiff) (Ciara Rowles), [AnimateLCM](https://github.com/G-U-N/AnimateLCM) (Fu-Yun Wang et al.); smooth long clips: [FreeNoise](http://haonanqiu.com/projects/FreeNoise.html) (Haonan Qiu et al.), via diffusers
- [RIFE](https://github.com/hzwer/Practical-RIFE) (hzwer); model code vendored from [ComfyUI-Frame-Interpolation](https://github.com/Fannovel16/ComfyUI-Frame-Interpolation) (MIT, see `vendor/LICENSE-rife`)
- [FILM](https://github.com/google-research/frame-interpolation) (Google Research, Reda et al., Apache-2.0); TorchScript port by [dajes](https://github.com/dajes/frame-interpolation-pytorch)
- [spandrel](https://github.com/chaiNNer-org/spandrel) for loading upscale models
- Comfy modes: [Kentskooking](https://github.com/Kentskooking/ComfyUI-MiniMaxH3-Experiment)'s [AnimateDiff LoRAs for MiniMax-H3](https://huggingface.co/kentskooking/MiniMax-H3-AnimateDiff-LoRAs), and the prompt writer's director notes, taken from his node pack unchanged (MIT, `engine/comfy/writer_flf.txt`)
- **[Comfy-DepthDiff](https://github.com/spiritform/Comfy-DepthDiff)** (spiritform) — the luma / depth mask behind DepthDiff, ported from the ComfyUI node
- [Differential Diffusion](https://differential-diffusion.github.io/) (Levin & Fried)
- The wordmark is set in [Alien Block](https://github.com/koci-design/AlienBlock) (OFL, see `vendor/fonts`)
- Page animation: [anime.js](https://animejs.com) by Julian Garnier (MIT, `vendor/anime.min.js`)

## License

MIT — see [LICENSE](LICENSE).
