cmake_minimum_required(VERSION 3.22)
project(dikte_llama LANGUAGES C CXX)

set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)

include(FetchContent)

# llama.cpp release b12894, commit ba16f3f8c9ba560657c211d507039c3856d38d05.
# Fetched by commit and checked against the archive's SHA-256, as whisper.cpp is.
FetchContent_Declare(llama
    URL https://github.com/ggml-org/llama.cpp/archive/ba16f3f8c9ba560657c211d507039c3856d38d05.tar.gz
    URL_HASH SHA256=8df3a9f657b8bbc7f3e90b27f60ebb553e7b398ecdec435a9153ef01caf2d5df
    DOWNLOAD_EXTRACT_TIMESTAMP TRUE
)

# The library alone: no tools, server, tests or the common helpers, and no
# network code. Its ggml is linked statically into this module's .so with
# every symbol hidden, like the whisper module's own copy, so the two copies
# of ggml in the app never see each other.
set(BUILD_SHARED_LIBS OFF CACHE BOOL "" FORCE)
set(LLAMA_BUILD_COMMON OFF CACHE BOOL "" FORCE)
set(LLAMA_BUILD_TESTS OFF CACHE BOOL "" FORCE)
set(LLAMA_BUILD_TOOLS OFF CACHE BOOL "" FORCE)
set(LLAMA_BUILD_EXAMPLES OFF CACHE BOOL "" FORCE)
set(LLAMA_BUILD_SERVER OFF CACHE BOOL "" FORCE)
set(LLAMA_BUILD_APP OFF CACHE BOOL "" FORCE)
set(LLAMA_OPENSSL OFF CACHE BOOL "" FORCE)
set(LLAMA_ALL_WARNINGS OFF CACHE BOOL "" FORCE)
set(GGML_NATIVE OFF CACHE BOOL "" FORCE)
set(GGML_OPENMP OFF CACHE BOOL "" FORCE)
set(GGML_BACKEND_DL OFF CACHE BOOL "" FORCE)
# The same CPU floor as the whisper module, checked by the app before loading.
set(GGML_CPU_ARM_ARCH "armv8.2-a+dotprod+fp16" CACHE STRING "" FORCE)

FetchContent_MakeAvailable(llama)

add_library(dikte_llama SHARED llama_jni.cpp)
target_link_libraries(dikte_llama PRIVATE llama log)
target_compile_options(dikte_llama PRIVATE -fvisibility=hidden)
target_link_options(dikte_llama PRIVATE -Wl,--exclude-libs,ALL -Wl,--gc-sections)
