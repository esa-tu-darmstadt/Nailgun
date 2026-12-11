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
