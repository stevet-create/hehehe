cmake_minimum_required(VERSION 3.16)
project(BreathalyzerCalibration LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_AUTOMOC ON)
set(CMAKE_AUTORCC ON)
set(CMAKE_AUTOUIC ON)

find_package(Qt6 REQUIRED COMPONENTS Core Gui Widgets SerialPort Charts)

if (MSVC)
    set(CMAKE_MSVC_RUNTIME_LIBRARY "MultiThreaded$<$<CONFIG:Debug>:Debug>")
endif()

add_executable(breathalyzer
    src/main.cpp
)

target_include_directories(breathalyzer PRIVATE ${CMAKE_CURRENT_SOURCE_DIR}/include)

target_link_libraries(breathalyzer PRIVATE
    Qt6::Core
    Qt6::Gui
    Qt6::Widgets
    Qt6::SerialPort
    Qt6::Charts
)

if (WIN32)
    # Ensure a lightweight, console-free executable on Windows
    set_target_properties(breathalyzer PROPERTIES WIN32_EXECUTABLE TRUE)
endif()
