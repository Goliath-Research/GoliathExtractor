# GoliathExtractor

GoliathExtractor is a native C DNA methylation and base-modification extractor built on HTSlib, HDF5, Zstd, and pthreads. These pages describe release **2026.12.1** (`v2026.12.1`).

It supports two workflows from coordinate-sorted, indexed BAM files and reference FASTA sequences:

- **Native `--mod-bam` mode (bacterial gDNA & long-read sequencing):** Direct htslib `MM`/`ML` tag extraction across **`m6A`**, **`m4C`**, **`5mC`**, and **`5hmC`** (`--mod-contexts`), emitting strand-preserved per-contig, per-modification HDF5/text tables and JSON QC manifests without bisulfite conversion.
- **Bisulfite mode (default):** WGBS/RRBS/EM-seq extraction for `CG`, `CHG` (`-G`), and `CHH` (`-H`), including mate overlap clipping and optional read-level pattern (`-R`) and CpG haplotype (`--mhap`) HDF5 sidecars.

GoliathExtractor began as an MIT-licensed fork of [MethylDackel](https://github.com/dpryan79/MethylDackel) (Devon P. Ryan) and now implements an independent C architecture spanning both bisulfite and native modified-base genomes; see [Design evolution & MethylDackel comparison](upstream.md).

## What a run does

1. Load `chrom_mapping.json` (beside the BAM, or `-m`) and an indexed reference FASTA.
2. Process mapped chromosomes/contigs with `"extract": true` in longest-first order within `--chrom-parallel` and `--max-rss-gb` memory gates:
   - **With `--mod-bam`:** enumerate reference canonical sites for each requested modification (`A`/`T` for `m6A`, `C`/`G` for `m4C`/`5mC`/`5hmC`), scan `MM`/`ML` probabilities via `bam_mods_at_qpos` using `--mod-threshold` / `--canonical-threshold`, and emit one output per contig and modification context.
   - **In bisulfite mode:** enumerate reference `C`/`G` sites (`CG` always; `CHG` with `-G`, `CHH` with `-H`), clip overlapping paired mates, and optionally emit read-level/haplotype sidecars (`-R`, `--mhap`).
3. Apply uniform read and base filters (`MAPQ >= --min-mapq`, `Phred >= --min-phred`, secondary/unmapped/QC-fail/dup/supplementary drops, `NH <= 1`).
4. Write sites passing `--min-cov` (default 4) to Zstd/gzip HDF5 (`methylation_data`) and/or TSV, with a JSON sidecar per file.
5. Write `{sample_id}.extraction_manifest.json` and `{sample_id}.timing.json` in the output directory.

Pass/fail decisions are not computed here. The JSON files report counts, coverage, methylation/modification fractions, and filter tallies.

## Pages

- [Install](install.md) — `make`, the Zstd plugin, and release tarballs
- [Command line](cli.md) — flags, `--mod-bam` mode, filters, strand calls, chromosome map
- [Output](output.md) — `methylation_data`, text columns, pattern and haplotype sidecars
- [Extraction QC](extraction_qc_contract.md) — context JSON, manifest (`by_context` & bisulfite summaries), and timing schemas
- [Performance](performance.md) — threads, chromosome parallelism, compression
- [Release packages](release_packaging.md) — self-contained Linux tarballs
- [Design evolution & MethylDackel comparison](upstream.md) — upstream attribution and architecture differences

The repository README is the short form of the same contract.
