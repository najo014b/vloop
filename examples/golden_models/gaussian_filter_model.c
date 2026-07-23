/*
 * Reference EXTERNAL golden model for the Gaussian filter, in C.
 *
 * Speaks the SubprocessGoldenModel line protocol (see verif/core/golden_backends.py):
 *
 *   stdin :  "<N> <M>\n"  then "<name_1>..<name_M>\n"  then N rows of M ints
 *   stdout:  "pixel_out valid_out col_count row_count accepted\n"
 *            then N rows of 5 ints
 *
 * Build (any of):
 *   gcc -O2 -o gaussian_filter_model gaussian_filter_model.c
 *   cl  /O2 /Fe:gaussian_filter_model.exe gaussian_filter_model.c
 *   clang -O2 -o gaussian_filter_model gaussian_filter_model.c
 *
 * Use:
 *   python verif/run_generic.py --dut gaussian_filter --golden-format c \
 *       --golden-cmd ./gaussian_filter_model --run-locally
 *
 * Cycle-accurate model of the 3x3 line-buffered pipeline (entity g_filter_cgat),
 * reproducing its non-blocking register semantics. pixel_out/valid_out are the
 * DUT pins; col_count/row_count/accepted are internal signals for coverage.
 */
#include <stdio.h>
#include <string.h>

#define DATA_WIDTH 8
#define IMAGE_WIDTH 640          /* matches the RTL generic default */
#define MASK      ((1u << DATA_WIDTH) - 1u)
#define MULT_MASK ((1u << (DATA_WIDTH + 4)) - 1u)
#define ACC_MASK  ((1u << (DATA_WIDTH + 8)) - 1u)

int main(void) {
    int n = 0, m = 0;
    if (scanf("%d %d", &n, &m) != 2) return 1;

    int c_rst = -1, c_pix = -1, c_valid = -1;
    char name[64];
    for (int j = 0; j < m; ++j) {
        if (scanf("%63s", name) != 1) return 1;
        if      (strcmp(name, "rst")      == 0) c_rst   = j;
        else if (strcmp(name, "pixel_in") == 0) c_pix   = j;
        else if (strcmp(name, "valid_in") == 0) c_valid = j;
    }

    /* Row-major 3x3 window (00..22) and kernel; sum(kernel) = 16. */
    static const unsigned kernel[9] = {1, 2, 1, 2, 4, 2, 1, 2, 1};
    static unsigned lb0[IMAGE_WIDTH], lb1[IMAGE_WIDTH];
    unsigned win[9], mult[9];
    int col_count = 0, row_count = 0;
    unsigned acc = 0, final = 0;
    int v1 = 0, v2 = 0, v3 = 0;

    memset(lb0, 0, sizeof lb0);
    memset(lb1, 0, sizeof lb1);
    memset(win, 0, sizeof win);
    memset(mult, 0, sizeof mult);

    printf("pixel_out valid_out col_count row_count accepted\n");

    for (int i = 0; i < n; ++i) {
        int row[64] = {0};
        for (int j = 0; j < m; ++j)
            if (scanf("%d", &row[j]) != 1) return 1;

        int rst = (c_rst >= 0) ? row[c_rst] : 0;
        if (rst == 1) {
            memset(lb0, 0, sizeof lb0);
            memset(lb1, 0, sizeof lb1);
            memset(win, 0, sizeof win);
            memset(mult, 0, sizeof mult);
            col_count = row_count = 0;
            acc = final = 0;
            v1 = v2 = v3 = 0;
            printf("0 0 0 0 0\n");
            continue;
        }

        unsigned pixel_in = (c_pix >= 0) ? ((unsigned)row[c_pix] & MASK) : 0u;
        int valid_in = (c_valid >= 0 && row[c_valid] == 1) ? 1 : 0;

        /* --- next-state values from pre-edge state (non-blocking) --- */
        int new_v1 = 0;
        unsigned new_win[9];
        memcpy(new_win, win, sizeof win);      /* window holds unless valid_in */
        int new_col = col_count, new_row = row_count;

        if (valid_in == 1) {
            new_win[0] = win[1];               /* 00 <- 01 */
            new_win[1] = win[2];               /* 01 <- 02 */
            new_win[2] = pixel_in;             /* 02 <- pixel_in */
            new_win[3] = win[4];               /* 10 <- 11 */
            new_win[4] = win[5];               /* 11 <- 12 */
            new_win[5] = lb0[col_count];       /* 12 <- line_buffer_0 */
            new_win[6] = win[7];               /* 20 <- 21 */
            new_win[7] = win[8];               /* 21 <- 22 */
            new_win[8] = lb1[col_count];       /* 22 <- line_buffer_1 */

            unsigned prev_lb0 = lb0[col_count];
            lb0[col_count] = pixel_in;
            lb1[col_count] = prev_lb0;

            if (col_count == IMAGE_WIDTH - 1) { new_col = 0; new_row = row_count + 1; }
            else                              { new_col = col_count + 1; }

            if (row_count >= 2 && col_count >= 2) new_v1 = 1;
        }

        /* stage 1: multiply pre-edge window by the kernel */
        unsigned new_mult[9];
        memcpy(new_mult, mult, sizeof mult);
        if (v1 == 1)
            for (int k = 0; k < 9; ++k)
                new_mult[k] = (win[k] * kernel[k]) & MULT_MASK;
        int new_v2 = v1;

        /* stage 2: accumulate pre-edge products */
        unsigned new_acc = acc;
        if (v2 == 1) {
            unsigned s = 0;
            for (int k = 0; k < 9; ++k) s += mult[k];
            new_acc = s & ACC_MASK;
        }
        int new_v3 = v2;

        /* stage 3: normalise (>> 4 == divide by 16) */
        unsigned new_final = final;
        if (v3 == 1) new_final = (acc >> 4) & MASK;

        /* --- commit --- */
        memcpy(win, new_win, sizeof win);
        memcpy(mult, new_mult, sizeof mult);
        col_count = new_col; row_count = new_row;
        acc = new_acc; final = new_final;
        v1 = new_v1; v2 = new_v2; v3 = new_v3;

        printf("%u %d %d %d %d\n", final, v3, col_count, row_count, valid_in);
    }
    return 0;
}
