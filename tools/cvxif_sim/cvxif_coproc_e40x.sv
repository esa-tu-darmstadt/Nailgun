// ===========================================================================
// CV32E40X eXtension-interface wrapper around the generated `cvxif_glue`.
//
// Binds the flat glue ports to the `cv32e40x_if_xif` coproc modports. The
// parameters must match the `cv32e40x_if_xif` instance and the core, as
// required by the CV32E40X integration manual.
// ===========================================================================
module cvxif_coproc_e40x #(
  parameter int unsigned X_ID_WIDTH  = 4,
  parameter int unsigned X_NUM_RS    = 2,
  parameter int unsigned X_RFR_WIDTH = 32,
  parameter int unsigned X_RFW_WIDTH = 32
) (
  input  logic clk_i,
  input  logic rst_ni,

  cv32e40x_if_xif.coproc_compressed  xif_compressed_if,
  cv32e40x_if_xif.coproc_issue       xif_issue_if,
  cv32e40x_if_xif.coproc_commit      xif_commit_if,
  cv32e40x_if_xif.coproc_mem         xif_mem_if,
  cv32e40x_if_xif.coproc_mem_result  xif_mem_result_if,
  cv32e40x_if_xif.coproc_result      xif_result_if
);

  // No compressed ISAX encodings: answer immediately, never accept.
  assign xif_compressed_if.compressed_ready       = 1'b1;
  assign xif_compressed_if.compressed_resp.instr  = 32'b0;
  assign xif_compressed_if.compressed_resp.accept = 1'b0;

  // The memory (request/response) interface is unused (see CVXIF.yaml).
  assign xif_mem_if.mem_valid = 1'b0;
  assign xif_mem_if.mem_req   = '0;

  cvxif_glue #(
    .X_ID_WIDTH  (X_ID_WIDTH),
    .X_NUM_RS    (X_NUM_RS),
    .X_RFR_WIDTH (X_RFR_WIDTH),
    .X_RFW_WIDTH (X_RFW_WIDTH)
  ) u_glue (
    .clk_i                    (clk_i),
    .rst_ni                   (rst_ni),

    .x_issue_valid_i          (xif_issue_if.issue_valid),
    .x_issue_ready_o          (xif_issue_if.issue_ready),
    .x_issue_req_instr_i      (xif_issue_if.issue_req.instr),
    .x_issue_req_mode_i       (xif_issue_if.issue_req.mode),
    .x_issue_req_id_i         (xif_issue_if.issue_req.id),
    .x_issue_req_rs_i         (xif_issue_if.issue_req.rs),
    .x_issue_req_rs_valid_i   (xif_issue_if.issue_req.rs_valid),
    .x_issue_resp_accept_o    (xif_issue_if.issue_resp.accept),
    .x_issue_resp_writeback_o (xif_issue_if.issue_resp.writeback),
    .x_issue_resp_dualwrite_o (xif_issue_if.issue_resp.dualwrite),
    .x_issue_resp_dualread_o  (xif_issue_if.issue_resp.dualread),
    .x_issue_resp_loadstore_o (xif_issue_if.issue_resp.loadstore),
    .x_issue_resp_ecswrite_o  (xif_issue_if.issue_resp.ecswrite),
    .x_issue_resp_exc_o       (xif_issue_if.issue_resp.exc),
    .x_issue_resp_regread_o   (),  // v1.0-only field, absent from rev 458c8a73

    .x_commit_valid_i         (xif_commit_if.commit_valid),
    .x_commit_id_i            (xif_commit_if.commit.id),
    .x_commit_commit_kill_i   (xif_commit_if.commit.commit_kill),

    .x_result_valid_o         (xif_result_if.result_valid),
    .x_result_ready_i         (xif_result_if.result_ready),
    .x_result_id_o            (xif_result_if.result.id),
    .x_result_data_o          (xif_result_if.result.data),
    .x_result_rd_o            (xif_result_if.result.rd),
    .x_result_we_o            (xif_result_if.result.we),
    .x_result_ecsdata_o       (xif_result_if.result.ecsdata),
    .x_result_ecswe_o         (xif_result_if.result.ecswe),
    .x_result_exc_o           (xif_result_if.result.exc),
    .x_result_exccode_o       (xif_result_if.result.exccode),
    .x_result_err_o           (xif_result_if.result.err),
    .x_result_dbg_o           (xif_result_if.result.dbg)
  );

endmodule
