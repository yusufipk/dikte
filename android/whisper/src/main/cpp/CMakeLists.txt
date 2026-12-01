cmake_minimum_required(VERSION 3.22)
project(dikte_whisper LANGUAGES C CXX)

set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)

include(FetchContent)

# whisper.cpp v1.9.6, commit 96ec4d9823e9d0211944172da35f9f29134af990. The
# archive is fetched by commit and checked against its SHA-256, so a moved tag
# or a changed archive fails the build instead of changing what is compiled.
FetchContent_Declare(whisper
    URL https://github.com/ggml-org/whisper.cpp/archive/96ec4d9823e9d0211944172da35f9f29134af990.tar.gz
    URL_HASH SHA256=4d46e659151f31535b3947e322a58b0c604d3cbe93dfb284294e989a19d25ad7
    DOWNLOAD_EXTRACT_TIMESTAMP TRUE
)

# Everything static and linked into the one library below, whose only exported
# symbols are the JNI functions. The llama module does the same with its own
# copy of ggml; neither library exports a ggml symbol, so the two copies never
# meet.
set(BUILD_SHARED_LIBS OFF CACHE BOOL "" FORCE)
set(WHISPER_BUILD_TESTS OFF CACHE BOOL "" FORCE)
set(WHISPER_BUILD_EXAMPLES OFF CACHE BOOL "" FORCE)
set(WHISPER_BUILD_SERVER OFF CACHE BOOL "" FORCE)
set(WHISPER_ALL_WARNINGS OFF CACHE BOOL "" FORCE)
set(GGML_NATIVE OFF CACHE BOOL "" FORCE)
set(GGML_OPENMP OFF CACHE BOOL "" FORCE)
set(GGML_BACKEND_DL OFF CACHE BOOL "" FORCE)
# ARMv8.2 with dot product and half floats: every phone that can run a model
# at a usable speed has them. The app checks the CPU before loading this
# library, so an older phone gets the option greyed out instead of a crash.
set(GGML_CPU_ARM_ARCH "armv8.2-a+dotprod+fp16" CACHE STRING "" FORCE)

FetchContent_MakeAvailable(whisper)

add_library(dikte_whisper SHARED whisper_jni.cpp)
target_link_libraries(dikte_whisper PRIVATE whisper log)
target_compile_options(dikte_whisper PRIVATE -fvisibility=hidden)
target_link_options(dikte_whisper PRIVATE -Wl,--exclude-libs,ALL -Wl,--gc-sections)
