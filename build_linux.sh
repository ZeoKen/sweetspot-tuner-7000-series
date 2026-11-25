#!/bin/sh
# Builds the rdna4_stress test engine on Linux. Needs only a C++17 compiler (g++ or clang++);
# Vulkan headers are vendored in third_party/vulkan, the runtime (libvulkan.so.1, Mesa RADV) comes with the distro.
set -e
cd "$(dirname "$0")"
${CXX:-g++} -O2 -std=c++17 -I third_party/vulkan rdna4_stress.cpp -ldl -o rdna4_stress
${CXX:-g++} -O2 -std=c++17 rdna4_aiprobe.cpp -ldl -o rdna4_aiprobe
echo "built ./rdna4_aiprobe – AI test, needs the AI test pack: python3 autotuner_linux.py --ai-pack-install"
echo "built ./rdna4_stress – test it with: ./rdna4_stress --test info"
