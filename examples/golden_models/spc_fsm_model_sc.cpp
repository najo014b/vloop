/*
 * Reference EXTERNAL golden model for SPC_FSM, in SystemC.
 *
 * A real clocked SystemC module (spc_fsm_model) driven by a harness in sc_main
 * that speaks the SubprocessGoldenModel line protocol (same as spc_fsm_model.c).
 * 'state' is exposed as an extra output for coverage (not a DUT pin).
 *
 * The module mirrors the RTL structure: a registered present_state plus
 * combinational next-state and output decoders. The spec-correct transition
 * COMPLETE -> IDLE is used (the RTL SPC_FSM_stuck holds COMPLETE - the bug).
 *
 * Build (Linux example):
 *   g++ -O2 -I$SYSTEMC_HOME/include -L$SYSTEMC_HOME/lib-linux64 \
 *       -o spc_fsm_model examples/golden_models/spc_fsm_model_sc.cpp -lsystemc
 * Use:
 *   python verif/run_generic.py --dut spc_fsm --golden-format systemc \
 *       --golden-cmd ./spc_fsm_model --run-locally
 *
 * NOTE: provided as a reference; it was not compiled in this repo (no SystemC
 * toolchain here). The protocol is identical to the C/C++/Python twins, which
 * are verified byte-for-byte against the in-process model.
 */
#include <systemc.h>
#include <iostream>
#include <string>
#include <vector>

enum { IDLE, SEND_ACK, TRANSFER, COMPLETE };

SC_MODULE(spc_fsm_model) {
    sc_in<bool> clk, rst, req, ready;
    sc_in<sc_uint<8> > data_in;
    sc_out<bool> ack, busy, done;
    sc_out<sc_uint<8> > data_out;
    sc_out<int> state_out;

    int present_state;

    void proc() {
        // Registered state update (synchronous, with reset).
        if (rst.read()) {
            present_state = IDLE;
        } else {
            switch (present_state) {
                case IDLE:     present_state = req.read() ? SEND_ACK : IDLE; break;
                case SEND_ACK: present_state = TRANSFER; break;
                case TRANSFER: present_state = ready.read() ? COMPLETE : TRANSFER; break;
                case COMPLETE: present_state = IDLE; break;  // spec-correct
                default:       present_state = IDLE; break;
            }
        }
        // Combinational output decode from the new state.
        bool a = false, b = false, d = false;
        sc_uint<8> dout = 0;
        if (present_state == SEND_ACK)      { a = true; b = true; }
        else if (present_state == TRANSFER) { b = true; dout = data_in.read(); }
        else if (present_state == COMPLETE) { d = true; }
        ack.write(a); busy.write(b); done.write(d);
        data_out.write(dout); state_out.write(present_state);
    }

    SC_CTOR(spc_fsm_model) {
        present_state = IDLE;
        SC_METHOD(proc);
        sensitive << clk.pos();
    }
};

int sc_main(int, char *[]) {
    int n = 0, m = 0;
    if (!(std::cin >> n >> m)) return 1;
    std::vector<std::string> names(m);
    for (auto &s : names) std::cin >> s;
    int cRst = -1, cReq = -1, cReady = -1, cD = -1;
    for (int j = 0; j < m; ++j) {
        if (names[j] == "rst")          cRst = j;
        else if (names[j] == "req")     cReq = j;
        else if (names[j] == "ready")   cReady = j;
        else if (names[j] == "data_in") cD = j;
    }
    std::vector<std::vector<int> > rows(n, std::vector<int>(m, 0));
    for (int i = 0; i < n; ++i)
        for (int j = 0; j < m; ++j) std::cin >> rows[i][j];

    sc_clock clk("clk", 10, SC_NS);
    sc_signal<bool> rst, req, ready, ack, busy, done;
    sc_signal<sc_uint<8> > din, dout;
    sc_signal<int> ssig;

    spc_fsm_model dut("dut");
    dut.clk(clk); dut.rst(rst); dut.req(req); dut.ready(ready);
    dut.data_in(din); dut.ack(ack); dut.busy(busy); dut.done(done);
    dut.data_out(dout); dut.state_out(ssig);

    std::cout << "ack busy done data_out state\n";
    for (int i = 0; i < n; ++i) {
        rst.write(cRst >= 0 ? (bool)rows[i][cRst] : false);
        req.write(cReq >= 0 ? (bool)rows[i][cReq] : false);
        ready.write(cReady >= 0 ? (bool)rows[i][cReady] : false);
        din.write(cD >= 0 ? (sc_uint<8>)rows[i][cD] : (sc_uint<8>)0);
        sc_start(10, SC_NS);  // one clock period -> posedge updates outputs
        std::cout << ack.read() << " " << busy.read() << " " << done.read() << " "
                  << dout.read() << " " << ssig.read() << "\n";
    }
    return 0;
}
