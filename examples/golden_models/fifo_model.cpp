/*
 * Reference EXTERNAL golden model for the FIFO, in C++.
 * Same SubprocessGoldenModel line protocol as fifo_model.c.
 *
 * Build:  g++ -O2 -o fifo_model examples/golden_models/fifo_model.cpp
 *         cl  /O2 /EHsc /Fe:fifo_model.exe examples\golden_models\fifo_model.cpp
 * Use  :  python verif/run_generic.py --dut fifo --golden-format cpp --golden-cmd ./fifo_model
 */
#include <iostream>
#include <vector>
#include <string>
#include <deque>

static const int DEPTH = 32;
static const int WIDTH = 16;
static const unsigned MASK = (1u << WIDTH) - 1u;

int main() {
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

    std::deque<unsigned> mem;
    unsigned last_read = 0;
    std::cout << "empty full data_read count\n";

    for (int i = 0; i < n; ++i) {
        std::vector<int> row(m);
        for (int j = 0; j < m; ++j) std::cin >> row[j];

        int reset = cR >= 0 ? row[cR] : 0;
        int wr    = cW >= 0 ? row[cW] : 0;
        int rd    = cRd >= 0 ? row[cRd] : 0;
        unsigned data = cD >= 0 ? ((unsigned)row[cD] & MASK) : 0u;

        if (reset == 1) {
            mem.clear();
            last_read = 0;
        } else {
            bool do_write = (wr == 1) && (int)mem.size() < DEPTH;
            bool do_read  = (rd == 1) && !mem.empty();
            if (do_read) { last_read = mem.front(); mem.pop_front(); }
            if (do_write) mem.push_back(data);
        }
        int count = (int)mem.size();
        int empty = count == 0 ? 1 : 0;
        int full  = count == DEPTH ? 1 : 0;
        std::cout << empty << " " << full << " " << last_read << " " << count << "\n";
    }
    return 0;
}
