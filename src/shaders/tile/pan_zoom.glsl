// PanZoomShader: shows a zoomed-in window of the tile. The Python side keeps
// the window inside the picture (zoom >= 1, centre within the margin).
uniform float zoom;   // >= 1
uniform vec2 centre;  // the window's centre, 0..1 across the tile from the top left

vec4 shade(vec2 p) {
    vec2 q = centre + (p - 0.5) / zoom;
    return texture(tile, tile_uv(clamp(q, vec2(0.0), vec2(1.0))));
}
