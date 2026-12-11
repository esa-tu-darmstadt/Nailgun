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

def drop_cv32e40x_sim_srcs(core_srcs, label):
    """Remove the simulation-only files of a `cv32e40x_manifest.flist`.

    The manifest lists the RVFI tracer (unsynthesizable: `parameter string`
    in cv32e40x_rvfi_sim_trace.sv) and `bhv/cv32e40x_wrapper.sv`, the RVFI and
    assertion wrapper around the core. `label` names the core in the log line.
    """
    markers = ("cv32e40x_rvfi", "cv32e40x_wrapper.sv")
    kept = [s for s in core_srcs if not any(m in s for m in markers)]
    if len(kept) != len(core_srcs):
        print(f" - {label}: dropped {len(core_srcs) - len(kept)} "
              f"simulation-only core source(s) from the synthesis list")
    return kept
