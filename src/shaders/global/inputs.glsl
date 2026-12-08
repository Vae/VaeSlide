// Inputs of every global effect (GlobalEffect). The effect's own file defines
// vec4 shade(vec2 uv), returning a premultiplied colour. uv spans the part of
// the screen the effect covers, which was copied into `screen`.
uniform sampler2D screen;  // the screen so far (unit 0), or the previous effect's output; sample with tile_uv(uv)
uniform vec2 size;         // the texture's size in device pixels
