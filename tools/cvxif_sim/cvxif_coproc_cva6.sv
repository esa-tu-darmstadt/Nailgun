// ===========================================================================
// CVA6 eXtension-interface wrapper around the generated `cvxif_glue`.
//
// CVA6 speaks CV-X-IF **v1.0**, the glue speaks rev 458c8a73. Three differences
// matter, and this wrapper is exactly the translation between them:
//
//  1. v1.0 bundles every channel into one `cvxif_req_t` / `cvxif_resp_t` pair of
//     packed structs instead of separate SystemVerilog interfaces.
//  2. v1.0 moved the source operands out of `issue_req` into their own
//     `register` channel. CVA6 builds with X_ISSUE_REGISTER_SPLIT = 0, so
//     `register_valid == issue_valid` (see cvxif_issue_register_commit_if_driver
//     .sv) and the operands still arrive in the issue cycle -- which is what the
//     glue assumes. A core with the split enabled would need a buffer here.
//  3. v1.0 added `issue_resp.register_read`, telling the core which operands to
//     wait for. Driving it from the ISAX's own decode avoids stalling on an rs2
//     field that a custom encoding uses as an immediate.
//
// Dropped, because v1.0 has no such fields: dualread/dualwrite, loadstore,
// ecswrite/ecsdata/ecswe, and the result-side exc/exccode/err/dbg. The memory
// interface is gone in v1.0 entirely, and CVXIF.yaml never uses it.
//
// CVA6 hardwires `commit.commit_kill = 0` (cvxif_issue_register_commit_if_
// driver.sv) and raises commit in the same cycle as the issue handshake, so no
// instruction is ever killed. An instruction offloaded in the shadow of a
// trapping one therefore executes, and executes again after the handler
// returns. The ISAX has no state, so the repeated execution by itself is
// harmless, but the orphaned result is NOT discarded: cvxif_fu.sv accepts every
// result (result_ready = 1) and the scoreboard writes it to the entry with that
// transaction id. Known limitation: the flush resets the scoreboard pointers,
// so an orphan that returns after its id has been handed out again overwrites
// the result of an unrelated instruction. That needs an ISAX whose latency
// exceeds the refetch time after the flush; such an ISAX is unsafe on CVA6 with
// traps or interrupts until the wrapper learns about the flush.
// ===========================================================================
module cvxif_coproc_cva6 #(
  parameter int unsigned X_ID_WIDTH  = 4,
  parameter int unsigned X_NUM_RS    = 2,
  parameter int unsigned X_RFR_WIDTH = 32,
  parameter int unsigned X_RFW_WIDTH = 32,
  parameter type         cvxif_req_t  = logic,
  parameter type         cvxif_resp_t = logic
) (
  input  logic        clk_i,
  input  logic        rst_ni,
  input  cvxif_req_t  cvxif_req_i,
  output cvxif_resp_t cvxif_resp_o
);

  logic                      issue_ready;
  logic                      issue_accept;
  logic                      issue_writeback;
  logic [X_NUM_RS-1:0]       issue_regread;
  logic                      result_valid;
  logic [X_ID_WIDTH-1:0]     result_id;
  logic [X_RFW_WIDTH-1:0]    result_data;
  logic [4:0]                result_rd;
  logic [X_RFW_WIDTH/32-1:0] result_we;

  cvxif_resp_t resp;
  always_comb begin
    resp                       = '0;
    // No compressed ISAX encodings: answer immediately, never accept.
    resp.compressed_ready      = 1'b1;
    resp.compressed_resp.instr = 32'b0;
    resp.compressed_resp.accept = 1'b0;

    resp.issue_ready           = issue_ready;
    // X_ISSUE_REGISTER_SPLIT = 0: one handshake covers issue and register.
    resp.register_ready        = issue_ready;
    resp.issue_resp.accept     = issue_accept;
    resp.issue_resp.writeback  = issue_writeback;
    resp.issue_resp.register_read = issue_regread;

    resp.result_valid          = result_valid;
    resp.result.hartid         = '0;   // single hart
    resp.result.id             = result_id;
    resp.result.data           = result_data;
    resp.result.rd             = result_rd;
    resp.result.we             = result_we;
  end
  assign cvxif_resp_o = resp;

  cvxif_glue #(
    .X_ID_WIDTH  (X_ID_WIDTH),
    .X_NUM_RS    (X_NUM_RS),
    .X_RFR_WIDTH (X_RFR_WIDTH),
    .X_RFW_WIDTH (X_RFW_WIDTH)
  ) u_glue (
    .clk_i                    (clk_i),
    .rst_ni                   (rst_ni),

    .x_issue_valid_i          (cvxif_req_i.issue_valid),
    .x_issue_ready_o          (issue_ready),
    .x_issue_req_instr_i      (cvxif_req_i.issue_req.instr),
    .x_issue_req_mode_i       (2'b11),   // no `mode` in v1.0; unused by the glue
    .x_issue_req_id_i         (cvxif_req_i.issue_req.id),
    .x_issue_req_rs_i         (cvxif_req_i.register.rs),
    .x_issue_req_rs_valid_i   (cvxif_req_i.register.rs_valid),
    .x_issue_resp_accept_o    (issue_accept),
    .x_issue_resp_writeback_o (issue_writeback),
    .x_issue_resp_dualwrite_o (),
    .x_issue_resp_dualread_o  (),
    .x_issue_resp_loadstore_o (),
    .x_issue_resp_ecswrite_o  (),
    .x_issue_resp_exc_o       (),
    .x_issue_resp_regread_o   (issue_regread),

    .x_commit_valid_i         (cvxif_req_i.commit_valid),
    .x_commit_id_i            (cvxif_req_i.commit.id),
    .x_commit_commit_kill_i   (cvxif_req_i.commit.commit_kill),

    .x_result_valid_o         (result_valid),
    .x_result_ready_i         (cvxif_req_i.result_ready),
    .x_result_id_o            (result_id),
    .x_result_data_o          (result_data),
    .x_result_rd_o            (result_rd),
    .x_result_we_o            (result_we),
    .x_result_ecsdata_o       (),
    .x_result_ecswe_o         (),
    .x_result_exc_o           (),
    .x_result_exccode_o       (),
    .x_result_err_o           (),
    .x_result_dbg_o           ()
  );

endmodule
