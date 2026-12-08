// ChannelChangeTransition: an old CRT switching channels. The old picture
// tears, splits and rolls away into snow, then the new one catches, flashes
// and rolls in. The same formula as TransitionChannelChange.crt_frame(), per
// pixel; keep the constants in step with that module.
uniform sampler2D noise;  // unit 2, R32F, NOISE_SIZE square, row 0 at the top; read with texelFetch
uniform float lines;      // TV lines across the tile's height

const float LOSE_END = 0.35;
const float LOCK_START = 0.6;
const float FRAMES = 48.0;
const float ROLL_OUT = 0.6;
const float ROLL_IN = 1.3;
const float TEAR = 0.08;
const float TEAR_BIG = 0.25;
const float WOBBLE = 0.015;
const float SPLIT = 0.01;
const float BLANK = 0.1;
const float SCAN = 0.5;
const float FLASH = 0.5;
const int NOISE_SIZE = 256;

float random_at(int x, int y) {
    return texelFetch(noise, ivec2(x % NOISE_SIZE, y % NOISE_SIZE), 0).r;
}

vec4 picture(vec2 p) {
    return progress < 0.5 ? texture(old_tile, tile_uv(p)) : texture(new_tile, tile_uv(p));
}

vec4 shade(vec2 p) {
    float lose = smoothstep(0.0, LOSE_END, progress);
    float lock = smoothstep(LOCK_START, 1.0, progress);
    float d = progress < 0.5 ? lose : 1.0 - lock;
    float roll = progress < 0.5 ? lose * lose * ROLL_OUT : (1.0 - lock) * (1.0 - lock) * ROLL_IN;
    int frame = int(floor(progress * FRAMES));

    // The picture, torn, rolled and split
    int line = int(floor(p.y * lines));
    float torn = random_at(frame * 7 + 128, line);
    float tear = d * d * (TEAR * (torn - 0.5) + (torn > 0.92 ? TEAR_BIG * (torn - 0.92) / 0.08 : 0.0));
    float x = p.x + tear + WOBBLE * d * sin(p.y * 25.0 + progress * 70.0);
    float y = fract(p.y - roll);
    float split = SPLIT * d;
    vec4 pic = picture(vec2(x, y));
    pic.r = picture(vec2(x + split, y)).r;
    pic.b = picture(vec2(x - split, y)).b;
    bool shown = x >= 0.0 && x <= 1.0 && y <= 1.0 - BLANK * d;
    if (!shown) pic = vec4(0.0, 0.0, 0.0, 1.0);
    float scan = 1.0 - SCAN * d * (0.5 - 0.5 * cos(6.2831853 * p.y * lines));
    float f = (progress - LOCK_START) / 0.05;  // squared by hand: pow() is undefined for negative bases
    float flash = FLASH * exp(-f * f);
    pic.rgb = min(pic.rgb * scan + flash * pic.a, vec3(pic.a));

    // Snow, in cells one line high and about as wide, with a hum bar drifting down
    int cols = max(1, int(floor(lines * size.x / size.y + 0.5)));
    int col = int(floor(p.x * float(cols)));
    float grain = pow(random_at(col + frame * 37, line + frame * 61), 1.5);
    float band = fract(p.y - progress * 2.5);
    float b = (band - 0.5) / 0.12;
    float hum = 1.0 - 0.35 * exp(-b * b);
    vec4 snow = vec4(vec3(0.9 * grain * hum), 1.0);

    float s = smoothstep(0.5, 1.0, d);
    return pic * (1.0 - s) + snow * s;
}
