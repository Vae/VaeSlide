// Inputs of every overlay tile shader (OverlayShader). The shader's own file
// defines vec4 shade(vec2 uv), returning a premultiplied colour that is drawn
// over the finished tile. Lengths are in strip px (they scale with a zoomed tile).
uniform vec2 size;    // the quad: the tile's slot plus the shader's margin on every side
uniform vec4 slot;    // the slot within the quad: x, y, w, h
uniform float pixel;  // the size of one device pixel, for antialiasing
