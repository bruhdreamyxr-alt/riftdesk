"""Configure from a disposable tree containing ncnn/, vulkan/ and rife/ (see README)."""
from pathlib import Path
import sys
base=Path(sys.argv[1]).resolve()
here=Path(__file__).resolve().parent
rife=base/'rife'
cmake=(rife/'CMakeLists.txt').read_text()
opts=[s for s in cmake.splitlines() if s.strip().startswith(('option(NCNN_', 'option(WITH_LAYER_'))]
# The Windows reference build uses the F16C round-toward-zero cast. NCNN's
# generic scalar path otherwise flushes half subnormals, changing RIFE weights.
mat=base/'ncnn/src/mat.cpp'
source=mat.read_text()
start=source.index('// Some normal fp32')
a=source.index('fp16 =', start)
b=source.index(';', a)
replacement='fp16 = (sign << 15) | (newexp < -9 ? 0 : ((significand | 0x800000) >> (14 - newexp)))'
if source[a:b] not in ('fp16 = (sign << 15) | (0x00 << 10) | 0x00', replacement):
    raise ValueError('Unexpected NCNN float conversion. Use the pinned revision.')
if source[a:b] != replacement:
    mat.write_text(source[:a]+replacement+source[b:])
# Build upstream kernels and preserve their operator and precision choices.
head=(rife/'rife.h').read_text().replace('private:', 'public: // RiftDesk streaming adapter')
(base/'rife.h').write_text(head)
from fuse import fuse
param=Path(sys.argv[2]).read_bytes()
(base/'residual_graph.h').write_text('static const char graph[]=R"model('+fuse(param)+')model";')
(base/'residual.h').write_text((here/'residual.h').read_text())
(base/'refine.h').write_text((here/'refine.h').read_text())
(base/'flow_update.h').write_text((here/'flow_update.h').read_text())
(base/'final_blend.h').write_text((here/'final_blend.h').read_text())
code='#include "residual.h"\n#include "refine.h"\n#include "flow_update.h"\n#include "final_blend.h"\n'+(rife/'rife.cpp').read_text()
code=code.replace('    flownet.register_custom_layer("rife.Warp", Warp_layer_creator);',
                  '    flownet.register_custom_layer("rife.Warp", Warp_layer_creator);\n'
                  '    flownet.register_custom_layer("Residual", Residual_layer_creator);\n'
                  '    flownet.register_custom_layer("RefineInput", RefineInput_layer_creator);\n'
                  '    flownet.register_custom_layer("FlowUpdate", FlowUpdate_layer_creator);\n'
                  '    flownet.register_custom_layer("FinalBlend", FinalBlend_layer_creator);')
code=code.replace('L"%s/%s.', 'L"%ls/%ls.').replace('specializations[0].i = 1;', 'specializations[0].i = 0;') # WIC RGB24
code=code.replace('net.load_param(fp);','if (!fp || net.load_param_mem(graph)) abort();').replace('net.load_model(fp);','if (!fp || net.load_model(fp)) abort();')
(base/'rife.cpp').write_text(code)
(base/'CMakeLists.txt').write_text("""cmake_minimum_required(VERSION 3.15)
project(worker)
set(CMAKE_CXX_STANDARD 17)
"""+'\n'.join(opts)+"""
add_subdirectory(ncnn)
# Preserve the order of the reference Winograd kernel transforms.
set_source_files_properties(ncnn/src/layer/vulkan/convolution_vulkan.cpp DIRECTORY ncnn/src PROPERTIES COMPILE_OPTIONS "-fno-fast-math;-ffp-contract=off")
set(worker_src "%s")
include_directories(rife . ${CMAKE_CURRENT_BINARY_DIR} ${Vulkan_INCLUDE_DIR})
file(GLOB shaders rife/*.comp)
foreach(shader IN LISTS shaders)
  get_filename_component(name ${shader} NAME)
  execute_process(COMMAND ${CMAKE_COMMAND} -DSHADER_SRC=${shader} -DSHADER_COMP_HEADER=${CMAKE_CURRENT_BINARY_DIR}/${name}.hex.h -P ${CMAKE_CURRENT_SOURCE_DIR}/rife/generate_shader_comp_header.cmake COMMAND_ERROR_IS_FATAL ANY)
endforeach()
add_executable(rift-vulkan ${worker_src} rife.cpp rife/warp.cpp)
target_include_directories(rift-vulkan BEFORE PRIVATE .)
target_link_libraries(rift-vulkan PRIVATE ncnn windowscodecs ole32)
target_link_options(rift-vulkan PRIVATE -municode -static -s)
""" % (here/'worker.cpp').as_posix())
