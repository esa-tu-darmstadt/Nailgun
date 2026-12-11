import os
import re

def read_file_lines(filename):
    lines = []
    with open(filename, 'r') as file:
        for line in file:
            # Strip newline character and truncate whitespace from both ends
            line = line.strip()
            # Skip empty lines
            if line:
                lines.append(line)
    return lines

def find_verilog_srcs(source_folder, blacklist = []):
    # Blacklist unnecessary files, ones that might break the build
    blacklist = [os.path.join(source_folder, f) for f in blacklist]

    v_sources = []
    # Iterate over the contents of the source folder
    for item in os.listdir(source_folder):
        source_item = os.path.join(source_folder, item)

        if source_item in blacklist or not os.path.isfile(source_item) or not source_item.endswith(".v"):
            continue

        v_sources.append(os.path.abspath(source_item))
    return v_sources

def read_flist(path, variables = None):
    """Read a simulator file list (`.f` / `.flist`).

    Returns (sources, include dirs, defines) in file order, without duplicate
    sources. `${NAME}` is replaced from `variables`; a name missing there is a
    ValueError. Nested lists are followed, `-F` relative to the list that
    names it and `-f` relative to the working directory, as simulators do.
    Comments (`//`, `#`) and other options are skipped.
    """
    variables = variables or {}
    srcs, incdirs, defines = [], [], []

    def read(flist):
        def expand(match):
            if match.group(1) not in variables:
                raise ValueError(f"{flist}: undefined variable {match.group(0)}")
            return variables[match.group(1)]

        for line in read_file_lines(flist):
            if line.startswith(("//", "#")):
                continue
            line = re.sub(r"\$\{(\w+)\}", expand, line)
            if line.startswith("+incdir+"):
                incdirs.append(line[len("+incdir+"):].rstrip("/"))
            elif line.startswith("+define+"):
                defines.extend(d for d in line[len("+define+"):].split("+") if d)
            elif line.startswith("-F "):
                read(os.path.join(os.path.dirname(flist), line[3:].strip()))
            elif line.startswith("-f "):
                read(line[3:].strip())
            elif line.startswith(("+", "-")):
                continue
            elif line not in srcs:
                srcs.append(line)

    read(path)
    return srcs, incdirs, defines

# SCAIE-V's cv32e40x_tb_wrapper.v (module `testbench`) and its OBI->AXI4
# adapter: the cocotb wrapper of every design that presents the port list of
# SCAIE-V's CV32E40X/CV32E40P maketop top.
CV32E40X_TB_WRAPPER_FILES = ("cv32e40x_tb_wrapper.v", "obi_axi_adapter.sv")

# The buses that wrapper exposes, with the memory map
# sim/linker_scripts/CV32E40X_link.ld is written for.
CV32E40X_TB_ENV_VARS = (
    # Number of Bus slave interfaces the simulator should instantiate.
    "NUM_BUSSI=2",
    # Types and port names for each Bus SI.
    "BUSSI0_TYPE=AXI4",
    "BUSSI0_SIGNAME=m_axi_instr",
    "BUSSI1_TYPE=AXI4",
    "BUSSI1_SIGNAME=m_axi_data",
    # Bus SI index for IMEM.
    "IMEM_BUSIDX=0",
    # The base address of the instruction memory on the bus.
    "IMEM_BASE=80000000",
    # The address of the exception handler on the instruction bus, for error detection (optional).
    "EXCEPTION_BASE=00000020",
    # Bus SI index for DMEM.
    "DMEM_BUSIDX=1",
    # The base address of the data memory on the bus.
    "DMEM_BASE=80100000",
    # The physical size of the data memory.
    "DMEM_SIZE=00100000",
    # Bus SI index for CTRL.
    "CTRL_BUSIDX=1",
    # The base address of the MMIO control block on the bus (for completion IRQ).
    "CTRL_BASE=80200000",
)

# Extra cocotb Makefile lines for the CV32E40* cores, keyed by simulator.
CV32E40_SIM_MAKEFILE_ARGS = {
    "verilator": """
# Verilator throws lots of warnings on the core. Ignoring some of them.
EXTRA_ARGS+=-Wno-WIDTHEXPAND -Wno-LITENDIAN -Wno-WIDTHTRUNC -Wno-BLKANDNBLK
"""
}
