# Install

GoliathExtractor is a C program. The supported build is the dynamic binary produced by `make` on Linux x86_64 or aarch64. Release **2026.12.1** is tag `v2026.12.1`.

## Build from source

The Makefile targets Debian and Ubuntu package names.

```bash
git clone https://github.com/Goliath-Research/GoliathExtractor.git
cd GoliathExtractor
make deps
make
```

`make deps` runs `sudo apt-get install` for:

- `build-essential`, `cmake`, `git`
- `libhdf5-dev`, `libhts-dev`, `hdf5-tools`
- `zlib1g-dev`, `libbz2-dev`, `liblzma-dev`
- `libcurl4-gnutls-dev`, `libssl-dev`
- `libzstd-dev`, `zstd`

`make` (the same as `make dynamic`) compiles with `gcc -O2` and links `libhts`, `libhdf5_serial`, `libhdf5_serial_hl`, `libpthread`, and `libm`. It does not pass `-fopenmp`; threads are pthreads. The binary is `build/dynamic/x64/goliath-extractor` or `build/dynamic/arm64/goliath-extractor`.

`make debug` builds `build/debug/<arch>/goliath-extractor` with `-g -O0 -DDEBUG`. `make static` attempts a fully static link. The Makefile notes that a static link needs static HTSlib and HDF5 archives that a normal distro install does not ship, so the dynamic binary is the one CI builds and packages.

`make clean` deletes `build/`.

## Zstd HDF5 plugin

Filter id **32015** is the HDF5 Zstandard filter. It is a plugin, not part of the stock HDF5 library this program links. Without it, HDF5 output still succeeds and uses gzip.

```bash
make plugin
```

That runs `scripts/install_hdf5_zstd_plugin.sh` and writes `build/dynamic/<arch>/hdf5_zstd_plugin/libH5Zzstd.so`. The target prints an `HDF5_PLUGIN_PATH` export for in-tree use. GoliathExtractor logs at startup whether `H5Zfilter_avail(32015)` succeeds.

## System install

```bash
make install
```

`make install` builds the dynamic binary and the plugin, then checks `file` output against the host (`x86-64` or `aarch64`). On a mismatch it exits before copying. On a match it:

- copies the binary to `/usr/local/bin/goliath-extractor`
- copies `libH5Zzstd.so` to `/usr/local/hdf5/lib/plugin/`
- appends `export HDF5_PLUGIN_PATH=/usr/local/hdf5/lib/plugin` to `~/.bashrc` when that file does not already mention `HDF5_PLUGIN_PATH`

Open a new shell, or export `HDF5_PLUGIN_PATH` yourself, before expecting Zstd-compressed files.

## Release tarball

The unified `ubuntu:26.04` `goliath-worker` image compiles `goliath-extractor` and `libH5Zzstd.so` directly from source (Ubuntu 26.04 and 24.04 are supported). Standalone GitHub Release tags `v*` build `goliath-extractor-linux-amd64.tar.gz` and `goliath-extractor-linux-aarch64.tar.gz` on Ubuntu 22.04 for broad glibc compatibility. See [Release packages](release_packaging.md).

```bash
mkdir -p "$HOME/goliath-extractor"
tar -xzf goliath-extractor-linux-amd64.tar.gz -C "$HOME/goliath-extractor"
. "$HOME/goliath-extractor/env.sh"
goliath-extractor --help
```

`env.sh` puts `bin` on `PATH`, points `HDF5_PLUGIN_PATH` at the bundled plugin, and sets `LD_LIBRARY_PATH` as a fallback. The binary's RPATH already looks in `lib/`.

## Python checks

`pyproject.toml` is a Poetry project with `package-mode = false`. It exists so Pyrefly can type-check `src/cap_coverage.py` and `tests/`. The C binary does not import those modules. `src/cap_coverage.py` rescales a pandas DataFrame; `--cap-cov` in the binary is the C path in `src/output_formats.c`.

```bash
poetry install
poetry run pyrefly check
```

`make typecheck` runs the same command.

## Documentation site

The Markdown in `docs/` is a [MkDocs Material](https://squidfunk.github.io/mkdocs-material/) site, published at [goliath-research.github.io/GoliathExtractor](https://goliath-research.github.io/GoliathExtractor/). Pull requests and the Pages workflow install [`requirements/mkdocs.txt`](https://github.com/Goliath-Research/GoliathExtractor/blob/main/requirements/mkdocs.txt) with `pip install --require-hashes` and run `mkdocs build --strict`. Pull requests do not deploy. Pushes to `main` publish the site.

```bash
pip install mkdocs-material
mkdocs build --strict
mkdocs serve
```

The HTML file `GoliathExtractor_Documentation.html` at the repository root is an older snapshot. Use `README.md` and `docs/` for release 2026.12.1.
