cmake_minimum_required(VERSION 3.18)
project(vela_windows LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)

add_library(vela_windows SHARED vela_windows.cpp)
target_compile_definitions(vela_windows PRIVATE VELA_BUILDING_DLL=1)
target_include_directories(vela_windows PRIVATE "${CMAKE_CURRENT_SOURCE_DIR}/../include")
target_link_libraries(vela_windows PRIVATE user32 ole32 shell32 shlwapi comdlg32 dwmapi advapi32 uuid)
