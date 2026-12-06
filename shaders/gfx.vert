#version 460
// RX 7000 Sweet-Spot Tuner – graphics-pipeline stress, vertex stage (MIT). No vertex buffer: every quad is generated
// from its index – big overlapping "particles" like an explosion (overdraw, blending, rasterizer + ROP load).
layout(push_constant) uniform PC { uint seed; uint quads; uint iters; uint flags; } pc;
layout(location = 0) out vec2 uv;
layout(location = 1) out vec4 col;
layout(location = 2) flat out uint qid;
uint hash(uint v) { v ^= v >> 16; v *= 0x7FEB352Du; v ^= v >> 15; v *= 0x846CA68Bu; v ^= v >> 16; return v; }
float r01(uint h) { return float(h & 0xFFFFFFu) * (1.0 / 16777216.0); }
void main() {
    uint q = uint(gl_VertexIndex) / 6u, c = uint(gl_VertexIndex) % 6u;
    const vec2 corner[6] = vec2[](vec2(0, 0), vec2(1, 0), vec2(1, 1), vec2(0, 0), vec2(1, 1), vec2(0, 1));
    uint h = hash(q * 0x9E3779B9u ^ pc.seed);
    vec2 center = vec2(r01(h), r01(hash(h))) * 2.0 - 1.0;
    float size = 0.03 + 0.37 * r01(hash(h + 1u)) * r01(hash(h + 2u));     // many small, some huge
    if ((pc.flags & 1u) != 0u) size = 0.0015 + 0.004 * r01(hash(h + 1u));    // v1.7: tiny triangles (rasterizer/geometry load)
    float ang = r01(hash(h + 3u)) * 6.2831853;
    vec2 k = corner[c] * 2.0 - 1.0;
    vec2 p = center + size * vec2(k.x * cos(ang) - k.y * sin(ang), k.x * sin(ang) + k.y * cos(ang));
    gl_Position = vec4(p, r01(hash(h + 4u)), 1.0);
    uv = corner[c] * (0.5 + 3.0 * r01(hash(h + 5u))) + vec2(r01(hash(h + 6u)), r01(hash(h + 7u)));
    col = vec4(r01(hash(h + 8u)), r01(hash(h + 9u)), r01(hash(h + 10u)), 0.35);
    qid = q;
}
