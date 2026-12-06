cmake_minimum_required(VERSION 3.16)
project(prism_native LANGUAGES C)

set(CMAKE_C_STANDARD 11)
set(CMAKE_C_STANDARD_REQUIRED ON)
set(CMAKE_POSITION_INDEPENDENT_CODE ON)
set(CMAKE_C_VISIBILITY_PRESET default)

find_package(PkgConfig QUIET)

set(PRISM_HAVE_JPEG 0)
set(PRISM_HAVE_WEBP 0)
set(PRISM_HAVE_TIFF 0)
set(PRISM_INC_DIRS "${CMAKE_CURRENT_SOURCE_DIR}/include")
set(PRISM_LINK_LIBS "")

if(PkgConfig_FOUND)
    pkg_check_modules(LIBJPEG QUIET libjpeg)
    if(NOT LIBJPEG_FOUND)
        pkg_check_modules(LIBJPEG QUIET libturbojpeg)
    endif()
    if(LIBJPEG_FOUND)
        if(APPLE AND LIBJPEG_LIBDIR AND EXISTS "${LIBJPEG_LIBDIR}/libjpeg.a")
            set(PRISM_HAVE_JPEG 1)
            list(APPEND PRISM_INC_DIRS ${LIBJPEG_INCLUDE_DIRS})
            list(APPEND PRISM_LINK_LIBS "${LIBJPEG_LIBDIR}/libjpeg.a")
        elseif(NOT APPLE)
            set(PRISM_HAVE_JPEG 1)
            list(APPEND PRISM_INC_DIRS ${LIBJPEG_INCLUDE_DIRS})
            list(APPEND PRISM_LINK_LIBS ${LIBJPEG_LINK_LIBRARIES})
        endif()
    endif()

    pkg_check_modules(LIBWEBP QUIET libwebp)
    if(LIBWEBP_FOUND)
        if(APPLE AND LIBWEBP_LIBDIR AND EXISTS "${LIBWEBP_LIBDIR}/libwebp.a")
            set(PRISM_HAVE_WEBP 1)
            list(APPEND PRISM_INC_DIRS ${LIBWEBP_INCLUDE_DIRS})
            list(APPEND PRISM_LINK_LIBS "${LIBWEBP_LIBDIR}/libwebp.a")
            if(EXISTS "${LIBWEBP_LIBDIR}/libsharpyuv.a")
                list(APPEND PRISM_LINK_LIBS "${LIBWEBP_LIBDIR}/libsharpyuv.a")
            endif()
        elseif(NOT APPLE)
            set(PRISM_HAVE_WEBP 1)
            list(APPEND PRISM_INC_DIRS ${LIBWEBP_INCLUDE_DIRS})
            list(APPEND PRISM_LINK_LIBS ${LIBWEBP_LINK_LIBRARIES})
        endif()
    endif()
endif()

message(STATUS "nox-prism codecs: JPEG=${PRISM_HAVE_JPEG}, WebP=${PRISM_HAVE_WEBP}, TIFF=${PRISM_HAVE_TIFF}")

add_library(prism_native SHARED
    bindings/prism_native_shim.c
    prism_py_bridge.c
)

target_include_directories(prism_native PUBLIC ${PRISM_INC_DIRS})
target_compile_definitions(prism_native PRIVATE
    PRISM_HAVE_JPEG=${PRISM_HAVE_JPEG}
    PRISM_HAVE_WEBP=${PRISM_HAVE_WEBP}
    PRISM_HAVE_TIFF=${PRISM_HAVE_TIFF}
)
target_link_libraries(prism_native PRIVATE ${PRISM_LINK_LIBS} m)
