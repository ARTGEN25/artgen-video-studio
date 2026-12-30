CXX ?= g++
CXXFLAGS ?= -std=c++17 -O3 -fopenmp -Wall -Wextra
LDFLAGS ?= -fopenmp

BIN_DIR ?= bin
OBJ_DIR ?= obj
TARGET := $(BIN_DIR)/video_probe
SRC := src/probe_main.cpp
OBJ := $(OBJ_DIR)/probe_main.o

.PHONY: all clean

all: $(TARGET)

$(TARGET): $(OBJ) | $(BIN_DIR)
	$(CXX) $(CXXFLAGS) -o $@ $< $(LDFLAGS)

$(OBJ): $(SRC) | $(OBJ_DIR)
	$(CXX) $(CXXFLAGS) -c $< -o $@

$(BIN_DIR) $(OBJ_DIR):
	mkdir -p $@

clean:
	rm -rf $(BIN_DIR) $(OBJ_DIR)
