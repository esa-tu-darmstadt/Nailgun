#!/usr/bin/env python3
import os
import importlib
import kconfiglib
import shutil
import re

import cvxif
import entrypoint
import error
import kconfig
import longnail
import run_cmd
import scaiev
import simulation
import splitop
import toolchain

from tools.critical_chains import merge_chains

def execute_plugins(entry_point_name):
    results = []
    plugin_folder = "plugins"
    # Walk through the directory, including subdirectories
    for root, dirs, files in os.walk(plugin_folder):
        # We calculate the depth by checking the number of separators in the path
        depth = root[len(plugin_folder):].count(os.sep)

        # We are only interested in directories at depth 1 (directories within the plugin folder)
        if depth == 1:
            for file in files:
                # Check if the file name matches the entry point
                if file == f"{entry_point_name}.py":
                    # Import the module by name. Note: `exec("import plugins.x.y")`
                    # binds the name into this function's locals snapshot, where a
                    # following `eval` cannot see it ("NameError: name 'plugins' is
                    # not defined"), so import and call it directly instead.
                    module = importlib.import_module(
                        f"{plugin_folder}.{os.path.basename(root)}.{entry_point_name}")
                    print(f"INFO: Running {entry_point_name} from {root}")
                    # Plugins read their arguments out of dispatch's module-level state.
                    res = module.main(globals())
                    if res:
                        results.append(res)
    return results

def create_output_folder(base_path, base_name):
    # Start with the base path
    os.makedirs(base_path, exist_ok=True)
    path = os.path.join(base_path, base_name + "_0")
    suffix = 1

    # Check if the directory exists, and if so, add a suffix
    while os.path.exists(path):
        path = os.path.join(base_path, f"{base_name}_{suffix}")
        suffix += 1

    # Create the directory
    os.makedirs(path)
    return path

def get_output_folder(base_path = "outputs", base_name = "run"):
    out_dir = os.getenv("OUTPUT_PATH")
    if out_dir:
        if not os.path.exists(out_dir):
            error.exit_error(f"Explicitly specified output path {out_dir} does not exist!", error.USER_ERROR)
        out_dir = os.path.abspath(out_dir)
    else:
        out_dir = create_output_folder(base_path, base_name)
    return out_dir

def extract_isax_name(mlir_path):
    if not mlir_path:
        return None
    # Extract the isax name directly from the used mlir file
    # Read the entire file into one string variable
    with open(mlir_path, 'r') as file:
        mlir_text = file.read()
    # Define the regex pattern
    pattern = r'(?:coredsl|lil).isax\s+"(\w+)"\s*\{'
    # Search for the pattern
    match = re.search(pattern, mlir_text)
    # Extract the module name if found
    if match:
        isax_name = match.group(1)
    else:
        error.exit_error("Could not extract the module's ISAX name", error.INTERNAL_ERROR)
    return isax_name

def cvxif_isax_name(kconf_syms, isax_name):
    """Name of the ISAX whose module `ISAX_<name>` the CV-X-IF integration
    attaches, or None for the NO_ISAX entry point. `isax_name` is the name
    taken from the ISAX's MLIR, if the entry point has one."""
    if kconf_syms["NO_ISAX_ENTRY_POINT"].str_value == "y":
        return None
    if kconf_syms["SV_ENTRY_POINT"].str_value == "y":
        # No MLIR to take the name from: the SV file is the module's, under
        # the name Longnail writes it.
        sv_file = os.path.basename(kconf_syms["SV_ENTRY_POINT_PATH"].str_value)
        match = re.fullmatch(r"ISAX_(\w+)\.sv", sv_file)
        if not match:
            error.exit_error(f"CV-X-IF integration needs the SV entry point's file to be named "
                             f"after its module, ISAX_<name>.sv; got '{sv_file}'", error.USER_ERROR)
        return match.group(1)
    if isax_name is None:
        error.exit_error("Could not determine the ISAX name for the CV-X-IF integration",
                         error.INTERNAL_ERROR)
    return isax_name

if __name__ == "__main__":
    # Read in Kconfig & .config file
    kconf = kconfiglib.Kconfig("Kconfig")
    config_path = os.getenv("CONFIG_PATH") if os.getenv("CONFIG_PATH") else ".config"
    kconf.load_config(config_path)

    core_name = kconfig.extract_kconfig_enabled(kconfig.extract_core_from_config(kconf.syms))
    scaiev.register_cores()
    scaiev_core_name = scaiev.select_core(core_name)
    core_support = scaiev.get_core_support(scaiev_core_name)

    # Package all results in an output folder
    out_dir = get_output_folder()
    print(f"Output folder: {os.path.relpath(out_dir, '.')}")
    run_cmd.set_log_dir(out_dir)

    # Copy config to output folder to simplify reproducing it
    shutil.copy(config_path, os.path.join(out_dir, "config"))

    mlir_paths, isax_yaml = entrypoint.resolve_mlir_paths(scaiev_core_name, out_dir, kconf.syms)

    only_add_cc_support = kconf.syms["ONLY_PATCH_CC"].str_value == "y"

    critical_chains = []
    iteration = 0
    while True:
        mlir_path = None
        if mlir_paths:
            if only_add_cc_support:
                # Only merge ISAXes — skip HLS scheduling and HW generation.
                # The compiler-patcher invokes its own LIL lowering internally.
                # This path needs only ShortNail passes, so we don't build or
                # call longnail at all.
                sn_path = longnail.get_shortnail_bin()
                if len(mlir_paths) > 1:
                    concat_file = os.path.abspath(os.path.join(out_dir, "pre_merged_isax.mlir"))
                    longnail.concat_mlir_files(mlir_paths, concat_file)
                else:
                    concat_file = mlir_paths[0]
                mlir_path = os.path.abspath(os.path.join(out_dir, "merged_isax.mlir"))
                longnail.merge_isaxes(out_dir, sn_path, concat_file, mlir_path)
            else:
                # Full LN pipeline: merge → schedule → HW-gen (.sv)
                longnail.build_longnail(kconf.syms)
                datasheet = longnail.select_core_datasheet(core_support)
                mlir_path = longnail.run_longnail(mlir_paths, datasheet, kconf.syms, out_dir, iteration, critical_chains)
                # Generate SystemVerilog for any split-datapath operators LN exported.
                # NOT gated on LN_SCHED_ALGO_MI: `-lower-lil-to-hw` exports a splitop YAML
                # whenever a split-datapath operator is instantiated (e.g. a latency>0 mul
                # from the cell library) and references its module in the ISAX SV -- this
                # happens for LEGACY baselines too, not only under resource sharing. Gating
                # on MI left those modules ungenerated -> dangling reference -> genus
                # elaboration failure. run_splitop_gen no-ops when no splitop YAML was
                # exported, so calling it unconditionally is safe.
                splitop.run_splitop_gen(os.path.join(out_dir, "splitops"), out_dir, kconf.syms)
                isax_yaml = longnail.provide_isax_yaml(out_dir)
        # ISAX analysis YAML, consumed only by the dynamic-ISAX clang during
        # simulation / compiler patching. Produce it only if such a consumer
        # will run: generate it from CoreDSL MLIR when the entry point provides
        # one, otherwise take the companion YAML carried by a skip-ahead entry
        # point (PREPARED/SOLUTION/SV start past the CoreDSL stage, so it cannot
        # be regenerated there).
        isax_analysis_yaml = None
        sim_enabled = kconf.syms["SIM_ENABLE"].str_value == "y"
        if only_add_cc_support or sim_enabled:
            if mlir_path is not None and entrypoint.entry_point_has_coredsl(kconf.syms):
                isax_analysis_yaml = toolchain.run_analyze_isax(mlir_path, out_dir)
            else:
                isax_analysis_yaml = entrypoint.resolve_analysis_yaml(kconf.syms)
                if isax_analysis_yaml is None and sim_enabled:
                    print("Warning: no ISAX analysis YAML available for this entry "
                          "point; testbench compilation will run without -misax-desc "
                          "(ISAX instructions cannot be assembled/disassembled). Set "
                          "ISAX_ANALYSIS_YAML_PATH to enable it.")

        isax_name = None
        if mlir_path is not None and os.path.exists(mlir_path):
            isax_name = extract_isax_name(mlir_path)

        # Integrate the ISAX into the core: SCAIE-V splices it into the
        # pipeline; CV-X-IF cores get glue on the eXtension interface instead.
        if not only_add_cc_support:
            if core_support.uses_cvxif():
                cvxif.run_cvxif(scaiev_core_name, isax_yaml,
                                cvxif_isax_name(kconf.syms, isax_name), out_dir, kconf.syms)
            else:
                scaiev.build_scaiev(kconf.syms)
                scaiev.run_scaiev(scaiev_core_name, isax_yaml, out_dir, kconf.syms)

        # Optionally run the simulation
        simulation.run_simulation(out_dir, scaiev_core_name, kconf.syms, isax_name, only_add_cc_support, isax_analysis_yaml)

        new_critical_chains = []
        if not only_add_cc_support:
            syn_dir_suffix = f"_{iteration}"
            # Optionally run synthesis plugins.
            new_critical_chains = execute_plugins("synthesis_plugin")

        # None or empty
        if not new_critical_chains or len(new_critical_chains) == 0 or len(new_critical_chains[0]) == 0:
            print("Done!")
            break
        else:
            assert(len(new_critical_chains) == 1)
            assert(len(new_critical_chains[0]) > 0)
            print(f"Found critical chains: {new_critical_chains[0]}\n")
            critical_chains = merge_chains(critical_chains, new_critical_chains[0])

        iteration += 1
