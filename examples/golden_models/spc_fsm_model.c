/*
 * Reference EXTERNAL golden model for SPC_FSM, in C.
 *
 * Speaks the SubprocessGoldenModel line protocol (see verif/core/golden_backends.py):
 *
 *   stdin :  "<N> <M>\n"  then "<name_1>..<name_M>\n"  then N rows of M ints
 *   stdout:  "ack busy done data_out state\n"          then N rows of 5 ints
 *
 * Build (any of):
 *   gcc -O2 -o spc_fsm_model spc_fsm_model.c
 *   cl  /O2 /Fe:spc_fsm_model.exe spc_fsm_model.c
 *   clang -O2 -o spc_fsm_model spc_fsm_model.c
 *
 * Use:
 *   python verif/run_generic.py --dut spc_fsm --golden-format c \
 *       --golden-cmd ./spc_fsm_model --run-locally
 *
 * Spec-correct FSM: COMPLETE returns to IDLE (the RTL SPC_FSM_stuck does not).
 * 'state' is an internal signal emitted for coverage, not a DUT pin.
 */
#include <stdio.h>
#include <string.h>

#define WIDTH 8
#define MASK ((1u << WIDTH) - 1u)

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

int main(void) {
    int n = 0, m = 0;
    if (scanf("%d %d", &n, &m) != 2) return 1;

    int c_rst = -1, c_req = -1, c_ready = -1, c_data = -1;
    char name[64];
    for (int j = 0; j < m; ++j) {
        if (scanf("%63s", name) != 1) return 1;
        if      (strcmp(name, "rst")     == 0) c_rst   = j;
        else if (strcmp(name, "req")     == 0) c_req   = j;
        else if (strcmp(name, "ready")   == 0) c_ready = j;
        else if (strcmp(name, "data_in") == 0) c_data  = j;
    }

    int state = IDLE;
    printf("ack busy done data_out state\n");

    for (int i = 0; i < n; ++i) {
        int row[64] = {0};
        for (int j = 0; j < m; ++j)
            if (scanf("%d", &row[j]) != 1) return 1;

        int rst   = (c_rst   >= 0) ? row[c_rst]   : 0;
        int req   = (c_req   >= 0) ? row[c_req]   : 0;
        int ready = (c_ready >= 0) ? row[c_ready] : 0;
        unsigned data = (c_data >= 0) ? ((unsigned)row[c_data] & MASK) : 0u;

        if (rst == 1) state = IDLE;
        else          state = next_state(state, req, ready);

        int ack = 0, busy = 0, done = 0;
        unsigned data_out = 0;
        if (state == SEND_ACK)      { ack = 1; busy = 1; }
        else if (state == TRANSFER) { busy = 1; data_out = data; }
        else if (state == COMPLETE) { done = 1; }

        printf("%d %d %d %u %d\n", ack, busy, done, data_out, state);
    }
    return 0;
}
