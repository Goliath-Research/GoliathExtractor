# GoliathExtractor

GoliathExtractor is a high-throughput native C tool (built on HTSlib, HDF5, Zstd, and pthreads) for extracting per-site DNA methylation and base-modification counts from coordinate-sorted, indexed BAMs and reference FASTA genomes. Release **2026.12.1** (tag `v2026.12.1`).

It supports two first-class extraction modes:

- **Bisulfite mode (default):** WGBS / EM-seq / RRBS alignments across `CG` (always), `CHG` (`-G`), and `CHH` (`-H`) contexts, with overlap clipping, strand-aware trinucleotide encoding, and optional read-level pattern (`-R`) and CpG haplotype (`--mhap`) HDF5 sidecars.
- **Native `--mod-bam` mode (bacterial gDNA & long-read sequencing):** Direct htslib `MM`/`ML` tag extraction across **`m6A`**, **`m4C`**, **`5mC`**, and **`5hmC`** (`--mod-contexts`, default `m6A,m4C,5mC`), supporting bacterial genomic DNA (`bacterial_gdna`, chromosomes + plasmids, multi-context strand-specific extraction) and single-end modified-base alignments without bisulfite conversion.

## Install

Debian or Ubuntu, from a clone of this repository:

```bash
make deps    # apt packages, including htslib, HDF5, and zstd (uses sudo)
make         # build/dynamic/<arch>/goliath-extractor
make plugin  # optional Zstd HDF5 filter (libH5Zzstd.so)
```

`<arch>` is `x64` on x86_64 and `arm64` on aarch64. `make` does not run `sudo`. `make install` copies the binary to `/usr/local/bin/goliath-extractor` and the plugin to `/usr/local/hdf5/lib/plugin`, and it appends `HDF5_PLUGIN_PATH` to `~/.bashrc` when that line is absent. It refuses to install a binary or plugin built for another machine.

GitHub Release tag `v2026.12.1` publishes `goliath-extractor-linux-amd64.tar.gz` and `goliath-extractor-linux-aarch64.tar.gz` (each with a `.sha256`). The tarballs are dynamically linked and carry their non-glibc libraries under `lib/`. Details: [Install](docs/install.md), [Release packages](docs/release_packaging.md).

## Usage

```bash
goliath-extractor [options] <input.bam> [output_dir] [ref.fa]
```

The BAM must be coordinate-sorted and indexed. The output directory is the second positional argument or `-o` / `--output-dir` (one of the two is required; the directory is created). The reference FASTA is the optional third positional argument; it overrides `reference` in the chromosome map.

Chromosome/contig names come from `chrom_mapping.json` next to the BAM, or from `-m` / `--chrom-mapping`. Only entries with `"extract": true` are processed. `fasta` is the reference contig, `bam` is the BAM contig, and `name` is the output file stem.

### Bacterial gDNA (`--mod-bam`, Nanopore / long-read)

Extract strand-preserved **`m6A`** (A/T), **`m4C`** (C/G), and **`5mC`** (C/G) counts from a coordinate-sorted `modBAM` (chromosome + plasmids, bacterial genomic DNA):

```json
{
  "reference": "/path/to/bacterial_genome.fa",
  "chromosomes": [
    {"name": "CHR1", "fasta": "NC_000913.3", "bam": "NC_000913.3", "extract": true},
    {"name": "PLAS1", "fasta": "PLASMID_1", "bam": "PLASMID_1", "extract": true}
  ]
}
```

```bash
goliath-extractor \
  --mod-bam \
  --mod-contexts m6A,m4C,5mC \
  --mod-threshold 0.75 \
  --canonical-threshold 0.25 \
  -t 16 -q 30 -p 10 -c 4 \
  -m chrom_mapping.json \
  -o results/sample_bact \
  sample.aligned.bam reference.fa
```

Supported `--mod-contexts` tokens (comma-separated, up to 4): `m6A` (`6mA`, htslib code `a`), `m4C` (`4mC`, ChEBI `-21839`), `5mC` (`m5C`, code `m`), and `5hmC` (`hmC`, code `h`).

### Bisulfite WGBS (`CG` / `CHG` / `CHH`)

```bash
goliath-extractor \
  -t 16 -q 30 -p 20 -c 4 -G -H -s -f hdf5 -z 6 \
  -m chrom_mapping.json -o results/sample_wgbs \
  sample.bam reference.fa
```

### Options

Defaults are the constants in `include/goliath_extractor.h` and the parser in `src/main.c`.

| Option | Default | Effect |
|--------|---------|--------|
| `-h`, `--help` | | Print usage and exit 0 |
| `-t`, `--threads INT` | CPU count (`16` if unreadable) | Region-worker budget, split across in-flight chromosomes/contigs |
| `-q`, `--min-mapq INT` | `30` | Drop reads with MAPQ lower than this |
| `-p`, `--min-phred INT` | `20` | Skip bases with Phred lower than this |
| `-c`, `--min-cov INT` | `4` | Omit sites with `mC + uC` below this from output files |
| `-C`, `--cap-cov INT` | `0` | `0` keeps raw counts. Any positive value rescales sites above the mean coverage of sites passing `--min-cov` down to that mean |
| `-G`, `--CHG` | off | Also extract `CHG` (bisulfite mode) |
| `-H`, `--CHH` | off | Also extract `CHH` (bisulfite mode) |
| `--mod-bam` | off | Extract native BAM `MM`/`ML` base modifications (disables bisulfite mode; emits per-context files) |
| `--mod-contexts STR` | `m6A,m4C,5mC` | Comma-separated native modification contexts (`m6A`, `m4C`, `5mC`, `5hmC`; aliases `6mA`, `4mC`, `m5C`, `hmC`) |
| `--mod-threshold F` | `0.75` | Minimum modification probability `(0.0, 1.0]` to count a base as modified (`mC`) in `--mod-bam` mode |
| `--canonical-threshold F` | `0.25` | Maximum total modification probability sum `[0.0, 1.0)` to count a base as canonical/unmethylated (`uC`) in `--mod-bam` mode |
| `-m`, `--chrom-mapping FILE` | `<bam_dir>/chrom_mapping.json` | Contig map JSON |
| `-z`, `--compression INT` | `6` | `0` = uncompressed HDF5; `1`–`19` = Zstd level when filter `32015` is loaded, otherwise gzip capped at 9 |
| `-k`, `--chunk-size INT` | `1000000` | HDF5 chunk length for `methylation_data` |
| `-f`, `--output-format STR` | `hdf5` | `hdf5`, `txt`, or `both` |
| `-s`, `--split` | off | Bisulfite mode: one file per context (`{name}-CG`, `{name}-CHG`, `{name}-CHH`). Always active per modification context in `--mod-bam` mode |
| `-o`, `--output-dir DIR` | required if omitted positionally | Output directory |
| `-R`, `--read-level` | off | Bisulfite mode: write `{name}-{ctx}.patterns.h5` |
| `--mhap` | off | Bisulfite mode: write `{name}-CG.mhap.h5` |
| `-T`, `--tile-size INT` | `4` | Consecutive sites per read-level tile (`2`–`8`) |
| `--chrom-parallel INT` | `2` | Maximum chromosomes/contigs in flight (drops to `1` when estimated RSS of the two largest exceeds `--max-rss-gb`) |
| `--max-rss-gb INT` | `32` | RSS gate for chromosome parallelism |

Full calling rules, `--mod-bam` semantics, overlap clipping, and file names: [Command line](docs/cli.md).

## Output

- **Bisulfite mode with `--split`:** `{output_dir}/{name}-{ctx}.h5` (or `.txt` when `-f txt`). Without `--split`, contexts share `{output_dir}/{name}.h5` and the sidecar context is `ALL`.
- **Native `--mod-bam` mode:** always writes one file per chromosome/contig and requested modification context (`{output_dir}/{name}-m6A.h5`, `{output_dir}/{name}-m4C.h5`, `{output_dir}/{name}-5mC.h5`, etc.), preserving strand (`+` for `A`/`C`, `-` for `T`/`G`).

HDF5 (default) stores a one-dimensional compound dataset named `methylation_data`:

| Field | HDF5 type | Meaning |
|-------|-----------|---------|
| `pos` | uint32 | 1-based reference position |
| `mC` | uint16 | Modified / methylated base count (`m6A`, `m4C`, `5mC`, `5hmC`, or bisulfite `mC`) |
| `uC` | uint16 | Canonical / unmethylated base count |
| `tnc` | uint8 | Packed trinucleotide code, context (`0` = `mod_bam`, `1` = `CG`, `2` = `CHG`, `3` = `CHH`), and strand (`0` = `+`, `1` = `-`) |

When `-z` is greater than 0 and `H5Zfilter_avail(32015)` succeeds, datasets use the Zstd filter (id **32015**); otherwise gzip/deflate at `min(level, 9)`.

Every written file gets a JSON sidecar (`CHR1-m6A.h5` → `CHR1-m6A.json`, `1-CG.h5` → `1-CG.json`) conforming to `goliath_extractor.context_qc` version `1.0.0`. After the run, the output directory receives `{sample_id}.extraction_manifest.json` (`summary.by_context` for `--mod-bam`, `summary.cpg_*`/`chg_*`/`chh_*` for bisulfite) and `{sample_id}.timing.json`. Pass the output directory without a trailing slash.

Field-level layouts: [Output](docs/output.md). QC & manifest schemas: [Extraction QC](docs/extraction_qc_contract.md).

## Performance

`-t` is a region-worker budget shared across `--chrom-parallel` in-flight chromosomes/contigs while `--max-rss-gb` bounds the estimated working set. `{sample_id}.timing.json` splits wall time into BAM scan and HDF5 write. Notes: [Performance](docs/performance.md).

## Development checks

Python under `src/goliath_extractor/` and `tests/` is type-checked with Pyrefly; integration tests cover native `--mod-bam` extraction (`tests/integration/test_mod_bam_extraction.py`).

```bash
poetry install
poetry run pyrefly check
# or: make typecheck
```

HTML docs are published at [goliath-research.github.io/GoliathExtractor](https://goliath-research.github.io/GoliathExtractor/). Preview locally:

```bash
pip install mkdocs-material
mkdocs serve
```

## Origin & License

GoliathExtractor originally forked [MethylDackel](https://github.com/dpryan79/MethylDackel) (Devon P. Ryan, MIT) for bisulfite cytosine extraction and has since evolved into an independent multi-platform native-C methylation and modified-base extractor adding HDF5/Zstd contracts, multi-contig parallelism, read-level/haplotype sidecars, and native `htslib` `--mod-bam` (`m6A`, `m4C`, `5mC`, `5hmC`) extraction for bacterial and long-read genomes. See [Design evolution & MethylDackel comparison](docs/upstream.md) and [`LICENSE`](LICENSE).

MIT. Copyright (c) 2015 Devon P. Ryan and the GoliathExtractor contributors. Copies must keep the copyright and permission notice in [`LICENSE`](LICENSE). Vendored cJSON remains Copyright (c) 2009-2017 Dave Gamble and cJSON contributors. HTSlib, HDF5, and Zstd keep their own licenses.
