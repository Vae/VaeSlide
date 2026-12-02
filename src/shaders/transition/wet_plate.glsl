// WetPlateTransition: the old tile is coated black as collodion flows over
// it, developer washes in a cream-and-silver positive of the new tile with
// a wet edge, then the colour comes back in a wave from the same corner. The same formula as
// TransitionWetPlate.plate_layer() followed by the fix, per pixel; keep the
// constants in step with that module.
uniform sampler2D pour;   // unit 2, R32F, row 0 at the top: when the liquid arrives, 0..1
uniform sampler2D flaws;  // unit 3, R32F, row 0 at the top: how spoiled the plate is, 0..1

const float COAT_END = 0.2;
const float COAT_SOFT = 0.25;
const float DEV_START = 0.22;
const float DEV_END = 0.7;
const float DEV_SOFT = 0.5;
const float SHEEN = 0.06;
const float FIX_START = 0.65;
const float FIX_SOFT = 0.8;

const vec3 PLATE = vec3(0.06, 0.05, 0.045);
const vec3 CREAM = vec3(0.88, 0.84, 0.74);
const vec3 SILVER = vec3(0.30, 0.31, 0.33);
const vec3 LUMA = vec3(0.2, 0.3, 0.5);  // blue-sensitive: reds come out dark

vec4 shade(vec2 p) {
    vec4 o = texture(old_tile, tile_uv(p));
    vec4 n = texture(new_tile, tile_uv(p));
    float m = texture(pour, p).r;
    float f = texture(flaws, p).r;

    float coat = clamp((progress / COAT_END * (1.0 + COAT_SOFT) - m) / COAT_SOFT, 0.0, 1.0);
    float d = (progress - DEV_START) / (DEV_END - DEV_START);
    float x = d * (1.0 + DEV_SOFT) - m;
    float dev = clamp(x / DEV_SOFT, 0.0, 1.0);
    float fp = (progress - FIX_START) / (1.0 - FIX_START);
    float fix = smoothstep(0.0, 1.0, (fp * (1.0 + FIX_SOFT) - m) / FIX_SOFT);
    float sheen = exp(-(x / SHEEN) * (x / SHEEN)) * clamp(d * 20.0, 0.0, 1.0) * (1.0 - fix);

    vec3 rgb = n.a > 0.0 ? n.rgb / n.a : vec3(0.0);
    float lum = smoothstep(0.08, 0.85, dot(rgb, LUMA));
    vec3 tone = mix(mix(PLATE, CREAM, lum), PLATE, f);

    vec4 c = mix(mix(o, vec4(PLATE, 1.0), coat), vec4(tone * n.a, n.a), dev);
    c.rgb = min(c.rgb + SILVER * sheen * c.a, vec3(c.a));
    return mix(c, n, fix);
}
