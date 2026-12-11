import os

from scaiev import CoreSupport, CoreExtensions
from cores.utils.cv32e40_testbench import CV32E40Testbench
from cores.utils.helpers import drop_cv32e40x_sim_srcs, read_flist

import yaml

class CV32E40_Support(CV32E40Testbench, CoreSupport):
    def copy_blacklist(self) -> list[str]:
        return [
            # CV32E40P
            "deps/scaie-v/CoresSrc/CV32E40P/.git", # unnecessary
            # CV32E40X
            "deps/scaie-v/CoresSrc/CV32E40X/.git", # unnecessary
        ]
    def run_extra_build_steps(self, target_dir, kconf_syms) -> None:
        pass
    def get_extensions(self) -> CoreExtensions:
        return CoreExtensions(['I','M','Zicsr'], "ilp32", 32)

    def get_linker_file(self) -> str:
        return self._get_linker_file("CV32E40X")
    def get_specific_startup_file(self) -> str:
        return self._get_specific_startup_file("CV32E40X")

class CV32E40XSupport(CV32E40_Support):
    def has_isax_support(self) -> bool:
        return True
    def get_longnail_datasheet_name(self) -> str:
        return "CV32E40X.yaml"
    def get_srcs_folder_name(self) -> str:
        return "CV32E40X"
    def get_maketop(self) -> str:
        return "cv32e40x_maketop.py"

    # -> tb srcs, core srcs, tb top module, core top module, include dirs, defines, extra sim makefile args
    def get_core_srcs(self, scal_sources, core_dir) -> tuple[list[str], list[str], str, str, list[str], list[str], dict[str, str]]:
        core_srcs, include_dirs, _ = read_flist(os.path.join(core_dir, "cv32e40x_manifest.flist"),
                                                {"DESIGN_RTL_DIR": "rtl"})
        defines = [
            "COREV_ASSERT_OFF"
        ]
        return self.get_tb_wrapper_files(), core_srcs + ["cv32e40x_top.sv"] + scal_sources, "testbench", "top", include_dirs, defines, self.get_sim_makefile_args()

    def filter_synthesis_core_srcs(self, core_srcs, core_dir) -> list[str]:
        # The remaining simulation-only constructs (the top's cv32e40x_core_log
        # and the wrapper's ex_wb_pipe relay feeding it) are `ifndef SYNTHESIS
        # in SCAIE-V's top template and the fork's cv32e40x_scaiev_wrapper.sv.
        return drop_cv32e40x_sim_srcs(core_srcs, "CV32E40X")

class CV32E40PSupport(CV32E40_Support):
    def has_isax_support(self) -> bool:
        return False
    def get_longnail_datasheet_name(self) -> str:
        return None
    def get_srcs_folder_name(self) -> str:
        return "CV32E40P"
    def get_maketop(self) -> str:
        return "cv32e40p_maketop.py"

    # -> tb srcs, core srcs, tb top module, core top module, include dirs, defines, extra sim makefile args
    def get_core_srcs(self, scal_sources, core_dir) -> tuple[list[str], list[str], str, str, list[str], list[str], dict[str, str]]:
        with open(os.path.join(core_dir, "src_files.yml")) as prj_yaml_desc:
            prj_desc = yaml.safe_load(prj_yaml_desc)
        core_srcs = prj_desc["cv32e40p"]["files"] + prj_desc["cv32e40p_regfile_verilator"]["files"] + ["bhv/cv32e40p_sim_clock_gate.sv"]
        defines = [
            # "COREV_ASSERT_OFF"
        ]
        include_dirs = prj_desc["cv32e40p"]["incdirs"]
        return self.get_tb_wrapper_files(), core_srcs + ["cv32e40p_top.sv"] + scal_sources, "testbench", "top", include_dirs, defines, self.get_sim_makefile_args()

def get_supported_cores():
    return [
        ("CORE_CV32E40P", "CV32E40P", CV32E40PSupport()),
        ("CORE_CV32E40X", "CV32E40X", CV32E40XSupport()),
    ]
