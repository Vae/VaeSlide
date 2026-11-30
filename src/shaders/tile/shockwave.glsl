// ShockwaveShader: one ring that pushes the image outward on its leading side
// and pulls it in on its trailing side, like a lens moving through it. Red and
// blue are displaced a little more and less than green, splitting the colours
// at the ring. It fades out so the effect ends exactly on the plain image.
uniform float t;         // 0..1 through the effect
uniform vec2 centre;     // where the ring starts, 0..1 across the tile
uniform float strength;  // max displacement, fraction of the height
uniform float width;     // ring thickness, fraction of the height

vec4 sample_at(vec2 px) {
    return texture(tile, tile_uv(clamp(px / size, vec2(0.0), vec2(1.0))));
}

vec4 shade(vec2 p) {
    vec2 px = p * size;
    vec2 c = centre * size;
    vec2 d = px - c;
    float dist = length(d);
    float w = max(1.0, width * size.y);
    float reach = length(max(c, size - c)) + 2.0 * w;  // past the farthest corner
    float x = (dist - t * reach) / w;
    // An odd bump: positive ahead of the ring, negative behind it, zero far away
    float profile = x * exp(-x * x) * 1.6487;  // scaled so its peak is 1
    float amount = smoothstep(0.0, 0.05, t) * (1.0 - smoothstep(0.55, 1.0, t));
    vec2 dir = dist > 0.0 ? d / dist : vec2(0.0);
    vec2 offset = dir * profile * amount * strength * size.y;

    vec4 g = sample_at(px - offset);
    float r = sample_at(px - offset * 1.25).r;
    float b = sample_at(px - offset * 0.75).b;
    float rim = exp(-x * x) * amount;  // a faint glow along the ring
    vec3 rgb = vec3(r, g.g, b) * (1.0 + 0.15 * rim);
    return vec4(min(rgb, vec3(g.a)), g.a);
}
