TOPLEVEL_LANG = vhdl
SIM ?= ghdl

TOPLEVEL = fifo
MODULE = test_fifo_cocotb

VHDL_SOURCES = $(PWD)/../rtl/fifo.vhd
PYTHONPATH := $(PWD):$(PWD)/...:$(PWD)/../verif:$(PWD)/../software_model
include $(shell cocotb-config --makefiles)/Makefile.sim