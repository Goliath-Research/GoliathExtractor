/* Build a coordinate-sorted modBAM for the query-cursor tests.

   htslib 1.19 bam_read1 rejects a mapped record whose CIGAR query length
   differs from l_qseq when l_qseq > 0, and sam_index_build fails on that
   record. The same reader accepts l_qseq == 0 with a query-consuming CIGAR.
   These fixtures use that accepted shape.

   Modes (argv[2]):
     control   four identical well-formed m6A reads
     poison    four empty-SEQ reads per query op, plus the control reads
     reverse   one reverse-strand empty-SEQ read, plus the control reads
     long-m    empty SEQ and a long CIGAR match, plus the control reads
     long-eq   empty SEQ and a long CIGAR '='
     long-x    empty SEQ and a long CIGAR 'X'
     long-s    empty SEQ, soft clip, then a long match
     long-i    empty SEQ, insertion, then a long match
*/
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <htslib/sam.h>

#define REF_SHORT 64
#define GOOD_SHORT 30
#define REF_LONG 512
#define GOOD_LONG 400
#define COPIES 4

static int fail(const char *msg)
{
    perror(msg);
    return 1;
}

static int write_read(samFile *out, const sam_hdr_t *hdr, const char *qname,
                      uint16_t flag, int32_t pos, const uint32_t *cigar, int n_cigar,
                      const char *seq, const char *qual, int poison, const char *mm,
                      const uint8_t *ml, int ml_len)
{
    bam1_t *b = bam_init1();
    size_t l_seq = seq ? strlen(seq) : 0;
    int rc = -1;
    if (!b)
        return -1;
    if (bam_set1(b, strlen(qname), qname, flag, 0, pos, 60, (size_t)n_cigar, cigar,
                 -1, 0, 0, l_seq, seq, qual, 128) < 0)
        goto done;
    if (poison)
    {
        /* poison 1: nibbles are A (0x1e). poison 2: high nibble is T (0x84). */
        unsigned char byte = (poison == 2) ? 0x84 : 0x1e;
        char tag[2] = {(char)byte, (char)byte};
        uint8_t val = byte;
        if (bam_aux_append(b, tag, 'A', 1, &val) < 0)
            goto done;
    }
    if (mm && bam_aux_append(b, "MM", 'Z', (int)strlen(mm) + 1, (const uint8_t *)mm) < 0)
        goto done;
    if (ml && bam_aux_append(b, "ML", 'B', ml_len, ml) < 0)
        goto done;
    if (sam_write1(out, hdr, b) < 0)
        goto done;
    rc = 0;
done:
    bam_destroy1(b);
    return rc;
}

static int write_controls(samFile *out, const sam_hdr_t *hdr, int32_t pos)
{
    uint32_t one = bam_cigar_gen(1, BAM_CMATCH);
    uint8_t ml[6] = {'C', 1, 0, 0, 0, 245};
    for (int i = 0; i < COPIES; i++)
    {
        char name[32];
        snprintf(name, sizeof name, "good%d", i);
        if (write_read(out, hdr, name, 0, pos, &one, 1, "A", "I", 0, "A+a.,0;", ml, 6) < 0)
            return -1;
    }
    return 0;
}

static int write_poison_group(samFile *out, const sam_hdr_t *hdr, const char *stem,
                              int32_t pos, const uint32_t *cigar, int n_cigar)
{
    for (int i = 0; i < COPIES; i++)
    {
        char name[32];
        snprintf(name, sizeof name, "%s%d", stem, i);
        if (write_read(out, hdr, name, 0, pos, cigar, n_cigar, NULL, NULL, 1, "A+a.;",
                       NULL, 0) < 0)
            return -1;
    }
    return 0;
}

int main(int argc, char **argv)
{
    if (argc != 3)
    {
        fprintf(stderr, "usage: %s <out.bam> <mode>\n", argv[0]);
        return 2;
    }
    const char *path = argv[1];
    const char *mode = argv[2];
    int ref_len = REF_SHORT;
    int long_mode = strncmp(mode, "long-", 5) == 0;
    if (long_mode)
        ref_len = REF_LONG;

    samFile *out = sam_open(path, "wb");
    if (!out)
        return fail(path);
    sam_hdr_t *hdr = sam_hdr_init();
    char sq[64];
    snprintf(sq, sizeof sq, "@SQ\tSN:chrQ\tLN:%d\n", ref_len);
    if (!hdr || sam_hdr_add_lines(hdr, sq, strlen(sq)) < 0 || sam_hdr_write(out, hdr) < 0)
        return fail("header");

    int rc = 0;
    if (strcmp(mode, "control") == 0)
    {
        rc = write_controls(out, hdr, GOOD_SHORT);
    }
    else if (strcmp(mode, "poison") == 0)
    {
        uint32_t match = bam_cigar_gen(1, BAM_CMATCH);
        uint32_t eq = bam_cigar_gen(1, BAM_CEQUAL);
        uint32_t diff = bam_cigar_gen(1, BAM_CDIFF);
        uint32_t ins[2] = {bam_cigar_gen(2, BAM_CINS), bam_cigar_gen(1, BAM_CMATCH)};
        uint32_t soft[2] = {bam_cigar_gen(2, BAM_CSOFT_CLIP), bam_cigar_gen(1, BAM_CMATCH)};
        rc = write_poison_group(out, hdr, "M", 0, &match, 1);
        if (rc == 0)
            rc = write_poison_group(out, hdr, "EQ", 1, &eq, 1);
        if (rc == 0)
            rc = write_poison_group(out, hdr, "X", 2, &diff, 1);
        if (rc == 0)
            rc = write_poison_group(out, hdr, "I", 3, ins, 2);
        if (rc == 0)
            rc = write_poison_group(out, hdr, "S", 4, soft, 2);
        if (rc == 0)
            rc = write_controls(out, hdr, GOOD_SHORT);
    }
    else if (strcmp(mode, "reverse") == 0)
    {
        /* First aux byte 0x84: high nibble is T. On a reverse read htslib
           complements that to A before the MM walk, which matches A+a and
           then dereferences an empty delta list. */
        uint32_t match = bam_cigar_gen(1, BAM_CMATCH);
        for (int i = 0; i < COPIES && rc == 0; i++)
        {
            char name[32];
            snprintf(name, sizeof name, "rev%d", i);
            rc = write_read(out, hdr, name, BAM_FREVERSE, 0, &match, 1, NULL, NULL, 2,
                            "A+a.;", NULL, 0);
        }
        if (rc == 0)
            rc = write_controls(out, hdr, GOOD_SHORT);
    }
    else if (long_mode)
    {
        uint32_t cig[2];
        int n = 1;
        if (strcmp(mode, "long-m") == 0)
            cig[0] = bam_cigar_gen(REF_LONG, BAM_CMATCH);
        else if (strcmp(mode, "long-eq") == 0)
            cig[0] = bam_cigar_gen(REF_LONG, BAM_CEQUAL);
        else if (strcmp(mode, "long-x") == 0)
            cig[0] = bam_cigar_gen(REF_LONG, BAM_CDIFF);
        else if (strcmp(mode, "long-s") == 0)
        {
            cig[0] = bam_cigar_gen(8, BAM_CSOFT_CLIP);
            cig[1] = bam_cigar_gen(REF_LONG, BAM_CMATCH);
            n = 2;
        }
        else if (strcmp(mode, "long-i") == 0)
        {
            cig[0] = bam_cigar_gen(8, BAM_CINS);
            cig[1] = bam_cigar_gen(REF_LONG, BAM_CMATCH);
            n = 2;
        }
        else
        {
            fprintf(stderr, "unknown mode %s\n", mode);
            return 2;
        }
        rc = write_read(out, hdr, "long0", 0, 0, cig, n, NULL, NULL, 0, "A+a.;", NULL, 0);
        if (rc == 0)
            rc = write_controls(out, hdr, GOOD_LONG);
    }
    else
    {
        fprintf(stderr, "unknown mode %s\n", mode);
        return 2;
    }

    if (rc < 0)
        return fail("write");
    sam_hdr_destroy(hdr);
    if (sam_close(out) < 0)
        return fail("close");
    if (sam_index_build(path, 0) < 0)
        return fail("index");
    return 0;
}
