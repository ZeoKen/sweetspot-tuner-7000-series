#version 460
// RX 7000 Sweet-Spot Tuner – graphics-pipeline stress, fragment stage (MIT): 4 texture taps at different LODs (TMUs,
// filtering), a short ALU chain, soft particle falloff; additive blending into an FP16 target (ROPs). Rasterization
// and blending follow primitive order (Vulkan rule), so two renders of the same frame are bit-identical.
layout(push_constant) uniform PC { uint seed; uint quads; uint iters; uint flags; } pc;
layout(binding = 0) uniform sampler2D tex;
#ifdef RQ
#extension GL_EXT_ray_query : require
layout(binding = 1) uniform accelerationStructureEXT tlas;   // v1.7: ray query per pixel, like RT shadows in games
#endif
// perf test only (flags bit 2): node table of shaders/perf_mem.comp – 128-byte nodes, word 0 = next node index
layout(std430, binding = 2) readonly buffer Nodes { uint nodes[]; };
layout(location = 0) in vec2 uv;
layout(location = 1) in vec4 col;
layout(location = 2) flat in uint qid;
layout(location = 0) out vec4 o;
void main() {
    precise vec4 t = texture(tex, uv) + textureLod(tex, uv * 1.7 + 0.3, 2.0) * 0.5
                   + textureLod(tex, uv * 0.6, 4.0) * 0.25 + texture(tex, uv.yx * 2.3, 1.0) * 0.125;
    precise vec3 a = t.rgb * col.rgb;
    if ((pc.flags & 4u) != 0u) {
        // perf test: n dependent reads far beyond the Infinity Cache, each followed by the ALU chain that feeds the next
        // address – like a game shader's dependent texture / G-buffer fetches: the pixel waits for DRAM row activations
        // (Fast Timing) AND for the ALU (clock, power limit), one after the other. Bits 8..15 = n, 16..20 = log2(nodes).
        uint mask = (1u << ((pc.flags >> 16) & 31u)) - 1u;
        uint p = (uint(gl_FragCoord.x) * 0x9E3779B1u ^ uint(gl_FragCoord.y) * 0x85EBCA77u ^ qid * 0xC2B2AE3Du) & mask;
        for (uint s = 0u, n = (pc.flags >> 8) & 255u; s < n; ++s) {
            p = nodes[p * 32u];
            for (uint i = 0u; i < pc.iters; ++i)
                a = fract(a * 1.6180339 + t.gba * 0.37 + float(p & 7u) * 0.01) * 0.9 + 0.05;
            p = (p ^ (floatBitsToUint(a.x) >> 9)) & mask;
        }
    } else {
        for (uint i = 0u; i < pc.iters; ++i)
            a = fract(a * 1.6180339 + t.gba * 0.37 + float(qid & 7u) * 0.01) * 0.9 + 0.05;
    }
#ifdef RQ
    if ((pc.flags & 2u) != 0u) {
        rayQueryEXT rq;
        vec3 ro = vec3(fract(uv * 0.37), 0.5) * 4.0;
        vec3 rd = normalize(vec3(a.r - 0.5, a.g - 0.5, 0.7));
        rayQueryInitializeEXT(rq, tlas, gl_RayFlagsOpaqueEXT, 0xFF, ro, 0.0005, rd, 64.0);
        while (rayQueryProceedEXT(rq)) {}
        precise float t = rayQueryGetIntersectionTypeEXT(rq, true) == gl_RayQueryCommittedIntersectionTriangleEXT ? rayQueryGetIntersectionTEXT(rq, true) : 64.0;
        a *= 0.5 + 0.5 * fract(t);
    }
#endif
    vec2 d = fract(uv) * 2.0 - 1.0;
    float fall = clamp(1.0 - dot(d, d), 0.0, 1.0);
    o = vec4(a * fall, col.a * fall);
}
