// ===========================================================================
// CV32E40PX eXtension-interface wrapper around the generated `cvxif_glue`.
//
// CV32E40PX (x-heep/cv32e40px -- not CV32E40P, which has no X-interface, and
// not CV32E40X) implements the *same* CV-X-IF revision as CV32E40X: issue_req
// carries the source operands, issue_resp has dualwrite/dualread/loadstore/
// ecswrite/exc, and the result carries the full ecs/exc/err/dbg side-band. Only
// the packaging differs -- `cv32e40px_core_v_xif_pkg` defines packed structs
// where CV32E40X defines a SystemVerilog interface -- so this wrapper is a
// field-for-field unpack, with none of the semantic translation the CVA6 (v1.0)
// wrapper has to do.
//
// One parameter difference that matters: the package sets X_NUM_RS = 3 (three
// read ports), so `rs` is 3 words wide and `rs_valid` three bits. The glue is
// parameterised on X_NUM_RS and only ever reads rs1/rs2.
//
// The memory interface is unused (see CVXIF.yaml) and tied off.
// ===========================================================================
module cvxif_coproc_e40px
  import cv32e40px_core_v_xif_pkg::*;
(
  input  logic               clk_i,
  input  logic               rst_ni,

  // compressed interface -- no compressed ISAX encodings
  /* verilator lint_off UNUSEDSIGNAL */
  input  logic               x_compressed_valid_i,
  input  x_compressed_req_t  x_compressed_req_i,
  output logic               x_compressed_ready_o,
  output x_compressed_resp_t x_compressed_resp_o,

  input  logic               x_issue_valid_i,
  input  x_issue_req_t       x_issue_req_i,
  output logic               x_issue_ready_o,
  output x_issue_resp_t      x_issue_resp_o,

  input  logic               x_commit_valid_i,
  input  x_commit_t          x_commit_i,

  // memory interface -- unused
  input  logic               x_mem_ready_i,
  input  x_mem_resp_t        x_mem_resp_i,
  output logic               x_mem_valid_o,
  output x_mem_req_t         x_mem_req_o,
  input  logic               x_mem_result_valid_i,
  input  x_mem_result_t      x_mem_result_i,
  /* verilator lint_on UNUSEDSIGNAL */

  input  logic               x_result_ready_i,
  output logic               x_result_valid_o,
  output x_result_t          x_result_o
);

  assign x_compressed_ready_o       = 1'b1;
  assign x_compressed_resp_o.instr  = 32'b0;
  assign x_compressed_resp_o.accept = 1'b0;

  assign x_mem_valid_o = 1'b0;
  assign x_mem_req_o   = '0;

  cvxif_glue #(
    .X_ID_WIDTH  (X_ID_WIDTH),
    .X_NUM_RS    (RF_READ_PORTS),
    .X_RFR_WIDTH (X_RFR_WIDTH),
    .X_RFW_WIDTH (X_RFW_WIDTH)
  ) u_glue (
    .clk_i                    (clk_i),
    .rst_ni                   (rst_ni),

    .x_issue_valid_i          (x_issue_valid_i),
    .x_issue_ready_o          (x_issue_ready_o),
    .x_issue_req_instr_i      (x_issue_req_i.instr),
    .x_issue_req_mode_i       (x_issue_req_i.mode),
    .x_issue_req_id_i         (x_issue_req_i.id),
    .x_issue_req_rs_i         (x_issue_req_i.rs),
    .x_issue_req_rs_valid_i   (x_issue_req_i.rs_valid),
    .x_issue_resp_accept_o    (x_issue_resp_o.accept),
    .x_issue_resp_writeback_o (x_issue_resp_o.writeback),
    .x_issue_resp_dualwrite_o (x_issue_resp_o.dualwrite),
    .x_issue_resp_dualread_o  (x_issue_resp_o.dualread),
    .x_issue_resp_loadstore_o (x_issue_resp_o.loadstore),
    .x_issue_resp_ecswrite_o  (x_issue_resp_o.ecswrite),
    .x_issue_resp_exc_o       (x_issue_resp_o.exc),
    .x_issue_resp_regread_o   (),  // v1.0-only field, absent from this revision

    .x_commit_valid_i         (x_commit_valid_i),
    .x_commit_id_i            (x_commit_i.id),
    .x_commit_commit_kill_i   (x_commit_i.commit_kill),

    .x_result_valid_o         (x_result_valid_o),
    .x_result_ready_i         (x_result_ready_i),
    .x_result_id_o            (x_result_o.id),
    .x_result_data_o          (x_result_o.data),
    .x_result_rd_o            (x_result_o.rd),
    .x_result_we_o            (x_result_o.we),
    .x_result_ecsdata_o       (x_result_o.ecsdata),
    .x_result_ecswe_o         (x_result_o.ecswe),
    .x_result_exc_o           (x_result_o.exc),
    .x_result_exccode_o       (x_result_o.exccode),
    .x_result_err_o           (x_result_o.err),
    .x_result_dbg_o           (x_result_o.dbg)
  );

endmodule
