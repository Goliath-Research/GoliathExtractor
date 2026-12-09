# Design evolution & MethylDackel comparison

GoliathExtractor originally forked [MethylDackel](https://github.com/dpryan79/MethylDackel) (earlier name PileOMeth) by Devon P. Ryan for coordinate-sorted BS-seq cytosine extraction, and has since evolved into an independent multi-platform DNA methylation and base-modification extractor supporting both **bisulfite BAMs** (`CG`/`CHG`/`CHH`) and **native `MM`/`ML` `--mod-bam` alignments** (bacterial genomic DNA `m6A`/`m4C`/`5mC`/`5hmC` and long-read sequencing), HDF5/Zstd output contracts, chromosome+plasmid parallelism, and read-level/haplotype sidecars. If you cite or compare legacy bisulfite behavior that overlaps MethylDackel, reference <https://github.com/dpryan79/MethylDackel>.

## License

Both programs are MIT. [`LICENSE`](https://github.com/Goliath-Research/GoliathExtractor/blob/main/LICENSE) in this repository keeps:

- Copyright (c) 2015 Devon P. Ryan
- Copyright (c) contributors to GoliathExtractor

The MIT permission notice must stay on copies and substantial portions of the software. Local changes are under the same MIT terms. Vendored `src/cjson/cJSON.c` keeps Copyright (c) 2009-2017 Dave Gamble and cJSON contributors. HTSlib, HDF5, and Zstd are linked under their own licenses and are not relicensed by this file.

## Beyond bisulfite: what GoliathExtractor adds

One executable handles both bisulfite alignments (`CG`/`CHG`/`CHH`) and native long-read / bacterial gDNA `--mod-bam` alignments (`m6A`, `m4C`, `5mC`, `5hmC`) using HTSlib `MM`/`ML` tag parsing (`src/mod_bam.c`).

| Topic | MethylDackel | GoliathExtractor 2026.12.1 |
|-------|----------------|---------------------------|
| Sequencing modes | Bisulfite BS-seq only | Dual-mode: Bisulfite (`CG`/`CHG`/`CHH`) and native `--mod-bam` (`m6A`, `m4C`, `5mC`, `5hmC` for bacterial gDNA & long reads) |
| Commands | `extract`, `mbias`, `mergeContext`, `perRead` | A single `main`. No mbias plots and no merge step |
| Default output | bedGraph (`chromosome`, 0-based half-open interval, percent, methylated, unmethylated), optional methylKit / fraction / logit / counts | HDF5 dataset `methylation_data` (`pos` 1-based, `mC`, `uC`, `tnc`), optional TSV, JSON QC sidecars, `extraction_manifest.json` |
| Contexts | CpG by default; `--CHG`, `--CHH`, `--noCpG` | Bisulfite: `CG` always, `-G`/`-H` add CHG/CHH. `--mod-bam`: `--mod-contexts` selects `m6A`, `m4C`, `5mC`, `5hmC` with probability thresholds |
| Merging a CpG | `--mergeContext` sums the two strands into one interval | Each strand stays its own record |
| Minimum depth | Sites with coverage ≥ 1 are written unless `--minDepth` is set | `--min-cov` defaults to **4** |
| MAPQ / Phred | Defaults MAPQ ≥ 10 and Phred ≥ 5 (`-q`, `-p`) | Defaults MAPQ ≥ **30** and Phred ≥ **20** (`-q`, `-p`) |
| Flag filter | Skips secondary, QC-fail, duplicate, and supplementary; `-F` / `--keepDupes` can change that | Same four flags, plus unmapped, are always dropped. No flag override |
| Multimappers | Optional mappability bigWig or BBM (`libBigWig`) | Drops reads whose `NH` tag is greater than 1. No bigWig |
| Overlap | Default: mates that overlap are not both counted; qualities are combined the way `samtools mpileup` combines them, then `-p` is applied | Coordinate clip: the left mate (smaller `POS`) skips bases at or after the mate start; equal starts yield read2. Qualities are not combined |
| Methylation bias | `mbias` SVG plots and `--OT` / `--OB` / `--CTOT` / `--CTOB` include bounds | No mbias command and no end-trimming bounds |
| Conversion and variants | `--minConversionEfficiency`, `--maxVariantFrac`, `--minOppositeDepth` | Not implemented |
| Per-read output | `perRead`: read name, chromosome, position, CpG percent, informative bases | `-R` writes a sparse per-tile pattern histogram. `--mhap` writes per-read CpG positions and calls. Neither is the `perRead` table |
| Reference and contigs | `MethylDackel extract reference.fa alignments.bam` | FASTA plus `chrom_mapping.json` so FASTA contig, BAM contig, and output stem can differ |
| Threads | Not the model this fork uses | pthread region workers and a memory-gated chromosome pool |
| Compression | Text bedGraph | In-file Zstd filter 32015, gzip if the plugin is absent |

Calling conventions that are still in the same family: Bismark `XG` / `XM` tags when they are present, otherwise C/T on OT/CTOT and G/A on OB/CTOB, and both CpG and (optionally) CHG/CHH contexts.

## Dependencies this fork uses instead of libBigWig

The dynamic link line is HTSlib, HDF5 (serial), pthread, and libm. Zstd is used through the HDF5 plugin at runtime, not through a direct `-lzstd` on the GoliathExtractor link line (`make dynamic`). cJSON is compiled in.
