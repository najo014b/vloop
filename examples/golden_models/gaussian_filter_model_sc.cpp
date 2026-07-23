/*
 * Reference EXTERNAL golden model for the Gaussian filter, in SystemC.
 *
 * A real clocked SystemC module (gaussian_filter_model) driven by a harness in
 * sc_main that speaks the SubprocessGoldenModel line protocol (same as
 * gaussian_filter_model.c). It mirrors the RTL's line buffers and 3-stage
 * pipeline. col_count/row_count/accepted are exposed as extra outputs for
 * coverage (not DUT pins).
 *
 * Build (Linux example):
 *   g++ -O2 -I$SYSTEMC_HOME/include -L$SYSTEMC_HOME/lib-linux64 \
 *       -o gaussian_filter_model examples/golden_models/gaussian_filter_model_sc.cpp -lsystemc
 * Use:
 *   python verif/run_generic.py --dut gaussian_filter --golden-format systemc \
 *       --golden-cmd ./gaussian_filter_model --run-locally
 *
 * NOTE: provided as a reference; it was not compiled in this repo (no SystemC
 * toolchain here). The protocol is identical to the C/C++/Python twins, which
 * are verified byte-for-byte against the in-process model.
 */
#include <systemc.h>
#include <iostream>
#include <string>
#include <vector>
#include <array>

static const int DATA_WIDTH = 8;
static const int IMAGE_WIDTH = 640;
static const unsigned MASK      = (1u << DATA_WIDTH) - 1u;
static const unsigned MULT_MASK = (1u << (DATA_WIDTH + 4)) - 1u;
static const unsigned ACC_MASK  = (1u << (DATA_WIDTH + 8)) - 1u;

SC_MODULE(gaussian_filter_model) {
    sc_in<bool> clk, rst, valid_in;
    sc_in<sc_uint<8> > pixel_in;
    sc_out<sc_uint<8> > pixel_out;
    sc_out<bool> valid_out;
    sc_out<int> col_out, row_out, accepted_out;

    // Registered state (mirrors the RTL signals).
    std::array<unsigned, 9> win, mult;
    std::vector<unsigned> lb0, lb1;
    int col_count, row_count;
    unsigned acc, final;
    bool v1, v2, v3;

    static const unsigned *kernel() {
        static const unsigned k[9] = {1, 2, 1, 2, 4, 2, 1, 2, 1};
        return k;
    }

    void clear() {
        win.fill(0u); mult.fill(0u);
        std::fill(lb0.begin(), lb0.end(), 0u);
        std::fill(lb1.begin(), lb1.end(), 0u);
        col_count = row_count = 0;
        acc = final = 0;
        v1 = v2 = v3 = false;
    }

    void proc() {
        if (rst.read()) {
            clear();
            pixel_out.write(0); valid_out.write(false);
            col_out.write(0); row_out.write(0); accepted_out.write(0);
            return;
        }

        unsigned pix = (unsigned)pixel_in.read() & MASK;
        bool vin = valid_in.read();

        bool new_v1 = false;
        std::array<unsigned, 9> new_win = win;   // holds unless valid_in
        int new_col = col_count, new_row = row_count;

        if (vin) {
            new_win[0] = win[1]; new_win[1] = win[2]; new_win[2] = pix;
            new_win[3] = win[4]; new_win[4] = win[5]; new_win[5] = lb0[col_count];
            new_win[6] = win[7]; new_win[7] = win[8]; new_win[8] = lb1[col_count];

            unsigned prev_lb0 = lb0[col_count];
            lb0[col_count] = pix;
            lb1[col_count] = prev_lb0;

            if (col_count == IMAGE_WIDTH - 1) { new_col = 0; new_row = row_count + 1; }
            else                              { new_col = col_count + 1; }

            if (row_count >= 2 && col_count >= 2) new_v1 = true;
        }

        std::array<unsigned, 9> new_mult = mult;
        if (v1)
            for (int k = 0; k < 9; ++k)
                new_mult[k] = (win[k] * kernel()[k]) & MULT_MASK;
        bool new_v2 = v1;

        unsigned new_acc = acc;
        if (v2) {
            unsigned s = 0;
            for (int k = 0; k < 9; ++k) s += mult[k];
            new_acc = s & ACC_MASK;
        }
        bool new_v3 = v2;

        unsigned new_final = final;
        if (v3) new_final = (acc >> 4) & MASK;

        // commit
        win = new_win; mult = new_mult;
        col_count = new_col; row_count = new_row;
        acc = new_acc; final = new_final;
        v1 = new_v1; v2 = new_v2; v3 = new_v3;

        pixel_out.write(final); valid_out.write(v3);
        col_out.write(col_count); row_out.write(row_count);
        accepted_out.write(vin ? 1 : 0);
    }

    SC_CTOR(gaussian_filter_model) : lb0(IMAGE_WIDTH, 0), lb1(IMAGE_WIDTH, 0) {
        clear();
        SC_METHOD(proc);
        sensitive << clk.pos();
    }
};

int sc_main(int, char *[]) {
    int n = 0, m = 0;
    if (!(std::cin >> n >> m)) return 1;
    std::vector<std::string> names(m);
    for (auto &s : names) std::cin >> s;
    int cRst = -1, cPix = -1, cValid = -1;
    for (int j = 0; j < m; ++j) {
        if (names[j] == "rst")           cRst = j;
        else if (names[j] == "pixel_in") cPix = j;
        else if (names[j] == "valid_in") cValid = j;
    }
    std::vector<std::vector<int> > rows(n, std::vector<int>(m, 0));
    for (int i = 0; i < n; ++i)
        for (int j = 0; j < m; ++j) std::cin >> rows[i][j];

    sc_clock clk("clk", 10, SC_NS);
    sc_signal<bool> rst, vin, vout;
    sc_signal<sc_uint<8> > pin, pout;
    sc_signal<int> csig, rsig, asig;

    gaussian_filter_model dut("dut");
    dut.clk(clk); dut.rst(rst); dut.valid_in(vin); dut.pixel_in(pin);
    dut.pixel_out(pout); dut.valid_out(vout);
    dut.col_out(csig); dut.row_out(rsig); dut.accepted_out(asig);

    std::cout << "pixel_out valid_out col_count row_count accepted\n";
    for (int i = 0; i < n; ++i) {
        rst.write(cRst >= 0 ? (bool)rows[i][cRst] : false);
        vin.write(cValid >= 0 ? (bool)rows[i][cValid] : false);
        pin.write(cPix >= 0 ? (sc_uint<8>)rows[i][cPix] : (sc_uint<8>)0);
        sc_start(10, SC_NS);  // one clock period -> posedge updates outputs
        std::cout << pout.read() << " " << vout.read() << " " << csig.read()
                  << " " << rsig.read() << " " << asig.read() << "\n";
    }
    return 0;
}
