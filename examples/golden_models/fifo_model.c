/*
 * Reference EXTERNAL golden model for the FIFO, in C.
 *
 * Speaks the SubprocessGoldenModel line protocol (see verif/core/golden_backends.py):
 *
 *   stdin :  "<N> <M>\n"  then "<name_1>..<name_M>\n"  then N rows of M ints
 *   stdout:  "empty full data_read\n"                  then N rows of 3 ints
 *
 * Build (any of):
 *   gcc -O2 -o fifo_model fifo_model.c          # Linux/MSYS2/MinGW
 *   cl  /O2 /Fe:fifo_model.exe fifo_model.c     # MSVC
 *   clang -O2 -o fifo_model fifo_model.c
 *
 * Then in the DUT package's model.py:
 *   GOLDEN = SubprocessGoldenModel(cmd=["path/to/fifo_model"], ...)
 *
 * This reads the input field NAMES from the header line and maps columns by
 * name, so it does not depend on the engine's field ordering.
 */
#include <stdio.h>
#include <string.h>

#define DEPTH 32
#define WIDTH 16
#define MASK ((1u << WIDTH) - 1u)

int main(void) {
    int n = 0, m = 0;
    if (scanf("%d %d", &n, &m) != 2) return 1;

    /* read M input field names, remember which column is which */
    int c_reset = -1, c_write = -1, c_read = -1, c_data = -1;
    char name[64];
    for (int j = 0; j < m; ++j) {
        if (scanf("%63s", name) != 1) return 1;
        if      (strcmp(name, "syn_reset")  == 0) c_reset = j;
        else if (strcmp(name, "write")      == 0) c_write = j;
        else if (strcmp(name, "read")       == 0) c_read  = j;
        else if (strcmp(name, "data_write") == 0) c_data  = j;
    }

    unsigned mem[DEPTH];
    int head = 0, count = 0;          /* circular buffer */
    unsigned last_read = 0;

    /* 'count' is an internal signal emitted for coverage bins, not a DUT pin. */
    printf("empty full data_read count\n");

    for (int i = 0; i < n; ++i) {
        int row[64] = {0};
        for (int j = 0; j < m; ++j)
            if (scanf("%d", &row[j]) != 1) return 1;

        int reset = (c_reset >= 0) ? row[c_reset] : 0;
        int wr    = (c_write >= 0) ? row[c_write] : 0;
        int rd    = (c_read  >= 0) ? row[c_read]  : 0;
        unsigned data = (c_data >= 0) ? ((unsigned)row[c_data] & MASK) : 0u;

        if (reset == 1) {
            head = 0; count = 0; last_read = 0;
        } else {
            int do_write = (wr == 1) && (count < DEPTH);
            int do_read  = (rd == 1) && (count > 0);
            if (do_read) {
                last_read = mem[head];
                head = (head + 1) % DEPTH;
                count--;
            }
            if (do_write) {
                mem[(head + count) % DEPTH] = data;
                count++;
            }
        }
        int empty = (count == 0) ? 1 : 0;
        int full  = (count == DEPTH) ? 1 : 0;
        printf("%d %d %u %d\n", empty, full, last_read, count);
    }
    return 0;
}
