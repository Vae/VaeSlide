// LightSweepShader: a soft band of light, at right angles to `direction`,
// slides across the tile. Pixels under it are blended towards white (a
// screen-like blend that never goes past white or the pixel's alpha). It
// fades in and out at the ends, so t = 0 and t = 1 are the plain image.
uniform float t;          // 0..1 through the effect
uniform vec2 direction;   // unit vector the band travels along (y down)
uniform float width;      // band width, fraction of the height
uniform float strength;   // 0..1 at the middle of the band

vec4 shade(vec2 p) {
    vec4 c = texture(tile, tile_uv(p));
    // Position along the direction, in tile heights
    vec2 extent = vec2(size.x / size.y, 1.0);
    float s = dot(p * extent, direction);
    // The range s covers over the tile's corners, plus the band's width at each end
    vec2 ends = direction * extent;
    float lo = min(0.0, ends.x) + min(0.0, ends.y) - width;
    float hi = max(0.0, ends.x) + max(0.0, ends.y) + width;
    float pos = mix(lo, hi, t);
    float x = (s - pos) / (0.5 * width);
    float glow = exp(-x * x) + 0.35 * exp(-x * x * 6.0);  // a soft band with a slightly brighter core
    float amount = strength * glow * smoothstep(0.0, 0.1, t) * (1.0 - smoothstep(0.9, 1.0, t));
    return vec4(c.rgb + min(amount, 1.0) * (vec3(c.a) - c.rgb), c.a);
}
