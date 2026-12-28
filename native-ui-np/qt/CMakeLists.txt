# The kiosk interface for the browser (Qt for WebAssembly, single thread).
# Sources: OSMIUM_SRC, prepared by prepare.py from the Osmium Sound
# repository; QML and assets are not compiled in, the page unpacks them.
cmake_minimum_required(VERSION 3.21)
project(osmium_kiosk_demo LANGUAGES C CXX)
set(CMAKE_CXX_STANDARD 17)
set(CMAKE_AUTOMOC ON)

find_package(Qt6 REQUIRED COMPONENTS Core Gui Network Qml Quick)

if(NOT OSMIUM_SRC)
  message(FATAL_ERROR "OSMIUM_SRC (the output of prepare.py) is required")
endif()
if(NOT OSMIUM_QML)
  message(FATAL_ERROR "OSMIUM_QML (native-ui-qt/qml of the checkout) is required")
endif()
file(GLOB SRC_CPP ${OSMIUM_SRC}/*.cpp)
file(GLOB SRC_H ${OSMIUM_SRC}/*.h)
file(GLOB SRC_C ${OSMIUM_SRC}/*.c)

qt_add_executable(hifi-qt ${CMAKE_CURRENT_SOURCE_DIR}/wasm/main.cpp ${SRC_CPP} ${SRC_H} ${SRC_C})
# linux/input.h for the remote-control code, which in the browser only maps
# keyboard keys (no /dev/input there)
target_include_directories(hifi-qt PRIVATE ${OSMIUM_SRC} ${CMAKE_CURRENT_SOURCE_DIR}/wasm/include)
target_link_libraries(hifi-qt PRIVATE Qt6::Core Qt6::Gui Qt6::Network Qt6::Qml Qt6::Quick)
# Qt 6.8.2's network reply frees a cancelled request twice (#163: the page
# freezes after resizing the window, which cancels the covers being loaded) and
# never frees a completed one.
# qtfix/ holds Qt's own file with that corrected: linked here, it takes the place
# of the one in libQt6Network.a. To drop once Qt clears m_fetch in close().
if(NOT Qt6_VERSION VERSION_EQUAL 6.8.2)
  message(FATAL_ERROR "qtfix/qnetworkreplywasmimpl.cpp is Qt 6.8.2's: update or drop it for Qt ${Qt6_VERSION}")
endif()
set(QTFIX ${CMAKE_CURRENT_SOURCE_DIR}/wasm/qtfix/qnetworkreplywasmimpl.cpp)
set(QTFIX_INC ${QT6_INSTALL_PREFIX}/${QT6_INSTALL_HEADERS}/QtNetwork/${Qt6_VERSION}/QtNetwork/private)
set(QTFIX_MOC ${CMAKE_CURRENT_BINARY_DIR}/qtfix/moc_qnetworkreplywasmimpl_p.cpp)
qt_generate_moc(${QTFIX_INC}/qnetworkreplywasmimpl_p.h ${QTFIX_MOC})
set_source_files_properties(${QTFIX} PROPERTIES SKIP_AUTOMOC ON OBJECT_DEPENDS ${QTFIX_MOC}
  INCLUDE_DIRECTORIES "${QTFIX_INC};${CMAKE_CURRENT_BINARY_DIR}/qtfix")
target_sources(hifi-qt PRIVATE ${QTFIX})
target_link_libraries(hifi-qt PRIVATE Qt6::CorePrivate Qt6::NetworkPrivate)
# a static build links only the QML modules it finds imported in these files
set_target_properties(hifi-qt PROPERTIES QT_QML_ROOT_PATH ${OSMIUM_QML})
# (Qt 6.8.2 needs scripts/fix-qt-static.py once, see there)
# the page unpacks the interface's files into Module.FS (Qt exports FS)
target_link_options(hifi-qt PRIVATE -sFORCE_FILESYSTEM=1)
