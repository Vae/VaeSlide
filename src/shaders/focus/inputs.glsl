// Input of the focus backdrop's passes (TileFocus.Backdrop): the previous pass's texture.
// Read texel by texel, so the result doesn't depend on the texture's filter.
uniform sampler2D source;  // unit 0
uniform vec2 size;         // its size in pixels

// The texel at `p` (px, (0, 0) at the top left); the edges are repeated
vec4 texel(vec2 p) {
    ivec2 q = ivec2(clamp(floor(p), vec2(0.0), size - 1.0));
    return texelFetch(source, ivec2(q.x, int(size.y) - 1 - q.y), 0);
}
