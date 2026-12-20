/* DWARP paint engine -- WebGL2.

   Why there is an engine at all: the old brush was a 2D canvas replaying a list of strokes at
   whatever size it was asked for. That is a fine way to draw a line and a dead end for anything
   with a character -- a bristle that rakes, paint that runs out as you drag, a colour that picks
   up what it is pulled through. All of those want the canvas itself to be the state, on the GPU,
   where a thousand stamps a second cost nothing.

   So: ONE paint buffer, held at RENDER size, and the square you draw in is a scaled view of it.
   There is no replay at a second resolution to disagree with the first, and the pair the stack
   reads (paint + matte) is that buffer read straight back -- which is what keeps a drawing
   breaking down into frame-by-frame output exactly as it did before.

   The buffer is RGBA8 with PREMULTIPLIED alpha. Premultiplied is what makes "paint over paint"
   one blendFunc instead of a shader that has to know what is underneath, and it is what the
   browser wants from a canvas it composites over the picture below. Straight colour goes in, the
   stamp shader multiplies, and pair() divides it back out at the end.

   ORIENTATION, the thing that bites: the buffer is stored right side up in GL's terms, so the
   view blits with no flip and readPixels comes back bottom-first. Every place that counts rows
   says which way it is counting.

   Strokes are still recorded, though undo is snapshot-based. Not for drawing -- for rebuild:
   "use settings" restores a drawing whose webp files may be long gone, and a log of stamps can be
   replayed where a bag of pixels cannot.
*/
(function () {
  'use strict';

  // ------------------------------------------------------------------ brushes
  // A tool is a bag of numbers, not a branch -- every one of these runs the same stamp path, and
  // what makes a knife a knife is flow 0.22 against mix 0.88 and drag 1.7: it moves far more paint
  // than it lays down.
  //   hard      0 = the edge fades over the whole radius, 1 = a disc with a cut edge
  //   flow      alpha laid per stamp, before falloff
  //   spacing   gap between stamps, in radii; small is smooth and costs more
  //   speedW    how much a fast stroke runs thin, the way a real brush lifts as it accelerates
  //   mix       how strongly the paint takes up the colour it is dragged through
  //   drag      how far behind itself it reads that colour -- this is what smears
  //   grain     canvas-locked noise bitten out of the stamp, so it reads as tooth
  //   hairs     bristles raked across the width, fixed for the stroke; 0 = one round stamp
  //   spread    how far the outer bristles sit from the middle, in radii
  //   jitter    per-bristle colour wobble, so the rake is not one flat tone
  //   thirst    how fast the load runs out, in brush widths travelled
  //   wander    how much each bristle waves along the stroke
  //   scatter   dabs thrown loose in a disc instead of raked in a line -- this is stipple
  //   smudge    1 = lay nothing where there is nothing: the mark only MOVES paint around
  //   lng       the stamp's length ALONG the travel, in radii. 1 is round; 0.16 is a chisel bar
  //             held across the stroke, which is what a flat brush or a knife actually leaves
  //   square    0 = a round stamp, 1 = a square one. A chisel has corners; a bristle has not
  //   hairR     bristle radius in radii; 0 works it out from the gap between them
  //   hairL     how far a bristle is drawn out ALONG the travel -- a hair leaves a streak, and
  //             round dabs in a row leave rungs
  //   wet       1 = the stroke lands in the WET layer, which goes on moving after you lift:
  //             it creeps, runs downhill and dries into the paint. This is watercolour.
  //   spread    how far wet paint creeps each frame, in texels
  //   dryRate   what fraction of the wet stays wet each frame -- below 1 it dries
  //   run       downhill bias on the creep, which is what makes a run run
  //   rim       how much pigment gathers at the drying edge: the dark ring watercolour leaves
  //   warp      0 = the whole stamp reads from the same place behind it, 1 = each pixel reads by
  //             its own share of the falloff, so the middle pushes hard and the rim not at all.
  //             That taper is the difference between a shove and a warp
  //   soften    radius in pixels of the extra taps averaged in -- a blur, not a move
  //   curl      how hard the wet layer is pushed along a curl-noise field. Spreading alone only
  //             makes a blot bigger; it is the curl that makes ink in water billow and trail
  //   swirl     the scale of that field: small is wide slow rolls, large is fine tendrils
  //   fixed     1 = the stamp is HELD at one angle instead of turning to follow the stroke. A
  //             bristle brush wants to follow; a blade does not -- a held knife meets the paint
  //             at the attitude your wrist is at, and the same attitude all the way round a curve
  //   tilt      that angle, in degrees
  //   skip      how much each bristle BREAKS CONTACT as it travels. A dry brush does not draw a
  //             line, it draws a line with holes in it, and the holes are what the eye reads as
  //             dry. Each hair keeps its own rhythm, so the gaps never line up into stripes
  // A dial is [key, label, min, max, step] and may carry a sixth number, the CURVE of its travel.
  // Above 1 the low end gets more of the slider: for anything whose effect is all spent in the
  // first fifth of its range -- a bleed, a blur -- that is the difference between a dial and a
  // switch. The value is unchanged by it; only how far the thumb moves to reach it.
  //   bite      how hard pressure drives the load. The alpha laid is flow * pressure^bite, so 1 is
  //             proportional and higher means a light hand stays light while a leaning one piles
  //             it on -- the whole RANGE of the stroke, not its top end, which is always flow
  var BASE = {
    size: 28, hard: 0.50, flow: 0.40, spacing: 0.06, speedW: 0.30, mix: 0, drag: 0,
    grain: 0, hairs: 0, spread: 0.95, jitter: 0, thirst: 0, wander: 0, scatter: 0, smudge: 0,
    lng: 1, square: 0, hairR: 0, hairL: 1,
    wet: 0, spread: 1.5, dryRate: 0.985, run: 0.3, rim: 0.45, warp: 0, soften: 0,
    curl: 0, swirl: 1, fixed: 0, tilt: 45, bite: 1.2, skip: 0,
  };
  // Smooth 1-D noise, for things that vary along a stroke. A sine would do it in one line and is
  // exactly what not to use: anything periodic reads as a pattern, and the eye finds a pattern in
  // a brush mark instantly.
  function nz1(x) {
    var i = Math.floor(x), f = x - i;
    f = f * f * (3 - 2 * f);
    var a = Math.sin(i * 127.1) * 43758.5453, b = Math.sin((i + 1) * 127.1) * 43758.5453;
    a -= Math.floor(a); b -= Math.floor(b);
    return a + (b - a) * f;
  }
  // What the tool is before a style says otherwise.
  var TOOLS = {
    paint: { size: 44, spacing: 0.035, speedW: 0.30 },
    brush: { size: 28, spacing: 0.070, speedW: 0.50 },
    pen:   { size: 6,  spacing: 0.050, speedW: 0.25, hard: 0.90, flow: 1 },
    erase: { size: 48, spacing: 0.060, speedW: 0.00, hard: 0.55, flow: 1 },
    smear: { size: 60, spacing: 0.100, speedW: 0.00, hard: 0.22, flow: 0.6, mix: 1, smudge: 1 },
    fill:  { size: 0 },
  };
  // The styles under each tool, in the order they are offered; the first is what you get. `dials`
  // are the numbers that style puts on the page -- [key, label, min, max, step] -- and a dial is
  // always literally one of the parameters above, never a second thing layered over it.
  var STYLES = {
    paint: [
      // The rake, and the only one that should look like one: separate hairs, each drawn out
      // along the stroke so it leaves a streak instead of a row of rungs.
      { k: 'dry', label: 'dry',
        set: { hairs: 18, spread: 0.95, hairL: 1.7, flow: 0.45, thirst: 0.18, grain: 0.30,
               hard: 0.42, mix: 0.45, drag: 0.60, wander: 0.10, jitter: 0.10, spacing: 0.020,
               skip: 0.38 },
        dials: [['skip', 'Break', 0, 1, 0.01], ['thirst', 'Dry out', 0, 1, 0.01],
                ['grain', 'Tooth', 0, 1, 0.01]] },
      // A loaded brush does not show its bristles. Five fat overlapping hairs give the uneven
      // ridges of thick paint without the comb.
      { k: 'oil', label: 'oil',
        set: { hairs: 5, spread: 0.55, hairR: 0.55, hairL: 1.2, flow: 0.80, thirst: 0.03,
               grain: 0.10, hard: 0.55, mix: 0.62, drag: 1.10, wander: 0.10, jitter: 0.18,
               spacing: 0.020 },
        dials: [['mix', 'Mix', 0, 1, 0.01], ['drag', 'Smear', 0, 2.5, 0.05]] },
      // The wet one: it creeps into the paper, runs downhill and dries with the dark ring at its
      // edge. Loaded, though -- at full pressure it lays real pigment, the way ink does, rather
      // than a wash it could never get past. What made it pale was not the water: flow 0.11 with
      // nearly half the ground mixed back in, so the harder you pressed the more of the paper you
      // got. The wetness is untouched (bleed, run, rim, the drying), and Load takes it back down
      // to a wash. Light pressure is still a wash either way -- that is what pressure is for.
      { k: 'water', label: 'water',
        set: { hairs: 0, lng: 1, square: 0, hard: 0.02, flow: 0.16, mix: 0.22, drag: 0.35,
               grain: 0.18, spacing: 0.060, speedW: 0.10,
               wet: 1, spread: 1.1, dryRate: 0.984, run: 0.25, rim: 0.55 },
        dials: [['spread', 'Bleed', 0, 4, 0.05, 2], ['run', 'Drip', 0, 2.5, 0.05],
                ['flow', 'Load', 0.05, 1, 0.01]] },
      // Ink in water. Almost nothing is laid down and what is goes on being stirred: it blooms
      // outward, and a curl-noise field drags it into the tendrils that make it read as water
      // rather than as a stain. It stays live for the best part of ten seconds.
      // Loaded, with the hand deciding how much of it arrives: bite 2 squares the pressure, so a
      // light pass is still a breath of ink in water and a leaning one goes down black and thick.
      // Both ends had been crushed into the same thin wash by a flow of 0.16.
      { k: 'ink', label: 'ink',
        set: { hairs: 0, lng: 1, square: 0, hard: 0.02, flow: 0.30, mix: 0.20, drag: 0.25,
               grain: 0.10, spacing: 0.080, speedW: 0.05, bite: 1.5,
               wet: 1, spread: 2.4, dryRate: 0.995, run: 0.05, rim: 0.10, curl: 3.2, swirl: 1 },
        dials: [['curl', 'Billow', 0, 8, 0.1], ['spread', 'Bloom', 0, 5, 0.05, 2],
                ['flow', 'Load', 0.05, 1, 0.01]] },
      // A palette knife: a hard straight blade that carries very little paint and moves a lot.
      // HELD, not steered. Turning the blade to follow the stroke is what a bristle brush does,
      // and on a knife it is wrong twice over: a real one keeps the attitude your wrist is at, and
      // a square-cornered bar that swivels throws a ragged flare at every change of direction --
      // the corner sweeps through paint the last stamp did not cover. One angle, and a curve comes
      // out the way a calligraphy nib draws one: fat across the blade, thin along it.
      { k: 'knife', label: 'knife',
        set: { hairs: 0, lng: 0.18, square: 0.95, hard: 0.92, flow: 0.22, mix: 0.88, drag: 1.70,
               grain: 0.03, spacing: 0.060, speedW: 0.10, fixed: 1, tilt: 45 },
        dials: [['tilt', 'Angle', 0, 180, 1], ['drag', 'Smear', 0, 3, 0.05],
                ['flow', 'Load', 0, 1, 0.01]] },
      // Dabs thrown loose in a disc. A dab is a DAB: at full pressure it lands solid, because a
      // preset that cannot reach the colour you picked is a preset with a ceiling -- flow 0.55
      // against a soft rim and a quarter of the ground mixed in could only ever make grey. Load
      // is the dial for wanting it lighter, the same one the knife has.
      { k: 'stipple', label: 'stipple',
        set: { hairs: 14, spread: 1.00, hairL: 1, flow: 1.00, thirst: 0.00, grain: 0.32,
               hard: 0.72, mix: 0.08, drag: 0.00, scatter: 1.00, jitter: 0.12, spacing: 0.55,
               speedW: 0 },
        dials: [['scatter', 'Scatter', 0.1, 2.5, 0.05], ['spacing', 'Gap', 0.1, 1.5, 0.05],
                ['flow', 'Load', 0.1, 1, 0.01]] },
    ],
    brush: [
      { k: 'soft', label: 'soft', set: { hard: 0.18, flow: 0.24, mix: 0.20, grain: 0.10, drag: 0.30 },
        dials: [['hard', 'Edge', 0, 1, 0.01], ['mix', 'Mix', 0, 1, 0.01]] },
      { k: 'marker', label: 'marker', set: { hard: 0.72, flow: 0.55, mix: 0.05, grain: 0, drag: 0.10, speedW: 0.15 },
        dials: [['flow', 'Flow', 0.05, 1, 0.01]] },
      { k: 'air', label: 'air', set: { hard: 0.02, flow: 0.05, mix: 0, grain: 0.45, drag: 0, speedW: 0, spacing: 0.05 },
        dials: [['flow', 'Flow', 0.01, 0.3, 0.01], ['grain', 'Speckle', 0, 1, 0.01]] },
    ],
    pen: [
      { k: 'fine', label: 'fine', set: { hard: 0.90, flow: 1, speedW: 0.25 }, dials: [] },
      { k: 'liner', label: 'liner', set: { hard: 0.95, flow: 1, speedW: 0 }, dials: [] },
    ],
    erase: [
      { k: 'soft', label: 'soft', set: { hard: 0.30 }, dials: [] },
      { k: 'hard', label: 'hard', set: { hard: 0.92 }, dials: [] },
    ],
    // Moving paint that is already down is not painting, so these are not paint brushes. None
    // of them lays a colour of its own: each reads what is under it and puts it somewhere else.
    smear: [
      { k: 'smudge', label: 'smudge',
        set: { hard: 0.22, flow: 0.60, drag: 1.40, warp: 0, spacing: 0.100 },
        dials: [['drag', 'Pull', 0, 3, 0.05], ['flow', 'Strength', 0.05, 1, 0.01]] },
      { k: 'liquify', label: 'liquify',
        set: { hard: 0.04, flow: 1.00, drag: 2.60, warp: 1, spacing: 0.060 },
        dials: [['drag', 'Push', 0, 5, 0.05], ['flow', 'Strength', 0.05, 1, 0.01]] },
      // Water, not paint. It takes its colour from whatever it is dragged over (mix 1) and lays
      // nothing where there is nothing (smudge 1), into the WET layer -- so the mark you wetted
      // stays where it is and its colour runs off the bottom of it. This is how you get a drip in
      // the colour of a stroke you made an hour ago.
      { k: 'drip', label: 'drip',
        set: { hard: 0.10, flow: 0.50, mix: 1, smudge: 1, drag: 0, warp: 0, soften: 0,
               grain: 0, spacing: 0.090, speedW: 0,
               wet: 1, spread: 0.9, dryRate: 0.992, run: 1.60, rim: 0.15 },
        dials: [['run', 'Drip', 0, 2.5, 0.05], ['spread', 'Bleed', 0, 3, 0.05, 2]] },
      { k: 'blur', label: 'blur',
        set: { hard: 0.10, flow: 0.50, drag: 0, warp: 0, soften: 2.5, spacing: 0.120 },
        dials: [['soften', 'Amount', 0.5, 10, 0.1], ['flow', 'Strength', 0.05, 1, 0.01]] },
    ],
    fill: [],
  };
  function styleList(tool) { return STYLES[tool] || []; }
  function styleDef(tool, k) {
    var l = styleList(tool);
    for (var i = 0; i < l.length; i++) if (l[i].k === k) return l[i];
    return l[0] || null;
  }
  // tool + style + whatever the dials have been moved to. The first two are cached; the dials are
  // folded on top, and only over keys the engine actually has.
  var specCache = {};
  function spec(tool, style, dials) {
    var key = tool + '|' + style;
    var base = specCache[key];
    if (!base) {
      var st = styleDef(tool, style);
      base = specCache[key] = Object.assign({}, BASE, TOOLS[tool] || {}, st ? st.set : {});
    }
    if (!dials) return base;
    var out = Object.assign({}, base), k;
    for (k in dials) if (dials[k] != null && Object.prototype.hasOwnProperty.call(BASE, k)) out[k] = +dials[k];
    return out;
  }

  // ------------------------------------------------------------------ shaders
  var STAMP_VS = `#version 300 es
precision highp float;
in vec2 a_corner;
in vec2 i_pos;
in float i_rad;
in float i_lng;
in float i_ang;
in vec4 i_col;
in float i_seed;
out vec2 v_uv;
out vec4 v_col;
out float v_seed;
uniform vec2 u_res;
void main() {
  // The stamp is an oriented box: i_lng along the way the stroke is going, i_rad across it. Round
  // when they match, a chisel held square to the stroke when lng is small.
  vec2 c = vec2(a_corner.x * i_lng, a_corner.y * i_rad);
  float ca = cos(i_ang), sa = sin(i_ang);
  vec2 p = i_pos + vec2(c.x * ca - c.y * sa, c.x * sa + c.y * ca);
  // p is in picture pixels, y down. The buffer is stored right side up, hence the flip here.
  gl_Position = vec4(p.x / u_res.x * 2.0 - 1.0, 1.0 - p.y / u_res.y * 2.0, 0.0, 1.0);
  v_uv = a_corner;
  v_col = i_col;
  v_seed = i_seed;
}`;

  var STAMP_FS = `#version 300 es
precision highp float;
in vec2 v_uv;
in vec4 v_col;
in float v_seed;
out vec4 o_col;
uniform float u_hard;
uniform float u_grain;
uniform float u_erase;
uniform float u_square;
uniform float u_mix;
uniform float u_warp;
uniform float u_soft;
uniform float u_smudge;
uniform vec2 u_res;
uniform vec2 u_drag;
uniform sampler2D u_under;
float hash(vec2 p) {
  return fract(sin(dot(p, vec2(127.1, 311.7))) * 43758.5453123);
}
float vnoise(vec2 p) {
  vec2 i = floor(p), f = p - i;
  f = f * f * (3.0 - 2.0 * f);
  return mix(mix(hash(i), hash(i + vec2(1.0, 0.0)), f.x),
             mix(hash(i + vec2(0.0, 1.0)), hash(i + vec2(1.0, 1.0)), f.x), f.y);
}
void main() {
  // Round or square, or anywhere between: a bristle fades off in every direction, a knife has
  // corners and a straight edge.
  vec2 q = abs(v_uv);
  float d = mix(length(v_uv), max(q.x, q.y), u_square);
  if (d > 1.0) discard;
  // 1 inside the hard core, 0 at the rim: hard near 1 cuts a disc, near 0 fades the whole way.
  // Written as 1 - smoothstep rather than smoothstep with its edges swapped, which GLSL leaves
  // undefined -- it happens to work on most drivers, and that is not a thing to rely on.
  float a = 1.0 - smoothstep(clamp(u_hard, 0.0, 0.99), 1.0, d);
  if (u_grain > 0.0) {
    // PAPER TOOTH. This did almost nothing, for two reasons. It was per-pixel white noise, which
    // at any size averages out to a flat dimming -- paper has a weave, not static. And it was
    // seeded per STAMP (v_seed), so every dab scrambled it afresh and going over the same place
    // twice could not hit the same tooth, which is the only way a texture builds. Now: value
    // noise at two scales, locked to the canvas, and it is a THRESHOLD rather than a dimmer --
    // where the paper dips the brush misses it entirely, which is what makes a dry mark broken
    // instead of pale.
    vec2 g0 = gl_FragCoord.xy;
    float g = vnoise(g0 * 0.09) * 0.62 + vnoise(g0 * 0.27) * 0.38;
    float dip = 1.0 - smoothstep(0.30, 0.72, g);     // 1 in the hollows of the weave
    // The tooth RESISTS the brush, it does not forbid it. Locked to the canvas it has to be, or
    // a texture could never build in the same places twice -- but as an absolute mask the hollows
    // were holes nothing could ever reach, however hard you pressed or how many passes you made,
    // and that is not paper, that is a stencil. So how deep it bites depends on how loaded the
    // stamp is: a dry touch skips across the top of the weave, a full one presses into it. And it
    // never bites the whole way, so even a light hand fills the hollows eventually.
    float bite = u_grain * 0.92 * (1.0 - 0.75 * smoothstep(0.20, 0.95, v_col.a));
    a *= 1.0 - bite * dip;
  }
  float fall = a;                 // the stamp's own shape, before the brush's weight
  a *= v_col.a;
  if (a <= 0.002) discard;
  vec3 col = v_col.rgb;
  if (u_mix > 0.0) {
    // The colour the brush is being dragged through, read from a copy taken before this batch.
    // Reading BEHIND the stamp is what carries paint forward instead of tinting it in place, and
    // scaling that read by the falloff is what turns a flat shove into a warp.
    vec2 at = (gl_FragCoord.xy + u_drag * mix(1.0, fall, u_warp)) / u_res;
    vec4 dst = texture(u_under, at);
    if (u_soft > 0.0) {
      vec2 rr = vec2(u_soft) / u_res;
      dst = (dst + texture(u_under, at + vec2(rr.x, 0.0)) + texture(u_under, at - vec2(rr.x, 0.0))
                 + texture(u_under, at + vec2(0.0, rr.y)) + texture(u_under, at - vec2(0.0, rr.y))) * 0.2;
    }
    float cover = clamp(dst.a, 0.0, 1.0);
    if (dst.a > 0.004) col = mix(col, dst.rgb / dst.a, u_mix * cover);
    // A smudge adds nothing of its own: over bare canvas it must leave bare canvas, or dragging
    // off the edge of a mark would trail the colour chip behind it.
    a *= mix(1.0, cover, u_smudge);
    if (a <= 0.002) discard;
  }
  // The eraser writes nothing and takes alpha away; blendFunc(ZERO, ONE_MINUS_SRC_ALPHA) does it.
  o_col = u_erase > 0.5 ? vec4(0.0, 0.0, 0.0, a) : vec4(col * a, a);
}`;

  var BLIT_VS = `#version 300 es
precision highp float;
in vec2 a_corner;
out vec2 v_uv;
uniform float u_flip;
void main() {
  float y = a_corner.y * 0.5 + 0.5;
  v_uv = vec2(a_corner.x * 0.5 + 0.5, mix(y, 1.0 - y, u_flip));
  gl_Position = vec4(a_corner, 0.0, 1.0);
}`;

  // One step of a wet layer settling: creep outward along a noise-warped offset so the edge
  // goes fibrous rather than merely blurred, drift downhill, lose a little to the air, and let
  // pigment gather where it is drying thin -- which is the dark ring watercolour always leaves.
  var WET_FS = `#version 300 es
precision highp float;
in vec2 v_uv;
out vec4 o_col;
uniform sampler2D u_src;
uniform vec2 u_texel;
uniform float u_spread;
uniform float u_dry;
uniform float u_run;
uniform float u_rim;
uniform float u_curl;
uniform float u_swirl;
uniform float u_time;
uniform float u_wet;
float hash(vec2 p) {
  return fract(sin(dot(p, vec2(127.1, 311.7))) * 43758.5453123);
}
float vnoise(vec2 p) {
  vec2 i = floor(p), f = p - i;
  f = f * f * (3.0 - 2.0 * f);
  return mix(mix(hash(i), hash(i + vec2(1.0, 0.0)), f.x),
             mix(hash(i + vec2(0.0, 1.0)), hash(i + vec2(1.0, 1.0)), f.x), f.y);
}
// The curl of a noise field: divergence free, so it stirs the ink without pumping it away or
// piling it up. This is the whole difference between a blot spreading and ink billowing.
vec2 curlAt(vec2 p) {
  const float e = 0.4;
  return vec2(vnoise(p + vec2(0.0, e)) - vnoise(p - vec2(0.0, e)),
              vnoise(p - vec2(e, 0.0)) - vnoise(p + vec2(e, 0.0)));
}
// How much of a pixel is free to run, and how fast its column is running. Both are asked about
// the pixel the paint is LEAVING, never the one it arrives at: that is what makes what leaves me
// exactly what arrives below me, however random the two get.
//
// GO and KEEP are different numbers on purpose, and that is what makes a drip long. One threshold
// did both jobs and could not: high enough that a pool had to build before it went, and so high
// that the run laid that much down again on every pixel it crossed -- the head was bled dry in a
// few dozen pixels. Now paint has to reach GO to start moving at all (pooling under a held brush,
// going only once there is enough of it), and once moving it leaves only KEEP behind, so a bead
// keeps most of itself and travels.
// It also matters what it is running INTO. Paint goes readily into paper that is already damp and
// resists pushing into dry -- surface tension at the advancing tip -- so a run does not simply
// extend at a flat front: it piles up just behind the frontier, which is the bead a real drip
// carries at its bottom, darker than the tail it leaves behind.
// Both sides of a transfer ask this about the same PAIR of pixels, so it stays conserved: what I
// shed into the one below me is what it works out it gained from me.
float freeAt(float src, float dst) {
  const float GO = 0.34, KEEP = 0.11;
  float into = 0.30 + 0.70 * smoothstep(0.0, 0.14, dst);
  // Heavier goes faster. A bead gathers mass as it runs, that mass pulls harder, and it leaves
  // the thin stuff behind -- which is the whole look of gravity: nothing much happens, then one
  // run gets away. A thin film barely moves however long you wait.
  float heavy = 0.55 + 1.05 * smoothstep(0.18, 0.80, src);
  return smoothstep(GO - 0.14, GO, src) * max(0.0, src - KEEP) * into * heavy;
}
// A column's speed, and it is not one number: the lane is slow or fast (squared, so most lanes
// are slow and a few run away), and along its length a slow noise makes it stall and surge. Real
// drips do not arrive in a row at the same speed, and a curtain that does reads as a comb.
float rateAt(vec2 px) {
  // The lane is a SMOOTH field across x, not a row of six-pixel buckets. A bucket hands every
  // column in it one speed and its neighbour another, and those seams are what made the runs a
  // picket fence: straight sides, and a flat bottom where a whole bucket stopped at once. Two
  // octaves, so a wide lane carries narrower ones inside it.
  float lane = vnoise(vec2(px.x * 0.055, 3.7)) * 0.75 + vnoise(vec2(px.x * 0.17, 9.1)) * 0.25;
  float along = vnoise(vec2(px.x * 0.02, px.y * 0.012));   // and it stalls and surges on the way
  return min(0.9, u_run * (0.20 + 1.5 * lane * lane) * (0.45 + 1.1 * along)
                  * 0.09 * (0.35 + 0.65 * u_wet));
}
void main() {
  vec2 t = u_texel * u_spread;
  vec2 cell = floor(gl_FragCoord.xy * 0.5);
  vec2 w = vec2(hash(cell) - 0.5, (hash(cell + 7.3) - 0.5) * 0.5) * t * 2.0;
  if (u_curl > 0.0) {
    vec2 f = gl_FragCoord.xy * u_swirl * 0.016 + vec2(u_time * 0.05, u_time * 0.03);
    w += (curlAt(f) + curlAt(f * 2.7) * 0.5) * t * u_curl * 3.0;
  }
  // THE BLEED: even in every direction, because that is what a bleed is. Gravity used to be
  // folded in here as a lean on these weights, and that was the mistake -- a weighted gather
  // TRANSPORTS the whole field, so a blot under the brush did not run, it travelled, and left
  // nothing where the brush was. It looked like paint falling in front of the canvas rather than
  // running down it. Gravity is a separate thing below, and it is a flux, not a lean.
  vec4 c = texture(u_src, v_uv + w) * 0.40
         + texture(u_src, v_uv + vec2(t.x, 0.0)) * 0.15
         + texture(u_src, v_uv - vec2(t.x, 0.0)) * 0.15
         + texture(u_src, v_uv + vec2(0.0, t.y)) * 0.15
         + texture(u_src, v_uv - vec2(0.0, t.y)) * 0.15;
  // GRAVITY -- watercolour on a canvas someone has tilted. Paper HOLDS paint: only what it cannot
  // hold is free to go, and that is the whole difference between a run and a landslide. So this
  // moves the excess over HOLD and nothing else, down two pixels a tick:
  //   the source keeps its mark   it sheds only its surplus, and a stain stays where the brush was
  //   a run leaves a trail        every pixel it crosses keeps HOLD's worth on the way past
  //   it has to build first       below HOLD nothing moves at all, so paint pools under a brush
  //                               held still and only goes once there is enough of it -- which is
  //                               the "eventually" of a drip, with no timer anywhere
  //   it is not a sheet           the rate is drawn per 6 px column, so neighbours run at
  //                               different speeds and one gets ahead: that difference is a finger
  //   it arrests as it dries      (u_wet) fastest as it lands, stopping as the water goes
  // What leaves me is exactly what arrives below me -- same column, same rate -- so the paint is
  // moved and never made. The buffer counts rows up, so +y is ABOVE in the picture.
  if (u_run > 0.0) {
    vec4 up = texture(u_src, v_uv + u_texel * vec2(0.0, 2.0));
    vec4 me = texture(u_src, v_uv);
    vec4 dn = texture(u_src, v_uv - u_texel * vec2(0.0, 2.0));
    float gain = freeAt(up.a, me.a) * rateAt(gl_FragCoord.xy + vec2(0.0, 2.0));
    float shed = freeAt(me.a, dn.a) * rateAt(gl_FragCoord.xy);
    c += up * (gain / max(up.a, 0.002)) - me * (shed / max(me.a, 0.002));
  }
  c *= u_dry;
  // THE RIM: the dark edge watercolour leaves, where pigment piles up as the water evaporates
  // inward. The buffer is premultiplied, so scaling all four channels together means "more
  // pigment, the same colour" -- but only while nothing clips. Unclamped it did not darken a
  // yellow, it turned it orange: red reached 1 and stopped there while green and alpha carried
  // on, and the colour divided back out of a premultiplied pixel is rgb/a. So the boost is held
  // to what keeps the pixel inside opaque, where every channel still rises together.
  if (u_rim > 0.0 && c.a > 0.004) {
    float k = 1.0 + u_rim * (1.0 - smoothstep(0.0, 0.45, c.a));
    c *= min(k, 1.0 / max(c.a, 0.004));
  }
  o_col = clamp(c, 0.0, 1.0);
}`;

  var BLIT_FS = `#version 300 es
precision highp float;
in vec2 v_uv;
out vec4 o_col;
uniform sampler2D u_src;
void main() { o_col = texture(u_src, v_uv); }`;

  // ------------------------------------------------------------------ state
  var gl = null, view = null;              // the visible canvas IS the GL canvas
  var W = 0, H = 0;                        // buffer size = render size
  var progStamp = null, progBlit = null;
  var vaoStamp = null, vaoBlit = null, quadBuf = null, instBuf = null;
  var paintTex = null, paintFbo = null, underTex = null, underFbo = null;
  var progWet = null;
  var wetTex = null, wetFbo = null, wet2Tex = null, wet2Fbo = null;
  var wetOn = false, wetLife = 0, wetFull = 1, wetB = null, raf = 0, wetAt = 0;
  var inst = new Float32Array(0), instN = 0, instCap = 0;
  var undos = [], redos = [], SNAP_MAX = 14;    // whole-buffer snapshots, as textures
  var marks = 0;                                // has anything been drawn at all
  var log = [];                                 // the stroke record, for rebuild
  var cur = null;                               // the stroke in hand
  var failed = false;

  function ok() { return !!gl && !failed && !!paintTex; }

  function shader(type, src) {
    var s = gl.createShader(type);
    gl.shaderSource(s, src); gl.compileShader(s);
    if (!gl.getShaderParameter(s, gl.COMPILE_STATUS)) throw new Error(gl.getShaderInfoLog(s) || 'shader');
    return s;
  }
  function program(vs, fs) {
    var p = gl.createProgram();
    gl.attachShader(p, shader(gl.VERTEX_SHADER, vs));
    gl.attachShader(p, shader(gl.FRAGMENT_SHADER, fs));
    // Every program takes the quad corner in slot 0, so one VAO serves all of them.
    gl.bindAttribLocation(p, 0, 'a_corner');
    gl.linkProgram(p);
    if (!gl.getProgramParameter(p, gl.LINK_STATUS)) throw new Error(gl.getProgramInfoLog(p) || 'link');
    return p;
  }
  function texture(w, h) {
    var t = gl.createTexture();
    gl.bindTexture(gl.TEXTURE_2D, t);
    gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA8, w, h, 0, gl.RGBA, gl.UNSIGNED_BYTE, null);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
    return t;
  }
  function framebuffer(t) {
    var f = gl.createFramebuffer();
    gl.bindFramebuffer(gl.FRAMEBUFFER, f);
    gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, t, 0);
    return f;
  }

  // The canvas, and the buffer behind it. Called whenever the render size changes; what was drawn
  // is scaled into the new buffer rather than thrown away.
  function open(canvas, w, h) {
    w = Math.max(8, w | 0); h = Math.max(8, h | 0);
    if (!gl) {
      view = canvas;
      gl = canvas.getContext('webgl2', {
        alpha: true, premultipliedAlpha: true, antialias: false,
        depth: false, stencil: false, preserveDrawingBuffer: false,
      });
      if (!gl) { failed = true; return false; }
      try { build(); } catch (err) { failed = true; console.warn('paint: ' + err.message); return false; }
    }
    if (failed) return false;
    view = canvas;
    if (w === W && h === H && paintTex) return true;
    bake();
    var had = (W && H && paintTex && marks) ? grab() : null;
    W = w; H = h;
    view.width = W; view.height = H;
    if (paintTex) { gl.deleteTexture(paintTex); gl.deleteFramebuffer(paintFbo); }
    if (underTex) { gl.deleteTexture(underTex); gl.deleteFramebuffer(underFbo); }
    if (wetTex) { gl.deleteTexture(wetTex); gl.deleteFramebuffer(wetFbo);
                  gl.deleteTexture(wet2Tex); gl.deleteFramebuffer(wet2Fbo); }
    paintTex = texture(W, H); paintFbo = framebuffer(paintTex);
    underTex = texture(W, H); underFbo = framebuffer(underTex);
    wetTex = texture(W, H); wetFbo = framebuffer(wetTex);
    wet2Tex = texture(W, H); wet2Fbo = framebuffer(wet2Tex);
    wetOn = false; wetLife = 0;
    clearFbo(wetFbo); clearFbo(paintFbo);
    drop(undos); drop(redos);
    if (had) { blit(had, paintFbo, false); gl.deleteTexture(had); }   // LINEAR does the scaling
    present();
    return true;
  }

  function build() {
    progStamp = program(STAMP_VS, STAMP_FS);
    progBlit = program(BLIT_VS, BLIT_FS);
    progWet = program(BLIT_VS, WET_FS);
    quadBuf = gl.createBuffer();
    gl.bindBuffer(gl.ARRAY_BUFFER, quadBuf);
    gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 1, -1, -1, 1, 1, 1]), gl.STATIC_DRAW);
    instBuf = gl.createBuffer();

    vaoBlit = gl.createVertexArray();
    gl.bindVertexArray(vaoBlit);
    gl.bindBuffer(gl.ARRAY_BUFFER, quadBuf);
    var bc = gl.getAttribLocation(progBlit, 'a_corner');
    gl.enableVertexAttribArray(bc);
    gl.vertexAttribPointer(bc, 2, gl.FLOAT, false, 0, 0);

    vaoStamp = gl.createVertexArray();
    gl.bindVertexArray(vaoStamp);
    gl.bindBuffer(gl.ARRAY_BUFFER, quadBuf);
    var sc = gl.getAttribLocation(progStamp, 'a_corner');
    gl.enableVertexAttribArray(sc);
    gl.vertexAttribPointer(sc, 2, gl.FLOAT, false, 0, 0);
    // one instance = x, y, across, along, angle, r, g, b, a, seed
    gl.bindBuffer(gl.ARRAY_BUFFER, instBuf);
    [['i_pos', 2, 0], ['i_rad', 1, 8], ['i_lng', 1, 12], ['i_ang', 1, 16],
     ['i_col', 4, 20], ['i_seed', 1, 36]].forEach(function (a) {
      var loc = gl.getAttribLocation(progStamp, a[0]);
      if (loc < 0) return;
      gl.enableVertexAttribArray(loc);
      gl.vertexAttribPointer(loc, a[1], gl.FLOAT, false, 40, a[2]);
      gl.vertexAttribDivisor(loc, 1);
    });
    gl.bindVertexArray(null);
  }

  function drop(list) { list.forEach(function (s) { gl.deleteTexture(s.t); }); list.length = 0; }

  function clearFbo(f) {
    gl.bindFramebuffer(gl.FRAMEBUFFER, f);
    gl.viewport(0, 0, W, H);
    gl.disable(gl.BLEND);
    gl.clearColor(0, 0, 0, 0);
    gl.clear(gl.COLOR_BUFFER_BIT);
  }

  // Texture -> framebuffer with nothing in the way. u_flip is for the one case that needs it: a
  // picture loaded off disk, which counts its rows the other way.
  function blit(srcTex, dstFbo, flip, over) {
    gl.bindFramebuffer(gl.FRAMEBUFFER, dstFbo || null);
    gl.viewport(0, 0, dstFbo ? W : view.width, dstFbo ? H : view.height);
    if (over) { gl.enable(gl.BLEND); gl.blendEquation(gl.FUNC_ADD); gl.blendFunc(gl.ONE, gl.ONE_MINUS_SRC_ALPHA); }
    else gl.disable(gl.BLEND);
    gl.useProgram(progBlit);
    gl.uniform1f(gl.getUniformLocation(progBlit, 'u_flip'), flip ? 1 : 0);
    gl.activeTexture(gl.TEXTURE0);
    gl.bindTexture(gl.TEXTURE_2D, srcTex);
    gl.uniform1i(gl.getUniformLocation(progBlit, 'u_src'), 0);
    gl.bindVertexArray(vaoBlit);
    gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);
    gl.bindVertexArray(null);
    gl.disable(gl.BLEND);
  }

  // ------------------------------------------------------------------ the wet layer
  // Watercolour does not stop when you lift. The stroke lands here instead of in the paint, and
  // every frame it creeps, runs and dries a little, until there is too little left to see -- at
  // which point it is laid into the paint for good and the page is told to save the drawing again.
  function diffuse(B) {
    gl.bindFramebuffer(gl.FRAMEBUFFER, wet2Fbo);
    gl.viewport(0, 0, W, H);
    gl.disable(gl.BLEND);
    gl.useProgram(progWet);
    var u = function (n) { return gl.getUniformLocation(progWet, n); };
    gl.uniform1f(u('u_flip'), 0);
    gl.uniform2f(u('u_texel'), 1 / W, 1 / H);
    gl.uniform1f(u('u_spread'), B.spread);
    // Drying takes the water, not the pigment. dryRate sets how LONG the paint stays live, and it
    // was also deciding how much of it survived: at water's 0.984 over its own wet life a stroke
    // was multiplied down to a TENTH of itself before it was ever baked into the picture. That is
    // most of why a wet style could not be the colour you picked, and why a pool under the brush
    // faded to nothing while its run was still going. The timing is unchanged; what is left when
    // it has dried is now a fixed share, and the loads below are set against that share.
    gl.uniform1f(u('u_dry'), Math.pow(0.35, 1 / Math.max(1, wetFull)));
    gl.uniform1f(u('u_run'), B.run);
    gl.uniform1f(u('u_rim'), B.rim);
    gl.uniform1f(u('u_curl'), B.curl || 0);
    gl.uniform1f(u('u_swirl'), B.swirl || 1);
    gl.uniform1f(u('u_time'), (performance.now() - wetAt) / 1000);
    gl.uniform1f(u('u_wet'), Math.max(0, Math.min(1, wetLife / (wetFull || 1))));
    gl.activeTexture(gl.TEXTURE0);
    gl.bindTexture(gl.TEXTURE_2D, wetTex);
    gl.uniform1i(u('u_src'), 0);
    gl.bindVertexArray(vaoBlit);
    gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);
    gl.bindVertexArray(null);
    var t = wetTex, f = wetFbo;                    // ping-pong
    wetTex = wet2Tex; wetFbo = wet2Fbo;
    wet2Tex = t; wet2Fbo = f;
  }
  // Wet paint, laid into the dry for good. Everything that reads or snapshots the buffer calls
  // this first, so nothing downstream has to know the wet layer exists.
  function bake() {
    if (!wetOn || !paintTex) return;
    blit(wetTex, paintFbo, false, true);
    clearFbo(wetFbo);
    wetOn = false; wetLife = 0;
    if (raf) { cancelAnimationFrame(raf); raf = 0; }
  }
  var settled = null;                              // the page's "it has stopped moving, save it"
  function tick() {
    raf = 0;
    if (!ok() || !wetOn) return;
    diffuse(wetB);
    present();
    if (--wetLife > 0) { raf = requestAnimationFrame(tick); return; }
    bake();
    present();
    if (settled) try { settled(); } catch (err) {}
  }
  function wake(B) {
    if (!wetOn) wetAt = performance.now();
    wetB = B; wetOn = true;
    // Long enough for a tenth of it to be left, worked out from the drying rate itself rather
    // than being a second number that can disagree with the first.
    var dr = Math.min(0.9995, Math.max(0.5, B.dryRate));
    // Drip is how much water went down with the stroke, so it buys drying time as well as pull:
    // a loaded brush is still moving long after a damp one has set.
    wetLife = Math.min(1400, Math.max(40, Math.round(Math.log(0.1) / Math.log(dr) * (1 + 1.6 * (B.run || 0)))));
    wetFull = wetLife;
    if (!raf) raf = requestAnimationFrame(tick);
  }

  // What the pane shows. The canvas is premultiplied and transparent where no paint has landed,
  // so the browser lays it over the picture underneath without us compositing anything.
  function present() {
    if (!ok()) return;
    gl.bindFramebuffer(gl.FRAMEBUFFER, null);
    gl.viewport(0, 0, view.width, view.height);
    gl.disable(gl.BLEND);
    gl.clearColor(0, 0, 0, 0);
    gl.clear(gl.COLOR_BUFFER_BIT);
    blit(paintTex, null, false);
    if (wetOn) blit(wetTex, null, false, true);
  }

  // ------------------------------------------------------------------ stamps
  var STRIDE = 10;
  function room(n) {
    if (instCap >= n) return;
    instCap = Math.max(512, n * 2);
    var next = new Float32Array(instCap * STRIDE);
    next.set(inst.subarray(0, instN * STRIDE));
    inst = next;
  }
  function push(x, y, r, lng, ang, cr, cg, cb, ca, seed) {
    if (ca <= 0.002 || r <= 0) return;
    room(instN + 1);
    var i = instN * STRIDE;
    inst[i] = x; inst[i + 1] = y; inst[i + 2] = r; inst[i + 3] = lng; inst[i + 4] = ang;
    inst[i + 5] = cr; inst[i + 6] = cg; inst[i + 7] = cb; inst[i + 8] = ca;
    inst[i + 9] = seed;
    instN++;
  }

  // One batch of stamps. A mixing brush needs to read the canvas it is painting on, and a shader
  // cannot read the buffer it writes -- so the buffer is copied aside first and every stamp in
  // this batch reads that copy. A batch is one pointer event, so the copy is never stale by much.
  function flush(B, S, near) {
    if (!instN) return;
    var mix = B.mix || 0;
    if (mix > 0) {
      // A smear copies the canvas between every dab. Copying the WHOLE canvas to do it would be
      // most of the cost of the stroke, and all a dab can read is the few radii around itself --
      // so the copy is scissored to that, and the rest of the spare buffer is simply left stale.
      if (near) {
        var pad = Math.ceil(near.r * (4 + (B.drag || 0)) + (B.soften || 0) + 6);
        var x0 = Math.max(0, Math.floor(near.x - pad));
        var y0 = Math.max(0, Math.floor(H - near.y - pad));   // the buffer counts rows up
        gl.enable(gl.SCISSOR_TEST);
        gl.scissor(x0, y0, Math.min(W - x0, pad * 2), Math.min(H - y0, pad * 2));
        blit(paintTex, underFbo, false);
        gl.disable(gl.SCISSOR_TEST);
      } else blit(paintTex, underFbo, false);
    }
    gl.bindFramebuffer(gl.FRAMEBUFFER, B.wet ? wetFbo : paintFbo);
    gl.viewport(0, 0, W, H);
    gl.useProgram(progStamp);
    var u = function (n) { return gl.getUniformLocation(progStamp, n); };
    gl.uniform2f(u('u_res'), W, H);
    gl.uniform1f(u('u_hard'), B.hard);
    gl.uniform1f(u('u_grain'), B.grain);
    gl.uniform1f(u('u_erase'), S && S.erase ? 1 : 0);
    gl.uniform1f(u('u_mix'), mix);
    gl.uniform1f(u('u_smudge'), B.smudge || 0);
    gl.uniform1f(u('u_square'), B.square || 0);
    gl.uniform1f(u('u_warp'), B.warp || 0);
    gl.uniform1f(u('u_soft'), B.soften || 0);
    // Behind the stamp, in framebuffer pixels: the buffer counts rows up, the stroke counts down.
    var k = (B.drag || 0) * (S ? S.lastR : 0);
    gl.uniform2f(u('u_drag'), S ? -S.dx * k : 0, S ? S.dy * k : 0);
    gl.activeTexture(gl.TEXTURE0);
    gl.bindTexture(gl.TEXTURE_2D, underTex);
    gl.uniform1i(u('u_under'), 0);
    gl.enable(gl.BLEND);
    gl.blendEquation(gl.FUNC_ADD);
    if (S && S.erase) gl.blendFunc(gl.ZERO, gl.ONE_MINUS_SRC_ALPHA);
    else gl.blendFunc(gl.ONE, gl.ONE_MINUS_SRC_ALPHA);
    gl.bindVertexArray(vaoStamp);
    gl.bindBuffer(gl.ARRAY_BUFFER, instBuf);
    gl.bufferData(gl.ARRAY_BUFFER, inst.subarray(0, instN * STRIDE), gl.DYNAMIC_DRAW);
    gl.drawArraysInstanced(gl.TRIANGLE_STRIP, 0, 4, instN);
    gl.bindVertexArray(null);
    gl.disable(gl.BLEND);
    instN = 0;
    if (B.wet) wake(B);
  }

  function rgb(hex) {
    var t = String(hex || '#ffffff').replace('#', '');
    if (t.length === 3) t = t.split('').map(function (c) { return c + c; }).join('');
    t = (t + '000000').slice(0, 6);
    return [parseInt(t.slice(0, 2), 16) / 255, parseInt(t.slice(2, 4), 16) / 255, parseInt(t.slice(4, 6), 16) / 255];
  }

  // The hairs of one brush, drawn once when it touches down and kept for the whole stroke. THIS
  // is what makes a stroke look brushed rather than blobbed: the same bristle in the same place
  // across every stamp traces one continuous streak, and the gaps between them are the texture.
  function hairsFor(B, rnd) {
    var n = B.hairs | 0;
    if (!n) return null;
    var gap = 2 * (B.spread || 0.9) / Math.max(1, n - 1), out = [];
    for (var i = 0; i < n; i++) {
      var t = n === 1 ? 0 : (i / (n - 1)) * 2 - 1;
      out.push({
        off: t * (B.spread || 0.9) + (rnd() - 0.5) * gap * 0.5,
        rad: gap * (0.45 + rnd() * 0.8),
        drink: 0.45 + rnd() * 1.3,                       // some hairs run dry long before others
        jit: 1 + (rnd() - 0.5) * (B.jitter || 0) * 2,
        phase: rnd() * 6.2832,
        freq: 0.5 + rnd() * 1.6,
        skf: 0.8 + rnd() * 2.4,                          // how often this hair lifts off
        skp: rnd() * 97,
      });
    }
    return out;
  }

  // One stamp -- which for a bristle brush is a row of small ones across the width, and for a
  // scattering one is a handful of dabs thrown loose in a disc.
  function stamp(S, x, y, r, nx, ny, ang) {
    var B = S.brush, c = S.rgb0, a0 = B.flow * S.ramp * S.pA;
    // Held at one attitude rather than steered by the travel. Only the stamp's FACING is fixed:
    // what a knife drags is still dragged the way the hand goes, because that is the hand, not
    // the blade.
    if (B.fixed) ang = B.tilt * Math.PI / 180;
    if (!S.hairs) {
      // One stamp: round when lng is 1, a chisel bar held across the stroke when it is not.
      push(x, y, r, Math.max(0.5, r * B.lng), ang, c[0], c[1], c[2], a0, S.seed);
      return;
    }
    var trav = S.at / Math.max(1, S.size);               // brush widths travelled, so far
    for (var i = 0; i < S.hairs.length; i++) {
      var h = S.hairs[i];
      // The load runs out as you drag, hair by hair, which is why a long stroke goes streaky.
      var load = 1 / (1 + (B.thirst || 0) * h.drink * trav);
      var rad = Math.max(0.5, (B.hairR > 0 ? B.hairR : h.rad) * r);
      var px, py, lng = Math.max(0.5, rad * B.hairL), at = ang;
      if (B.scatter > 0) {
        // Thrown fresh on every stamp. Reusing the stroke's fixed hairs here would repeat one
        // pattern the whole way down and read as printed texture rather than as a hand dabbing.
        var th = S.rnd() * 6.2832, out = Math.sqrt(S.rnd()) * r * B.scatter;
        px = x + Math.cos(th) * out; py = y + Math.sin(th) * out;
        rad *= 1.5; lng = rad; at = th;
      } else {
        // Two frequencies rather than one. A single sine put every hair on a regular wave and the
        // eighteen of them crossing each other read as basket weave -- the "wiggle" of it.
        var wob = B.wander ? (Math.sin(trav * h.freq * 2.4 + h.phase) * 0.62
                            + Math.sin(trav * h.freq * 5.9 + h.phase * 2.3) * 0.38) * B.wander * 0.5 : 0;
        var off = (h.off + wob) * r;
        px = x + nx * off; py = y + ny * off;
      }
      // Contact. A hair rides the paper, lifts, catches again -- on its own rhythm, so the gaps
      // never queue up across the brush. This is what dry looks like, far more than any wobble.
      var touch = 1;
      if (B.skip > 0) {
        touch = (nz1(trav * h.skf + h.skp) - B.skip * 0.72) * 3.2;
        if (touch <= 0) continue;
        if (touch > 1) touch = 1;
      }
      push(px, py, rad, lng, at, c[0] * h.jit, c[1] * h.jit, c[2] * h.jit,
           a0 * load * touch, S.seed + i * 3.7);
    }
  }

  // Walk the segment dropping a stamp every `spacing` radii. The leftover distance carries to the
  // next segment, or a slow hand would stamp on every event and a fast one would dot the line.
  function run(S, x1, y1) {
    var B = S.brush;
    var x0 = S.x, y0 = S.y;
    var ddx = x1 - x0, ddy = y1 - y0, d = Math.hypot(ddx, ddy);
    if (d < 0.01) return;
    var now = performance.now(), dt = Math.max(8, now - S.t);
    S.t = now;
    S.speed += (d / dt - S.speed) * 0.35;                // smoothed, or the width flickers
    // Direction, smoothed as well: bristles that snap round on every wobble look like a comb.
    var ux = ddx / d, uy = ddy / d;
    // Smoothed hard. A bristle row turning to follow the stroke is correct -- that is what makes
    // the hairs streak ALONG it rather than comb across it -- but at 0.5 it snapped round on
    // every wobble, and on a curve the long hair stamps swept through each other and left the
    // rungs of a ladder. Turning gently costs nothing and the crossing goes.
    S.dx += (ux - S.dx) * 0.25; S.dy += (uy - S.dy) * 0.25;
    var dl = Math.hypot(S.dx, S.dy) || 1;
    var nx = -S.dy / dl, ny = S.dx / dl;                 // across the stroke
    var ang = Math.atan2(S.dy, S.dx);                    // and the way it is going
    // How hard the hand is pressing, and how much of that reaches the brush.
    // A stylus reports its own pressure. A mouse reports nothing useful (the spec says 0.5 the
    // whole time a button is down), so there the stroke's SPEED stands in for it -- fast is
    // light, the way a hand that hurries presses less.
    // They get a dial each, because they are not the same thing and one number could not be the
    // amount of both: turning a tablet's pressure up should not also make a mouse fade, and a
    // mouse user who wants no variation at all should not have to give up pen pressure to say so.
    // Whichever hand is on the canvas, the other dial sits idle.
    var pen = S.press != null;
    var inp = pen ? S.press : 1 - 0.8 * Math.min(1, S.speed / 2.2);
    var pr = 1 - (pen ? S.dyn : S.spd) * (1 - inp);
    // When speed is already deciding the load, the brush's own speed response stands down rather
    // than charging for the same thing twice.
    var sw = (!pen && S.spd > 0) ? 0 : B.speedW;
    var r = Math.max(0.6, S.size * 0.5 * (sw ? 1 - sw * Math.min(1, S.speed / 2.2) : 1) * pr);
    S.lastR = r;
    S.pA = Math.pow(Math.max(0.04, pr), B.bite);  // press harder, lay more paint -- not just a wider mark
    var step = Math.max(0.6, r * Math.max(0.02, B.spacing) * 2);
    // A smear is sequential: each dab has to read what the one before it moved, so it goes to
    // the buffer on its own. Everything else batches the whole segment into one draw.
    var live = B.smudge > 0 || B.drag > 1.2;
    var t = S.carry;
    while (t <= d) {
      var k = t / d, px = x0 + ddx * k, py = y0 + ddy * k;
      S.at = S.len + t;
      S.ramp = Math.min(1, S.at / Math.max(2, S.size * 0.35));   // a stroke starts from nothing
      stamp(S, px, py, r, nx, ny, ang);
      if (live) flush(B, S, { x: px, y: py, r: r });
      t += step;
    }
    S.carry = t - d;
    S.len += d;
    S.x = x1; S.y = y1;
    if (!live) flush(B, S);
  }

  // ------------------------------------------------------------------ buffer in, buffer out
  function grab() {                                      // the buffer, copied into a fresh texture
    bake();
    var t = texture(W, H), f = framebuffer(t);
    blit(paintTex, f, false);
    gl.deleteFramebuffer(f);
    return t;
  }
  // Before every mutation: the state you can get back to -- the pixels AND the record of them,
  // because a clear empties the log, and an undo that put the paint back without it would leave
  // the page saying "canvas" over a drawing it no longer knew about. Redo dies, as it does
  // everywhere.
  function here() { return { t: grab(), log: log.slice(), marks: marks }; }
  function snapshot() {
    if (!ok()) return;
    undos.push(here());
    if (undos.length > SNAP_MAX) gl.deleteTexture(undos.shift().t);
    drop(redos);
  }
  function back(from, to) {
    var s = from.pop();
    to.push(here());
    blit(s.t, paintFbo, false);
    gl.deleteTexture(s.t);
    log = s.log; marks = s.marks;
    present();
    return true;
  }

  // The pair the stack reads. Premultiplied comes back out straight: the paint keeps its colour
  // with the alpha thrown away, and the matte IS that alpha -- a soft edge blended into black
  // here would come back doubled as a dark fringe, which is the whole reason there are two files.
  function pair() {
    if (!ok()) return null;
    bake();
    var buf = new Uint8Array(W * H * 4);
    gl.bindFramebuffer(gl.FRAMEBUFFER, paintFbo);
    gl.readPixels(0, 0, W, H, gl.RGBA, gl.UNSIGNED_BYTE, buf);
    var pc = document.createElement('canvas'); pc.width = W; pc.height = H;
    var mc = document.createElement('canvas'); mc.width = W; mc.height = H;
    var pg = pc.getContext('2d'), mg = mc.getContext('2d');
    var pi = pg.createImageData(W, H), mi = mg.createImageData(W, H);
    var P = pi.data, M = mi.data, row = W * 4;
    for (var y = 0; y < H; y++) {
      var src = (H - 1 - y) * row, dst = y * row;        // readPixels counts up, a picture counts down
      for (var x = 0; x < row; x += 4) {
        var a = buf[src + x + 3], k = a ? 255 / a : 0;
        P[dst + x] = Math.min(255, buf[src + x] * k);
        P[dst + x + 1] = Math.min(255, buf[src + x + 1] * k);
        P[dst + x + 2] = Math.min(255, buf[src + x + 2] * k);
        P[dst + x + 3] = 255;
        M[dst + x] = M[dst + x + 1] = M[dst + x + 2] = a;
        M[dst + x + 3] = 255;
      }
    }
    pg.putImageData(pi, 0, 0); mg.putImageData(mi, 0, 0);
    return [pc, mc];
  }

  // The bucket, on the CPU. A flood is a walk over neighbours and the GPU is bad at walks; it is
  // also one click, so the readback costs once and never in a loop.
  function flood(nx, ny, hex) {
    bake();
    var buf = new Uint8Array(W * H * 4);
    gl.bindFramebuffer(gl.FRAMEBUFFER, paintFbo);
    gl.readPixels(0, 0, W, H, gl.RGBA, gl.UNSIGNED_BYTE, buf);
    var x0 = Math.min(W - 1, Math.max(0, Math.round(nx * W)));
    var y0 = Math.min(H - 1, Math.max(0, Math.round((1 - ny) * (H - 1))));   // counting up, like the buffer
    var c = rgb(hex);
    var R = Math.round(c[0] * 255), G = Math.round(c[1] * 255), B = Math.round(c[2] * 255);
    var i0 = (y0 * W + x0) * 4, TOL = 42;
    var tr = buf[i0], tg = buf[i0 + 1], tb = buf[i0 + 2], ta = buf[i0 + 3];
    if (ta === 255 && tr === R && tg === G && tb === B) return false;
    var okAt = function (i) {
      var a = buf[i + 3];
      if (Math.abs(a - ta) > TOL) return false;
      return a < 12 || (Math.abs(buf[i] - tr) <= TOL && Math.abs(buf[i + 1] - tg) <= TOL
                        && Math.abs(buf[i + 2] - tb) <= TOL);
    };
    var N = W * H, seen = new Uint8Array(N), stack = [y0 * W + x0];
    while (stack.length) {
      var p = stack.pop();
      if (seen[p]) continue;
      var start = (p / W | 0) * W, a = p, b = p;
      while (a > start && !seen[a - 1] && okAt((a - 1) * 4)) a--;
      while (b < start + W - 1 && !seen[b + 1] && okAt((b + 1) * 4)) b++;
      for (var i = a; i <= b; i++) {
        seen[i] = 1;
        var q = i * 4;
        buf[q] = R; buf[q + 1] = G; buf[q + 2] = B; buf[q + 3] = 255;
        if (i - W >= 0 && !seen[i - W] && okAt((i - W) * 4)) stack.push(i - W);
        if (i + W < N && !seen[i + W] && okAt((i + W) * 4)) stack.push(i + W);
      }
    }
    gl.bindTexture(gl.TEXTURE_2D, underTex);
    gl.texSubImage2D(gl.TEXTURE_2D, 0, 0, 0, W, H, gl.RGBA, gl.UNSIGNED_BYTE, buf);
    blit(underTex, paintFbo, false);
    return true;
  }

  // ------------------------------------------------------------------ the API the page calls
  var Paint = {
    // What the page offers under each tool, and the dials each style puts on the card.
    styles: function (tool) {
      return styleList(tool).map(function (s) {
        return { k: s.k, label: s.label, dials: (s.dials || []).slice() };
      });
    },
    spec: spec,
    ready: ok,
    failed: function () { return failed; },
    size: function () { return [W, H]; },
    marks: function () { return marks; },
    log: function () { return log.slice(); },
    setLog: function (l) { log = (l || []).slice(); },
    present: present,
    open: open,

    // A stroke: down, to, to, ..., up. Coordinates are a share of the frame, the way they have
    // always been stored, so the record survives a change of render size.
    down: function (nx, ny, o) {
      if (!ok()) return;
      o = o || {};
      var kind = o.tool || 'paint', hex = o.colour, size = o.size;
      var dyn = o.dyn, spd = o.spd, press = o.press;
      var B = spec(kind, o.style, o.dials);
      var seed = Math.random() * 1e6;
      var rnd = function () { seed = (seed * 16807) % 2147483647; return seed / 2147483647; };
      snapshot();
      cur = {
        brush: B, kind: kind, erase: kind === 'erase',
        size: Math.max(1, size * Math.min(W, H) / 1000),
        x: nx * W, y: ny * H, t: performance.now(),
        speed: 0, carry: 0, len: 0, at: 0, ramp: 1, lastR: 1,
        dyn: Math.max(0, Math.min(1, dyn || 0)),
        spd: Math.max(0, Math.min(1, spd || 0)),
        press: (press == null ? null : Math.max(0.02, Math.min(1, press))), pA: 1,
        dx: 1, dy: 0,
        rgb0: rgb(hex), seed: Math.random() * 1000,
        hairs: hairsFor(B, rnd), rnd: rnd,
        rec: { k: kind, s: o.style || '', c: hex, w: size, d: dyn || 0, sp: spd || 0, v: o.dials || null,
               pts: [[nx, ny, press == null ? null : +press.toFixed(3)]] },
      };
      cur.lastR = Math.max(0.6, cur.size * 0.5);
      marks++;
    },
    to: function (nx, ny, press) {
      if (!ok() || !cur) return;
      if (press != null) {
        press = Math.max(0.02, Math.min(1, press));
        cur.press = cur.press == null ? press : cur.press + (press - cur.press) * 0.4;
      }
      run(cur, nx * W, ny * H);
      cur.rec.pts.push([nx, ny, press == null ? null : +press.toFixed(3)]);
      present();
    },
    up: function () {
      if (!cur) return null;
      // A click is a mark. It is laid on the LIFT, not on the press: stamping the moment the
      // brush lands put a full-strength blob at the head of every drag, ahead of the taper.
      if (!cur.len) {
        cur.ramp = 1; cur.at = 0;
        stamp(cur, cur.x, cur.y, cur.lastR, 0, 1, 0);
        flush(cur.brush, cur);
        present();
      }
      var rec = cur.rec;
      log.push(rec);
      cur = null;
      return rec;
    },
    fill: function (nx, ny, hex) {
      if (!ok()) return;
      snapshot();
      if (flood(nx, ny, hex)) { marks++; log.push({ k: 'fill', c: hex, pts: [[nx, ny]] }); present(); }
      else { var s = undos.pop(); if (s) gl.deleteTexture(s.t); }   // nothing happened: no step to undo
    },

    clear: function () {
      if (!ok()) return;
      snapshot();
      clearFbo(wetFbo); wetOn = false; wetLife = 0;
      clearFbo(paintFbo);
      log = []; marks = 0;
      present();
    },
    canUndo: function () { return undos.length > 0; },
    canRedo: function () { return redos.length > 0; },
    undo: function () { return ok() && undos.length ? back(undos, redos) : false; },
    redo: function () { return ok() && redos.length ? back(redos, undos) : false; },

    pair: pair,
    // Watercolour goes on moving after the brush lifts, so the page cannot save the drawing on
    // the lift alone: it is told again once the paint has stopped.
    onSettled: function (fn) { settled = fn; },
    wet: function () { return wetOn; },
    settle: function () { if (ok() && wetOn) { bake(); present(); } },

    // Put a drawing back: the paint and its matte, recombined into the premultiplied buffer. This
    // is how a session reopens -- truer than replaying strokes, because it is the pixels that were
    // written rather than a second attempt at making them.
    load: function (paintUrl, matteUrl, step) {
      if (!ok()) return Promise.resolve(false);
      var get = function (u) {
        return new Promise(function (res, rej) {
          var im = new Image();
          im.onload = function () { res(im); };
          im.onerror = function () { rej(new Error('no ' + u)); };
          im.src = u;
        });
      };
      return Promise.all([get(paintUrl), get(matteUrl)]).then(function (ims) {
        // Asked for over a drawing in hand (a run's settings being taken, a picture imported):
        // the canvas as it stands becomes an undo step rather than simply going.
        if (step) snapshot();
        var c = document.createElement('canvas'); c.width = W; c.height = H;
        var g = c.getContext('2d');
        g.drawImage(ims[0], 0, 0, W, H);
        var P = g.getImageData(0, 0, W, H).data;
        g.clearRect(0, 0, W, H);
        g.drawImage(ims[1], 0, 0, W, H);
        var M = g.getImageData(0, 0, W, H).data;
        for (var i = 0; i < P.length; i += 4) {
          var a = M[i];                                   // the matte is grey: any channel is it
          P[i] = P[i] * a / 255; P[i + 1] = P[i + 1] * a / 255; P[i + 2] = P[i + 2] * a / 255;
          P[i + 3] = a;
        }
        gl.bindTexture(gl.TEXTURE_2D, underTex);
        gl.texSubImage2D(gl.TEXTURE_2D, 0, 0, 0, W, H, gl.RGBA, gl.UNSIGNED_BYTE, P);
        bake();
        clearFbo(paintFbo);
        blit(underTex, paintFbo, true);                   // a picture counts down, the buffer counts up
        marks++;
        present();
        return true;
      }).catch(function () { return false; });
    },

    // The fallback when the files are gone: the strokes, stamped again. Not pixel for pixel -- a
    // bristle is drawn fresh each time -- but the same drawing, made the same way.
    replay: function (strokes, step) {
      if (!ok() || !strokes || !strokes.length) return;
      if (step) snapshot();                               // same bargain as load(), below
      bake();
      clearFbo(paintFbo);
      if (!step) { drop(undos); drop(redos); }
      marks = 0;
      strokes.forEach(function (S) {
        var pts = S.pts || [];
        if (!pts.length) return;
        if (S.k === 'fill') { if (flood(pts[0][0], pts[0][1], S.c)) marks++; return; }
        Paint.down(pts[0][0], pts[0][1], { tool: S.k, style: S.s, dials: S.v, colour: S.c,
                                           size: S.w, dyn: S.d || 0, spd: S.sp || 0, press: pts[0][2] });
        for (var i = 1; i < pts.length; i++) Paint.to(pts[i][0], pts[i][1], pts[i][2]);
        Paint.up();
      });
      drop(undos); drop(redos);
      log = strokes.slice();
      marks = log.length;
      present();
    },
  };

  window.Paint = Paint;
})();
