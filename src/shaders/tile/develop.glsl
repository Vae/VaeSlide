// DevelopShader: coarse pixel blocks that shrink to single pixels, with an
// optional faded sepia tint that clears at the same time. At t = 1 every
// pixel samples its own texel centre with no tint: exactly the plain tile.
uniform float t;           // 0..1 through the effect
uniform float block_size;  // starting block size, fraction of the height
uniform float tint;        // 1 = start faded and sepia, 0 = blocks only

vec4 shade(vec2 p) {
    float e = smoothstep(0.0, 1.0, t);
    // Shrink the blocks geometrically, so each halving takes the same time
    float start = max(1.0, block_size * size.y);
    float block = exp(mix(log(start), 0.0, e));
    vec2 px = p * size;
    vec2 q = (floor(px / block) + 0.5) * block;
    vec4 c = texture(tile, tile_uv(clamp(q / size, vec2(0.0), vec2(1.0))));
    if (c.a <= 0.0) return c;

    vec3 rgb = c.rgb / c.a;
    float grey = dot(rgb, vec3(0.299, 0.587, 0.114));
    vec3 sepia = vec3(grey) * vec3(1.07, 0.95, 0.78);
    vec3 faded = mix(sepia, vec3(0.93, 0.9, 0.84), 0.45);  // washed out towards warm paper
    float amount = tint * (1.0 - e);
    rgb = mix(rgb, faded, amount);
    return vec4(clamp(rgb, 0.0, 1.0) * c.a, c.a);
}
