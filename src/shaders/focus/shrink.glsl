// Shrinks the painted layers: each pixel is the average of the ones it covers.
const int MAX_TAPS = 16;  // per direction; enough for every pixel up to a blur of 64 px

uniform vec2 cell;  // source pixels per output pixel, >= 1

vec4 shade(vec2 uv) {
    ivec2 taps = clamp(ivec2(ceil(cell - 0.01)), ivec2(1), ivec2(MAX_TAPS));
    vec2 corner = uv * size - 0.5 * cell;
    vec4 sum = vec4(0.0);
    for (int y = 0; y < taps.y; y++)
        for (int x = 0; x < taps.x; x++)
            sum += texel(corner + (vec2(x, y) + 0.5) * cell / vec2(taps));
    return sum / float(taps.x * taps.y);
}
