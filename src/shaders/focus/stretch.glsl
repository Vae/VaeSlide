// Stretches the small blurred picture back over the screen, interpolated.
vec4 shade(vec2 uv) {
    vec2 p = uv * size - 0.5;
    vec2 f = fract(p);
    vec2 base = floor(p) + 0.5;
    return mix(mix(texel(base), texel(base + vec2(1.0, 0.0)), f.x),
               mix(texel(base + vec2(0.0, 1.0)), texel(base + vec2(1.0, 1.0)), f.x), f.y);
}
