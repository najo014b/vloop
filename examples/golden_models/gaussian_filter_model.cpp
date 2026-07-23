/*
 * Reference EXTERNAL golden model for the Gaussian filter, in C++.
 * Same SubprocessGoldenModel line protocol as gaussian_filter_model.c.
 *
 * Build:  g++ -O2 -o gaussian_filter_model examples/golden_models/gaussian_filter_model.cpp
 *         cl  /O2 /EHsc /Fe:gaussian_filter_model.exe examples\golden_models\gaussian_filter_model.cpp
 * Use  :  python verif/run_generic.py --dut gaussian_filter --golden-format cpp \
 *             --golden-cmd ./gaussian_filter_model --run-locally
 *
 * Cycle-accurate model of the 3x3 line-buffered pipeline (entity g_filter_cgat).
 * pixel_out/valid_out are the DUT pins; col_count/row_count/accepted are
 * internal signals emitted for coverage.
 */
#include <iostream>
#include <vector>
#include <string>
#include <array>

static const int DATA_WIDTH = 8;
static const int IMAGE_WIDTH = 640;          // matches the RTL generic default
static const unsigned MASK      = (1u << DATA_WIDTH) - 1u;
static const unsigned MULT_MASK = (1u << (DATA_WIDTH + 4)) - 1u;
static const unsigned ACC_MASK  = (1u << (DATA_WIDTH + 8)) - 1u;

int main() {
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

    // Row-major 3x3 window (00..22) and kernel; sum(kernel) = 16.
    static const std::array<unsigned, 9> kernel = {1, 2, 1, 2, 4, 2, 1, 2, 1};
    std::vector<unsigned> lb0(IMAGE_WIDTH, 0), lb1(IMAGE_WIDTH, 0);
    std::array<unsigned, 9> win{}, mult{};
    int col_count = 0, row_count = 0;
    unsigned acc = 0, final = 0;
    int v1 = 0, v2 = 0, v3 = 0;

    std::cout << "pixel_out valid_out col_count row_count accepted\n";

    for (int i = 0; i < n; ++i) {
        std::vector<int> row(m);
        for (int j = 0; j < m; ++j) std::cin >> row[j];

        int rst = cRst >= 0 ? row[cRst] : 0;
        if (rst == 1) {
            std::fill(lb0.begin(), lb0.end(), 0u);
            std::fill(lb1.begin(), lb1.end(), 0u);
            win.fill(0u); mult.fill(0u);
            col_count = row_count = 0;
            acc = final = 0;
            v1 = v2 = v3 = 0;
            std::cout << "0 0 0 0 0\n";
            continue;
        }

        unsigned pixel_in = cPix >= 0 ? ((unsigned)row[cPix] & MASK) : 0u;
        int valid_in = (cValid >= 0 && row[cValid] == 1) ? 1 : 0;

        // --- next-state values from pre-edge state (non-blocking) ---
        int new_v1 = 0;
        std::array<unsigned, 9> new_win = win;   // window holds unless valid_in
        int new_col = col_count, new_row = row_count;

        if (valid_in == 1) {
            new_win[0] = win[1];                 // 00 <- 01
            new_win[1] = win[2];                 // 01 <- 02
            new_win[2] = pixel_in;               // 02 <- pixel_in
            new_win[3] = win[4];                 // 10 <- 11
            new_win[4] = win[5];                 // 11 <- 12
            new_win[5] = lb0[col_count];         // 12 <- line_buffer_0
            new_win[6] = win[7];                 // 20 <- 21
            new_win[7] = win[8];                 // 21 <- 22
            new_win[8] = lb1[col_count];         // 22 <- line_buffer_1

            unsigned prev_lb0 = lb0[col_count];
            lb0[col_count] = pixel_in;
            lb1[col_count] = prev_lb0;

            if (col_count == IMAGE_WIDTH - 1) { new_col = 0; new_row = row_count + 1; }
            else                              { new_col = col_count + 1; }

            if (row_count >= 2 && col_count >= 2) new_v1 = 1;
        }

        // stage 1: multiply pre-edge window by the kernel
        std::array<unsigned, 9> new_mult = mult;
        if (v1 == 1)
            for (int k = 0; k < 9; ++k)
                new_mult[k] = (win[k] * kernel[k]) & MULT_MASK;
        int new_v2 = v1;

        // stage 2: accumulate pre-edge products
        unsigned new_acc = acc;
        if (v2 == 1) {
            unsigned s = 0;
            for (int k = 0; k < 9; ++k) s += mult[k];
            new_acc = s & ACC_MASK;
        }
        int new_v3 = v2;

        // stage 3: normalise (>> 4 == divide by 16)
        unsigned new_final = final;
        if (v3 == 1) new_final = (acc >> 4) & MASK;

        // --- commit ---
        win = new_win; mult = new_mult;
        col_count = new_col; row_count = new_row;
        acc = new_acc; final = new_final;
        v1 = new_v1; v2 = new_v2; v3 = new_v3;

        std::cout << final << " " << v3 << " " << col_count << " "
                  << row_count << " " << valid_in << "\n";
    }
    return 0;
}
