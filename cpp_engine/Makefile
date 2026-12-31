CXX ?= g++
CXXFLAGS ?= -std=c++17 -O3 -fopenmp -Wall -Wextra
LDFLAGS ?= -fopenmp

BIN_DIR ?= bin
OBJ_DIR ?= obj
HEADERS := $(wildcard include/*.hpp) $(wildcard third_party/*.hpp)

PROBE_TARGET := $(BIN_DIR)/video_probe
SCENE_TARGET := $(BIN_DIR)/scene_render
SELFTEST_TARGET := $(BIN_DIR)/engine_selftest
TARGETS := $(PROBE_TARGET) $(SCENE_TARGET) $(SELFTEST_TARGET)

.PHONY: all clean probe scene selftest

all: $(TARGETS)

probe: $(PROBE_TARGET)
scene: $(SCENE_TARGET)
selftest: $(SELFTEST_TARGET)

$(PROBE_TARGET): $(OBJ_DIR)/probe_main.o | $(BIN_DIR)
	$(CXX) $(CXXFLAGS) -o $@ $< $(LDFLAGS)

$(SCENE_TARGET): $(OBJ_DIR)/scene_render.o | $(BIN_DIR)
	$(CXX) $(CXXFLAGS) -o $@ $< $(LDFLAGS)

$(SELFTEST_TARGET): $(OBJ_DIR)/engine_selftest.o | $(BIN_DIR)
	$(CXX) $(CXXFLAGS) -o $@ $< $(LDFLAGS)

$(OBJ_DIR)/probe_main.o: src/probe_main.cpp | $(OBJ_DIR)
	$(CXX) $(CXXFLAGS) -c $< -o $@

$(OBJ_DIR)/scene_render.o: src/scene_render.cpp $(HEADERS) | $(OBJ_DIR)
	$(CXX) $(CXXFLAGS) -Iinclude -Ithird_party -c $< -o $@

$(OBJ_DIR)/engine_selftest.o: src/engine_selftest.cpp $(HEADERS) | $(OBJ_DIR)
	$(CXX) $(CXXFLAGS) -Iinclude -Ithird_party -c $< -o $@

$(BIN_DIR) $(OBJ_DIR):
	mkdir -p $@

clean:
	rm -rf $(BIN_DIR) $(OBJ_DIR)
