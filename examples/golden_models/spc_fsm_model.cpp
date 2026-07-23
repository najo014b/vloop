/*
 * Reference EXTERNAL golden model for SPC_FSM, in C++.
 * Same SubprocessGoldenModel line protocol as spc_fsm_model.c.
 *
 * Build:  g++ -O2 -o spc_fsm_model examples/golden_models/spc_fsm_model.cpp
 *         cl  /O2 /EHsc /Fe:spc_fsm_model.exe examples\golden_models\spc_fsm_model.cpp
 * Use  :  python verif/run_generic.py --dut spc_fsm --golden-format cpp \
 *             --golden-cmd ./spc_fsm_model --run-locally
 */
#include <iostream>
#include <vector>
#include <string>

static const int WIDTH = 8;
static const unsigned MASK = (1u << WIDTH) - 1u;

enum { IDLE, SEND_ACK, TRANSFER, COMPLETE };

static int next_state(int state, int req, int ready) {
    switch (state) {
        case IDLE:     return req == 1 ? SEND_ACK : IDLE;
        case SEND_ACK: return TRANSFER;
        case TRANSFER: return ready == 1 ? COMPLETE : TRANSFER;
        case COMPLETE: return IDLE;
        default:       return IDLE;
    }
}

int main() {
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

    int state = IDLE;
    std::cout << "ack busy done data_out state\n";

    for (int i = 0; i < n; ++i) {
        std::vector<int> row(m);
        for (int j = 0; j < m; ++j) std::cin >> row[j];

        int rst   = cRst   >= 0 ? row[cRst]   : 0;
        int req   = cReq   >= 0 ? row[cReq]   : 0;
        int ready = cReady >= 0 ? row[cReady] : 0;
        unsigned data = cD >= 0 ? ((unsigned)row[cD] & MASK) : 0u;

        if (rst == 1) state = IDLE;
        else          state = next_state(state, req, ready);

        int ack = 0, busy = 0, done = 0;
        unsigned data_out = 0;
        if (state == SEND_ACK)      { ack = 1; busy = 1; }
        else if (state == TRANSFER) { busy = 1; data_out = data; }
        else if (state == COMPLETE) { done = 1; }

        std::cout << ack << " " << busy << " " << done << " "
                  << data_out << " " << state << "\n";
    }
    return 0;
}
