// One direction of a gaussian blur.
uniform vec2 direction;  // (1, 0) or (0, 1)
uniform float sigma;     // px, > 0

vec4 shade(vec2 uv) {
    vec2 p = uv * size;
    int reach = int(ceil(3.0 * sigma));
    vec4 sum = vec4(0.0);
    float total = 0.0;
    for (int i = -reach; i <= reach; i++) {
        float weight = exp(-0.5 * float(i * i) / (sigma * sigma));
        sum += weight * texel(p + float(i) * direction);
        total += weight;
    }
    return sum / total;
}
