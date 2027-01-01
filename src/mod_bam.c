#include "goliath_extractor.h"

#define MAX_MODS_PER_BASE 16

typedef struct
{
    ThreadArg base;
    hts_idx_t *idx;
    uint32_t *mC[MAX_MOD_CONTEXTS];
    uint32_t *uC[MAX_MOD_CONTEXTS];
    FilterStats filter_stats;
} ModRegionArg;

static int eq_ci(const char *a, const char *b)
{
    while (*a && *b)
    {
        if (tolower((unsigned char)*a) != tolower((unsigned char)*b))
            return 0;
        a++;
        b++;
    }
    return *a == '\0' && *b == '\0';
}

static int lookup_mod_context(const char *tok, ModContextSpec *spec)
{
    memset(spec, 0, sizeof(*spec));
    if (eq_ci(tok, "m6A") || eq_ci(tok, "6mA"))
    {
        strncpy(spec->name, "m6A", sizeof(spec->name) - 1);
        spec->canonical_plus = 'A';
        spec->canonical_minus = 'T';
        spec->mod_code = 'a';
        strncpy(spec->mod_code_str, "a", sizeof(spec->mod_code_str) - 1);
        return 0;
    }
    if (eq_ci(tok, "m4C") || eq_ci(tok, "4mC"))
    {
        strncpy(spec->name, "m4C", sizeof(spec->name) - 1);
        spec->canonical_plus = 'C';
        spec->canonical_minus = 'G';
        spec->mod_code = -21839;
        strncpy(spec->mod_code_str, "21839", sizeof(spec->mod_code_str) - 1);
        return 0;
    }
    if (eq_ci(tok, "5mC") || eq_ci(tok, "m5C"))
    {
        strncpy(spec->name, "5mC", sizeof(spec->name) - 1);
        spec->canonical_plus = 'C';
        spec->canonical_minus = 'G';
        spec->mod_code = 'm';
        strncpy(spec->mod_code_str, "m", sizeof(spec->mod_code_str) - 1);
        return 0;
    }
    if (eq_ci(tok, "5hmC") || eq_ci(tok, "hmC"))
    {
        strncpy(spec->name, "5hmC", sizeof(spec->name) - 1);
        spec->canonical_plus = 'C';
        spec->canonical_minus = 'G';
        spec->mod_code = 'h';
        strncpy(spec->mod_code_str, "h", sizeof(spec->mod_code_str) - 1);
        return 0;
    }
    return -1;
}

int parse_mod_contexts(const char *spec, ModContextSpec *out, int max_out)
{
    if (!spec || !*spec || !out || max_out <= 0)
        return -1;

    char buf[256];
    strncpy(buf, spec, sizeof(buf) - 1);
    buf[sizeof(buf) - 1] = '\0';

    int n = 0;
    char *saveptr = NULL;
    for (char *tok = strtok_r(buf, ", ", &saveptr); tok != NULL;
         tok = strtok_r(NULL, ", ", &saveptr))
    {
        if (!*tok)
            continue;
        ModContextSpec parsed;
        if (lookup_mod_context(tok, &parsed) != 0)
        {
            fprintf(stderr, "Error: unsupported --mod-contexts token '%s' "
                            "(allowed: m6A, m4C, 5mC, 5hmC)\n",
                    tok);
            return -1;
        }
        int dup = 0;
        for (int i = 0; i < n; i++)
        {
            if (strcmp(out[i].name, parsed.name) == 0)
            {
                dup = 1;
                break;
            }
        }
        if (dup)
            continue;
        if (n >= max_out)
        {
            fprintf(stderr, "Error: too many --mod-contexts (max %d)\n", max_out);
            return -1;
        }
        out[n++] = parsed;
    }
    return n > 0 ? n : -1;
}

static char seq_char_from_bam(int bam_base)
{
    switch (bam_base)
    {
    case 1:
        return 'A';
    case 2:
        return 'C';
    case 4:
        return 'G';
    case 8:
        return 'T';
    default:
        return 'N';
    }
}

static void *process_mod_bam_region(void *arg)
{
    ModRegionArg *r = (ModRegionArg *)arg;
    ThreadArg *t = &r->base;

    samFile *in = sam_open(t->bam_file, "r");
    if (!in)
        return NULL;
    if (t->bgzf_threads > 1)
        hts_set_threads(in, t->bgzf_threads);

    hts_itr_t *iter = sam_itr_queryi(r->idx, t->tid, t->start_pos, t->end_pos);
    if (!iter)
    {
        sam_close(in);
        return NULL;
    }

    bam1_t *b = bam_init1();
    hts_base_mod_state *m_state = hts_base_mod_state_alloc();
    if (!b || !m_state)
    {
        if (b)
            bam_destroy1(b);
        if (m_state)
            hts_base_mod_state_free(m_state);
        hts_itr_destroy(iter);
        sam_close(in);
        return NULL;
    }

    hts_base_mod mods[MAX_MODS_PER_BASE];
    double mod_thresh = t->mod_threshold;
    double can_thresh = t->canonical_threshold;

    while (sam_itr_next(in, iter, b) >= 0)
    {
        bam1_core_t *c = &b->core;
        r->filter_stats.reads_seen++;

        if (c->flag & BAM_FUNMAP)
        {
            r->filter_stats.reads_dropped_unmapped++;
            continue;
        }
        if (c->flag & BAM_FSECONDARY)
        {
            r->filter_stats.reads_dropped_secondary++;
            continue;
        }
        if (c->flag & BAM_FQCFAIL)
        {
            r->filter_stats.reads_dropped_qc_fail++;
            continue;
        }
        if (c->flag & BAM_FDUP)
        {
            r->filter_stats.reads_dropped_duplicate++;
            continue;
        }
        if (c->flag & BAM_FSUPPLEMENTARY)
        {
            r->filter_stats.reads_dropped_supplementary++;
            continue;
        }
        if (c->qual < t->min_mapq)
        {
            r->filter_stats.reads_dropped_low_mapq++;
            continue;
        }
        uint8_t *nh = bam_aux_get(b, "NH");
        if (nh && bam_aux2i(nh) > 1)
        {
            r->filter_stats.reads_dropped_multimap++;
            continue;
        }

        if (!bam_query_len_consistent(b))
            continue;

        if (bam_parse_basemod(b, m_state) < 0)
            continue;

        int has_type[MAX_MOD_CONTEXTS] = {0};
        int is_implicit[MAX_MOD_CONTEXTS] = {0};
        int any_requested = 0;
        for (int ci = 0; ci < t->n_mod_contexts; ci++)
        {
            int q_strand = 0;
            int q_imp = 0;
            char q_canon = 0;
            if (bam_mods_query_type(m_state, t->mod_contexts[ci].mod_code,
                                    &q_strand, &q_imp, &q_canon) == 0)
            {
                has_type[ci] = 1;
                is_implicit[ci] = q_imp;
                any_requested = 1;
            }
        }
        if (!any_requested)
            continue;

        int used_this_read = 0;
        int read_rev = (c->flag & BAM_FREVERSE) ? 1 : 0;
        uint8_t *seq = bam_get_seq(b);
        uint8_t *qual = bam_get_qual(b);
        uint32_t *cigar = bam_get_cigar(b);
        int32_t pos = c->pos;
        int qpos = 0;
        int l_qseq = c->l_qseq;
        int out_of_read = 0;

        for (int k = 0; k < c->n_cigar && !out_of_read; ++k)
        {
            int op = bam_cigar_op(cigar[k]);
            int len = bam_cigar_oplen(cigar[k]);

            if (op == BAM_CMATCH || op == BAM_CEQUAL || op == BAM_CDIFF)
            {
                for (int i = 0; i < len; ++i)
                {
                    if (qpos < 0 || qpos >= l_qseq)
                    {
                        out_of_read = 1;
                        break;
                    }
                    if (pos < (int32_t)t->start_pos || pos >= (int32_t)t->end_pos)
                    {
                        pos++;
                        qpos++;
                        continue;
                    }
                    if (qual && qual[0] != 0xff && qual[qpos] < t->min_phred)
                    {
                        r->filter_stats.bases_skipped_low_phred++;
                        pos++;
                        qpos++;
                        continue;
                    }

                    char ref_base = (char)toupper((unsigned char)t->chr_seq[pos]);
                    char q_base = seq_char_from_bam(bam_seqi(seq, qpos));
                    uint32_t rel = (uint32_t)(pos - (int32_t)t->start_pos);

                    int n_found = bam_mods_at_qpos(b, qpos, m_state, mods,
                                                   MAX_MODS_PER_BASE);
                    int n_check = n_found;
                    if (n_check > MAX_MODS_PER_BASE)
                        n_check = MAX_MODS_PER_BASE;

                    for (int ci = 0; ci < t->n_mod_contexts; ci++)
                    {
                        if (!has_type[ci])
                            continue;
                        const ModContextSpec *mc = &t->mod_contexts[ci];

                        // Match reference strand base for this modification type.
                        if (ref_base != mc->canonical_plus &&
                            ref_base != mc->canonical_minus)
                            continue;
                        char expected_genomic_strand =
                            (ref_base == mc->canonical_plus) ? '+' : '-';
                        int expected_gstrand_bit =
                            (expected_genomic_strand == '-') ? 1 : 0;

                        int found_ci = 0;
                        double p_ci = -1.0;
                        double sum_mod_prob = 0.0;
                        int saw_unknown_qual = 0;

                        for (int mi = 0; mi < n_check; mi++)
                        {
                            int mod_gstrand = read_rev ^ (mods[mi].strand ? 1 : 0);
                            if (mod_gstrand != expected_gstrand_bit)
                                continue;
                            if (mods[mi].qual >= 0)
                                sum_mod_prob += ((double)mods[mi].qual + 0.5) / 256.0;
                            if (mods[mi].modified_base == mc->mod_code)
                            {
                                found_ci = 1;
                                if (mods[mi].qual >= 0)
                                    p_ci = ((double)mods[mi].qual + 0.5) / 256.0;
                                else
                                    saw_unknown_qual = 1;
                            }
                        }

                        if (found_ci)
                        {
                            if (saw_unknown_qual || p_ci < 0.0)
                                continue;
                            if (p_ci >= mod_thresh)
                            {
                                r->mC[ci][rel]++;
                                r->filter_stats.bases_counted_methylated++;
                                used_this_read = 1;
                            }
                            else if (sum_mod_prob <= can_thresh)
                            {
                                r->uC[ci][rel]++;
                                r->filter_stats.bases_counted_unmethylated++;
                                used_this_read = 1;
                            }
                        }
                        else if (is_implicit[ci])
                        {
                            // Simplex read orientation matches the expected genomic strand,
                            // base agrees with reference, and no other mod at this site is elevated.
                            if (read_rev == expected_gstrand_bit && q_base == ref_base &&
                                sum_mod_prob <= can_thresh)
                            {
                                r->uC[ci][rel]++;
                                r->filter_stats.bases_counted_unmethylated++;
                                used_this_read = 1;
                            }
                        }
                    }

                    pos++;
                    qpos++;
                }
            }
            else if (op == BAM_CDEL || op == BAM_CREF_SKIP)
            {
                pos += len;
            }
            else if (op == BAM_CINS || op == BAM_CSOFT_CLIP)
            {
                qpos += len;
            }
            // BAM_CHARD_CLIP / BAM_CPAD consume neither reference nor BAM SEQ.
        }

        if (used_this_read)
            r->filter_stats.reads_used++;
    }

    hts_base_mod_state_free(m_state);
    bam_destroy1(b);
    hts_itr_destroy(iter);
    sam_close(in);
    return NULL;
}

void process_chromosome_mod_bam(ThreadArg *targ)
{
    uint64_t chrom_t0 = now_ms();
    ChromosomeTiming *timing = targ->timing;
    if (timing)
    {
        memset(timing, 0, sizeof(*timing));
        strncpy(timing->chromosome, targ->chr, sizeof(timing->chromosome) - 1);
        timing->chromosome[sizeof(timing->chromosome) - 1] = '\0';
        timing->rss_est_bytes =
            (uint64_t)targ->chr_len * (1ull + 8ull * (uint64_t)targ->n_mod_contexts);
    }

    ChromosomeExport *export_out = targ->chr_export;
    if (export_out)
    {
        memset(export_out, 0, sizeof(*export_out));
        strncpy(export_out->chromosome, targ->chr, sizeof(export_out->chromosome) - 1);
        export_out->chromosome[sizeof(export_out->chromosome) - 1] = '\0';
    }

    if (targ->chr_len == 0 || targ->n_mod_contexts <= 0)
    {
        if (timing)
            timing->total_ms = elapsed_ms(chrom_t0);
        return;
    }

    samFile *idx_fp = sam_open(targ->bam_file, "r");
    hts_idx_t *idx = idx_fp ? sam_index_load(idx_fp, targ->bam_file) : NULL;
    if (!idx)
    {
        fprintf(stderr,
                "Failed to load BAM index for %s (is the modBAM sorted and "
                "indexed?)\n",
                targ->chr);
        if (idx_fp)
            sam_close(idx_fp);
        return;
    }

    int n_threads = targ->num_threads;
    if (n_threads < 1)
        n_threads = 1;
    if ((uint32_t)n_threads > targ->chr_len)
        n_threads = (int)targ->chr_len;

    uint32_t bases_per_thread = (targ->chr_len + (uint32_t)n_threads - 1) / (uint32_t)n_threads;
    ModRegionArg *regions = calloc((size_t)n_threads, sizeof(ModRegionArg));
    pthread_t *threads = malloc((size_t)n_threads * sizeof(pthread_t));
    if (!regions || !threads)
    {
        free(regions);
        free(threads);
        hts_idx_destroy(idx);
        sam_close(idx_fp);
        return;
    }

    int n_created = 0;
    for (int i = 0; i < n_threads; i++)
    {
        uint32_t s = (uint32_t)i * bases_per_thread;
        if (s >= targ->chr_len)
            break;
        uint32_t e = s + bases_per_thread;
        if (e > targ->chr_len)
            e = targ->chr_len;
        uint32_t range = e - s;

        ModRegionArg *r = &regions[i];
        r->base = *targ;
        r->base.start_pos = s;
        r->base.end_pos = e;
        r->idx = idx;
        for (int ci = 0; ci < targ->n_mod_contexts; ci++)
        {
            r->mC[ci] = calloc(range, sizeof(uint32_t));
            r->uC[ci] = calloc(range, sizeof(uint32_t));
        }
        pthread_create(&threads[i], NULL, process_mod_bam_region, r);
        n_created++;
    }

    uint64_t t_bam = now_ms();
    for (int i = 0; i < n_created; i++)
        pthread_join(threads[i], NULL);
    if (timing)
        timing->bam_scan_ms = elapsed_ms(t_bam);

    FilterStats chr_filters;
    memset(&chr_filters, 0, sizeof(chr_filters));
    for (int i = 0; i < n_created; i++)
        merge_filter_stats(&chr_filters, &regions[i].filter_stats);
    if (export_out)
        export_out->filter_stats = chr_filters;

    uint64_t t_write = now_ms();
    for (int ci = 0; ci < targ->n_mod_contexts; ci++)
    {
        const ModContextSpec *mc = &targ->mod_contexts[ci];
        size_t site_count = 0;
        for (uint32_t p = 0; p < targ->chr_len; p++)
        {
            char b = (char)toupper((unsigned char)targ->chr_seq[p]);
            if (b == mc->canonical_plus || b == mc->canonical_minus)
                site_count++;
        }

        if (site_count == 0)
            continue;

        MethylRecord *buf = calloc(site_count, sizeof(MethylRecord));
        if (!buf)
            continue;

        size_t idx_out = 0;
        for (int ri = 0; ri < n_created; ri++)
        {
            uint32_t s = regions[ri].base.start_pos;
            uint32_t e = regions[ri].base.end_pos;
            for (uint32_t p = s; p < e; p++)
            {
                char b = (char)toupper((unsigned char)targ->chr_seq[p]);
                if (b != mc->canonical_plus && b != mc->canonical_minus)
                    continue;
                char strand_char = (b == mc->canonical_plus) ? '+' : '-';
                uint32_t rel = p - s;
                uint32_t m_val = regions[ri].mC[ci][rel];
                uint32_t u_val = regions[ri].uC[ci][rel];
                buf[idx_out].pos = p + 1;
                buf[idx_out].mC = (uint16_t)(m_val > UINT16_MAX ? UINT16_MAX : m_val);
                buf[idx_out].uC = (uint16_t)(u_val > UINT16_MAX ? UINT16_MAX : u_val);
                buf[idx_out].tnc.tnc =
                    encode_trinucleotide_context(targ->chr_seq, (int)p,
                                                 (int)targ->chr_len, strand_char);
                buf[idx_out].tnc.context = CONTEXT_MODBAM;
                buf[idx_out].tnc.strand = (strand_char == '-') ? 1 : 0;
                idx_out++;
            }
        }

        char out_path[1024];
        const char *ext = (targ->output_format == OUTPUT_TXT) ? ".txt" : ".h5";
        snprintf(out_path, sizeof(out_path), "%s/%s-%s%s", targ->out_dir, targ->chr,
                 mc->name, ext);

        ExtractionMeta meta = {
            .chromosome = targ->chr,
            .context = mc->name,
            .output_path = out_path,
            .min_mapq = targ->min_mapq,
            .min_phred = targ->min_phred,
            .min_cov = targ->min_cov,
            .cap_cov = targ->cap_cov,
            .mod_bam = 1,
            .mod_code_str = mc->mod_code_str,
            .mod_threshold = targ->mod_threshold,
            .canonical_threshold = targ->canonical_threshold,
            .timing = timing,
        };
        MethylStats stats;
        flush_buffer(out_path, buf, idx_out, targ->compression,
                     targ->hdf5_chunk_size, 0, targ->min_cov, targ->cap_cov,
                     targ->output_format, &meta, &chr_filters, &stats);
        record_context_export(export_out, mc->name, out_path, &stats);
        free(buf);
    }

    if (timing)
        timing->hdf5_write_ms = elapsed_ms(t_write);

    for (int ri = 0; ri < n_created; ri++)
    {
        for (int ci = 0; ci < targ->n_mod_contexts; ci++)
        {
            free(regions[ri].mC[ci]);
            free(regions[ri].uC[ci]);
        }
    }
    free(regions);
    free(threads);
    hts_idx_destroy(idx);
    sam_close(idx_fp);

    if (timing)
        timing->total_ms = elapsed_ms(chrom_t0);
}
