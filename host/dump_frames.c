/*
 * Host-side helper: render the synthetic specimen to PGM files so you can
 * see exactly what the scorer sees. Uses the same embryo.c as the target.
 *
 *   gcc -O2 -I src -o out/dump_frames host/dump_frames.c src/common/embryo.c -lm
 *   out/dump_frames out/frames 0 400 2
 */
#include "common/embryo.h"

#include <stdio.h>
#include <stdlib.h>

int main(int argc, char **argv)
{
    const char *dir = argc > 1 ? argv[1] : ".";
    unsigned long first = argc > 2 ? strtoul(argv[2], NULL, 10) : 0;
    unsigned long last = argc > 3 ? strtoul(argv[3], NULL, 10) : 300;
    unsigned long step = argc > 4 ? strtoul(argv[4], NULL, 10) : 1;
    static frame_t f;
    char path[512];

    for (unsigned long seq = first; seq <= last; seq += step) {
        uint32_t stage = 0;
        embryo_generate(&f, seq, 100);
        uint32_t score = embryo_score(&f, &stage);
        snprintf(path, sizeof path, "%s/frame_%05lu.pgm", dir, seq);
        FILE *fp = fopen(path, "wb");
        if (!fp) { perror(path); return 1; }
        fprintf(fp, "P5\n%d %d\n255\n", FRAME_W, FRAME_H);
        fwrite(f.pixels, 1, FRAME_BYTES, fp);
        fclose(fp);
        printf("%lu %u %u %s\n", seq, score, stage, stage_name(stage));
    }
    return 0;
}
