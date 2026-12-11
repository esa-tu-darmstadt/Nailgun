class CV32E40Testbench:
    """Simulation setup shared by the core supports whose top presents the
    port list of SCAIE-V's CV32E40X/CV32E40P maketop top: the SCAIE-V
    CV32E40P and CV32E40X, and the CV-X-IF attached CV32E40X and CV32E40PX.

    A mixin: list it before the CoreSupport base class.
    """

    def get_tb_wrapper_files(self) -> list[str]:
        # SCAIE-V's cocotb wrapper (module `testbench`) and its OBI->AXI4
        # adapter, relative to SCAIE-V's util/maketop.
        return ["cv32e40x_tb_wrapper.v", "obi_axi_adapter.sv"]

    def get_tb_env_vars(self, kconf_syms) -> list[str]:
        # The buses that wrapper exposes, with the memory map
        # sim/linker_scripts/CV32E40X_link.ld is written for.
        return [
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
        ]

    def get_sim_makefile_args(self) -> dict[str, str]:
        # Extra cocotb Makefile lines, keyed by simulator.
        return {
            "verilator": """
# Verilator throws lots of warnings on the core. Ignoring some of them.
EXTRA_ARGS+=-Wno-WIDTHEXPAND -Wno-LITENDIAN -Wno-WIDTHTRUNC -Wno-BLKANDNBLK
"""
        }


class CV32E40XSynthesisSources:
    """Synthesis source filter shared by the core supports built from a
    `cv32e40x_manifest.flist`: the SCAIE-V CV32E40X fork and the CV-X-IF
    attached upstream CV32E40X.

    A mixin: list it before the CoreSupport base class.
    """

    # The manifest's simulation-only files: the RVFI tracer (unsynthesizable:
    # `parameter string` in cv32e40x_rvfi_sim_trace.sv) and
    # bhv/cv32e40x_wrapper.sv, the RVFI and assertion wrapper around the core.
    SIM_ONLY_SRC_MARKERS = ("cv32e40x_rvfi", "cv32e40x_wrapper.sv")

    def filter_synthesis_core_srcs(self, core_srcs, core_dir) -> list[str]:
        kept = [s for s in core_srcs
                if not any(m in s for m in self.SIM_ONLY_SRC_MARKERS)]
        if len(kept) != len(core_srcs):
            print(f" - {self.get_srcs_folder_name()}: dropped "
                  f"{len(core_srcs) - len(kept)} simulation-only core source(s) "
                  f"from the synthesis list")
        return kept
