cmake_minimum_required(VERSION 3.18)
project(vela_linux LANGUAGES C)

set(CMAKE_C_VISIBILITY_PRESET default)

find_package(PkgConfig REQUIRED)
pkg_check_modules(GTK3 REQUIRED gtk+-3.0)
pkg_check_modules(WEBKIT2 REQUIRED webkit2gtk-4.1)

add_library(vela_linux SHARED vela_linux.c)
set_target_properties(vela_linux PROPERTIES C_VISIBILITY_PRESET default)
target_include_directories(vela_linux PRIVATE
    "${CMAKE_CURRENT_SOURCE_DIR}/../include"
    ${GTK3_INCLUDE_DIRS}
    ${WEBKIT2_INCLUDE_DIRS}
)
target_compile_options(vela_linux PRIVATE -fPIC -Wall -Wextra)
target_link_libraries(vela_linux PRIVATE
    ${GTK3_LINK_LIBRARIES}
    ${WEBKIT2_LINK_LIBRARIES}
    pthread
    util
)
