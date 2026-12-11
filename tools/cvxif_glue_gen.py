#!/usr/bin/env python3
"""CV-X-IF glue logic generator.

Turns a Longnail-generated ISAX (described by its ``ISAX_<name>.yaml``,
scheduled against ``deps/longnail/datasheets/CVXIF.yaml``) into SystemVerilog
glue that attaches it to a CORE-V-XIF (CV-X-IF) host.

This is a standalone alternative to SCAIE-V: the core RTL is not touched at
all, only the standard eXtension interface is used.

The output is ``cvxif_glue.sv`` (module ``cvxif_glue``) with flat CV-X-IF
ports.  The per-core wrappers that bind it to a core's interface flavour are
static sources in ``tools/cvxif_sim/cvxif_coproc_<core>.sv``.

What the glue does
------------------
1. **Decode.**  Every offered instruction word is matched against the ISAX's
   encoding masks; the match drives ``issue_resp.accept`` and
   ``issue_resp.writeback``.  Unknown instructions are rejected in the same
   cycle (``issue_ready = 1``, ``accept = 0``) so the core never waits on us.

2. **Issue.**  The instruction enters stage 0 in its issue cycle;
   ``issue_ready`` is withheld while stage 0 is held or while an operand the
   instruction needs is not yet valid (``rs_valid``).  With ``--input-buffer``
   it is latched into a one-entry buffer first, which decouples the core's ID
   stage from the ISAX pipeline at the cost of a cycle.

3. **Speculative execution.**  Instructions execute before the core commits
   them; only the result transaction waits for the commit, since CV-X-IF
   forbids speculative results, not speculative execution.  Every in-flight
   entry tracks its own commit, and a ``commit_kill`` for its id drops it in
   place.  The ISAX has no architectural state, so nothing has to be rolled
   back and the ISAX is not told (``RdFlush`` is not provided).

4. **Shadow pipeline.**  A rigid in-order pipeline of ``LMAX+1`` stages (the
   stages the ISAX actually uses, i.e. the virtual datasheet's pipeline)
   carries valid / commit / id / rd / we / decode index / result payload alongside
   the ISAX datapath.  It generates every ``RdIValid_*`` and ``RdStall_*``
   input of the ISAX and consumes its ``WrStall_*`` outputs:

       rdstall[LMAX] = result back-pressure
       rdstall[s]    = rdstall[s+1] | wrstall[s+1]      (s < LMAX)
       hold[s]       = rdstall[s]   | wrstall[s]

   ``RdStall`` deliberately excludes the same stage's ``WrStall``, as SCAIE-V's
   core-interface contract requires.

   The pipeline is as deep as the ISAX needs, taken from the stages that appear
   in the ISAX's schedule (not from the datasheet's ``last stage``).
   Because both ends of CV-X-IF are handshakes, an arbitrarily long ISAX just
   means a longer shadow pipeline -- there is no need for a decoupled writeback
   path, and CVXIF.yaml gives WrRD no ``latest``, so the scheduler never
   decouples it.  A ``_spawn`` port therefore means the ISAX was scheduled
   against another datasheet, and is rejected.

5. **Result.**  Every accepted+committed instruction produces exactly one
   result transaction -- including instructions that do not write rd, which
   the interface requires to report back with ``we = 0``.

Not supported (see the datasheet header for the reasoning): ``RdPC``/``WrPC``,
``RdRD``, ``RdMem``/``WrMem``, ``RdX``/``WrX`` (``XRd``/``XWr`` in the ISAX
YAML), ``MultiRdMem``/``MultiWrMem``, ``RdFlush``,
``always`` blocks, data-dependent ``WrRD`` valid, and custom registers.  Each
is reported with a diagnostic instead of being silently mis-generated.

Usage
-----
    tools/cvxif_glue_gen.py outputs/run_N/ISAX_FOO.yaml --isax-name FOO -o outputs/run_N
    tools/cvxif_glue_gen.py --no-isax -o outputs/run_N

The ISAX YAML and the ISAX's name are the only inputs: the module is
``ISAX_<name>`` and its ports follow from the schedule entries.  ``--no-isax``
writes a ``cvxif_glue`` with the same ports that accepts no instruction, for a
design without an ISAX.
"""

from __future__ import annotations

import argparse
import os
import sys
from dataclasses import dataclass, field

import yaml

# --------------------------------------------------------------------------
# ISAX description (ISAX_<name>.yaml)
# --------------------------------------------------------------------------


class GlueError(Exception):
    """A property of the ISAX that CV-X-IF cannot express."""


@dataclass
class Instruction:
    name: str
    mask: str
    # The schedule entries: `interface`, `stage` and optional flags.
    schedule: list[dict] = field(default_factory=list)

    def uses(self, iface: str) -> bool:
        return any(entry.get("interface") == iface for entry in self.schedule)


@dataclass
class IsaxDesc:
    name: str
    instructions: list[Instruction]


def parse_isax_yaml(path: str, name: str) -> IsaxDesc:
    """Read the ISAX description `path` of the ISAX called `name`."""
    with open(path) as f:
        doc = yaml.safe_load(f)
    if not isinstance(doc, list):
        raise GlueError(f"{path}: expected a YAML list at the top level")

    instructions: list[Instruction] = []

    for entry in doc:
        if not isinstance(entry, dict):
            raise GlueError(f"{path}: unexpected list element {entry!r}")
        if "register" in entry:
            raise GlueError(
                f"{path}: ISAX declares the custom register '{entry['register']}'. "
                "The CV-X-IF glue does not implement custom registers.")
        elif "instruction" in entry:
            mask = entry.get("mask")
            if not isinstance(mask, str):
                raise GlueError(
                    f"{path}: instruction '{entry['instruction']}' needs an encoding "
                    f"`mask` string, got {mask!r}")
            schedule = entry.get("schedule") or []
            if not isinstance(schedule, list) or not all(
                    isinstance(s, dict) for s in schedule):
                raise GlueError(
                    f"{path}: instruction '{entry['instruction']}' has a malformed "
                    "`schedule`")
            instructions.append(Instruction(entry["instruction"], mask, schedule))
        elif "always" in entry:
            raise GlueError(
                f"{path}: ISAX '{entry['always']}' is an `always` block. CV-X-IF "
                "only ever hands over instructions; there is no interface through "
                "which a free-running ISAX could observe or drive the core.")
        elif "last stage" in entry:
            pass
        else:
            raise GlueError(f"{path}: unrecognised entry {sorted(entry)}")

    if not instructions:
        raise GlueError(f"{path}: no instructions")
    return IsaxDesc(name, instructions)


def mask_to_care_value(mask: str) -> tuple[int, int]:
    """Encoding mask (MSB-first, '-' = don't care) -> (care, value) bit masks."""
    if len(mask) != 32:
        raise GlueError(f"encoding mask '{mask}' is {len(mask)} bits, expected 32")
    care = 0
    value = 0
    for i, ch in enumerate(mask):
        bit = 31 - i
        if ch == "-":
            continue
        if ch not in "01":
            raise GlueError(f"encoding mask '{mask}' has an invalid character '{ch}'")
        care |= 1 << bit
        if ch == "1":
            value |= 1 << bit
    return care, value


# --------------------------------------------------------------------------
# ISAX module ports
# --------------------------------------------------------------------------

# Interfaces CV-X-IF cannot serve, with the reason reported to the user.
_UNSUPPORTED_IFACES = {
    "RdPC": "x_issue_req_t carries no program counter",
    "WrPC": "CV-X-IF explicitly excludes control-transfer instructions",
    "RdRD": "the interface offers rs1/rs2 only, there is no read port for rd",
    "RdMem": "the memory (request/response) interface was removed in CV-X-IF v1.0",
    "WrMem": "the memory (request/response) interface was removed in CV-X-IF v1.0",
    "MultiRdMem": "no counterpart in CV-X-IF",
    "MultiWrMem": "no counterpart in CV-X-IF",
    # The datasheet interfaces RdX / WrX.
    "XRd": "CV-X-IF has no register-file access by index",
    "XWr": "CV-X-IF has no register-file access by index",
    "RdFlush": "the glue drops a killed instruction without notifying the ISAX",
}

# Interface -> (direction, width) of its port on the ISAX module.
_IFACE_PORTS = {
    "RdInstr": ("input", 32),
    "RdRS1": ("input", 32),
    "RdRS2": ("input", 32),
    "RdIValid": ("input", 1),
    "RdStall": ("input", 1),
    "WrStall": ("output", 1),
    "WrRD": ("output", 32),
}

# What CV-X-IF hands over at issue. The glue provides it in stage 0 only.
_ISSUE_IFACES = ("RdInstr", "RdRS1", "RdRS2")


@dataclass
class IsaxPort:
    name: str
    direction: str         # "input" / "output"
    width: int
    head: str              # interface: "RdRS1", "WrRD", ...
    instr: str             # instruction name
    stage: int
    kind: str = ""         # "" for the data port, or "validReq"


def isax_ports(desc: IsaxDesc) -> list[IsaxPort]:
    """Ports of the ISAX module besides clock and reset.

    Longnail emits one port per schedule entry, named after SCAIE-V's scheme
    `<interface>_<instruction>_<stage>_<i|o>`; an entry with `has valid` adds
    `<interface>_validReq_<instruction>_<stage>_o`.

    This holds for a schedule against CVXIF.yaml. A datasheet that bounds WrRD
    with a `latest` makes Longnail move a later write to a `WrRD_spawn_*` port;
    the YAML marks that only for a decoupled write (`is decoupled`), so a
    stalling write past such a bound is not recognised here and the generated
    instance then names a port the ISAX module does not have.
    """
    out: list[IsaxPort] = []
    for instr in desc.instructions:
        for entry in instr.schedule:
            iface = entry.get("interface")
            stage = entry.get("stage")
            if not isinstance(iface, str) or not isinstance(stage, int):
                raise GlueError(
                    f"instruction '{instr.name}': schedule entry {entry!r} needs an "
                    "`interface` name and an integer `stage`")
            where = f"instruction '{instr.name}', {iface} in stage {stage}"
            if iface in _UNSUPPORTED_IFACES:
                raise GlueError(
                    f"{where}: the CV-X-IF glue cannot provide this interface: "
                    f"{_UNSUPPORTED_IFACES[iface]}.")
            if iface not in _IFACE_PORTS:
                raise GlueError(f"{where}: unrecognised interface")
            if entry.get("is decoupled"):
                raise GlueError(
                    f"{where}: decoupled (spawn) interface. CVXIF.yaml never "
                    "decouples WrRD (it has no `latest`); was the ISAX scheduled "
                    "against another datasheet?")
            if iface in _ISSUE_IFACES and stage != 0:
                raise GlueError(
                    f"{where}: CV-X-IF hands the instruction word and the operands "
                    "over once, at issue, and the glue provides them in stage 0 "
                    "only. CVXIF.yaml pins these reads there (`latest: 0`); was the "
                    "ISAX scheduled against another datasheet?")

            direction, width = _IFACE_PORTS[iface]
            suffix = "i" if direction == "input" else "o"
            out.append(IsaxPort(f"{iface}_{instr.name}_{stage}_{suffix}",
                                direction, width, iface, instr.name, stage))
            if entry.get("has valid"):
                out.append(IsaxPort(f"{iface}_validReq_{instr.name}_{stage}_o",
                                    "output", 1, iface, instr.name, stage, "validReq"))
    return out


# --------------------------------------------------------------------------
# SystemVerilog emission
# --------------------------------------------------------------------------


class SvWriter:
    def __init__(self) -> None:
        self.lines: list[str] = []

    def __call__(self, text: str = "") -> None:
        """Emit one line, or a block of lines.

        A block is a triple-quoted string that starts with a newline and ends with the
        indentation of its closing quotes. That indentation is stripped from every
        line, so a block is indented like the code around it and the SystemVerilog
        indentation is whatever the lines have beyond the closing quotes.
        """
        if "\n" not in text:
            self.lines.append(text)
            return
        first, *body, margin = text.split("\n")
        if first or margin.strip():
            raise ValueError("a block starts with a newline and ends with the "
                             "indentation of its closing quotes")
        for line in body:
            if not line.strip():
                self.lines.append("")
            elif line.startswith(margin):
                self.lines.append(line[len(margin):])
            else:
                raise ValueError(f"block line indented less than its closing quotes: "
                                 f"{line!r}")

    def section(self, title: str) -> None:
        self(f"""

          // {"-" * 72}
          // {title}
          // {"-" * 72}
        """)

    def text(self) -> str:
        return "\n".join(self.lines) + "\n"


def _sv_hex(value: int, width: int = 32) -> str:
    return f"{width}'h{value:0{(width + 3) // 4}x}"


def _or_terms(terms: list[str], zero: str = "1'b0") -> str:
    if not terms:
        return zero
    if len(terms) == 1:
        return terms[0]
    return "(" + " | ".join(terms) + ")"


class GlueGenerator:
    def __init__(self, desc: IsaxDesc, cports: list[IsaxPort],
                 isax_module: str, yaml_src: str,
                 input_buffer: bool = False, ooo_result: bool = True):
        self.desc = desc
        self.cports = cports
        self.isax_module = isax_module
        self.yaml_src = yaml_src
        # Without the input buffer the core's operand bus feeds the stage-0 registers
        # combinationally -- measured arriving at ~92% of the period on CV32E40X -- so
        # leaving it out trades 125 register bits for the interface's worst timing path.
        self.input_buffer = input_buffer

        self.instrs = desc.instructions
        self.idx = {ins.name: i for i, ins in enumerate(self.instrs)}
        self.n = len(self.instrs)

        self.lmax = max((cp.stage for cp in cports), default=0)

        self._check_unsupported()

        self.by_head: dict[str, list[IsaxPort]] = {}
        for cp in cports:
            self.by_head.setdefault(cp.head, []).append(cp)

        # Which instructions write rd (statically -> issue_resp.writeback).
        self.wb_instrs = sorted({cp.instr for cp in self.by_head.get("WrRD", [])
                                 if cp.kind == ""})
        # Operand needs, for the rs_valid gating at issue.
        self.rs1_instrs = sorted({i.name for i in self.instrs if i.uses("RdRS1")})
        self.rs2_instrs = sorted({i.name for i in self.instrs if i.uses("RdRS2")})

        self.wrrd_at: dict[int, list[IsaxPort]] = {}
        for cp in self.by_head.get("WrRD", []):
            if cp.kind == "":
                self.wrrd_at.setdefault(cp.stage, []).append(cp)
        self.min_wr = min(self.wrrd_at) if self.wrrd_at else None
        # Out-of-order result emission: hand each result over at the stage that produces
        # it instead of dragging it to LMAX through 32-bit staging registers. Only sound
        # if no instruction still needs the shadow pipeline AFTER its WrRD -- an entry is
        # retired at the stage it emits from, so a later RdIValid/RdStall for it would
        # never fire. Checked here rather than assumed.
        #
        # And only if EVERY instruction has a WrRD: the result bids are built from the WrRD
        # stages, so an instruction without one would never produce its result
        # transaction. CV-X-IF requires one per accepted+committed instruction, and
        # CV32E40X waits for it in WB regardless of issue_resp.writeback (CV32E40PX only
        # tracks pending writebacks). The in-order emitter hands every instruction's
        # result over at LMAX, we = 0 included.
        self.ooo_result = ooo_result
        if ooo_result:
            last_wr, last_obs = {}, {}
            for head, cps in self.by_head.items():
                for cp in cps:
                    if head == "WrRD":
                        last_wr[cp.instr] = max(last_wr.get(cp.instr, 0), cp.stage)
                    else:
                        last_obs[cp.instr] = max(last_obs.get(cp.instr, 0), cp.stage)
            bad = [i for i, w in last_wr.items() if last_obs.get(i, 0) > w]
            no_wr = [i.name for i in self.instrs if i.name not in last_wr]
            if bad or no_wr:
                self.ooo_result = False
                if bad:
                    why = (f"{', '.join(sorted(bad)[:3])} observe the interface after their "
                           f"WrRD, so they cannot retire there")
                else:
                    why = (f"{', '.join(sorted(no_wr)[:3])} have no WrRD, so no stage would "
                           f"emit their result")
                print(f"cvxif_glue_gen: out-of-order result emission not applicable "
                      f"({why}); emitting results in order.")
        # Stages that carry an already-captured result payload: everything past
        # the earliest WrRD. The last stage always feeds the result register.
        # OOO emits at the producing stage, so nothing has to ride to LMAX.
        self.data_stages = set() if self.ooo_result else (
                            set(range(self.min_wr + 1, self.lmax + 1))
                            if self.min_wr is not None else set())
        self.res_sel_stages = (set(self.wrrd_at) if self.ooo_result
                               else {self.lmax} | {s - 1 for s in self.data_stages})

        # The issue payload some instruction reads: (interface, signal stem,
        # its source on the issue interface).
        self.issue_fields = [
            (head, stem, src)
            for head, stem, src in (("RdInstr", "instr", "iw"),
                                    ("RdRS1", "rs1", "issue_rs1"),
                                    ("RdRS2", "rs2", "issue_rs2"))
            if head in self.by_head]

    # ---- validation ----------------------------------------------------

    def _check_unsupported(self) -> None:
        wr_stage: dict[str, int] = {}
        for cp in self.cports:
            if cp.head == "WrRD" and cp.kind == "":
                if wr_stage.setdefault(cp.instr, cp.stage) != cp.stage:
                    raise GlueError(
                        f"instruction '{cp.instr}' writes rd in stages "
                        f"{wr_stage[cp.instr]} and {cp.stage}. CV-X-IF returns one "
                        "result per instruction.")
            if cp.head == "WrRD" and cp.kind == "validReq":
                raise GlueError(
                    f"'{cp.name}': instruction '{cp.instr}' writes rd "
                    "conditionally. CV-X-IF requires result.we to equal the "
                    "issue_resp.writeback reported at decode time, so a "
                    "data-dependent writeback cannot be expressed. Make the "
                    "instruction write rd unconditionally.")

    # ---- emission ------------------------------------------------------

    def generate(self) -> str:
        w = SvWriter()
        self._header(w)
        self._ports(w)
        self._decode(w)
        # Cross-section signals, declared before ANY section reads them and
        # `assign`ed where their logic lives: Verilator accepts forward
        # references inside a module, Genus' read_hdl (VLOGPT-20) does not.
        w.section("Cross-section wires (defined in their own sections below)")
        w("""
          wire [LMAX:0]   sp_hold;
          wire            out_stall;
        """)
        self._issue(w)
        # ISAX output wires are referenced by the stall network, the shadow
        # pipeline's result muxes and the result section below. Verilator accepts
        # forward references inside a module; Genus' read_hdl (VLOGPT-20) does
        # not, so declare them before first use.
        self._isax_output_wires(w)
        self._stalls(w)
        self._pipeline(w)
        self._result(w)
        self._isax_instance(w)
        self._assertions(w)
        w("endmodule")
        return w.text()

    def _header(self, w: SvWriter) -> None:
        w(f"""
        // {"=" * 74}
        // CV-X-IF glue logic for ISAX '{self.desc.name}'.
        //
        // Generated by tools/cvxif_glue_gen.py -- DO NOT EDIT.
        //   ISAX description : {self.yaml_src}
        //   ISAX module      : {self.isax_module}
        //   Virtual datasheet: deps/longnail/datasheets/CVXIF.yaml
        //
        // Shadow pipeline stages : 0 .. {self.lmax}
        // Instructions           : {len(self.instrs)}
        //
        // Instructions execute speculatively from the issue handshake; only the
        // result transaction waits for the commit. A killed entry is dropped in
        // place: the ISAX has no state to roll back, so it is not told.
        // {"=" * 74}

        """)

    def _ports(self, w: SvWriter) -> None:
        # Width of the shadow pipeline's decode index. NINSTR==1 still needs one bit.
        idxw = max(1, (self.n - 1).bit_length())
        self._module_head(w)
        w(f"""

          localparam int unsigned LMAX   = {self.lmax};  // last shadow-pipeline stage
          localparam int unsigned NINSTR = {self.n};
          localparam int unsigned IDXW   = {idxw};  // $clog2(NINSTR), the decode carried per stage

          wire isax_rst = ~rst_ni;  // the Longnail ISAX uses an active-high reset
        """)

    def _decode(self, w: SvWriter) -> None:
        w.section("Instruction decode")
        w("""
          wire [31:0] iw = x_issue_req_instr_i;

        """)
        for ins in self.instrs:
            care, value = mask_to_care_value(ins.mask)
            w(f"  // {ins.mask}")
            w(f"  wire dec_{ins.name} = (iw & {_sv_hex(care)}) == {_sv_hex(value)};")
        w("")
        dec_bits = ", ".join(f"dec_{ins.name}" for ins in reversed(self.instrs))
        w(f"""
          wire [NINSTR-1:0] dec = {{{dec_bits}}};
          wire dec_any = |dec;

          // Static per-instruction properties the issue response must report.
          wire dec_wb      = {_or_terms([f"dec_{n}" for n in self.wb_instrs])};
          wire dec_use_rs1 = {_or_terms([f"dec_{n}" for n in self.rs1_instrs])};
          wire dec_use_rs2 = {_or_terms([f"dec_{n}" for n in self.rs2_instrs])};
        """)

    def _issue(self, w: SvWriter) -> None:
        """Issue interface. Both variants end in the same `adm_*` wires: the
        instruction offered to stage 0 this cycle, which the shadow pipeline
        takes when stage 0 is not held."""
        w.section("Issue interface and commit tracking")
        w("""
          assign x_issue_resp_accept_o    = dec_any;
          assign x_issue_resp_writeback_o = dec_wb;

          // Index form of `dec`, encoded once at issue. The shadow pipeline carries
          // this instead of the one-hot; `dec` itself stays for the issue-time
          // decisions that read several of its bits at once.
          logic [IDXW-1:0] dec_idx;
          always_comb begin
            dec_idx = '0;
            for (int unsigned i = 0; i < NINSTR; i++)
              if (dec[i]) dec_idx = IDXW'(i);
          end
          assign x_issue_resp_dualwrite_o = 1'b0;   // X_RFW_WIDTH == XLEN
          assign x_issue_resp_dualread_o  = 3'b000; // X_RFR_WIDTH == XLEN
          assign x_issue_resp_loadstore_o = 1'b0;   // no memory interface
          assign x_issue_resp_ecswrite_o  = 1'b0;
          assign x_issue_resp_exc_o       = 1'b0;   // no ISAX-side exceptions
          // Zero-extended when X_NUM_RS > 2: no ISAX reads a third operand.
          assign x_issue_resp_regread_o   = {dec_use_rs2, dec_use_rs1};

        """)
        if "RdRS1" in self.by_head:
            w("  wire [31:0] issue_rs1 = x_issue_req_rs_i[0*X_RFR_WIDTH +: 32];")
        if "RdRS2" in self.by_head:
            w("  wire [31:0] issue_rs2 = x_issue_req_rs_i[1*X_RFR_WIDTH +: 32];")
        if not ({"RdRS1", "RdRS2"} & set(self.by_head)):
            w("  wire _unused_rs = |x_issue_req_rs_i;  // no ISAX reads rs1/rs2")
        w("""

          // Operands are handed over exactly once, at issue: do not complete the
          // handshake before the ones this instruction needs are valid.
          wire rs_ok = (~dec_use_rs1 | x_issue_req_rs_valid_i[0])
                     & (~dec_use_rs2 | x_issue_req_rs_valid_i[1]);

          // Age comparison in the wrapping id space: the modular difference lands
          // in the negative half exactly when commit.id is older. This assumes
          // incrementally allocated ids and fewer than 2**(X_ID_WIDTH-1)
          // instructions between an issue and its commit; the glue does not check
          // either. The supported cores commit at most a pipeline depth after the
          // issue (CV32E40PX and CVA6 in the issue cycle itself).
          wire [X_ID_WIDTH-1:0] cmt_delta_new = x_commit_id_i - x_issue_req_id_i;
          wire cmt_older_new = cmt_delta_new[X_ID_WIDTH-1];  // strictly older
          // commit_kill=0 marks that instruction AND every older one non-speculative,
          // so the instruction on the issue interface is committed by its own id
          // or by any newer one.
          wire new_commit_hit = x_commit_valid_i & ~x_commit_commit_kill_i
                              & ~cmt_older_new;

        """)
        if self.input_buffer:
            self._issue_buffered(w)
        else:
            self._issue_direct(w)

    def _issue_direct(self, w: SvWriter) -> None:
        """No register between the issue interface and stage 0: the instruction
        enters stage 0 in its issue cycle. `issue_ready` is withheld while
        stage 0 cannot take it, which blocks the core's ID stage -- and any
        instruction behind the ISAX one -- for as long as stage 0 is held."""
        w("""
          // Instructions we do not implement are rejected in the same cycle so the
          // core never stalls on us.
          assign x_issue_ready_o = ~dec_any | (~sp_hold[0] & rs_ok);

          // Offered to stage 0 straight from the issue interface. A commit in the
          // issue cycle marks the entry non-speculative right away; a later one
          // (and a kill) is matched in the shadow pipeline.
          wire                  adm_valid  = x_issue_valid_i & dec_any & rs_ok;
          wire                  adm_commit = new_commit_hit;
          wire [X_ID_WIDTH-1:0] adm_id     = x_issue_req_id_i;
          wire [4:0]            adm_rd     = iw[11:7];
          wire                  adm_we     = dec_wb;
          wire [IDXW-1:0]       adm_idx    = dec_idx;
        """)
        for _, stem, src in self.issue_fields:
            w(f"  wire [31:0]           adm_{stem:<6} = {src};")

    def _issue_buffered(self, w: SvWriter) -> None:
        """One-entry input buffer between the issue interface and stage 0. It
        decouples the core's ID stage from the ISAX pipeline: the handshake
        completes while stage 0 is held, at the cost of a cycle of latency."""
        w("""
          logic                  ib_valid_q;   // input buffer occupied
          logic                  ib_commit_q;  // ... and committed
          logic [X_ID_WIDTH-1:0] ib_id_q;
          logic [4:0]            ib_rd_q;
          logic                  ib_we_q;
          logic [IDXW-1:0]       ib_idx_q;
        """)
        for _, stem, _ in self.issue_fields:
            w(f"  logic [31:0]           ib_{stem}_q;")
        w("""

          wire [X_ID_WIDTH-1:0] cmt_delta_ib = x_commit_id_i - ib_id_q;
          wire cmt_older_ib = cmt_delta_ib[X_ID_WIDTH-1];
          wire cmt_same_ib  = ~(|cmt_delta_ib);

          // A kill is honoured only for the buffered instruction's OWN id.
          //
          // The spec also says a commit_kill kills every *newer* instruction, but
          // acting on that is unsafe against CV32E40X: it raises commit_kill for
          // every instruction the coprocessor rejects (`kill_rejected`) -- including
          // legal CSR accesses, which it offers on the issue interface and then
          // executes normally *without* flushing the pipeline. Killing newer
          // entries on such a commit would drop an ISAX instruction the core still
          // expects a result for, and the core would wait at WB forever.
          //
          // Safe, because the core marks every issue transaction individually: when
          // it really does flush, the buffered instruction receives its own
          // commit_kill (observed: a rejected illegal instruction traps, and both
          // its id and the speculatively accepted id behind it are killed by id).
          wire ib_kill = x_commit_valid_i &  x_commit_commit_kill_i
                       & ib_valid_q & ~ib_commit_q & cmt_same_ib;
          // The buffer is committed by its own id or by any newer one.
          wire ib_commit_hit = x_commit_valid_i & ~x_commit_commit_kill_i
                             & ib_valid_q & ~cmt_older_ib;

          // Offered to stage 0 from the buffer, without waiting for the commit:
          // it is tracked per entry and gates only the result transaction. An
          // entry killed in this cycle must not be admitted: no commit would
          // follow.
          wire                  adm_valid  = ib_valid_q & ~ib_kill;
          wire                  adm_commit = ib_commit_q | ib_commit_hit;
          wire [X_ID_WIDTH-1:0] adm_id     = ib_id_q;
          wire [4:0]            adm_rd     = ib_rd_q;
          wire                  adm_we     = ib_we_q;
          wire [IDXW-1:0]       adm_idx    = ib_idx_q;
        """)
        for _, stem, _ in self.issue_fields:
            w(f"  wire [31:0]           adm_{stem:<6} = ib_{stem}_q;")
        w("""

          wire ib_pop   = adm_valid & ~sp_hold[0];
          wire ib_free  = ~ib_valid_q | ib_pop;
          // Instructions we do not implement are rejected in the same cycle so the
          // core never stalls on us.
          assign x_issue_ready_o = ~dec_any | (ib_free & rs_ok);
          wire issue_hs = x_issue_valid_i & dec_any & ib_free & rs_ok;

          always_ff @(posedge clk_i or negedge rst_ni) begin
            if (!rst_ni) begin
              ib_valid_q  <= 1'b0;
              ib_commit_q <= 1'b0;
            end else if (ib_kill) begin
              ib_valid_q  <= 1'b0;
              ib_commit_q <= 1'b0;
            end else if (issue_hs) begin
              ib_valid_q  <= 1'b1;
              ib_commit_q <= new_commit_hit;
              ib_id_q     <= x_issue_req_id_i;
              ib_rd_q     <= iw[11:7];
              ib_we_q     <= dec_wb;
              ib_idx_q    <= dec_idx;
        """)
        for _, stem, src in self.issue_fields:
            w(f"      ib_{stem}_q  <= {src};")
        w("""
            end else if (ib_pop) begin
              ib_valid_q  <= 1'b0;
              ib_commit_q <= 1'b0;
            end else if (ib_commit_hit) begin
              ib_commit_q <= 1'b1;
            end
          end
        """)

    @staticmethod
    def _module_head(w: SvWriter) -> None:
        """Module declaration and port list: the flat CV-X-IF interface the
        per-core wrappers bind to."""
        w("""
        module cvxif_glue #(
          parameter int unsigned X_ID_WIDTH  = 4,
          parameter int unsigned X_NUM_RS    = 2,
          parameter int unsigned X_RFR_WIDTH = 32,
          parameter int unsigned X_RFW_WIDTH = 32
        ) (
          input  logic                                 clk_i,
          input  logic                                 rst_ni,

          // ---- issue interface (cpu -> coprocessor) ----
          input  logic                                 x_issue_valid_i,
          output logic                                 x_issue_ready_o,
          input  logic [31:0]                          x_issue_req_instr_i,
          /* verilator lint_off UNUSEDSIGNAL */
          input  logic [1:0]                           x_issue_req_mode_i,  // privilege level: unused
          /* verilator lint_on UNUSEDSIGNAL */
          input  logic [X_ID_WIDTH-1:0]                x_issue_req_id_i,
          input  logic [X_NUM_RS*X_RFR_WIDTH-1:0]      x_issue_req_rs_i,
          input  logic [X_NUM_RS-1:0]                  x_issue_req_rs_valid_i,
          output logic                                 x_issue_resp_accept_o,
          output logic                                 x_issue_resp_writeback_o,
          output logic                                 x_issue_resp_dualwrite_o,
          output logic [2:0]                           x_issue_resp_dualread_o,
          output logic                                 x_issue_resp_loadstore_o,
          output logic                                 x_issue_resp_ecswrite_o,
          output logic                                 x_issue_resp_exc_o,
          // CV-X-IF v1.0 `issue_resp.register_read`: which source registers
          // this instruction actually needs. Rev 458c8a73 has no such field
          // (it hands over every operand unconditionally), so the CV32E40X
          // wrapper leaves this unconnected; CVA6 uses it to decide which
          // operands to wait for.
          output logic [X_NUM_RS-1:0]                  x_issue_resp_regread_o,

          // ---- commit interface (cpu -> coprocessor, no ready) ----
          input  logic                                 x_commit_valid_i,
          input  logic [X_ID_WIDTH-1:0]                x_commit_id_i,
          input  logic                                 x_commit_commit_kill_i,

          // ---- result interface (coprocessor -> cpu) ----
          output logic                                 x_result_valid_o,
          input  logic                                 x_result_ready_i,
          output logic [X_ID_WIDTH-1:0]                x_result_id_o,
          output logic [X_RFW_WIDTH-1:0]               x_result_data_o,
          output logic [4:0]                           x_result_rd_o,
          output logic [X_RFW_WIDTH/32-1:0]            x_result_we_o,
          output logic [5:0]                           x_result_ecsdata_o,
          output logic [2:0]                           x_result_ecswe_o,
          output logic                                 x_result_exc_o,
          output logic [5:0]                           x_result_exccode_o,
          output logic                                 x_result_err_o,
          output logic                                 x_result_dbg_o
        );
        """)

    @staticmethod
    def empty() -> str:
        """A `cvxif_glue` without an ISAX behind it: every instruction offered
        is rejected in the same cycle, and no result is ever produced."""
        w = SvWriter()
        w(f"""
        // {"=" * 74}
        // CV-X-IF glue logic without an ISAX: accepts no instruction.
        //
        // Generated by tools/cvxif_glue_gen.py -- DO NOT EDIT.
        // {"=" * 74}

        """)
        GlueGenerator._module_head(w)
        w("""

          assign x_issue_ready_o          = 1'b1;
          assign x_issue_resp_accept_o    = 1'b0;
          assign x_issue_resp_writeback_o = 1'b0;
          assign x_issue_resp_dualwrite_o = 1'b0;
          assign x_issue_resp_dualread_o  = 3'b000;
          assign x_issue_resp_loadstore_o = 1'b0;
          assign x_issue_resp_ecswrite_o  = 1'b0;
          assign x_issue_resp_exc_o       = 1'b0;
          assign x_issue_resp_regread_o   = '0;

          assign x_result_valid_o   = 1'b0;
          assign x_result_id_o      = '0;
          assign x_result_data_o    = '0;
          assign x_result_rd_o      = 5'b0;
          assign x_result_we_o      = '0;
          assign x_result_ecsdata_o = 6'b0;
          assign x_result_ecswe_o   = 3'b0;
          assign x_result_exc_o     = 1'b0;
          assign x_result_exccode_o = 6'b0;
          assign x_result_err_o     = 1'b0;
          assign x_result_dbg_o     = 1'b0;

          wire _unused = &{1'b0, clk_i, rst_ni, x_issue_valid_i, x_issue_req_instr_i,
                           x_issue_req_mode_i, x_issue_req_id_i, x_issue_req_rs_i,
                           x_issue_req_rs_valid_i, x_commit_valid_i, x_commit_id_i,
                           x_commit_commit_kill_i, x_result_ready_i};

        endmodule
        """)
        return w.text()

    def _ooo_arb_decl(self, w: SvWriter) -> None:
        """Declare the arbitration wires ahead of the stall chain that consumes them.

        Section order is issue -> stalls -> pipeline -> result, but the grants depend on
        pipeline state while the stall chain depends on the grants. Genus only requires
        DECLARE-before-use (VLOGPT-20), not assign-before-use, so the declarations go here
        and the assignments with the result logic, after the pipeline exists. Lint accepts
        either order, which is why linting alone did not catch the original bug.
        """
        w.section("Result arbitration (out-of-order) -- declarations")
        for st in sorted(self.wrrd_at, reverse=True):
            w(f"  wire res_here_{st};")
            w(f"  wire res_cand_{st};")
            w(f"  wire res_gnt_{st};")
        w("  wire res_any;")

    def _ooo_arb_assign(self, w: SvWriter) -> None:
        """Drive the wires declared by `_ooo_arb_decl` (needs the pipeline to exist)."""
        stages = sorted(self.wrrd_at, reverse=True)   # deepest first = oldest first
        w.section("Result arbitration (out-of-order)")
        w("""
          // `res_here` = the entry currently in this stage is one whose WrRD is HERE.
          // Every stage is traversed by every instruction, so liveness alone would
          // stall entries that are only passing through.
        """)
        for st in stages:
            idxs = sorted({self.idx[cp.instr] for cp in self.wrrd_at[st]})
            sel = " | ".join(f"(sp_idx_q[{st}] == IDXW'({i}))" for i in idxs)
            w(f"  assign res_here_{st} = sp_live_{st} & ({sel});")
        w("")
        for st in stages:
            w(f"  assign res_cand_{st} = res_here_{st} & sp_cmt_eff_{st};")
        w("""

          // Fixed priority, deepest first.
        """)
        older: list[str] = []
        for st in stages:
            blocked = "".join(f" & ~res_cand_{o}" for o in older)
            w(f"  assign res_gnt_{st} = ~out_stall & res_cand_{st}{blocked};")
            older.append(st)
        w(f"""

          assign res_any = {" | ".join(f"res_gnt_{st}" for st in stages)};
        """)

    def _stalls(self, w: SvWriter) -> None:
        if self.ooo_result:
            self._ooo_arb_decl(w)
        w.section("Stall chain")
        w("""
          // RdStall of a stage must NOT contain that stage's own WrStall (SCAIE-V
          // core-interface contract); it carries everything downstream of it.
          wire [LMAX:0] sp_wrstall;
          wire [LMAX:0] sp_rdstall;
          assign sp_hold = sp_rdstall | sp_wrstall;

        """)
        for s in range(self.lmax + 1):
            terms = [f"{cp.name}_w"
                     for cp in self.by_head.get("WrStall", []) if cp.stage == s]
            # OOO: a stage that has a result ready but lost the arbitration for the single
            # result port holds its entry in place. No FIFO -- the shadow pipeline itself
            # is the buffer, which is why the loser must stall rather than be dropped.
            if self.ooo_result and s in self.wrrd_at:
                # res_here, NOT res_cand: an uncommitted entry is not bidding yet, but it
                # still must not advance past the only stage that can emit its result.
                terms.append(f"(res_here_{s} & ~res_gnt_{s})")
            w(f"  assign sp_wrstall[{s}] = " + _or_terms(sorted(terms)) + ";")
        w(f"""

          // The only external back-pressure is the result port.
          assign sp_rdstall[{self.lmax}] = out_stall;
        """)
        for s in range(self.lmax - 1, -1, -1):
            w(f"  assign sp_rdstall[{s}] = sp_rdstall[{s + 1}] | sp_wrstall[{s + 1}];")

    def _res_sel(self, stage: int) -> str:
        """Result payload of the instruction leaving `stage`."""
        base = f"sp_data_q[{stage}]" if stage in self.data_stages else "32'h0"
        expr = base
        for cp in sorted(self.wrrd_at.get(stage, []), key=lambda c: c.name):
            expr = (f"(sp_idx_q[{stage}] == IDXW'({self.idx[cp.instr]})) ? "
                    f"{cp.name}_w : {expr}")
        return expr

    def _pipeline(self, w: SvWriter) -> None:
        w.section("Shadow pipeline")
        # The decode rides the shadow pipeline as an INDEX, not as a one-hot: it is the
        # widest field by far (NINSTR bits vs IDXW), and it is replicated across every
        # stage with a stall-hold mux on each bit. Consumers need at most one bit of it at
        # a time, so an equality compare against the index reconstructs what they used to
        # read from the one-hot -- (NINSTR - IDXW) flops and hold muxes saved per stage.
        w("""
          logic [LMAX:0]         sp_valid_q;
          logic [X_ID_WIDTH-1:0] sp_id_q   [0:LMAX];
          logic [4:0]            sp_rd_q   [0:LMAX];
          logic                  sp_we_q   [0:LMAX];
          logic [IDXW-1:0]       sp_idx_q  [0:LMAX];
          // Per-entry commit status. An entry may sit anywhere in the
          // pipeline when its commit transaction arrives.
          logic                  sp_cmt_q  [0:LMAX];
        """)
        if self.data_stages:
            w(f"""
              // Result payload, captured at the WrRD stage and carried to the end.
              logic [31:0]           sp_data_q [{min(self.data_stages)}:LMAX];
            """)
        w("")
        for s in sorted(self.res_sel_stages):
            w(f"  wire [31:0] sp_res_sel_{s} = {self._res_sel(s)};")
        w("""

          // Commit / kill matching by id against every in-flight entry: an
          // entry may sit anywhere in the pipeline when its commit arrives.
          // A killed entry is dropped in place and does not propagate.
        """)
        for s in range(self.lmax + 1):
            match = f"sp_valid_q[{s}] & (x_commit_id_i == sp_id_q[{s}])"
            w(f"""
              wire sp_cmt_hit_{s} = x_commit_valid_i & ~x_commit_commit_kill_i & {match};
              wire sp_kill_{s}    = x_commit_valid_i &  x_commit_commit_kill_i & {match};
              wire sp_live_{s}    = sp_valid_q[{s}] & ~sp_kill_{s};
              wire sp_cmt_eff_{s} = sp_cmt_q[{s}] | sp_cmt_hit_{s};
            """)
        w("""

          always_ff @(posedge clk_i or negedge rst_ni) begin
            if (!rst_ni) begin
              sp_valid_q <= '0;
            end else begin
        """)
        for s in range(self.lmax + 1):
            # OOO: the entry that just handed its result over is done -- retire it here
            # instead of shifting it on. Sound because no instruction observes the
            # interface after its WrRD (checked in __init__).
            retire = (f" & ~res_gnt_{s - 1}"
                      if self.ooo_result and (s - 1) in self.wrrd_at else "")
            src_valid = ("adm_valid" if s == 0
                         else f"sp_live_{s - 1} & ~sp_hold[{s - 1}]{retire}")
            src_cmt = "adm_commit" if s == 0 else f"sp_cmt_eff_{s - 1}"
            w(f"""
                  if (!sp_hold[{s}]) begin
                    sp_valid_q[{s}] <= {src_valid};
                    sp_cmt_q[{s}]   <= {src_cmt};
            """)
            if s == 0:
                w("""
                        sp_id_q[0]      <= adm_id;
                        sp_rd_q[0]      <= adm_rd;
                        sp_we_q[0]      <= adm_we;
                        sp_idx_q[0]     <= adm_idx;
                """)
            else:
                w(f"""
                        sp_id_q[{s}]      <= sp_id_q[{s - 1}];
                        sp_rd_q[{s}]      <= sp_rd_q[{s - 1}];
                        sp_we_q[{s}]      <= sp_we_q[{s - 1}];
                        sp_idx_q[{s}]     <= sp_idx_q[{s - 1}];
                """)
                if s in self.data_stages:
                    w(f"        sp_data_q[{s}]    <= sp_res_sel_{s - 1};")
            # Stalled: absorb a kill in place, and a commit that arrives
            # while the entry is waiting.
            w(f"""
                  end else begin
                    if (sp_kill_{s})    sp_valid_q[{s}] <= 1'b0;
                    if (sp_cmt_hit_{s}) sp_cmt_q[{s}]   <= 1'b1;
                  end
            """)
        w("""
            end
          end

          // Per-instruction, per-stage instruction-valid for the ISAX.
        """)
        for cp in sorted(self.by_head.get("RdIValid", []), key=lambda c: c.name):
            w(f"  wire {cp.name}_w = sp_valid_q[{cp.stage}] "
              f"& (sp_idx_q[{cp.stage}] == IDXW'({self.idx[cp.instr]}));")
        if not self.issue_fields:
            return
        w("""

          // The issue payload of the stage-0 entry: CV-X-IF hands it over once,
          // and the ISAX reads it in stage 0 only.
        """)
        for _, stem, _ in self.issue_fields:
            w(f"  logic [31:0] sp_{stem}_q;")
        w("  always_ff @(posedge clk_i) begin")
        w("    if (!sp_hold[0]) begin")
        for _, stem, _ in self.issue_fields:
            w(f"      sp_{stem}_q <= adm_{stem};")
        w("""
            end
          end
        """)

    def _result_ooo(self, w: SvWriter) -> None:
        """Out-of-order result emission: each WrRD stage bids for the single result port.

        Priority is deepest-stage-first, which is age order (a deeper entry was admitted
        earlier), so a loser is at most one stage from winning and cannot starve. Losers
        stall in place via sp_wrstall -- the shadow pipeline is the buffer, so no result
        FIFO is needed. A winner retires at its stage rather than riding to LMAX, which is
        what removes the 32-bit staging registers this whole path used to need.
        """
        self._ooo_arb_assign(w)
        w.section("Result interface (out-of-order)")
        stages = sorted(self.wrrd_at, reverse=True)   # deepest first = oldest first
        w("""
          logic                  res_valid_q;
          logic [X_ID_WIDTH-1:0] res_id_q;
          logic [4:0]            res_rd_q;
          logic                  res_we_q;
          logic [31:0]           res_data_q;

          // The register is free when it is empty or being drained this cycle.
          wire res_accept = res_valid_q & x_result_ready_i;
          assign out_stall = res_valid_q & ~res_accept;

          always_ff @(posedge clk_i or negedge rst_ni) begin
            if (!rst_ni) begin
              res_valid_q <= 1'b0;
            end else if (!out_stall) begin
              res_valid_q <= res_any;
        """)
        for fld, src in (("res_id_q", "sp_id_q"), ("res_rd_q", "sp_rd_q"),
                         ("res_we_q", "sp_we_q")):
            expr = "'0"
            for st in reversed(stages):
                expr = f"res_gnt_{st} ? {src}[{st}] : {expr}"
            w(f"      {fld}    <= {expr};")
        expr = "32'h0"
        for st in reversed(stages):
            expr = f"res_gnt_{st} ? sp_res_sel_{st} : {expr}"
        # Candidates are gated on the commit, so what sits in the register is already
        # non-speculative: no res_cmt_q / res_kill machinery is needed here.
        w(f"""
              res_data_q  <= {expr};
            end
          end

          assign x_result_valid_o   = res_valid_q;
        """)

    def _result(self, w: SvWriter) -> None:
        if self.ooo_result:
            self._result_ooo(w)
            self._result_tail(w)
            return
        w.section("Result interface")
        L = self.lmax
        w(f"""
          // Every accepted+committed instruction produces exactly one result
          // transaction -- also the ones that do not write rd (we = 0).
          logic                  res_valid_q;
          logic [X_ID_WIDTH-1:0] res_id_q;
          logic [4:0]            res_rd_q;
          logic                  res_we_q;
          logic [31:0]           res_data_q;

          // A result may only be handed over once the core has committed the
          // instruction, so the holding register carries the commit status and
          // waits for it if it has not arrived yet.
          logic                  res_cmt_q;
          wire res_cmt_hit = x_commit_valid_i & ~x_commit_commit_kill_i
                           & res_valid_q & (x_commit_id_i == res_id_q);
          wire res_kill    = x_commit_valid_i &  x_commit_commit_kill_i
                           & res_valid_q & (x_commit_id_i == res_id_q);
          wire res_go     = res_valid_q & (res_cmt_q | res_cmt_hit);
          wire res_accept = res_go & x_result_ready_i;
          assign out_stall  = res_valid_q & ~res_accept;

          always_ff @(posedge clk_i or negedge rst_ni) begin
            if (!rst_ni) begin
              res_valid_q <= 1'b0;
              res_cmt_q   <= 1'b0;
            end else if (!out_stall) begin
              res_valid_q <= sp_live_{L};
              res_cmt_q   <= sp_cmt_eff_{L};
              res_id_q    <= sp_id_q[{L}];
              res_rd_q    <= sp_rd_q[{L}];
              res_we_q    <= sp_we_q[{L}];
              res_data_q  <= sp_res_sel_{L};
            end else begin
              if (res_kill)    res_valid_q <= 1'b0;
              if (res_cmt_hit) res_cmt_q   <= 1'b1;
            end
          end

          assign x_result_valid_o   = res_go;
        """)
        self._result_tail(w)

    def _result_tail(self, w: SvWriter) -> None:
        """Interface assignments shared by the in-order and out-of-order emitters."""
        w("""
          assign x_result_id_o      = res_id_q;
          assign x_result_data_o    = X_RFW_WIDTH'(res_data_q);
        """)
        # rd and we are zero while the result register is empty. The spec leaves
        # the result fields undefined while result_valid is 0, but upstream
        # CV32E40PX reads rd anyway: cv32e40px_x_disp.sv suppresses its RAW stall
        # with
        #   dep = regs_used & scoreboard[rs] & (x_result_rd_i != rs)
        # -- no `& x_result_valid_i`. A held rd of the previous transaction
        # cancels the interlock for the *next* instruction writing the same
        # register, and a dependent instruction reads the register one writeback
        # too early (measured: every result shifted by one).
        # core_patches/cv32e40px_xif_result_handshake.patch qualifies that term
        # with the result handshake; driving zero costs 5 gates and keeps the
        # glue correct on a core without it.
        w("""
          assign x_result_rd_o      = res_valid_q ? res_rd_q : 5'b0;
          assign x_result_we_o      = res_valid_q ? (X_RFW_WIDTH/32)'(res_we_q)
                                                  : (X_RFW_WIDTH/32)'(1'b0);
          assign x_result_ecsdata_o = 6'b0;
          assign x_result_ecswe_o   = 3'b0;
          assign x_result_exc_o     = 1'b0;
          assign x_result_exccode_o = 6'b0;
          assign x_result_err_o     = 1'b0;
          assign x_result_dbg_o     = 1'b0;
        """)

    def _isax_output_wires(self, w: SvWriter) -> None:
        w.section("ISAX outputs")
        # One wire per ISAX output, declared BEFORE any section that reads them
        # (Genus rejects forward references).
        for cp in self.cports:
            if cp.direction != "output":
                continue
            width = cp.width
            decl = "wire" + (f" [{width - 1}:0]" if width > 1 else "")
            w(f"  {decl} {cp.name}_w;")

    def _isax_instance(self, w: SvWriter) -> None:
        w.section("ISAX instance")
        w(f"""
          {self.isax_module} u_isax (
            .clk_i (clk_i),
            .rst_i (isax_rst){"," if self.cports else ""}
        """)
        for i, cp in enumerate(self.cports):
            sep = "," if i + 1 < len(self.cports) else ""
            w(f"    .{cp.name} ({self._connect(cp)}){sep}")
        w("  );")

    def _connect(self, cp: IsaxPort) -> str:
        if cp.direction == "output":
            return cp.name + "_w"
        if cp.head == "RdStall":
            return f"sp_rdstall[{cp.stage}]"
        for head, stem, _ in self.issue_fields:
            if cp.head == head:
                return f"sp_{stem}_q"
        return cp.name + "_w"

    def _assertions(self, w: SvWriter) -> None:
        w.section("Simulation-only checks")
        w("""
        `ifndef SYNTHESIS
          /* verilator lint_off SYNCASYNCNET */  // rst_ni is only sampled here
          initial begin
            if (X_NUM_RS < 2)
              $fatal(1, "cvxif_glue: X_NUM_RS must be >= 2");
            if (X_RFR_WIDTH != 32 || X_RFW_WIDTH != 32)
              $fatal(1, "cvxif_glue: only X_RFR_WIDTH == X_RFW_WIDTH == 32 is supported (no dual read/write)");
          end

          always_ff @(posedge clk_i) begin
            if (rst_ni) begin
              // Encoding masks must stay mutually exclusive.
              if (x_issue_valid_i && !$onehot0(dec))
                $error("cvxif_glue: instruction %08x matches several ISAX encodings", iw);
            end
          end
          /* verilator lint_on SYNCASYNCNET */
        `endif
        """)


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------


def generate(out_dir: str, yaml_path: str | None = None, isax_name: str | None = None,
             input_buffer: bool = False, ooo_result: bool = True) -> str:
    """Write `cvxif_glue.sv` into `out_dir` and return its path.

    `yaml_path` describes the ISAX `isax_name`, whose module is
    `ISAX_<isax_name>`. Without them the glue accepts no instruction.
    """
    if (yaml_path is None) != (isax_name is None):
        raise ValueError("an ISAX needs both its YAML and its name")
    if yaml_path is None:
        text = GlueGenerator.empty()
    else:
        desc = parse_isax_yaml(yaml_path, isax_name)
        text = GlueGenerator(desc, isax_ports(desc), f"ISAX_{isax_name}", yaml_path,
                             input_buffer=input_buffer, ooo_result=ooo_result).generate()

    os.makedirs(out_dir, exist_ok=True)
    glue_path = os.path.join(out_dir, "cvxif_glue.sv")
    with open(glue_path, "w") as f:
        f.write(text)
    return glue_path


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="Generate CV-X-IF glue logic for a Longnail-generated ISAX.")
    ap.add_argument("isax_yaml", nargs="?",
                    help="the ISAX description emitted by -generate-isax-ports")
    ap.add_argument("--isax-name",
                    help="name of the ISAX; its module is ISAX_<name>")
    ap.add_argument("--no-isax", action="store_true",
                    help="generate glue that accepts no instruction")
    ap.add_argument("-o", "--out-dir", required=True, help="output directory")
    ap.add_argument("--in-order-result", dest="ooo_result", action="store_false",
                    help="emit results in program order: every result rides 32-bit "
                         "staging registers to the last stage. Required by hosts that "
                         "assign a result to their oldest outstanding offloaded "
                         "instruction without checking its id (CV32E40X). The default "
                         "hands each result over at the stage that produces it, which "
                         "can reorder results of instructions writing rd at different "
                         "stages.")
    ap.add_argument("--input-buffer", action="store_true",
                    help="put a one-entry buffer between the issue handshake and "
                         "stage 0. Use it if the combinational path from the core's "
                         "operand bus into stage 0 costs too much timing.")
    args = ap.parse_args(argv)
    if args.no_isax == (args.isax_yaml is not None) or \
            args.no_isax == (args.isax_name is not None):
        ap.error("give either an ISAX YAML with --isax-name, or --no-isax")

    try:
        path = generate(args.out_dir, args.isax_yaml, args.isax_name,
                        input_buffer=args.input_buffer,
                        ooo_result=args.ooo_result)
    except GlueError as e:
        print(f"cvxif_glue_gen: error: {e}", file=sys.stderr)
        return 1
    print(f"cvxif_glue_gen: wrote {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
