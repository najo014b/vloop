/*
 * Reference EXTERNAL golden model for the FIFO, in SystemC.
 *
 * A real clocked SystemC module (fifo_model) driven by a harness in sc_main that
 * speaks the SubprocessGoldenModel line protocol (same as fifo_model.c). 'count'
 * is exposed as an extra output for coverage (not a DUT pin).
 *
 * Build (Linux example):
 *   g++ -O2 -I$SYSTEMC_HOME/include -L$SYSTEMC_HOME/lib-linux64 \
 *       -o fifo_model examples/golden_models/fifo_model_sc.cpp -lsystemc
 * Use:
 *   python verif/run_generic.py --dut fifo --golden-format systemc --golden-cmd ./fifo_model
 *
 * NOTE: provided as a reference; it was not compiled in this repo (no SystemC
 * toolchain here). The protocol is identical to the C/C++/Python twins, which
 * are verified byte-for-byte against the in-process model.
 */
#include <systemc.h>
#include <iostream>
#include <string>
#include <vector>

static const int DEPTH = 32;
static const int WIDTH = 16;

SC_MODULE(fifo_model) {
    sc_in<bool> clk, syn_reset, wr, rd;
    sc_in<sc_uint<WIDTH> > data_write;
    sc_out<bool> empty, full;
    sc_out<sc_uint<WIDTH> > data_read;
    sc_out<int> count_out;

    sc_uint<WIDTH> mem[DEPTH];
    int head, cnt;
    sc_uint<WIDTH> last;

    void proc() {
        if (syn_reset.read()) {
            head = 0; cnt = 0; last = 0;
        } else {
            bool do_write = wr.read() && cnt < DEPTH;
            bool do_read  = rd.read() && cnt > 0;
            if (do_read) { last = mem[head]; head = (head + 1) % DEPTH; cnt--; }
            if (do_write) { mem[(head + cnt) % DEPTH] = data_write.read(); cnt++; }
        }
        empty.write(cnt == 0);
        full.write(cnt == DEPTH);
        data_read.write(last);
        count_out.write(cnt);
    }

    SC_CTOR(fifo_model) {
        head = 0; cnt = 0; last = 0;
        SC_METHOD(proc);
        sensitive << clk.pos();
    }
};

int sc_main(int, char *[]) {
    int n = 0, m = 0;
    if (!(std::cin >> n >> m)) return 1;
    std::vector<std::string> names(m);
    for (auto &s : names) std::cin >> s;
    int cR = -1, cW = -1, cRd = -1, cD = -1;
    for (int j = 0; j < m; ++j) {
        if (names[j] == "syn_reset")       cR = j;
        else if (names[j] == "write")      cW = j;
        else if (names[j] == "read")       cRd = j;
        else if (names[j] == "data_write") cD = j;
    }
    std::vector<std::vector<int> > rows(n, std::vector<int>(m, 0));
    for (int i = 0; i < n; ++i)
        for (int j = 0; j < m; ++j) std::cin >> rows[i][j];

    sc_clock clk("clk", 10, SC_NS);
    sc_signal<bool> rst, wsig, rsig, esig, fsig;
    sc_signal<sc_uint<WIDTH> > dwsig, drsig;
    sc_signal<int> csig;

    fifo_model dut("dut");
    dut.clk(clk); dut.syn_reset(rst); dut.wr(wsig); dut.rd(rsig);
    dut.data_write(dwsig); dut.empty(esig); dut.full(fsig);
    dut.data_read(drsig); dut.count_out(csig);

    std::cout << "empty full data_read count\n";
    for (int i = 0; i < n; ++i) {
        rst.write(cR >= 0 ? (bool)rows[i][cR] : false);
        wsig.write(cW >= 0 ? (bool)rows[i][cW] : false);
        rsig.write(cRd >= 0 ? (bool)rows[i][cRd] : false);
        dwsig.write(cD >= 0 ? (sc_uint<WIDTH>)rows[i][cD] : (sc_uint<WIDTH>)0);
        sc_start(10, SC_NS);  // one clock period -> posedge updates outputs
        std::cout << esig.read() << " " << fsig.read() << " "
                  << drsig.read() << " " << csig.read() << "\n";
    }
    return 0;
}
