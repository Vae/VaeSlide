// NeonBorderShader: a thin line just inside the slot's edge, with evenly spaced
// light segments running clockwise around it. Each one has a bright core and
// drags a fading trail, and the whole line glows softly to both sides.
const int MAX_SEGMENTS = 6;         // the same as in TileShaderNeonBorder.py
const float BLOOM_STRENGTH = 0.55;  // brightness of the glow right next to the line
const float TRAIL_START = 0.7;      // brightness of the trail where it leaves the segment

uniform int count;                  // number of segments, 1..MAX_SEGMENTS
uniform vec3 colors[MAX_SEGMENTS];
uniform float phase;                // where the first segment's head is: 0..1 clockwise from the top left
uniform float thickness;            // of the line
uniform float segment_length;
uniform float trail;                // the trail's length, as a fraction of the distance to the next segment
uniform float bloom;                // how far the glow reaches
uniform float idle;                 // brightness of the line where no light is passing

// The light at `s` px clockwise along the line: for the line itself, and for
// its glow, which also reaches a little ahead of each segment.
void light_at(float s, float perimeter, out vec3 line, out vec3 glow) {
    float n = float(count);
    float spacing = perimeter / n;
    float len = min(segment_length, 0.4 * spacing);
    float tail_length = max(1.3 * len, trail * spacing);

    // The unlit line blends from each segment's colour to the next one's
    float between = fract(s / perimeter - phase) * n;
    int i = int(between) % count;
    line = glow = idle * mix(colors[i], colors[(i + 1) % count], fract(between));

    for (int k = 0; k < count; k++) {
        float behind = fract(phase + float(k) / n - s / perimeter) * perimeter;  // px behind the head
        float ahead = perimeter - behind;
        float segment = 1.0 - smoothstep(0.7 * len, 1.3 * len, behind);
        float tail = max(0.0, 1.0 - behind / tail_length);
        float body = max(segment, TRAIL_START * tail * tail);
        float line_front = exp(-pow(ahead / thickness, 2.0));
        float glow_front = exp(-pow(ahead / (0.5 * bloom), 2.0));
        // The segment is lighter than its trail, but still saturated
        vec3 hot = mix(colors[k], vec3(1.0), 0.3 * max(segment, line_front));
        line = max(line, hot * max(body, line_front));
        glow = max(glow, colors[k] * max(body, glow_front));
    }
}

// Adds the light of one side of the line, which starts at `a` and runs `len` px
// along `dir`. Taking the brightest of the four sides keeps the corners seamless.
void add_side(vec2 p, vec2 a, vec2 dir, float len, float start, float perimeter, inout vec3 line, inout vec3 glow) {
    float along = clamp(dot(p - a, dir), 0.0, len);
    float d = distance(p, a + dir * along);
    if (d > max(bloom, thickness + pixel)) return;
    vec3 side_line, side_glow;
    light_at(start + along, perimeter, side_line, side_glow);
    float falloff = max(0.0, 1.0 - d / bloom);
    line = max(line, side_line * clamp((0.5 * thickness - d) / pixel + 0.5, 0.0, 1.0));
    glow = max(glow, side_glow * BLOOM_STRENGTH * falloff * falloff * falloff);
}

vec4 shade(vec2 uv) {
    // The middle of the line, so that its outer edge is the slot's edge
    vec2 p = uv * size - slot.xy - 0.5 * thickness;
    vec2 box = max(slot.zw - thickness, vec2(1.0));
    vec2 inside = min(p, box - p);
    if (min(inside.x, inside.y) > max(bloom, thickness + pixel)) return vec4(0.0);  // most of the tile

    float perimeter = 2.0 * (box.x + box.y);
    vec3 line = vec3(0.0), glow = vec3(0.0);
    add_side(p, vec2(0.0), vec2(1.0, 0.0), box.x, 0.0, perimeter, line, glow);             // top
    add_side(p, vec2(box.x, 0.0), vec2(0.0, 1.0), box.y, box.x, perimeter, line, glow);    // right
    add_side(p, box, vec2(-1.0, 0.0), box.x, box.x + box.y, perimeter, line, glow);        // bottom
    add_side(p, vec2(0.0, box.y), vec2(0.0, -1.0), box.y, 2.0 * box.x + box.y, perimeter, line, glow);  // left

    vec3 light = 1.0 - (1.0 - line) * (1.0 - glow);
    // As opaque as it is bright, so the colours also show on a white picture
    return vec4(light, max(light.r, max(light.g, light.b)));
}
